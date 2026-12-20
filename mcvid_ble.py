#!/usr/bin/env python3
"""Bluetooth side of mcvid: find, storage and send.

Needs bleak and the pinned monicard-cli package (`uv sync` installs both) and
is started by mcvid.py under a no-network sandbox. On macOS, run it from a
terminal app that has Bluetooth permission (System Settings > Privacy & Security
> Bluetooth).
"""

from __future__ import annotations

import argparse
import asyncio
import struct
import sys
import time
from pathlib import Path

from monicard.constants import SERIAL_DATA_CHARACTERISTIC_UUID
import monicard.operations as ops
from monicard.control_protocol import encode_control
from monicard.operations import upload_bytes
from monicard.session import MoniCardClient
from monicard.watchface_protocol import CATEGORY_FILE, DEFAULT_CHUNK_SIZE, TransferBytes, encode_abort

HERE = Path(__file__).resolve().parent
ADDRESS_FILE = HERE / ".card-address"
GET_FS_INFO, GET_FS_INFO_RESPONSE = 32, 33
FREE_MARGIN = 50 * 1024  # same safety margin as MoniCard-web
# Measured on 15 s of a busy music video at 240x320/20 fps: MP4 q4 = 4.6 MB, GIF = 11.8 MB.
MP4_BYTES_PER_S = 306_000
GIF_BYTES_PER_S = 790_000
WEB_PACKET = 244  # MoniCard-web: 240-byte payload + 4-byte header at MTU 247

# "web" follows NekodaKohaku/MoniCard-web: one BLE packet per write (sized to the
# link's MTU), no per-write acknowledgement, 4 ms between writes, 8 ms between
# 10 KiB blocks. "safe" is monicard-cli's default: 512-byte acknowledged writes
# with 30 ms between them; much slower.
PACING = {
    "web": {"response": False, "write_delay": 0.004, "block_delay": 0.008},
    "safe": {"response": True, "write_delay": 0.03, "block_delay": 0.0},
}


def _crc_table() -> list[int]:
    table = []
    for i in range(256):
        c = i << 24
        for _ in range(8):
            c = ((c << 1) ^ 0x04C11DB7) if c & 0x80000000 else (c << 1)
        table.append(c & 0xFFFFFFFF)
    return table


_CRC_TABLE = _crc_table()


def fast_crc32_mpeg2(data: bytes) -> int:
    """Table-driven CRC-32/MPEG-2; same result as monicard's bitwise crc32_mpeg2, ~10x faster."""
    crc, t = 0xFFFFFFFF, _CRC_TABLE
    for b in data:
        crc = ((crc << 8) & 0xFFFFFFFF) ^ t[(crc >> 24) ^ b]
    return crc


def fast_prepare_transfer_bytes(raw: bytes) -> TransferBytes:
    raw = bytes(raw)
    aligned = (len(raw) + 3) & ~3
    padded = raw + b"\x00" * (aligned - len(raw))
    crc = fast_crc32_mpeg2(padded)
    return TransferBytes(raw_length=len(raw), aligned_length=aligned, crc=crc, payload=padded + crc.to_bytes(4, "little"))


# upload_bytes() calls prepare_transfer_bytes() through the operations module.
ops.prepare_transfer_bytes = fast_prepare_transfer_bytes


def transfer_length(n: int) -> int:
    return ((n + 3) & ~3) + 4


def fmt_bytes(n: float) -> str:
    return f"{n / 1024 / 1024:.1f} MB" if n >= 1024 * 1024 else f"{n / 1024:.0f} KB"


def fmt_time(seconds: float) -> str:
    seconds = max(0, int(seconds))
    return f"{seconds // 60}:{seconds % 60:02d}"


class ProgressBar:
    def __init__(self, total_bytes: int, width: int = 28, stream=sys.stderr) -> None:
        self.total = total_bytes
        self.width = width
        self.stream = stream
        self.start = time.monotonic()
        self.done = 0
        self.tty = stream.isatty()
        self._last_line = 0.0

    def update(self, done_bytes: int) -> None:
        self.done = min(done_bytes, self.total)
        now = time.monotonic()
        # On a terminal redraw in place; otherwise print a line every 5 s.
        if not self.tty and now - self._last_line < 5 and self.done < self.total:
            return
        self._last_line = now
        self.stream.write(("\r" if self.tty else "") + self.render(now) + ("" if self.tty else "\n"))
        self.stream.flush()

    def render(self, now: float | None = None) -> str:
        now = time.monotonic() if now is None else now
        frac = self.done / self.total if self.total else 1.0
        filled = int(frac * self.width)
        bar = "█" * filled + "░" * (self.width - filled)
        elapsed = now - self.start
        rate = self.done / elapsed if elapsed > 0 else 0.0
        eta = (self.total - self.done) / rate if rate > 0 else 0.0
        return (f"  {bar} {frac * 100:5.1f}%  {fmt_bytes(self.done)} / {fmt_bytes(self.total)}  "
                f"{rate / 1024:5.1f} KB/s  elapsed {fmt_time(elapsed)}  left ~{fmt_time(eta)} ")

    def finish(self) -> None:
        if self.tty:
            self.stream.write("\n")
            self.stream.flush()


def saved_address(given: str | None) -> str | None:
    if given:
        return given
    if ADDRESS_FILE.exists():
        return ADDRESS_FILE.read_text().strip() or None
    return None


def say(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


async def read_fs_info(client: MoniCardClient) -> tuple[int, int] | None:
    """(total_bytes, free_bytes) as the card reports them, or None."""
    body = await client.send_control_command(
        encode_control(GET_FS_INFO, b"\x01"), expected_command=GET_FS_INFO_RESPONSE, timeout=5.0
    )
    if len(body) < 12:
        return None
    block, total, free = struct.unpack_from("<III", body, 0)
    return block * total, block * free


async def do_upload(client, data: bytes, remote_name: str, *, block_delay: float, bar: ProgressBar) -> dict:
    """Upload with a progress bar. `client` is a connected MoniCardClient (or a test double)."""
    chunk = DEFAULT_CHUNK_SIZE

    async def on_progress(done_chunks: int, total_chunks: int) -> None:
        bar.update(done_chunks * chunk)
        if block_delay:
            await asyncio.sleep(block_delay)

    try:
        return await upload_bytes(client, data=data, remote_name=remote_name, chunk_size=chunk, progress=on_progress)
    except asyncio.CancelledError:
        bar.finish()
        say("cancelled; telling the card to abort the transfer...")
        try:
            await asyncio.wait_for(client.send_category(CATEGORY_FILE, encode_abort()), timeout=3)
        except Exception:
            pass
        raise


# ------------------------------------------------------------------ commands --

async def find(args: argparse.Namespace) -> int:
    from bleak import BleakScanner

    say("scanning 10 s for MoniCard devices...")
    found = await BleakScanner.discover(timeout=10, return_adv=True)
    cards = [(d.address, d.name or a.local_name, a.rssi) for d, a in found.values()
             if (d.name or a.local_name or "").lower().startswith("monicard")]
    if not cards:
        say("no MoniCard found: wake the card's screen, keep it close, and close the 魔力卡 app on your phone")
        return 1
    for addr, name, rssi in cards:
        print(f"  {name}  {addr}  (signal {rssi} dBm)")
    if len(cards) > 1:
        say("several cards found: pass --address to send/storage")
        return 1
    ADDRESS_FILE.write_text(cards[0][0] + "\n")
    print(f"saved {cards[0][0]} to {ADDRESS_FILE.name}; send/storage will use it")
    return 0


async def storage(args: argparse.Namespace) -> int:
    say("connecting...")
    async with MoniCardClient(address=saved_address(args.address)) as client:
        info = await read_fs_info(client)
    if info is None:
        say("the card sent an unexpected reply")
        return 1
    total, free = info
    used = total - free
    frac = used / total if total else 0.0
    bar = "█" * int(frac * 24) + "░" * (24 - int(frac * 24))
    room = max(0, free - FREE_MARGIN)
    print(f"used  {fmt_bytes(used)} of {fmt_bytes(total)}  {bar} {frac * 100:.0f}%  (includes ~1.5-2.3 MB the system reserves)")
    print(f"free  {fmt_bytes(free)}")
    print(f"room for about {room / MP4_BYTES_PER_S:.0f} s of MP4 or {room / GIF_BYTES_PER_S:.0f} s of GIF "
          f"(default quality; busy footage needs more)")
    return 0


async def send(args: argparse.Namespace) -> int:
    clip = Path(args.clip)
    data = clip.read_bytes()
    transfer_len = transfer_length(len(data))
    pacing = PACING[args.pacing]
    address = saved_address(args.address)
    if not address:
        say("no card address; run `uv run mcvid.py find` first")
        return 1

    say(f"connecting to {address}...")
    client = MoniCardClient(address=address, response=pacing["response"], write_delay=pacing["write_delay"])
    await client.connect()
    try:
        if args.pacing == "web":
            char = client.client.services.get_characteristic(SERIAL_DATA_CHARACTERISTIC_UUID)
            size = getattr(char, "max_write_without_response_size", 0) or 0
            # MoniCard-web writes (MTU 247 - 7) bytes of payload = 244-byte packets.
            # Stay at or below that even if macOS reports a bigger MTU.
            client.max_write_size = max(20, min(WEB_PACKET, size)) if size else WEB_PACKET
            say(f"connected; web pacing, {client.max_write_size}-byte writes (link allows {size or 'unknown'})")
        else:
            say(f"connected; safe pacing, {client.max_write_size}-byte acknowledged writes")

        try:
            info = await read_fs_info(client)
        except Exception as exc:
            info = None
            say(f"couldn't read free space ({exc}); uploading anyway")
        if info:
            free = info[1]
            say(f"card free space: {fmt_bytes(free)}; clip needs {fmt_bytes(transfer_len)}")
            if transfer_len + FREE_MARGIN > free:
                say("not enough space: delete some clips on the card (long-press the left button) and retry")
                return 1

        say(f"uploading {clip.name} as {args.remote_name}  (Ctrl-C cancels)")
        bar = ProgressBar(transfer_len)
        bar.update(0)
        try:
            await do_upload(client, data, args.remote_name, block_delay=pacing["block_delay"], bar=bar)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            bar.finish()
            say(f"upload failed at {bar.done / transfer_len * 100:.1f}% "
                f"({fmt_bytes(bar.done)} of {fmt_bytes(transfer_len)}, after {fmt_time(time.monotonic() - bar.start)}): "
                f"{type(exc).__name__}: {exc}")
            if "disconnect" in str(exc).lower():
                say("the Bluetooth link dropped. Keep the card's screen on (turn off auto screen-off in its "
                    "power-saving menu), keep it close, and keep the 魔力卡 phone app closed."
                    + ("" if args.pacing == "safe" else " If it keeps dropping, try --pacing safe."))
            return 1
        bar.finish()
        say(f"done in {fmt_time(time.monotonic() - bar.start)}: {clip.name} is on the card as {args.remote_name}")
        return 0
    finally:
        await client.disconnect()


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("find")
    st = sub.add_parser("storage")
    st.add_argument("--address")
    s = sub.add_parser("send")
    s.add_argument("clip")
    s.add_argument("--remote-name", required=True)
    s.add_argument("--address")
    s.add_argument("--pacing", choices=sorted(PACING), default="web")
    args = p.parse_args()
    fn = {"find": find, "storage": storage, "send": send}[args.cmd]
    try:
        sys.exit(asyncio.run(fn(args)))
    except KeyboardInterrupt:
        sys.exit(130)


if __name__ == "__main__":
    main()

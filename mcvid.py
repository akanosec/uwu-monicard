#!/usr/bin/env python3
"""Cut clips from any video for a MoniCard (魔力卡) and upload them over Bluetooth.

  prepare - get videos ready for the picker: a small preview copy, thumbnails
            and the measured size of every frame (all stored in work/).
  pick    - serve the clip picker on http://127.0.0.1 (local only).
  make    - cut a clip and convert it to what the card plays: 240x320, 20 fps,
            silent Motion-JPEG in a minimal MP4. `--format gif` makes a GIF.
  find    - scan for the card and save its address for send/storage.
  storage - read the card's used/free storage (read-only).
  send    - upload a clip. Runs the Bluetooth code under a macOS sandbox
            profile that denies all network access.

prepare, pick and make use only ffmpeg and the Python standard library.
"""

from __future__ import annotations

import argparse
import http.server
import importlib.util
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import webbrowser
from pathlib import Path

WIDTH, HEIGHT = 240, 320
FPS = 20
MAX_SECONDS = 10.0
HERE = Path(__file__).resolve().parent
VIDEOS = HERE / "videos"
WORK = HERE / "work"
CLIPS = HERE / "clips"
PICKER = HERE / "picker"
VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".mkv", ".webm", ".avi", ".gif"}
THUMB_STEP = 5           # seconds between timeline thumbnails
QUALITIES = (4, 7, 10, 13)
SANDBOX_EXEC = "/usr/bin/sandbox-exec"
# Deny every kind of network access; Bluetooth goes through XPC to bluetoothd,
# which is not network access, so BLE keeps working.
NO_NETWORK_PROFILE = "(version 1)(allow default)(deny network*)"


# ---------------------------------------------------------------- MP4 muxer --
# Byte-for-byte the same output as buildMjpegMp4() in NekodaKohaku/MoniCard-web.

def _box(kind: str, *parts: bytes) -> bytes:
    body = b"".join(parts)
    return struct.pack(">I", len(body) + 8) + kind.encode("ascii") + body


def _full_box(kind: str, version: int, flags: int, *parts: bytes) -> bytes:
    return _box(kind, bytes([version]) + flags.to_bytes(3, "big"), *parts)


def _u16(v: int) -> bytes:
    return struct.pack(">H", v & 0xFFFF)


def _u32(v: int) -> bytes:
    return struct.pack(">I", v & 0xFFFFFFFF)


def _fixed16(v: int) -> bytes:
    return _u32(v << 16)


_MATRIX = _fixed16(1) + _u32(0) * 3 + _fixed16(1) + _u32(0) * 3 + _u32(0x40000000)


def _sample_entry(width: int, height: int) -> bytes:
    codec = b"Motion JPEG"
    name = bytes([len(codec)]) + codec + bytes(32 - 1 - len(codec))
    return _box(
        "mjpg",
        bytes(6), _u16(1), _u16(0), _u16(0), _u32(0), _u32(0), _u32(0),
        _u16(width), _u16(height), _u32(0x00480000), _u32(0x00480000), _u32(0),
        _u16(1), name, _u16(24), _u16(0xFFFF),
    )


def build_mjpeg_mp4(frames: list[bytes], fps: int = FPS, width: int = WIDTH, height: int = HEIGHT) -> bytes:
    if not frames:
        raise ValueError("no frames to encode")
    n = len(frames)
    duration_ms = max(1, round(n / fps * 1000))
    ftyp = _box("ftyp", b"isom", _u32(512), b"isom", b"iso2", b"mp41", b"mjpg")
    mdat = _box("mdat", *frames)
    stsd = _full_box("stsd", 0, 0, _u32(1), _sample_entry(width, height))
    stts = _full_box("stts", 0, 0, _u32(1), _u32(n), _u32(1))
    stsc = _full_box("stsc", 0, 0, _u32(1), _u32(1), _u32(n), _u32(1))
    stsz = _full_box("stsz", 0, 0, _u32(0), _u32(n), *(_u32(len(f)) for f in frames))
    stco = _full_box("stco", 0, 0, _u32(1), _u32(len(ftyp) + 8))
    stss = _full_box("stss", 0, 0, _u32(n), *(_u32(i + 1) for i in range(n)))
    stbl = _box("stbl", stsd, stts, stsc, stsz, stco, stss)
    vmhd = _full_box("vmhd", 0, 1, _u16(0) * 4)
    dinf = _box("dinf", _full_box("dref", 0, 0, _u32(1), _full_box("url ", 0, 1)))
    minf = _box("minf", vmhd, dinf, stbl)
    mdhd = _full_box("mdhd", 0, 0, _u32(0), _u32(0), _u32(fps), _u32(n), _u16(21956), _u16(0))
    hdlr = _full_box("hdlr", 0, 0, _u32(0), b"vide", _u32(0) * 3, b"VideoHandler", b"\x00")
    mdia = _box("mdia", mdhd, hdlr, minf)
    tkhd = _full_box(
        "tkhd", 0, 7,
        _u32(0), _u32(0), _u32(1), _u32(0), _u32(duration_ms), bytes(8),
        _u16(0), _u16(0), _u16(0), _u16(0), _MATRIX, _fixed16(width), _fixed16(height),
    )
    trak = _box("trak", tkhd, mdia)
    mvhd = _full_box(
        "mvhd", 0, 0,
        _u32(0), _u32(0), _u32(1000), _u32(duration_ms), _fixed16(1), _u16(0x0100), _u16(0),
        bytes(8), _MATRIX, bytes(24), _u32(2),
    )
    return ftyp + mdat + _box("moov", mvhd, trak)


# ------------------------------------------------------------------ helpers --

def need(tool: str) -> str:
    path = shutil.which(tool)
    if not path:
        sys.exit(f"error: {tool} not found (macOS: brew install ffmpeg)")
    return path


def probe(src: Path) -> dict:
    """Duration (s), width and height of the first video stream; missing values are None."""
    out = subprocess.run(
        [need("ffprobe"), "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=width,height:format=duration", "-of", "json", str(src)],
        capture_output=True, text=True,
    ).stdout
    try:
        j = json.loads(out or "{}")
    except json.JSONDecodeError:
        j = {}
    st = (j.get("streams") or [{}])[0]
    try:
        duration = float(j.get("format", {}).get("duration"))
    except (TypeError, ValueError):
        duration = None
    return {"duration": duration, "width": st.get("width"), "height": st.get("height")}


def geometry(fit: str, x: float) -> str:
    if fit == "cover":
        return (f"scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=increase,"
                f"crop={WIDTH}:{HEIGHT}:(iw-{WIDTH})*{x}:(ih-{HEIGHT})/2,setsar=1")
    return (f"scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=decrease,"
            f"pad={WIDTH}:{HEIGHT}:(ow-iw)/2:(oh-ih)/2:black,setsar=1")


def _ffmpeg() -> list[str]:
    return [need("ffmpeg"), "-hide_banner", "-loglevel", "error", "-nostdin", "-y"]


def _input_args(src: Path, start: float, duration: float) -> list[str]:
    return [*_ffmpeg(), "-ss", f"{start}", "-t", f"{duration}", "-i", str(src),
            "-an", "-sn", "-dn", "-map_metadata", "-1"]


def make_gif(src: Path, start: float, duration: float, fit: str, x: float, out: Path) -> None:
    vf = (f"fps={FPS},{geometry(fit, x)},split[a][b];"
          "[a]palettegen=stats_mode=diff[p];[b][p]paletteuse=dither=bayer:bayer_scale=4:diff_mode=rectangle")
    subprocess.run([*_input_args(src, start, duration), "-filter_complex", vf, "-loop", "0", str(out)], check=True)


def extract_frames(src: Path, start: float, duration: float, fit: str, x: float, quality: int, workdir: Path) -> list[bytes]:
    cmd = [
        *_input_args(src, start, duration),
        "-vf", f"fps={FPS},{geometry(fit, x)},format=yuvj420p",
        "-c:v", "mjpeg", "-q:v", str(quality),
        str(workdir / "f_%05d.jpg"),
    ]
    subprocess.run(cmd, check=True)
    frames = [p.read_bytes() for p in sorted(workdir.glob("f_*.jpg"))]
    return frames[: int(round(duration * FPS))]


def slugify(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "video"


def titleize(stem: str) -> str:
    t = re.sub(r"[-_]+", " ", stem).strip()
    return " ".join(w[:1].upper() + w[1:] for w in t.split()) if t == t.lower() else t


def display_path(p: Path) -> str:
    """Path as the picker should print it in commands: relative to this folder when inside it."""
    p = Path(os.path.abspath(p))  # keep symlinks as given
    try:
        return str(p.relative_to(HERE))
    except ValueError:
        return str(p)


# ----------------------------------------------------------------- prepare --

def _proxy_cmd(src: Path, out: Path) -> list[str]:
    # 960-wide H.264 with frequent keyframes so the browser can seek quickly.
    return [*_ffmpeg(), "-i", str(src), "-map", "0:v:0", "-map", "0:a:0?",
            "-vf", "scale='min(960,iw)':-2", "-c:v", "libx264", "-preset", "veryfast", "-crf", "24",
            "-g", "12", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "96k",
            "-movflags", "+faststart", str(out)]


def _thumbs_cmd(src: Path, outdir: Path) -> list[str]:
    return [*_ffmpeg(), "-i", str(src), "-an", "-vf", f"fps=1/{THUMB_STEP}:round=down,scale=320:-2",
            "-q:v", "4", "-start_number", "0", str(outdir / "t_%03d.jpg")]


def _sizes_cmd(src: Path, tmp: Path) -> list[str]:
    # Encode every frame the way `make` does (centre crop) at each quality and
    # record only the JPEG sizes; the picker sums them to estimate clip sizes.
    splits = "".join(f"[s{q}]" for q in QUALITIES)
    vf = f"fps={FPS},{geometry('cover', 0.5)},format=yuvj420p,split={len(QUALITIES)}{splits}"
    cmd = [*_ffmpeg(), "-i", str(src), "-an", "-filter_complex", vf]
    for q in QUALITIES:
        cmd += ["-map", f"[s{q}]", "-c:v", "mjpeg", "-q:v", str(q), "-f", "framecrc", str(tmp / f"q{q}.txt")]
    return cmd


def _read_framecrc(path: Path) -> list[int]:
    sizes = []
    for line in path.read_text().splitlines():
        if line.startswith("#"):
            continue
        fields = [f.strip() for f in line.split(",")]
        if len(fields) >= 5:
            sizes.append(int(fields[4]))
    return sizes


def prepare_one(src: Path, slug: str) -> dict:
    info = probe(src)
    if not info["width"]:
        raise RuntimeError(f"{src}: no video stream ffmpeg can read")
    out = WORK / slug
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    with tempfile.TemporaryDirectory(prefix="mcvid-sizes-") as tmp:
        cmds = [_proxy_cmd(src, out / "proxy.mp4"), _thumbs_cmd(src, out), _sizes_cmd(src, Path(tmp))]
        procs = [subprocess.Popen(c) for c in cmds]
        if any(p.wait() for p in procs):
            raise RuntimeError(f"{src}: ffmpeg failed")
        sizes = {str(q): _read_framecrc(Path(tmp) / f"q{q}.txt") for q in QUALITIES}
    (out / "sizes.json").write_text(json.dumps(sizes, separators=(",", ":")))
    return {
        "slug": slug,
        "title": titleize(src.stem),
        "source": display_path(src),
        "duration": info["duration"] or len(sizes["4"]) / FPS,
        "width": info["width"],
        "height": info["height"],
        "thumbs": len(list(out.glob("t_*.jpg"))),
        "thumb_step": THUMB_STEP,
        "mtime": int(src.stat().st_mtime),
    }


def load_library() -> list[dict]:
    try:
        return json.loads((WORK / "library.json").read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return []


def save_library(lib: list[dict]) -> None:
    WORK.mkdir(exist_ok=True)
    (WORK / "library.json").write_text(json.dumps(lib, indent=1, ensure_ascii=False) + "\n")


def cmd_prepare(args: argparse.Namespace) -> None:
    if args.videos:
        srcs = [Path(v).expanduser() for v in args.videos]
    else:
        srcs = sorted(p for p in VIDEOS.glob("*") if p.suffix.lower() in VIDEO_EXTS) if VIDEOS.is_dir() else []
        if not srcs:
            sys.exit(f"no videos given and none in {display_path(VIDEOS)}/; "
                     "put some there or pass paths: uv run mcvid.py prepare path/to/video.mp4")
    missing = [s for s in srcs if not s.is_file()]
    if missing:
        sys.exit("error: no such file: " + ", ".join(map(str, missing)))

    # Forget videos whose file is gone (and delete their preview files); keep everything else.
    lib = []
    for e in load_library():
        if (HERE / e["source"]).is_file():
            lib.append(e)
        else:
            print(f"removed: {e['source']} (file is gone)")
            shutil.rmtree(WORK / e["slug"], ignore_errors=True)
    by_source = {e["source"]: e for e in lib}
    todo = []
    for src in srcs:
        entry = by_source.get(display_path(src))
        fresh = (entry and entry.get("mtime") == int(src.stat().st_mtime)
                 and (WORK / entry["slug"] / "sizes.json").is_file())
        if fresh and not args.force:
            print(f"up to date: {display_path(src)}")
            continue
        if entry:
            slug = entry["slug"]
        else:
            base = slug = slugify(src.stem)
            taken = {e["slug"] for e in lib} | {s for _, s in todo}
            n = 2
            while slug in taken:
                slug, n = f"{base}-{n}", n + 1
        todo.append((src, slug))

    for i, (src, slug) in enumerate(todo, 1):
        t0 = time.monotonic()
        print(f"[{i}/{len(todo)}] preparing {display_path(src)} ...", flush=True)
        entry = prepare_one(src, slug)
        lib = [e for e in lib if e["slug"] != slug] + [entry]
        save_library(lib)
        print(f"        {entry['duration']:.0f} s video, {entry['thumbs']} thumbnails, "
              f"done in {time.monotonic() - t0:.0f} s", flush=True)
    if not todo:
        save_library(lib)
    print(f"{len(lib)} video(s) ready. Open the picker with: uv run mcvid.py pick")


# -------------------------------------------------------------------- pick --

class PickerHandler(http.server.SimpleHTTPRequestHandler):
    """Serves only picker/ and work/, with HTTP Range support (needed for video seeking)."""

    ROOTS = {"picker": PICKER, "work": WORK}

    def __init__(self, *a, **kw):
        super().__init__(*a, directory=str(HERE), **kw)

    def translate_path(self, path: str) -> str:
        real = Path(super().translate_path(path)).resolve()
        for root in self.ROOTS.values():
            if real == root.resolve() or root.resolve() in real.parents:
                return str(real)
        return str(HERE / "__denied__")

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            self.send_response(302)
            self.send_header("Location", "/picker/")
            self.end_headers()
            return
        super().do_GET()

    def send_head(self):
        rng = self.headers.get("Range")
        path = Path(self.translate_path(self.path))
        if not rng or not path.is_file():
            return super().send_head()
        m = re.match(r"bytes=(\d*)-(\d*)$", rng.strip())
        size = path.stat().st_size
        if not m:
            self.send_error(416)
            return None
        start = int(m[1]) if m[1] else max(0, size - int(m[2] or 0))
        end = min(int(m[2]), size - 1) if (m[1] and m[2]) else size - 1
        if start >= size or start > end:
            self.send_response(416)
            self.send_header("Content-Range", f"bytes */{size}")
            self.end_headers()
            return None
        f = path.open("rb")
        f.seek(start)
        self.send_response(206)
        self.send_header("Content-Type", self.guess_type(str(path)))
        self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Accept-Ranges", "bytes")
        self.end_headers()
        self._remaining = end - start + 1
        return f

    def copyfile(self, src, dst):
        left = getattr(self, "_remaining", None)
        if left is None:
            return super().copyfile(src, dst)
        while left > 0:
            chunk = src.read(min(1 << 16, left))
            if not chunk:
                break
            try:
                dst.write(chunk)
            except (BrokenPipeError, ConnectionResetError):
                break
            left -= len(chunk)

    def end_headers(self):
        self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    def log_message(self, *a):
        pass


def cmd_pick(args: argparse.Namespace) -> None:
    if not load_library():
        print("note: no videos prepared yet; run `uv run mcvid.py prepare` first", file=sys.stderr)
    server = http.server.ThreadingHTTPServer(("127.0.0.1", args.port), PickerHandler)
    url = f"http://127.0.0.1:{args.port}/picker/"
    print(f"picker at {url}  (Ctrl-C stops it)", flush=True)
    if not args.no_open:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


# -------------------------------------------------------------------- make --

def cmd_make(args: argparse.Namespace) -> None:
    src = Path(args.input).expanduser()
    if not src.is_file():
        sys.exit(f"error: no such file: {src}")
    total = probe(src)["duration"]
    limit = 60.0 if args.allow_long else MAX_SECONDS
    if args.duration > limit:
        print(f"note: clipping --duration to {limit:g}s" + ("" if args.allow_long else " (use --allow-long to test longer clips)"), file=sys.stderr)
    duration = min(args.duration, limit)
    if total is not None:
        if args.start >= total:
            sys.exit(f"error: --start {args.start}s is past the end of the video ({total:.1f}s)")
        duration = min(duration, total - args.start)
    if not 0.0 <= args.x <= 1.0:
        sys.exit("error: --x must be between 0 (left edge) and 1 (right edge)")
    ext = ".gif" if args.format == "gif" else ".mp4"
    out = Path(args.out).expanduser() if args.out else CLIPS / f"{src.stem}_{args.start:g}s{ext}"
    out.parent.mkdir(parents=True, exist_ok=True)
    if args.format == "gif":
        make_gif(src, args.start, duration, args.fit, args.x, out)
        size = out.stat().st_size
        print(f"{out}  ({duration:.2f}s GIF, {size / 1024:.0f} KiB)")
        if size > 20 * 1024 * 1024:
            print("warning: over the card's 20 MB image limit; shorten the clip", file=sys.stderr)
        return
    with tempfile.TemporaryDirectory(prefix="mcvid-") as tmp:
        frames = extract_frames(src, args.start, duration, args.fit, args.x, args.quality, Path(tmp))
    if not frames:
        sys.exit("error: ffmpeg produced no frames")
    data = build_mjpeg_mp4(frames)
    out.write_bytes(data)
    print(f"{out}  ({len(frames)} frames, {len(frames) / FPS:.2f}s, {len(data) / 1024:.0f} KiB)")


# --------------------------------------------------------------- bluetooth --

def _ble(sub: list[str], no_sandbox: bool = False) -> None:
    """Run mcvid_ble.py with this interpreter, inside the no-network sandbox. Never returns."""
    if not (importlib.util.find_spec("bleak") and importlib.util.find_spec("monicard")):
        sys.exit("error: the Bluetooth dependencies aren't installed for this Python; "
                 "run it as `uv run mcvid.py ...` (see README)")
    cmd = [sys.executable, str(HERE / "mcvid_ble.py"), *sub]
    if not no_sandbox:
        if not Path(SANDBOX_EXEC).exists():
            sys.exit("error: sandbox-exec not found (it's macOS-only). "
                     "Add --no-sandbox to run without the no-network sandbox.")
        cmd = [SANDBOX_EXEC, "-p", NO_NETWORK_PROFILE, *cmd]
    os.execv(cmd[0], cmd)


def cmd_find(args: argparse.Namespace) -> None:
    _ble(["find"], args.no_sandbox)


def cmd_storage(args: argparse.Namespace) -> None:
    _ble(["storage", *(["--address", args.address] if args.address else [])], args.no_sandbox)


def cmd_send(args: argparse.Namespace) -> None:
    clip = Path(args.clip).expanduser().resolve()
    if not clip.is_file():
        sys.exit(f"error: no such file: {clip}")
    remote = args.remote_name or f"v{_base36(int(time.time() * 1000))}{clip.suffix.lower()}"
    sub = ["send", str(clip), "--remote-name", remote, "--pacing", args.pacing]
    if args.address:
        sub += ["--address", args.address]
    _ble(sub, args.no_sandbox)


def _base36(n: int) -> str:
    digits = "0123456789abcdefghijklmnopqrstuvwxyz"
    s = ""
    while n:
        n, r = divmod(n, 36)
        s = digits[r] + s
    return s or "0"


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    pr = sub.add_parser("prepare", help="get videos ready for the picker")
    pr.add_argument("videos", nargs="*", help="video files (default: everything in videos/)")
    pr.add_argument("--force", action="store_true", help="redo videos that are already prepared")
    pr.set_defaults(func=cmd_prepare)

    pk = sub.add_parser("pick", help="open the clip picker (local web page)")
    pk.add_argument("--port", type=int, default=8765)
    pk.add_argument("--no-open", action="store_true", help="don't open a browser, just print the address")
    pk.set_defaults(func=cmd_pick)

    m = sub.add_parser("make", help="cut and convert a clip")
    m.add_argument("input", help="source video (anything ffmpeg can read, GIFs too)")
    m.add_argument("--start", type=float, default=0.0, help="start time in seconds (default 0)")
    m.add_argument("--duration", type=float, default=MAX_SECONDS, help="clip length in seconds, max 10")
    m.add_argument("--allow-long", action="store_true",
                   help="allow up to 60 s; the official apps cap clips at 10 s, but 15 s has played fine")
    m.add_argument("--fit", choices=["cover", "contain"], default="cover",
                   help="cover = crop to fill the screen (default); contain = letterbox")
    m.add_argument("--x", type=float, default=0.5,
                   help="horizontal crop position for cover: 0 = left edge, 0.5 = centre (default), 1 = right edge")
    m.add_argument("--format", choices=["mp4", "gif"], default="mp4",
                   help="mp4 = MJPEG MP4 like the official tools (default); gif = animated GIF, ~2.6x bigger")
    m.add_argument("--quality", type=int, default=4, choices=range(2, 32), metavar="2-31",
                   help="JPEG quality, lower is better and bigger (default 4)")
    m.add_argument("-o", "--out", help="output path (default clips/<name>_<start>s.mp4)")
    m.set_defaults(func=cmd_make)

    sandbox_help = "run without the no-network sandbox (needed off macOS)"

    s = sub.add_parser("send", help="upload a clip to the card over Bluetooth")
    s.add_argument("clip")
    s.add_argument("--address", help="card address (default: the one `find` saved)")
    s.add_argument("--pacing", choices=["web", "safe"], default="web",
                   help="web = fast, like the MoniCard web tool (default); safe = slow acknowledged writes")
    s.add_argument("--remote-name", help="name on the card (default v<timestamp>.mp4, like the official tools)")
    s.add_argument("--no-sandbox", action="store_true", help=sandbox_help)
    s.set_defaults(func=cmd_send)

    fd = sub.add_parser("find", help="scan for your card and remember its address")
    fd.add_argument("--no-sandbox", action="store_true", help=sandbox_help)
    fd.set_defaults(func=cmd_find)

    st = sub.add_parser("storage", help="show the card's used and free storage (read-only)")
    st.add_argument("--address")
    st.add_argument("--no-sandbox", action="store_true", help=sandbox_help)
    st.set_defaults(func=cmd_storage)

    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()

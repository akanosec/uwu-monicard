# uwu-monicard

Put clips from any video on a **MoniCard (魔力卡)**, the 240×320 Bluetooth display badge, straight from your computer. You don't need the phone app, an account or the cloud.

- **Pick** sections in a local web page. It plays your video, loops the selection and shows the exact crop the card will show, at the card's 20 fps. It also adds up how much card space your clips need.
- **Convert** with ffmpeg into the same Motion-JPEG MP4 the official web tool makes.
- **Upload** over Bluetooth with a progress bar. The upload code runs in a sandbox that blocks all network access.

## Requirements

- macOS. The picker and the converter work anywhere ffmpeg does. Bluetooth uses [bleak](https://github.com/hbldh/bleak), which also supports Linux and Windows, but that's untested there (use `--no-sandbox`, since the sandbox is macOS-only).
- [uv](https://docs.astral.sh/uv/) and [ffmpeg](https://ffmpeg.org/): `brew install uv ffmpeg`
- A terminal app with Bluetooth permission. See [Bluetooth permission](#bluetooth-permission).

## Setup

```bash
git clone https://github.com/akanosec/uwu-monicard.git
cd uwu-monicard
uv sync
```

`uv sync` creates `.venv/` with the exact dependency versions locked in `uv.lock`; see [Security](#security).

## Quick start

1. **Add videos.** Put any videos in `videos/`, or pass their paths to `prepare`.
2. **Prepare them for the picker.** This makes a small preview copy, timeline thumbnails and the measured size of every frame. It takes well under a minute per 5-minute video on a recent Mac, and stores everything in `work/`.

   ```bash
   uv run mcvid.py prepare
   ```

3. **Pick sections.** This opens the picker at http://127.0.0.1:8765/picker/:

   ```bash
   uv run mcvid.py pick
   ```

   Find a section, press <kbd>A</kbd> to add it, then press **Copy all picks**.
4. **Make and upload.** Paste the copied commands into a terminal. They look like this:

   ```bash
   # make the clips
   uv run mcvid.py make videos/andariel.mp4 --start 30 --duration 9 -o clips/andariel_30s_9s_q4.mp4

   # upload (from a terminal with Bluetooth access)
   uv run mcvid.py storage
   uv run mcvid.py send clips/andariel_30s_9s_q4.mp4
   ```

   The first time, run `uv run mcvid.py find` with the card's screen on. It saves the card's address for `send` and `storage`.

## Example: the UWU Underground MVs

These three music videos are good for trying it out. The videos aren't in this repo; download them with [yt-dlp](https://github.com/yt-dlp/yt-dlp):

| MV | Link |
|---|---|
| Andariel | https://x.com/uwu_underground/status/2123169927427244223 |
| Clean | https://x.com/uwu_underground/status/2123169599084720628 |
| Fake That Work | https://x.com/uwu_underground/status/2123169085227974734 |

```bash
uvx yt-dlp --no-playlist -f "bv*+ba/b" --merge-output-format mp4 -o videos/andariel.mp4 https://x.com/uwu_underground/status/2123169927427244223
uvx yt-dlp --no-playlist -f "bv*+ba/b" --merge-output-format mp4 -o videos/clean.mp4 https://x.com/uwu_underground/status/2123169599084720628
uvx yt-dlp --no-playlist -f "bv*+ba/b" --merge-output-format mp4 -o videos/fake-that-work.mp4 https://x.com/uwu_underground/status/2123169085227974734
uv run mcvid.py prepare
```

yt-dlp is a separate tool, and it does use the network. Nothing in this repo downloads anything.

## The picker

- **Preview:** plays a preview copy of the video and loops your selection. The card preview on the right shows the crop at 20 fps.
- **Crop:** drag the yellow box to move it. Choose **Letterbox** to show the whole frame with black bars instead.
- **Timelines:** the top one shows the whole video and the zoomed one shows 30 s around your selection. Click either to jump; drag the selection to move it.
- **Keys:** <kbd>Space</kbd> play/pause, <kbd>[</kbd> start at the playhead, <kbd>←</kbd>/<kbd>→</kbd> nudge the start (<kbd>Shift</kbd> for 1 s), <kbd>A</kbd> add pick.
- **Size:** each clip's size comes from the measured frames. It's exact for a centred crop and within about 5% for other crops.
- **Card space:** enter the free space from `uv run mcvid.py storage`. The bar shows each pick and the current selection, and turns red when they won't fit. **Fit length to space left** picks the longest length that still fits.
- **Copy all picks:** copies the `make` commands and the matching `send` commands. Picks are saved in your browser.

The preview can't show GIF colour banding (a GIF only has 256 colours), so check a real GIF file before uploading one.

The picker server only listens on 127.0.0.1 and only serves `picker/` and `work/`.

## Commands

| Command | What it does |
|---|---|
| `prepare [videos…] [--force]` | Gets videos ready for the picker. Defaults to everything in `videos/`, and skips videos that haven't changed. |
| `pick [--port N] [--no-open]` | Serves the picker on 127.0.0.1. |
| `make VIDEO [options]` | Cuts and converts one clip (see below). |
| `find` | Scans for MoniCards for 10 s and saves the address to `.card-address`. |
| `storage` | Shows used and free space on the card (read-only). |
| `send CLIP [--pacing web\|safe]` | Uploads a clip with a progress bar. It checks free space first; <kbd>Ctrl</kbd>-<kbd>C</kbd> cancels cleanly. |

`make` options:

| Option | Default | Meaning |
|---|---|---|
| `--start S` | 0 | Start time in seconds. |
| `--duration S` | 10 | Length in seconds. The limit is 10 unless you add `--allow-long` (up to 60). |
| `--fit cover\|contain` | cover | Crop to fill the screen, or letterbox. |
| `--x 0..1` | 0.5 | Crop position: 0 = left edge, 1 = right edge. |
| `--quality 2..31` | 4 | JPEG quality. Lower numbers look better and make bigger files. |
| `--format mp4\|gif` | mp4 | GIFs are about 2.6× bigger. |
| `-o PATH` | `clips/<name>_<start>s.mp4` | Output file. |

Run `uv run python -m unittest discover -s tests` to run the tests.

## About the card

- **Format:** 240×320 portrait, 20 fps, no audio. Each frame is a baseline JPEG inside a minimal MP4, named `v<timestamp>.mp4` on the card. This matches the official web tool; `tests/` pins the exact bytes.
- **Length:** every official app stops at 10 s, but a 15 s clip uploaded and played in full on our test card. The real limit is unknown; use `make --allow-long` to try longer clips.
- **Storage is small.** The test card has about 10.4 MB, and the system takes ~2 MB of that. At q4, a clip uses roughly 300–350 KB per second, so a 5.7 MB gap fits about 19 s in total. Lower quality (q7, q10) fits about 1.5–2× as much, and still looks good at card size.
- **Prefer MP4 to GIF.** GIFs are about 2.6× bigger. The official web tool turns GIFs into this MP4 format too.
- **Deleting clips happens on the card:** long-press the **left** button to delete the item on screen. There's no known Bluetooth command to delete or list files.
- **Power:** short-press the power button for the menu, which includes the auto screen-off setting. Long-press it to turn the card on or off.

## Bluetooth permission

On macOS, Bluetooth permission belongs to the app that starts the command: your terminal app. Allow it in **System Settings → Privacy & Security → Bluetooth**. If `find`, `storage` or `send` dies straight away with `Abort trap: 6`, that app doesn't have permission. Commands started by an editor or an AI agent may also be blocked; run these three from your own terminal.

## Troubleshooting

- **The card isn't found:** wake its screen, keep it close and close the 魔力卡 phone app (the card talks to one device at a time).
- **The upload disconnects partway:** turn off auto screen-off in the card's power menu, stay close and keep the phone app closed. If it keeps dropping, try `send --pacing safe`, which is slower but acknowledges every write.
- **Not enough space:** delete clips on the card, or pick shorter clips or a lower quality in the picker.

## Security

This repo is small enough to read in one sitting, and it's built so you don't have to trust it blindly.

**This repo's code**

- `mcvid.py` uses only the Python standard library and runs `ffmpeg`/`ffprobe`. Its one server is the picker, which binds to `127.0.0.1`.
- `mcvid_ble.py` does the Bluetooth work using bleak and monicard-cli. It reads the clip you send, and writes only `.card-address`.
- Neither file has outbound network code, telemetry or update checks.

**Dependencies**

- `bleak` 3.1.0 is the standard Python Bluetooth Low Energy library. On macOS it pulls in the `pyobjc` 13.1 bindings.
- [bmanturner/monicard-cli](https://github.com/bmanturner/monicard-cli) provides the card's protocol. It's pinned to commit `05259c1` and installed from that exact commit.
- `uv.lock` pins every package with hashes.

**Review of monicard-cli at `05259c1` (December 2026)**

- About 2,000 lines of Python in a single commit. Its only dependency is bleak.
- No network code: no `socket`, `urllib`, `requests`, `http` or `subprocess`, and no `eval`, `exec`, base64 or obfuscated code. Its URLs are documentation links.
- File access: it reads the file being uploaded, and writes JSON only if you pass `--out` to its own CLI (which this repo doesn't use).

**Sandbox**

On macOS, `find`, `storage` and `send` run the Bluetooth code under `sandbox-exec` with the profile `(deny network*)`. Python networking fails inside it, but Bluetooth still works, because Bluetooth goes through the system's Bluetooth service, not the network. `--no-sandbox` turns this off. It's needed on other systems, where `sandbox-exec` doesn't exist.

**What gets sent to the card**

Only the file transfer and the read-only free-space query. The card has control commands nobody has documented, and this tool never sends them, because one could be a format or a factory reset.

**Updating monicard-cli**

Review the upstream diff first. Then change the commit hash in `pyproject.toml` and run `uv lock`.

## Credits

- [bmanturner/monicard-cli](https://github.com/bmanturner/monicard-cli) for the Bluetooth protocol (used as a dependency, not copied).
- [NekodaKohaku/MoniCard-web](https://github.com/NekodaKohaku/MoniCard-web) for the video format and upload pacing that `mcvid.py` follows.

This project isn't affiliated with the makers of MoniCard. Only put videos on your card that you have the right to use.

## License

[MIT](LICENSE)

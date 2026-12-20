"""Run with: uv run python -m unittest discover -s tests"""

import hashlib
import http.client
import http.server
import struct
import sys
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import mcvid  # noqa: E402


def boxes(data: bytes, start: int = 0, end: int | None = None):
    end = len(data) if end is None else end
    i = start
    while i < end:
        size, kind = struct.unpack_from(">I4s", data, i)
        yield kind.decode(), i, size
        i += size


class Mp4Test(unittest.TestCase):
    frames = [b"\xff\xd8" + bytes([n]) * (100 + n) + b"\xff\xd9" for n in range(30)]

    def test_layout(self):
        data = mcvid.build_mjpeg_mp4(self.frames)
        self.assertEqual([k for k, _, _ in boxes(data)], ["ftyp", "mdat", "moov"])
        # stco points at the first frame, right after the mdat header.
        off = data.index(b"stco") + 4 + 4 + 4
        (first,) = struct.unpack_from(">I", data, off)
        self.assertEqual(data[first:first + len(self.frames[0])], self.frames[0])

    def test_golden(self):
        # Pins the byte layout, which was checked against MoniCard-web's buildMjpegMp4().
        data = mcvid.build_mjpeg_mp4(self.frames)
        self.assertEqual(hashlib.sha256(data).hexdigest(), GOLDEN_SHA256)


class CrcTest(unittest.TestCase):
    def test_fast_prepare_matches_monicard(self):
        import mcvid_ble
        from monicard.watchface_protocol import prepare_transfer_bytes

        for n in (0, 1, 3, 4, 5, 1000, 4097):
            raw = bytes((i * 7 + 3) & 0xFF for i in range(n))
            self.assertEqual(mcvid_ble.fast_prepare_transfer_bytes(raw), prepare_transfer_bytes(raw))
            self.assertEqual(mcvid_ble.transfer_length(n), len(prepare_transfer_bytes(raw).payload))


class ServerTest(unittest.TestCase):
    def test_only_picker_and_work_are_served(self):
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), mcvid.PickerHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            def get(path):
                c = http.client.HTTPConnection("127.0.0.1", server.server_address[1])
                c.request("GET", path)
                r = c.getresponse()
                r.read()
                c.close()
                return r.status
            self.assertEqual(get("/picker/index.html"), 200)
            self.assertEqual(get("/"), 302)
            for path in ("/mcvid.py", "/.card-address", "/picker/../mcvid.py", "/work/../pyproject.toml", "/%2e%2e/"):
                self.assertEqual(get(path), 404, path)
        finally:
            server.shutdown()
            server.server_close()


GOLDEN_SHA256 = "a5efabb5160a75744ea58e0736e9f7b9919d67339749928eda3c03f248631de0"

if __name__ == "__main__":
    unittest.main()

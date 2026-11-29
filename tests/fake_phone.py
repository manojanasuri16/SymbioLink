#!/usr/bin/env python3
"""A fake SymbioLink phone.

Implements the SL/1 server side over TCP against a local directory, so the PC
client and the protocol can be tested (and developed) without the phone. It is
also useful for trying symdb before building the SIS.

    python3 tests/fake_phone.py --root /tmp/phone --announce
    symdb -s 127.0.0.1:47020 shell info
"""

import argparse
import json
import os
import socket
import sys
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "phone", "devices"))

from symbiolink import proto  # noqa: E402
from symbiolink.transport import ANNOUNCE_MAGIC, ANNOUNCE_PORT, DEFAULT_PORT  # noqa: E402
from n79 import KEYS  # noqa: E402  (the same key table the phone uses)

try:
    from PIL import Image, ImageDraw
except ImportError:  # frames fall back to TINY_JPEG
    Image = None

# An 8x8 white JPEG (valid baseline), so anything that writes the bytes out
# still opens and Qt decodes it when Pillow is not installed.
TINY_JPEG = bytes.fromhex(
    "ffd8ffe000104a46494600010100000100010000ffdb004300100b0c0e0c0a100e0d0e1211101318"
    "281a181616183123251d283a333d3c3933383740485c4e404457453738506d51575f626768673e4d"
    "71797064785c656763ffdb0043011112121815182f1a1a2f63423842636363636363636363636363"
    "6363636363636363636363636363636363636363636363636363636363636363636363636363ffc0"
    "0011080008000803012200021101031101ffc4001f00000105010101010101000000000000000001"
    "02030405060708090a0bffc400b5100002010303020403050504040000017d010203000411051221"
    "31410613516107227114328191a1082342b1c11552d1f02433627282090a161718191a2526272829"
    "2a3435363738393a434445464748494a535455565758595a636465666768696a737475767778797a"
    "838485868788898a92939495969798999aa2a3a4a5a6a7a8a9aab2b3b4b5b6b7b8b9bac2c3c4c5c6"
    "c7c8c9cad2d3d4d5d6d7d8d9dae1e2e3e4e5e6e7e8e9eaf1f2f3f4f5f6f7f8f9faffc4001f010003"
    "0101010101010101010000000000000102030405060708090a0bffc400b511000201020404030407"
    "05040400010277000102031104052131061241510761711322328108144291a1b1c109233352f015"
    "6272d10a162434e125f11718191a262728292a35363738393a434445464748494a53545556575859"
    "5a636465666768696a737475767778797a82838485868788898a92939495969798999aa2a3a4a5a6"
    "a7a8a9aab2b3b4b5b6b7b8b9bac2c3c4c5c6c7c8c9cad2d3d4d5d6d7d8d9dae2e3e4e5e6e7e8e9ea"
    "f2f3f4f5f6f7f8f9faffda000c03010002110311003f00f40a28a2803fffd9"
)

CAPS = {
    "screen": {"state": "ok", "detail": "fake phone"},
    "input": {"state": "ok", "detail": "fake phone: keys are logged",
              "keys": sorted(KEYS), "text": True},
    "fs": {"state": "ok", "detail": "fake phone"},
    "apps": {"state": "unsupported", "detail": "fake phone: not implemented"},
}


class FakePhone:
    def __init__(self, root, port=DEFAULT_PORT, announce=False, announce_port=ANNOUNCE_PORT,
                 model="Fake N79", server="fake-phone 0.1.0"):
        self.root = os.path.abspath(root)
        os.makedirs(self.root, exist_ok=True)
        self.port = port
        self.announce = announce
        self.announce_port = announce_port
        self.model = model
        self.server = server
        self.sock = None
        self.thread = None
        self._stop = threading.Event()
        self.upload = None
        self.keys = []           # (name, action) received, in order
        self.texts = []          # input.text strings received
        self.frame_no = 0
        self._send_lock = threading.Lock()
        self._stream = None      # threading.Event that stops the stream thread

    # ------------------------------------------------------------- lifecycle
    def local_path(self, remote):
        rel = remote.replace("\\", "/").lstrip("/")
        if ":" in rel.split("/")[0]:
            rel = rel.split("/", 1)[1] if "/" in rel else ""
        rel = rel.lstrip("/")
        target = os.path.abspath(os.path.join(self.root, rel))
        if not (target == self.root or target.startswith(self.root + os.sep)):
            raise ValueError("path escapes the fake phone root")
        return target

    def start(self, background=True):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", self.port))
        self.sock.listen(4)
        self.sock.settimeout(0.25)
        if background:
            self.thread = threading.Thread(target=self.serve_forever, daemon=True)
            self.thread.start()
        return self

    def stop(self):
        self._stop.set()
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass
            self.sock = None
        if self.thread is not None:
            self.thread.join(timeout=3)

    def serve_forever(self):
        announcer = None
        if self.announce:
            announcer = threading.Thread(target=self._announce_loop, daemon=True)
            announcer.start()
        while not self._stop.is_set():
            try:
                conn, _ = self.sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with conn:
                conn.settimeout(30)
                try:
                    self.handle(conn)
                except (OSError, proto.ProtocolError, ValueError):
                    pass

    def _announce_loop(self):
        payload = json.dumps(
            {"magic": ANNOUNCE_MAGIC, "proto": 1, "port": self.port, "name": "fake",
             "model": self.model}
        ).encode("utf-8")
        out = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        out.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        try:
            while not self._stop.is_set():
                try:
                    out.sendto(payload, ("127.0.0.1", self.announce_port))
                except OSError:
                    pass
                time.sleep(0.5)
        finally:
            out.close()

    # ---------------------------------------------------------------- frames
    def send_frame(self, ftype, seq, payload):
        with self._send_lock:
            self._conn.sendall(proto.pack(ftype, seq, payload))

    def send_json(self, ftype, seq, obj):
        self.send_frame(ftype, seq, json.dumps(obj).encode("utf-8"))

    def handle(self, conn):
        self._conn = conn
        try:
            self._handle(conn)
        finally:
            self._stop_stream()

    def _handle(self, conn):
        while True:
            frame = proto.read_frame(conn)
            if frame.ftype == proto.TYPE_DATA:
                self.on_data(frame.payload)
            elif frame.ftype == proto.TYPE_REQ:
                self.on_request(frame)
            else:
                self.send_json(proto.TYPE_ERR, frame.seq, {"error": "unexpected frame"})

    def on_request(self, frame):
        msg = frame.json
        op = msg.get("op")
        args = msg.get("args") or {}
        try:
            handler = getattr(self, "op_" + op.replace(".", "_"))
        except AttributeError:
            self.send_json(proto.TYPE_ERR, frame.seq, {"error": "unknown op %r" % op})
            return
        try:
            handler(frame.seq, args)
        except ValueError as exc:
            self.send_json(proto.TYPE_ERR, frame.seq, {"error": str(exc)})

    def on_data(self, payload):
        if self.upload is None:
            return
        self.upload["fh"].write(payload)
        self.upload["got"] += len(payload)

    # ------------------------------------------------------------------- ops
    def op_hello(self, seq, args):
        self.send_json(proto.TYPE_RES, seq, {
            "ok": True, "proto": 1, "server": self.server,
            "device": {"model": self.model, "platform": "fake", "screen": [240, 320]},
            "caps": CAPS,
        })

    def op_caps(self, seq, args):
        self.send_json(proto.TYPE_RES, seq, {"caps": CAPS})

    def op_info(self, seq, args):
        self.send_json(proto.TYPE_RES, seq, {
            "model": self.model, "platform": "Symbian OS 9.3 (fake)",
            "screen": {"width": 240, "height": 320, "touch": False},
            "memory": {"ram_free": 64 * 1024 * 1024, "ram_total": 96 * 1024 * 1024},
        })

    def op_battery(self, seq, args):
        self.send_json(proto.TYPE_RES, seq, {"percent": 77, "charging": False})

    def op_fs_list(self, seq, args):
        path = args.get("path", "C:\\")
        target = self.local_path(path)
        entries = []
        if os.path.isdir(target):
            for name in sorted(os.listdir(target)):
                full = os.path.join(target, name)
                entries.append({
                    "name": name,
                    "dir": os.path.isdir(full),
                    "size": 0 if os.path.isdir(full) else os.path.getsize(full),
                })
            self.send_json(proto.TYPE_RES, seq, {"path": path, "entries": entries})
        else:
            self.send_json(proto.TYPE_RES, seq, {"path": path, "entries": [],
                                                 "error": "not a directory: " + path})

    def op_fs_read(self, seq, args):
        target = self.local_path(args["path"])
        with open(target, "rb") as fh:
            blob = fh.read()
        self.send_json(proto.TYPE_RES, seq, {"ok": True, "size": len(blob)})
        for part in proto.chunk(blob):
            self._conn.sendall(proto.pack(proto.TYPE_DATA, seq, part))

    def op_fs_write(self, seq, args):
        target = self.local_path(args["path"])
        os.makedirs(os.path.dirname(target) or self.root, exist_ok=True)
        fh = open(target, "wb")
        self.upload = {"fh": fh, "got": 0, "path": args["path"], "want": int(args.get("size", 0))}
        self.send_json(proto.TYPE_RES, seq, {"ok": True})

    def op_fs_write_end(self, seq, args):
        up, self.upload = self.upload, None
        if up is None:
            self.send_json(proto.TYPE_ERR, seq, {"error": "no upload in progress"})
            return
        up["fh"].close()
        want = int(args.get("size", up["want"]))
        if want and up["got"] != want:
            self.send_json(proto.TYPE_ERR, seq,
                           {"error": "size mismatch: got %d want %d" % (up["got"], want)})
            return
        self.send_json(proto.TYPE_RES, seq, {"ok": True, "size": up["got"]})

    def op_fs_mkdir(self, seq, args):
        os.makedirs(self.local_path(args["path"]), exist_ok=True)
        self.send_json(proto.TYPE_RES, seq, {"ok": True})

    def op_fs_rm(self, seq, args):
        target = self.local_path(args["path"])
        if os.path.isdir(target):
            import shutil
            shutil.rmtree(target)
        else:
            os.remove(target)
        self.send_json(proto.TYPE_RES, seq, {"ok": True})

    def op_screen_capture(self, seq, args):
        self.send_json(proto.TYPE_RES, seq, {
            "ok": True, "mime": "image/jpeg", "width": 240, "height": 320,
            "size": len(TINY_JPEG), "source": "fake",
        })
        self._conn.sendall(proto.pack(proto.TYPE_DATA, seq, TINY_JPEG))

    # ----------------------------------------------------------- mirror ops
    def make_frame(self, quality=50):
        """A synthetic 240x320 phone screen that changes every call."""
        self.frame_no += 1
        if Image is None:
            return TINY_JPEG
        n = self.frame_no
        img = Image.new("RGB", (240, 320), (16, 24, 48))
        d = ImageDraw.Draw(img)
        d.rectangle([0, 0, 239, 18], fill=(40, 60, 120))
        d.text((4, 4), "Fake N79  frame %d" % n, fill=(255, 255, 255))
        x = (n * 7) % 220
        d.rectangle([x, 60, x + 20, 80], fill=(255, 200, 40))
        d.ellipse([100, 120 + (n % 40), 140, 160 + (n % 40)], fill=(80, 200, 255))
        last = ", ".join("%s/%s" % k for k in self.keys[-4:]) or "-"
        d.text((4, 200), "keys: " + last, fill=(200, 255, 200))
        if self.texts:
            d.text((4, 216), "text: " + self.texts[-1][:30], fill=(200, 255, 200))
        d.rectangle([0, 300, 239, 319], fill=(40, 60, 120))
        d.text((4, 304), "Options", fill=(255, 255, 255))
        d.text((196, 304), "Exit", fill=(255, 255, 255))
        import io
        out = io.BytesIO()
        img.save(out, "JPEG", quality=quality)
        return out.getvalue()

    def _quality(self, args):
        return max(10, min(95, int(args.get("quality") or 50)))

    def op_screen_frame(self, seq, args):
        q = self._quality(args)
        blob = self.make_frame(q)
        self.send_json(proto.TYPE_RES, seq, {
            "ok": True, "mime": "image/jpeg", "width": 240, "height": 320,
            "size": len(blob), "quality": q, "source": "fake",
        })
        self.send_frame(proto.TYPE_DATA, seq, blob)

    def op_screen_stream(self, seq, args):
        if self._stream is not None:
            raise ValueError("a stream is already running")
        q = self._quality(args)
        interval = max(0, int(args.get("interval_ms") or 0))
        max_frames = int(args.get("max_frames") or 0)
        self.send_json(proto.TYPE_RES, seq, {
            "ok": True, "mime": "image/jpeg", "quality": q, "interval_ms": interval,
            "max_frames": max_frames, "source": "fake",
        })
        stop = threading.Event()
        self._stream = stop
        self._stream_count = 0

        def run():
            # ~15 fps unless the client asked for slower; a real N79 is slower.
            delay = max(interval / 1000.0, 1 / 15.0)
            try:
                while not stop.is_set():
                    self.send_frame(proto.TYPE_DATA, seq, self.make_frame(q))
                    self._stream_count += 1
                    if max_frames and self._stream_count >= max_frames:
                        self._stream = None
                        self.send_json(proto.TYPE_RES, seq, {
                            "ok": True, "end": True, "frames": self._stream_count})
                        return
                    stop.wait(delay)
            except OSError:
                pass

        self._stream_thread = threading.Thread(target=run, daemon=True)
        self._stream_thread.start()

    def _stop_stream(self):
        stop, self._stream = self._stream, None
        if stop is not None:
            stop.set()
            self._stream_thread.join(timeout=2)

    def op_screen_stream_stop(self, seq, args):
        running = self._stream is not None
        self._stop_stream()
        frames = getattr(self, "_stream_count", 0) if running else 0
        self.send_json(proto.TYPE_RES, seq, {"ok": True, "frames": frames})

    def op_input_key(self, seq, args):
        name = str(args.get("key") or "").lower()
        action = args.get("action") or "press"
        if name not in KEYS:
            raise ValueError("unknown key %r (known: %s)" % (name, ", ".join(sorted(KEYS))))
        if action not in ("press", "down", "up"):
            raise ValueError("unknown action %r (press, down, up)" % action)
        scan, code = KEYS[name]
        self.keys.append((name, action))
        print("fake phone: key %s %s" % (name, action), flush=True)
        self.send_json(proto.TYPE_RES, seq, {"ok": True, "key": name, "action": action,
                                             "scan": scan, "code": code})

    def op_input_text(self, seq, args):
        text = args.get("text") or ""
        if len(text) > 256:
            raise ValueError("text too long (max 256 characters)")
        self.texts.append(text)
        print("fake phone: text %r" % text, flush=True)
        self.send_json(proto.TYPE_RES, seq, {"ok": True, "sent": len(text)})


def main(argv=None):
    parser = argparse.ArgumentParser(description="fake SymbioLink phone")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--root", default="/tmp/symbiolink-fake")
    parser.add_argument("--announce", action="store_true", help="broadcast a UDP announcement")
    parser.add_argument("--announce-port", type=int, default=ANNOUNCE_PORT)
    args = parser.parse_args(argv)
    phone = FakePhone(args.root, args.port, args.announce, args.announce_port)
    phone.start()
    print("fake phone on 127.0.0.1:%d, root %s" % (args.port, phone.root))
    try:
        while True:
            time.sleep(0.5)
    except KeyboardInterrupt:
        phone.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())

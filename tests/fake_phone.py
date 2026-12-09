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

from symbiolink import framebuf, proto  # noqa: E402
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
    "screen": {"state": "ok", "detail": "fake phone", "formats": ["rgb565z", "jpeg"]},
    "input": {"state": "ok", "detail": "fake phone: keys are logged",
              "keys": sorted(KEYS), "text": True},
    "fs": {"state": "ok", "detail": "fake phone"},
    "apps": {"state": "ok", "detail": "fake phone"},
    "processes": {"state": "ok", "detail": "fake phone"},
    "kill": {"state": "ok", "detail": "fake phone"},
    "install": {"state": "ok", "detail": "fake phone"},
    "reboot": {"state": "unsupported", "detail": "fake phone: no restart API"},
    "logs": {"state": "ok", "detail": "fake phone"},
    "bootstart": {"state": "ok", "enabled": True, "detail": "fake phone"},
}

SELF_UID = "e7a3d601"
FAKE_APPS = [
    ("e7a3d601", "SymbioLink", "C:\\sys\\bin\\SymbioLink_0xe7a3d601.exe"),
    ("10005901", "Clock", "Z:\\sys\\bin\\clock.exe"),
    ("101f4cd2", "Messaging", "Z:\\sys\\bin\\mce.exe"),
    ("10005a22", "Calculator", "Z:\\sys\\bin\\calcsoft.exe"),
    ("2000b1a0", "Python", "C:\\sys\\bin\\Python_launcher.exe"),
]
CORE_PROCS = {"ekern", "efile", "estart", "sysap", "ewsrv", "starter"}
FAKE_SIS_ERRORS = {"corrupt": (-30472, "KSWInstErrFileCorrupted: the SIS file is corrupt")}


class FakePhone:
    def __init__(self, root, port=DEFAULT_PORT, announce=False, announce_port=ANNOUNCE_PORT,
                 model="Simulated phone", server="symbiolink simulator",
                 formats=("rgb565z", "jpeg"), screen=(240, 320), touch=False):
        self.root = os.path.abspath(root)
        self.screen = tuple(screen)    # (w, h) in the current orientation
        self.touch = touch             # a touch-screen phone (0.7.0)
        self.touches = []              # (action, x, y) pointer events, in order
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
        self.formats = list(formats)   # ["jpeg"] = an old phone without capture_delta
        self.stream_format = None
        self.delta_pieces = []         # sizes of the rgb565z payloads sent
        self.keyframe_requests = 0
        self._stream_key = False
        self._send_lock = threading.Lock()
        self._stream = None      # threading.Event that stops the stream thread
        self.installed = {}      # uid -> drive (pkg.install on the fake phone)
        self.install_log = []    # (uid, size) of every pkg.install, in order
        self.boot_enabled = True
        self.started = time.time()
        self.uptime_at_start = 30          # pretend it was started at boot
        self.procs = [
            ["ekern.exe[100041af]0001", "100041af", 400, 3],
            ["EFile.exe[100039e3]0001", "100039e3", 350, 3],
            ["SysAp.exe[100058f3]0001", "100058f3", 300, 3],
            ["SymbioLink_0xe7a3d601[e7a3d601]0001", "e7a3d601", 350, 3],
            ["symbiolink_usb.exe[e7a3d5f8]0001", "e7a3d5f8", 350, 3],
        ]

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
            "caps": self.caps(),
        })

    def op_caps(self, seq, args):
        self.send_json(proto.TYPE_RES, seq, {"caps": self.caps()})

    def caps(self):
        caps = dict(CAPS)
        caps["screen"] = dict(CAPS["screen"], formats=list(self.formats))
        caps["input"] = dict(CAPS["input"], touch=self.touch)
        return caps

    def op_info(self, seq, args):
        self.send_json(proto.TYPE_RES, seq, {
            "model": self.model, "platform": "Symbian OS 9.3 (fake)",
            "screen": {"width": self.screen[0], "height": self.screen[1],
                       "rotation": 0, "touch": self.touch},
            "memory": {"ram_free": 64 * 1024 * 1024, "ram_total": 96 * 1024 * 1024},
            "uptime_s": int(self.uptime_at_start + time.time() - self.started),
            "started_at_boot": self.uptime_at_start < 120,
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
        try:
            with open(target, "rb") as fh:
                blob = fh.read()
        except OSError as exc:   # like the phone: "[Errno 13] Permission denied: ..."
            self.send_json(proto.TYPE_ERR, seq, {"error": "[Errno %s] %s: %r" % (
                exc.errno, exc.strerror, args["path"])})
            return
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
        """A synthetic 240x320 phone screen that changes every call, as JPEG."""
        img = self.make_image()
        if img is None:
            return TINY_JPEG
        import io
        out = io.BytesIO()
        img.save(out, "JPEG", quality=quality)
        return out.getvalue()

    def make_rgb565(self):
        """The next synthetic screen as RGB565 little-endian bytes."""
        img = self.make_image()
        if img is None:
            # No Pillow: a flat screen whose colour still changes per frame.
            v = (self.frame_no * 2113) & 0xFFFF
            return bytes([v & 0xFF, v >> 8]) * (240 * 320)
        r, g, b = img.split()
        from PIL import ImageChops
        lo = ImageChops.add(g.point(lambda v: (v & 0x1C) << 3), b.point(lambda v: v >> 3))
        hi = ImageChops.add(r.point(lambda v: v & 0xF8), g.point(lambda v: v >> 5))
        return Image.merge("LA", (lo, hi)).tobytes()

    def make_image(self):
        self.frame_no += 1
        if Image is None:
            return None
        n = self.frame_no
        img = Image.new("RGB", (240, 320), (16, 24, 48))
        d = ImageDraw.Draw(img)
        d.rectangle([0, 0, 239, 18], fill=(40, 60, 120))
        d.text((4, 4), "Simulated phone  frame %d" % n, fill=(255, 255, 255))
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
        return img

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
        fmt = args.get("format") or "jpeg"
        if fmt not in self.formats:
            fmt = "jpeg"
        reply = {"ok": True, "mime": "image/jpeg", "quality": q, "interval_ms": interval,
                 "max_frames": max_frames, "source": "fake"}
        if "rgb565z" in self.formats:      # an old server sends no "format"
            reply["format"] = fmt
            if fmt == "rgb565z":
                reply["mime"] = "application/x-symbiolink-rgb565z"
        self.send_json(proto.TYPE_RES, seq, reply)
        stop = threading.Event()
        self._stream = stop
        self._stream_count = 0
        self._stream_key = True
        self.stream_format = fmt
        state = {"prev": None, "frame": 0}

        def next_pieces():
            if fmt != "rgb565z":
                return [self.make_frame(q)]
            cur = self.make_rgb565()
            key, self._stream_key = self._stream_key, False
            state["frame"] += 1
            pieces = framebuf.encode(None if key else state["prev"], cur, 240, 320,
                                     state["frame"], key=key)
            state["prev"] = cur
            self.delta_pieces.extend(len(p) for p in pieces)
            return pieces

        def run():
            # ~15 fps unless the client asked for slower; a real N79 is slower.
            delay = max(interval / 1000.0, 1 / 15.0)
            try:
                while not stop.is_set():
                    for piece in next_pieces():
                        self.send_frame(proto.TYPE_DATA, seq, piece)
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

    def op_screen_stream_key(self, seq, args):
        self.keyframe_requests += 1
        self._stream_key = True
        self.send_json(proto.TYPE_RES, seq, {"ok": True, "streaming": self._stream is not None})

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

    def _pointer(self, action, x, y):
        if not self.touch:
            raise ValueError("touch input unsupported: no touch screen (HAL EPen = 0)")
        x, y = int(x), int(y)
        if not (0 <= x < self.screen[0] and 0 <= y < self.screen[1]):
            raise ValueError("inject_pointer failed rc=-6")
        self.touches.append((action, x, y))

    def op_input_touch(self, seq, args):
        action = args.get("action")
        if action not in ("down", "move", "up"):
            raise ValueError("unknown touch action %r (down, move, up)" % action)
        self._pointer(action, args.get("x"), args.get("y"))
        self.send_json(proto.TYPE_RES, seq, {"ok": True, "action": action,
                                             "x": args.get("x"), "y": args.get("y")})

    def op_input_tap(self, seq, args):
        self._pointer("down", args.get("x"), args.get("y"))
        self._pointer("up", args.get("x"), args.get("y"))
        self.send_json(proto.TYPE_RES, seq, {"ok": True})

    def op_input_swipe(self, seq, args):
        x1, y1, x2, y2 = (int(args.get(k)) for k in ("x1", "y1", "x2", "y2"))
        ms = max(0, min(5000, int(args.get("duration_ms") or 300)))
        steps = max(1, ms // 20)
        self._pointer("down", x1, y1)
        for i in range(1, steps + 1):
            if (x1, y1) != (x2, y2):
                self._pointer("move", x1 + (x2 - x1) * i // steps, y1 + (y2 - y1) * i // steps)
        self._pointer("up", x2, y2)
        self.send_json(proto.TYPE_RES, seq, {"ok": True, "duration_ms": ms})

    # ------------------------------------------------- packages, apps, procs
    def op_pkg_install(self, seq, args):
        path = args.get("path") or ""
        target = self.local_path(path)
        if not os.path.isfile(target):
            raise ValueError("no such file: %s" % path)
        with open(target, "rb") as fh:
            head = fh.read(12)
        uid = None
        if len(head) == 12 and head[:4] == bytes.fromhex("7a1a2010"):
            uid = "%08x" % int.from_bytes(head[8:12], "little")
        drive = (args.get("drive") or "C").upper()
        if drive not in ("C", "E"):
            raise ValueError("drive must be C or E")
        out = {"ok": True, "path": path, "drive": drive, "uid": uid}
        self.install_log.append((uid, os.path.getsize(target)))
        if uid == SELF_UID:
            detail = "handing over to the updater, reconnect in ~40 s"
            out.update({"self": True, "reconnect_after": 40, "detail": detail,
                        "message": detail})
        elif uid is None:
            out.update({"ok": False, "code": -30472,
                        "result": FAKE_SIS_ERRORS["corrupt"][1]})
        else:
            self.installed[uid] = drive
            out.update({"code": 0, "result": "ok"})
        self.send_json(proto.TYPE_RES, seq, out)

    def op_pkg_uninstall(self, seq, args):
        uid = str(args.get("uid") or "").lower().replace("0x", "").rjust(8, "0")
        if uid == SELF_UID and not args.get("force"):
            raise ValueError("refusing to uninstall SymbioLink itself (pass force to do it anyway)")
        if uid in self.installed:
            del self.installed[uid]
            out = {"ok": True, "uid": uid, "code": 0, "result": "ok"}
        else:
            out = {"ok": False, "uid": uid, "code": -1, "result": "KErrNotFound"}
        self.send_json(proto.TYPE_RES, seq, out)

    def _apps(self):
        return list(FAKE_APPS) + [(u, "Installed %s" % u, "%s:\\sys\\bin\\app_%s.exe" % (d, u))
                                  for u, d in sorted(self.installed.items())]

    def op_app_list(self, seq, args):
        self.send_json(proto.TYPE_RES, seq, {"ok": True, "apps": [
            {"uid": u, "caption": c, "exe": e} for u, c, e in self._apps()]})

    def op_app_start(self, seq, args):
        uid = args.get("uid")
        if not uid:
            name = (args.get("name") or "").lower()
            hits = [u for u, c, e in self._apps() if name in c.lower()]
            if len(hits) != 1:
                raise ValueError("no app called %r" % name if not hits else
                                 "%r matches %d apps, use the uid" % (name, len(hits)))
            uid = hits[0]
        uid = str(uid).lower().replace("0x", "").rjust(8, "0")
        apps = {u: (c, e) for u, c, e in self._apps()}
        if uid not in apps:
            self.send_json(proto.TYPE_RES, seq, {"ok": False, "uid": uid, "code": -1,
                                                 "result": "KErrNotFound"})
            return
        exe = apps[uid][1].rsplit("\\", 1)[-1]
        name = "%s[%s]0001" % (exe, uid)
        if not any(p[0] == name and p[3] == 3 for p in self.procs):
            self.procs.append([name, uid, 350, 3])
        self.send_json(proto.TYPE_RES, seq, {"ok": True, "uid": uid, "code": 0, "result": "ok"})

    def op_proc_list(self, seq, args):
        names = {0: "kill", 1: "terminate", 2: "panic", 3: "running"}
        self.send_json(proto.TYPE_RES, seq, {"ok": True, "procs": [
            {"name": n, "sid": s, "priority": pr, "exit_type": names[e], "running": e == 3,
             "self": s == SELF_UID} for n, s, pr, e in self.procs]})

    def op_proc_kill(self, seq, args):
        uid = args.get("uid")
        name = (args.get("name") or "").lower()
        if name.endswith(".exe"):
            name = name[:-4]
        # also by app caption or the exe file name from the app list
        names = {name}
        uids = set()
        if name:
            for u, c, e in self._apps():
                base = e.rsplit("\\", 1)[-1].lower()
                if base.endswith(".exe"):
                    base = base[:-4]
                if base == name or c.lower() == name:
                    names.add(base)
                    uids.add(u)
        killed = []
        for p in self.procs:
            if p[3] != 3:
                continue
            base = p[0].split("[")[0].lower()
            if base.endswith(".exe"):
                base = base[:-4]
            hit = ((p[1] == str(uid).lower().replace("0x", "").rjust(8, "0")) if uid
                   else (base in names or p[1] in uids))
            if not hit:
                continue
            if p[1] == SELF_UID:
                raise ValueError("refusing to kill the SymbioLink server itself")
            if base in CORE_PROCS and not args.get("force"):
                raise ValueError("%s is a core system process (use force)" % p[0])
            p[3] = 0
            killed.append(p[0])
        if not killed:
            raise ValueError("no running process matches")
        self.send_json(proto.TYPE_RES, seq, {"ok": True, "killed": killed})

    def op_sys_reboot(self, seq, args):
        raise ValueError("reboot not available: no restart API in the public S60 3rd SDKs")

    def op_sys_bootstart(self, seq, args):
        if "enable" in args:
            self.boot_enabled = bool(args["enable"])
        self.send_json(proto.TYPE_RES, seq, {"ok": True, "enabled": self.boot_enabled,
                                             "detail": "fake phone"})

    def op_log_read(self, seq, args):
        path = args.get("path") or ""
        target = self.local_path(path)
        if not os.path.isfile(target):
            raise ValueError("no such file: %s" % path)
        total = os.path.getsize(target)
        offset = int(args.get("offset") or 0)
        limit = int(args.get("max") or 65536)
        limit = 65536 if limit <= 0 or limit > 65536 else limit
        if offset < 0:
            offset = max(0, total + offset)
        if offset > total:
            offset = 0
        with open(target, "rb") as fh:
            fh.seek(offset)
            data = fh.read(limit)
        self.send_json(proto.TYPE_RES, seq, {
            "ok": True, "path": path, "offset": offset + len(data), "start": offset,
            "size": len(data), "file_size": total})
        if data:
            self.send_frame(proto.TYPE_DATA, seq, data)

    def op_log_list(self, seq, args):
        logs = []
        for drive in ("E:\\", "C:\\Data\\", "C:\\"):
            folder = self.local_path(drive)
            if not os.path.isdir(folder):
                continue
            for name in sorted(os.listdir(folder)):
                if name.lower().endswith("_log.txt"):
                    logs.append({"path": drive + name,
                                 "size": os.path.getsize(os.path.join(folder, name))})
        self.send_json(proto.TYPE_RES, seq, {"ok": True, "logs": logs})

    # ------------------------------------------- 0.6 feature ops (features.py)
    FAKE_SMS = {"inbox": [{"id": 1, "time": 1700000000, "address": "+100",
                           "text": "hello", "unread": True}],
                "sent": [{"id": 2, "time": 1700000100, "address": "+200",
                          "text": "reply"}]}
    FAKE_VCF = b"BEGIN:VCARD\r\nVERSION:2.1\r\nN:Doe;Ann\r\nTEL;CELL:+100\r\nEND:VCARD\r\n"

    def push_event(self, event):
        """Tests: deliver an event to the subscriber (or queue it)."""
        event = dict(event, ts=int(time.time()))
        seq = getattr(self, "_event_seq", None)
        if seq is None:
            self.__dict__.setdefault("event_queue", []).append(event)
        else:
            self.send_json(proto.TYPE_DATA, seq, event)

    def op_events_subscribe(self, seq, args):
        self._event_seq = seq
        pending, self.event_queue = list(getattr(self, "event_queue", [])), []
        self.send_json(proto.TYPE_RES, seq, {"ok": True, "push": True,
                                             "pending": pending, "errors": []})

    def op_events_poll(self, seq, args):
        out, self.event_queue = list(getattr(self, "event_queue", [])), []
        self.send_json(proto.TYPE_RES, seq, {"ok": True, "events": out, "errors": []})

    def op_sms_list(self, seq, args):
        folder = args.get("folder") or "inbox"
        msgs = self.FAKE_SMS.get(folder, [])
        self.send_json(proto.TYPE_RES, seq, {"ok": True, "folder": folder,
                                             "total": len(msgs),
                                             "messages": msgs[:int(args.get("limit") or 50)]})

    def op_sms_send(self, seq, args):
        if not args.get("confirm"):
            raise ValueError("sms.send needs confirm=true")
        self.__dict__.setdefault("sms_sent", []).append((args["number"], args["text"]))
        self.send_json(proto.TYPE_RES, seq, {"ok": True, "number": args["number"],
                                             "length": len(args["text"])})

    def op_contacts_list(self, seq, args):
        self.send_json(proto.TYPE_RES, seq, {"ok": True, "count": 1, "contacts": [
            {"id": 1, "name": "Ann Doe", "numbers": ["+100"]}]})

    def op_contacts_export(self, seq, args):
        self.send_json(proto.TYPE_RES, seq, {"ok": True, "count": 1,
                                             "size": len(self.FAKE_VCF)})
        self.send_frame(proto.TYPE_DATA, seq, self.FAKE_VCF)

    def op_contacts_import(self, seq, args):
        target = self.local_path(args.get("path"))
        with open(target, "rb") as fh:
            self.__dict__.setdefault("vcf_imported", []).append(fh.read())
        if args.get("remove"):
            os.remove(target)
        self.send_json(proto.TYPE_RES, seq, {"ok": True, "imported": 1})

    clipboard = ""
    app_py_calls = 0

    def op_app_py(self, seq, args):
        self.app_py_calls += 1
        self.send_json(proto.TYPE_RES, seq, {"ok": True, "uid": "e7a3d601", "code": 0,
                                             "result": "ok", "reconnect_after": 12})

    def op_clip_get(self, seq, args):
        self.send_json(proto.TYPE_RES, seq, {"ok": True, "text": self.clipboard,
                                             "length": len(self.clipboard)})

    def op_clip_set(self, seq, args):
        if "text" not in args:
            raise ValueError("clip.set needs text")
        self.clipboard = args["text"]
        self.send_json(proto.TYPE_RES, seq, {"ok": True, "length": len(self.clipboard)})

    def op_py_exec(self, seq, args):
        if "HANG" in args.get("code", ""):
            import time
            time.sleep(3)   # a blocked socket call on the real phone
        import contextlib
        import io
        import traceback
        if getattr(self, "py_ns", None) is None or args.get("reset"):
            self.py_ns = {}
        buf = io.StringIO()
        out = {"ok": True, "mode": "exec"}
        with contextlib.redirect_stdout(buf):
            try:
                try:
                    code = compile(args.get("code", ""), "<symdb>", "eval")
                    out["mode"] = "eval"
                except SyntaxError:
                    code = compile(args.get("code", ""), "<symdb>", "exec")
                value = eval(code, self.py_ns)
                if out["mode"] == "eval" and value is not None:
                    out["result"] = repr(value)
            except Exception:
                out["ok"] = False
                out["error"] = traceback.format_exc()
        out["out"] = buf.getvalue()
        self.send_json(proto.TYPE_RES, seq, out)

    def op_camera_snap(self, seq, args):
        w, h = args.get("size") or [640, 480]
        self.send_json(proto.TYPE_RES, seq, {"ok": True, "mime": "image/jpeg",
                                             "width": w, "height": h,
                                             "size": len(TINY_JPEG)})
        self.send_frame(proto.TYPE_DATA, seq, TINY_JPEG)

    def op_audio_record(self, seq, args):
        path = args.get("path") or "C:\\Data\\symbiolink_rec.wav"
        target = self.local_path(path)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "wb") as fh:
            fh.write(b"RIFF" + b"\0" * 40)
        self._rec = path
        self.send_json(proto.TYPE_RES, seq, {"ok": True, "path": path,
                                             "seconds": args.get("seconds")})

    def op_audio_status(self, seq, args):
        path = getattr(self, "_rec", None)
        out = {"ok": True, "recording": False}
        if path:
            out["path"] = path
            out["size"] = os.path.getsize(self.local_path(path))
        self.send_json(proto.TYPE_RES, seq, out)

    def op_audio_stop(self, seq, args):
        self.send_json(proto.TYPE_RES, seq, {"ok": True, "stopped": False})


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

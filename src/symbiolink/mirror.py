"""symcast: live screen mirror + keypad for SymbioLink phones (PyQt5).

Network runs on two plain threads (reader + writer) owned by MirrorClient;
results reach the GUI only through Qt signals, so the GUI never blocks.
Frames are coalesced: the reader keeps only the newest JPEG and the GUI pulls
it, so a slow GUI drops stale frames instead of queueing them.
"""

import datetime
import json
import os
import sys
import queue
import shutil
import socket
import struct
import subprocess
import threading
import time

from PyQt5 import QtCore, QtGui, QtWidgets

from . import framebuf, proto
from .device import connect

KEY_NAMES = ["up", "down", "left", "right", "select", "lsk", "rsk", "call", "end",
             "menu", "clear", "backspace", "0", "1", "2", "3", "4", "5", "6", "7",
             "8", "9", "star", "hash", "volup", "voldown", "focus", "camera"]

# PC key -> (phone key, hold).  hold=True sends down/up, else press.
Qt = QtCore.Qt
KEYMAP = {
    Qt.Key_Up: ("up", True), Qt.Key_Down: ("down", True),
    Qt.Key_Left: ("left", True), Qt.Key_Right: ("right", True),
    Qt.Key_Return: ("select", True), Qt.Key_Enter: ("select", True),
    Qt.Key_Space: ("select", True),
    Qt.Key_F1: ("lsk", False), Qt.Key_F2: ("rsk", False),
    Qt.Key_F3: ("call", False), Qt.Key_F4: ("end", False),
    Qt.Key_F5: ("menu", False), Qt.Key_Escape: ("rsk", False),
    Qt.Key_Backspace: ("clear", True), Qt.Key_Delete: ("clear", True),
    Qt.Key_Asterisk: ("star", False), Qt.Key_NumberSign: ("hash", False),
    Qt.Key_PageUp: ("volup", True), Qt.Key_PageDown: ("voldown", True),
    Qt.Key_F6: ("camera", False),
}
for _d in range(10):
    KEYMAP[getattr(Qt, "Key_%d" % _d)] = (str(_d), False)

HELP_TEXT = """<b>symcast keys</b><br><br>
Arrows &nbsp; d-pad (held)<br>
Enter / Space &nbsp; select<br>
F1 / F2 &nbsp; left / right softkey<br>
Esc &nbsp; right softkey (back)<br>
F3 / F4 &nbsp; call / end<br>
F5 &nbsp; menu (apps key)<br>
Backspace / Del &nbsp; clear<br>
0-9 * # &nbsp; keypad<br>
PgUp / PgDn &nbsp; volume up / down<br>
F6 &nbsp; camera key<br>
Mouse &nbsp; touch: click, drag, hold (touch screens)<br>
Ctrl+T &nbsp; type text<br>
Ctrl+S &nbsp; screenshot<br>
Ctrl+R &nbsp; reconnect<br>
Ctrl+K &nbsp; full frame (keyframe)<br>
Drop a file &nbsp; .sis/.sisx installs, others go to E:\\<br>
H or ? &nbsp; toggle this help"""


def _ebml(eid, payload):
    """One EBML element with an 8-byte size."""
    return eid + struct.pack(">Q", 0x0100000000000000 | len(payload)) + payload


def _uint(value):
    return struct.pack(">Q", value)


def mkv_header(w, h):
    """EBML header + Segment (unknown size) + Info (1 ms ticks) + one MJPEG track."""
    head = _ebml(b"\x1a\x45\xdf\xa3",
                 _ebml(b"\x42\x86", b"\x01") + _ebml(b"\x42\xf7", b"\x01") +
                 _ebml(b"\x42\xf2", b"\x04") + _ebml(b"\x42\xf3", b"\x08") +
                 _ebml(b"\x42\x82", b"matroska") + _ebml(b"\x42\x87", b"\x04") +
                 _ebml(b"\x42\x85", b"\x02"))
    info = _ebml(b"\x15\x49\xa9\x66",
                 _ebml(b"\x2a\xd7\xb1", _uint(1000000)) +
                 _ebml(b"\x4d\x80", b"symcast") + _ebml(b"\x57\x41", b"symcast"))
    video = _ebml(b"\xe0", _ebml(b"\xb0", _uint(w)) + _ebml(b"\xba", _uint(h)))
    track = _ebml(b"\xae", _ebml(b"\xd7", b"\x01") + _ebml(b"\x73\xc5", b"\x01") +
                  _ebml(b"\x83", b"\x01") + _ebml(b"\x86", b"V_MJPEG") +
                  _ebml(b"\x9c", b"\x00") + video)
    tracks = _ebml(b"\x16\x54\xae\x6b", track)
    segment = b"\x18\x53\x80\x67" + b"\x01\xff\xff\xff\xff\xff\xff\xff"
    return head + segment + info + tracks


def mkv_cluster(ms, frame):
    """A Cluster at ms holding one keyframe SimpleBlock of track 1."""
    block = b"\x81" + struct.pack(">hB", 0, 0x80) + frame
    return _ebml(b"\x1f\x43\xb6\x75", _ebml(b"\xe7", _uint(ms)) + _ebml(b"\xa3", block))


def qimage_jpeg(img, quality):
    buf = QtCore.QBuffer()
    buf.open(QtCore.QIODevice.WriteOnly)
    img.save(buf, "JPG", quality)
    return bytes(buf.data())


def fit_image(img, w, h):
    """img scaled into w x h, letterboxed (a stream whose size changed)."""
    img = img.scaled(w, h, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    canvas = QtGui.QImage(w, h, QtGui.QImage.Format_RGB888)
    canvas.fill(0)
    p = QtGui.QPainter(canvas)
    p.drawImage((w - img.width()) // 2, (h - img.height()) // 2, img)
    p.end()
    return canvas


class Recorder:
    """Screen recording with real frame times.

    With ffmpeg: every frame is written as one cluster of a small Matroska
    stream (MJPEG: the phone's own JPEG, or the rgb565z frame encoded at
    quality 92) carrying the time the frame arrived, in ms, and piped to
    ffmpeg, which writes a variable-frame-rate H.264 MP4 (or whatever the file
    name says) with those exact times. Frames go through a queue and a writer
    thread, so a slow encoder never stalls the mirror. Without ffmpeg: a
    directory of JPEGs plus timestamps.txt (seconds since the first frame).
    """

    def __init__(self, path, log=None):
        self.path = path
        self.log = log or (lambda msg: print("symcast: " + msg, file=sys.stderr))
        self.count = 0
        self.dropped = 0
        self.size = None
        self.proc = None
        self.dir = None
        self.t0 = None
        self.ffmpeg = shutil.which("ffmpeg")
        self.q = queue.Queue(maxsize=120)
        if not self.ffmpeg:
            self.dir = os.path.splitext(path)[0] + "_frames"
            os.makedirs(self.dir, exist_ok=True)
            self.log("ffmpeg not found: recording JPEG frames to %s/ (with timestamps.txt) "
                     "instead of %s; install ffmpeg for a real video" % (self.dir, path))
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def mode(self):
        return "ffmpeg" if self.ffmpeg else "jpeg"

    def add(self, frame, t=None):
        """frame: ("jpeg", bytes) or ("rgb565", w, h, bytes). Thread-safe."""
        try:
            self.q.put_nowait((t if t is not None else time.time(), frame))
        except queue.Full:
            self.dropped += 1

    def close(self):
        if self.thread is None:
            return
        self.q.put(None)
        self.thread.join(timeout=30)
        self.thread = None
        if self.proc:
            try:
                self.proc.stdin.close()
            except OSError:
                pass
            try:
                self.proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                self.proc.kill()
            self.proc = None
        where = self.path if self.ffmpeg else self.dir
        if self.count:
            self.log("recorded %d frames to %s%s" % (
                self.count, where, (" (%d dropped)" % self.dropped) if self.dropped else ""))

    # ------------------------------------------------------------- internals
    @staticmethod
    def to_qimage(frame):
        if frame[0] == "jpeg":
            return QtGui.QImage.fromData(frame[1], "JPG")
        _, w, h, data = frame
        return QtGui.QImage(data, w, h, w * 2, QtGui.QImage.Format_RGB16).copy()

    def _codec_args(self):
        enc = ""
        try:
            enc = subprocess.run([self.ffmpeg, "-hide_banner", "-encoders"],
                                 capture_output=True, text=True, timeout=10).stdout
        except (OSError, subprocess.TimeoutExpired):
            pass
        if " libx264 " in enc:
            return ["-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p"]
        return ["-c:v", "mpeg4", "-q:v", "3", "-pix_fmt", "yuv420p"]

    def _vfr_args(self):
        """-fps_mode is ffmpeg 5.1+; older builds only know -vsync."""
        try:
            out = subprocess.run([self.ffmpeg, "-hide_banner", "-h", "full"],
                                 capture_output=True, text=True, timeout=10).stdout
        except (OSError, subprocess.TimeoutExpired):
            out = ""
        return ["-fps_mode", "vfr"] if "-fps_mode" in out else ["-vsync", "vfr"]

    def _start_ffmpeg(self, w, h):
        cmd = [self.ffmpeg, "-loglevel", "error", "-y", "-f", "matroska", "-i", "-",
               "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2"] + self._vfr_args() + self._codec_args()
        if self.path.lower().endswith((".mp4", ".mov", ".m4v")):
            cmd += ["-video_track_timescale", "1000", "-movflags", "+faststart"]
        cmd.append(self.path)
        self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
        self.proc.stdin.write(mkv_header(w, h))

    def _run(self):
        while True:
            item = self.q.get()
            if item is None:
                return
            t, frame = item
            try:
                img = self.to_qimage(frame)
                if img.isNull():
                    continue
                if self.t0 is None:
                    self.t0 = t
                if self.dir is not None:
                    name = "%06d.jpg" % (self.count + 1)
                    img.save(os.path.join(self.dir, name), "JPG", 90)
                    with open(os.path.join(self.dir, "timestamps.txt"), "a") as fh:
                        fh.write("%s %.3f\n" % (name, t - self.t0))
                    self.count += 1
                    continue
                if self.size is None:
                    self.size = (img.width(), img.height())
                    self._start_ffmpeg(*self.size)
                w, h = self.size
                if frame[0] == "jpeg" and (img.width(), img.height()) == (w, h):
                    jpeg = frame[1]
                else:
                    if (img.width(), img.height()) != (w, h):
                        img = fit_image(img, w, h)
                    jpeg = qimage_jpeg(img, 92)
                self.proc.stdin.write(mkv_cluster(int(round((t - self.t0) * 1000)), jpeg))
                self.proc.stdin.flush()
                self.count += 1
            except (OSError, ValueError) as exc:
                self.log("recording stopped: %s" % exc)
                self.proc = None if self.proc is None or self.proc.poll() is not None else self.proc
                return


class MirrorClient(QtCore.QObject):
    """Connection + stream. Thread-safe public methods; results via signals.

    The stream asks for format rgb565z (changed bands only, see framebuf.py)
    and falls back to JPEG when the phone replies with another format (an
    old server says nothing, which means JPEG). The reader thread keeps the
    framebuffer, so every delta is applied even when the GUI drops frames;
    the GUI pulls only the newest complete frame.
    """

    frameReady = QtCore.pyqtSignal()          # pull with take_frame()
    stateChanged = QtCore.pyqtSignal(str)     # connecting/streaming/disconnected/...
    capsReady = QtCore.pyqtSignal(dict)
    reply = QtCore.pyqtSignal(str, object)    # op, result dict or error string
    streamEnded = QtCore.pyqtSignal(str)
    formatChanged = QtCore.pyqtSignal(str)    # stream format the phone chose

    def __init__(self, host, port, quality=50, recorder=None, fmt="rgb565z"):
        super().__init__()
        self.host, self.port, self.quality = host, port, quality
        self.recorder = recorder
        self.want_format = fmt or "jpeg"
        self.format = None
        self.fb = framebuf.FrameBuffer()
        self._key_asked = False
        self._lock = threading.Lock()
        self._latest = None
        self._signalled = False
        self._dev = None
        self._sendq = None
        self._stream_seq = None
        self._pending = {}       # seq -> op
        self._waiters = {}       # seq -> [Event, frame] for call()
        self._gen = 0
        self.frames = 0
        self.delta_errors = 0
        self.stopped = threading.Event()

    def where(self):
        if self.host.startswith("usb"):
            return self.host
        return "%s:%d" % (self.host, self.port)

    # ------------------------------------------------------------- public
    def start(self):
        self.stop()
        self._gen += 1
        gen = self._gen
        self.stopped.clear()
        threading.Thread(target=self._run, args=(gen,), daemon=True).start()

    def stop(self, graceful=True):
        """Stop the stream (stop op if graceful) and close the socket."""
        dev, self._dev = self._dev, None
        q, self._sendq = self._sendq, None
        if dev is None:
            return
        if graceful and self._stream_seq is not None:
            try:
                with self._lock:
                    self._pending[(dev.seq + 1) & 0xFFFFFFFF] = "screen.stream.stop"
                    dev._send_json(proto.TYPE_REQ, {"op": "screen.stream.stop", "args": {}})
                self.stopped.wait(2.0)
            except OSError:
                pass
        if q is not None:
            q.put(None)
        try:
            dev.transport.sock.shutdown(socket.SHUT_RDWR)
        except (OSError, AttributeError):
            pass
        dev.close()
        self._fail_waiters("disconnected")

    def send_key(self, name, action="press"):
        self._submit("input.key", {"key": name, "action": action})

    def send_text(self, text):
        self._submit("input.text", {"text": text[:256]})

    def send_touch(self, action, x, y):
        self._submit("input.touch", {"action": action, "x": int(x), "y": int(y)})

    def request_keyframe(self):
        """Ask the phone for a full frame (rgb565z); harmless otherwise."""
        self._submit("screen.stream.key", {})

    def take_frame(self):
        """The newest frame: ("jpeg", bytes) or ("rgb565", w, h, bytes), or None."""
        with self._lock:
            frame, self._latest, self._signalled = self._latest, None, False
        return frame

    def call(self, op, args=None, timeout=30.0):
        """Request/response on the mirror connection, from any thread except
        the reader. Returns the RES dict; raises RemoteError on ERR."""
        from .device import RemoteError
        dev = self._dev
        if dev is None:
            raise OSError("not connected")
        waiter = [threading.Event(), None]
        with self._lock:
            seq = (dev.seq + 1) & 0xFFFFFFFF
            self._waiters[seq] = waiter
            dev._send_json(proto.TYPE_REQ, {"op": op, "args": args or {}})
        if not waiter[0].wait(timeout):
            with self._lock:
                self._waiters.pop(seq, None)
            raise OSError("%s: no answer in %d s" % (op, timeout))
        fr = waiter[1]
        if isinstance(fr, str):
            raise OSError(fr)
        if fr.ftype == proto.TYPE_ERR:
            raise RemoteError(fr.json.get("error", "remote error"))
        return fr.json

    def send_data(self, blob):
        dev = self._dev
        if dev is None:
            raise OSError("not connected")
        with self._lock:
            dev._send(proto.TYPE_DATA, blob)

    # ----------------------------------------------------------- internals
    def _fail_waiters(self, why):
        with self._lock:
            waiters, self._waiters = self._waiters, {}
        for w in waiters.values():
            w[1] = why
            w[0].set()

    def _submit(self, op, args):
        q = self._sendq
        if q is not None:
            q.put((op, args))

    def _writer(self, dev, q):
        while True:
            item = q.get()
            if item is None:
                return
            op, args = item
            with self._lock:
                seq = (dev.seq + 1) & 0xFFFFFFFF
                self._pending[seq] = op
                try:
                    dev._send_json(proto.TYPE_REQ, {"op": op, "args": args})
                except OSError:
                    return

    def _stream_args(self):
        return {"quality": self.quality, "interval_ms": 0, "max_frames": 0,
                "format": self.want_format}

    def _start_stream(self, dev):
        with self._lock:
            self.fb = framebuf.FrameBuffer()
            self._key_asked = False
            dev._send_json(proto.TYPE_REQ, {"op": "screen.stream", "args": self._stream_args()})
            self._stream_seq = dev.seq

    def _run(self, gen):
        self.stateChanged.emit("connecting to %s" % self.where())
        try:
            dev = connect(self.host, self.port, timeout=8.0)
            caps = dev.caps()
        except Exception as exc:  # noqa: BLE001
            if gen == self._gen:
                from symbiolink.auth import AuthError
                if isinstance(exc, AuthError):
                    exc = "%s (run: symdb pair)" % exc
                self.stateChanged.emit("disconnected: %s" % exc)
            return
        self.capsReady.emit(caps)
        with self._lock:
            self._pending = {}
        self._start_stream(dev)
        dev.transport.sock.settimeout(None)
        q = queue.Queue()
        self._dev, self._sendq = dev, q
        threading.Thread(target=self._writer, args=(dev, q), daemon=True).start()
        self.stateChanged.emit("streaming from %s" % self.where())
        reason = "disconnected"
        restarts = []
        try:
            while True:
                fr = proto.read_frame(dev.transport)
                if fr.seq == self._stream_seq:
                    if fr.ftype == proto.TYPE_DATA:
                        self._on_data(fr.payload)
                    elif fr.ftype == proto.TYPE_ERR:
                        reason = fr.json.get("error", "stream error")
                        now = time.time()
                        restarts = [t for t in restarts if now - t < 60] + [now]
                        if len(restarts) <= 5:
                            # Restart the stream on the same connection.
                            self.stateChanged.emit("stream restarted after: %s" % reason)
                            self._start_stream(dev)
                            continue
                        self.streamEnded.emit(reason)
                        break
                    elif fr.json.get("end"):
                        reason = "stream ended (%s frames)" % fr.json.get("frames")
                        self.streamEnded.emit(reason)
                        break
                    elif fr.ftype == proto.TYPE_RES and "quality" in fr.json:
                        # the stream reply: which format the phone picked
                        self.format = fr.json.get("format") or "jpeg"
                        self.formatChanged.emit(self.format)
                    continue
                with self._lock:
                    waiter = self._waiters.pop(fr.seq, None)
                    op = self._pending.pop(fr.seq, "?") if waiter is None else None
                if waiter is not None:
                    waiter[1] = fr
                    waiter[0].set()
                    continue
                payload = fr.json if fr.ftype in (proto.TYPE_RES, proto.TYPE_ERR) else {}
                if op == "screen.stream.stop":
                    reason = "stopped (%s frames)" % payload.get("frames")
                    self.stopped.set()
                    break
                if op == "screen.stream.key":
                    continue
                if fr.ftype == proto.TYPE_ERR:
                    self.reply.emit(op, payload.get("error", "error"))
                else:
                    self.reply.emit(op, payload)
        except (OSError, proto.ProtocolError, ValueError) as exc:
            reason = "disconnected: %s" % exc
        finally:
            self._stream_seq = None
            self.stopped.set()
            self._fail_waiters(reason)
            if self._sendq is q:
                self.stop(graceful=False)
            if gen == self._gen:
                self.stateChanged.emit(reason)

    def _on_data(self, payload):
        if framebuf.is_delta(payload):
            try:
                done = self.fb.apply(payload)
            except framebuf.DeltaError:
                # Lost sync (or a delta before any keyframe): ask once for a
                # keyframe and drop deltas until it comes.
                self.delta_errors += 1
                if not self._key_asked:
                    self._key_asked = True
                    self.request_keyframe()
                return
            if payload[1] & framebuf.FLAG_KEY:
                self._key_asked = False
            if done:
                self._on_frame(("rgb565", self.fb.width, self.fb.height, self.fb.snapshot()))
            return
        self._on_frame(("jpeg", payload))

    def _on_frame(self, frame):
        self.frames += 1
        if self.recorder:
            self.recorder.add(frame, time.time())
        with self._lock:
            self._latest = frame
            emit = not self._signalled
            self._signalled = True
        if emit:
            self.frameReady.emit()


def view_to_frame(view_w, view_h, frame_w, frame_h, x, y):
    """Widget point -> phone screen pixel for a frame drawn scaled to fit and
    centred (ScreenView.paintEvent); None outside the picture. Any frame size
    or orientation (240x320, 360x640, 640x360 ...)."""
    if frame_w <= 0 or frame_h <= 0 or view_w <= 0 or view_h <= 0:
        return None
    k = min(view_w / frame_w, view_h / frame_h)
    w, h = int(frame_w * k), int(frame_h * k)
    ox, oy = (view_w - w) // 2, (view_h - h) // 2
    if not (ox <= x < ox + w and oy <= y < oy + h):
        return None
    fx = min(frame_w - 1, max(0, int((x - ox) / k)))
    fy = min(frame_h - 1, max(0, int((y - oy) / k)))
    return fx, fy


class ScreenView(QtWidgets.QWidget):
    """The phone picture. With touch on (a touch-screen phone), the mouse is
    the finger: press = down, drag = move (at most every MOVE_MS), release =
    up; touch(action, x, y) is called with phone screen pixels."""

    MOVE_MS = 30

    def __init__(self, scale):
        super().__init__()
        self.scale = scale
        self.image = None
        self.touch = None            # callable(action, x, y) or None
        self._down = False
        self._last_move = 0.0
        self._last_pt = None
        self.setMinimumSize(int(240 * scale), int(320 * scale))
        self.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Expanding)

    def set_image(self, img):
        self.image = img
        self.update()

    def _frame_point(self, ev, clamp=False):
        if self.image is None or self.image.isNull():
            return None
        pos = ev.pos()
        x, y = pos.x(), pos.y()
        fw, fh = self.image.width(), self.image.height()
        pt = view_to_frame(self.width(), self.height(), fw, fh, x, y)
        if pt is None and clamp and self._last_pt is not None:
            return self._last_pt         # dragged off the picture: stay at the edge
        return pt

    def mousePressEvent(self, ev):
        if self.touch is None or ev.button() != Qt.LeftButton:
            return super().mousePressEvent(ev)
        pt = self._frame_point(ev)
        if pt is None:
            return
        self._down, self._last_pt, self._last_move = True, pt, time.time()
        self.touch("down", *pt)

    def mouseMoveEvent(self, ev):
        if not self._down or self.touch is None:
            return super().mouseMoveEvent(ev)
        pt = self._frame_point(ev, clamp=True)
        now = time.time()
        if pt is None or pt == self._last_pt or (now - self._last_move) * 1000 < self.MOVE_MS:
            return
        self._last_pt, self._last_move = pt, now
        self.touch("move", *pt)

    def mouseReleaseEvent(self, ev):
        if not self._down or ev.button() != Qt.LeftButton:
            return super().mouseReleaseEvent(ev)
        self._down = False
        pt = self._frame_point(ev, clamp=True) or self._last_pt
        if self.touch is not None and pt is not None:
            self.touch("up", *pt)

    def paintEvent(self, _ev):
        p = QtGui.QPainter(self)
        p.fillRect(self.rect(), QtGui.QColor("#111"))
        if self.image is None or self.image.isNull():
            p.setPen(QtGui.QColor("#888"))
            p.drawText(self.rect(), Qt.AlignCenter, "no picture yet")
            return
        p.setRenderHint(QtGui.QPainter.SmoothPixmapTransform)
        size = self.image.size().scaled(self.size(), Qt.KeepAspectRatio)
        x = (self.width() - size.width()) // 2
        y = (self.height() - size.height()) // 2
        p.drawImage(QtCore.QRect(x, y, size.width(), size.height()), self.image)


class Keypad(QtWidgets.QWidget):
    LAYOUT = [
        [("LSK", "lsk"), ("Menu", "menu"), ("RSK", "rsk")],
        [None, ("▲", "up"), None],
        [("◀", "left"), ("OK", "select"), ("▶", "right")],
        [None, ("▼", "down"), None],
        [("Call", "call"), ("C", "clear"), ("End", "end")],
        [("1", "1"), ("2 abc", "2"), ("3 def", "3")],
        [("4 ghi", "4"), ("5 jkl", "5"), ("6 mno", "6")],
        [("7 pqrs", "7"), ("8 tuv", "8"), ("9 wxyz", "9")],
        [("*", "star"), ("0 ␣", "0"), ("#", "hash")],
    ]
    # A touch-screen phone without a keypad: only its hardware keys.
    LAYOUT_TOUCH = [
        [("Call", "call"), ("Menu", "menu"), ("End", "end")],
        [("Vol +", "volup"), ("Vol -", "voldown"), ("Camera", "camera")],
    ]
    HOLD = {"up", "down", "left", "right", "select", "clear", "volup", "voldown"}
    COLORS = {"call": "#2e7d32", "end": "#c62828", "select": "#1565c0"}

    def __init__(self, client_getter):
        super().__init__()
        self.client = client_getter
        self.grid = QtWidgets.QGridLayout(self)
        self.grid.setSpacing(4)
        self.buttons = []
        self.set_layout(self.LAYOUT)

    def set_layout(self, layout):
        for b in self.buttons:
            self.grid.removeWidget(b)
            b.deleteLater()
        self.buttons = []
        for r, row in enumerate(layout):
            for c, cell in enumerate(row):
                if cell is None:
                    continue
                label, key = cell
                b = QtWidgets.QPushButton(label)
                b.setFocusPolicy(Qt.NoFocus)
                b.setMinimumSize(64, 38)
                if key in self.COLORS:
                    b.setStyleSheet("background:%s;color:white;font-weight:bold" % self.COLORS[key])
                if key in self.HOLD:
                    b.pressed.connect(lambda k=key: self._send(k, "down"))
                    b.released.connect(lambda k=key: self._send(k, "up"))
                else:
                    b.clicked.connect(lambda _=False, k=key: self._send(k, "press"))
                self.grid.addWidget(b, r, c)
                self.buttons.append(b)
        self.grid.setRowStretch(len(layout), 1)

    def _send(self, key, action):
        cl = self.client()
        if cl:
            cl.send_key(key, action)


SELF_UID = "e7a3d601"        # SymbioLink itself: needs symdb install (updater)
DROP_CHUNK = 32768


class DropHandler(QtCore.QObject):
    """Files dropped on the window: .sis/.sisx are installed the way
    `symdb install` does (push to C:\\Data, pkg.install to C:, remove the
    temp file), anything else is pushed to E:\\ (C:\\Data\\ without a memory
    card). Runs on a worker thread over the mirror's own connection (the phone
    takes one client at a time), one file after another."""

    message = QtCore.pyqtSignal(str, int)

    def __init__(self, win):
        super().__init__()
        self.win = win
        self.q = queue.Queue()
        self.busy = False
        self.message.connect(self._show, Qt.QueuedConnection)
        threading.Thread(target=self._run, daemon=True).start()

    def handle(self, paths):
        for p in paths:
            self.q.put(p)
        self.message.emit("queued %d file(s) for the phone" % len(paths), 3000)

    def _show(self, text, ms):
        self.win.statusBar().showMessage(text, ms)

    def _run(self):
        while True:
            path = self.q.get()
            client = self.win.client
            name = os.path.basename(path)
            try:
                if client is None or client._dev is None:
                    raise OSError("not connected")
                text = self.process(client, path)
            except Exception as exc:  # noqa: BLE001
                text = "%s: failed: %s" % (name, exc)
            print("symcast: " + text, file=sys.stderr)
            self.message.emit(text, 8000)

    def push(self, client, local, remote):
        with open(local, "rb") as fh:
            data = fh.read()
        client.call("fs.write", {"path": remote, "size": len(data)})
        for at in range(0, len(data), DROP_CHUNK):
            client.send_data(data[at:at + DROP_CHUNK])
        res = client.call("fs.write.end", {"path": remote, "size": len(data)}, timeout=120)
        if not res.get("ok"):
            raise OSError(res.get("error", "write failed"))
        return len(data)

    def target_dir(self, client):
        try:
            client.call("fs.list", {"path": "E:\\"})
            return "E:\\"
        except Exception:  # noqa: BLE001
            return "C:\\Data\\"

    def process(self, client, path):
        from .device import sis_package_uid
        name = os.path.basename(path)
        if name.lower().endswith((".sis", ".sisx")):
            uid = sis_package_uid(path)
            if uid == SELF_UID:
                return "%s is SymbioLink itself: use `symdb install %s` (it needs the updater)" % (name, path)
            remote = "C:\\Data\\symcast_drop_%d.sis" % (int(time.time() * 10) % 1000000)
            self.message.emit("%s: pushing ..." % name, 0)
            self.push(client, path, remote)
            self.message.emit("%s: installing ..." % name, 0)
            args = {"path": remote, "drive": "C"}
            if uid:
                args["uid"] = uid
            res = client.call("pkg.install", args, timeout=300)
            try:
                client.call("fs.rm", {"path": remote})
            except Exception:  # noqa: BLE001
                pass
            if res.get("ok"):
                return "%s: installed (%s)" % (name, res.get("result"))
            return "%s: install failed: %s (code %s)" % (name, res.get("result"), res.get("code"))
        remote = self.target_dir(client) + name
        self.message.emit("%s: pushing to %s ..." % (name, remote), 0)
        sent = self.push(client, path, remote)
        return "%s: pushed to %s (%d bytes)" % (name, remote, sent)


class MirrorWindow(QtWidgets.QMainWindow):
    def __init__(self, host, port, scale=2.0, quality=50, record=None, fmt="rgb565z"):
        super().__init__()
        self.setWindowTitle("symcast - %s" % (host if host.startswith("usb") else "%s:%d" % (host, port)))
        self.host, self.port, self.quality, self.fmt = host, port, quality, fmt
        self.recorder = Recorder(record, log=self._recorder_log) if record else None
        self.client = None
        self.last_jpeg = None
        self.last_image = None
        self.stream_format = None
        self.drops = DropHandler(self)
        self.setAcceptDrops(True)
        self.input_ok = True
        self._fps_frames = 0
        self._fps_t = time.time()
        self.fps = 0.0
        self.frame_size = None

        self.view = ScreenView(scale)
        self.keypad = Keypad(lambda: self.client if self.input_ok else None)
        side = QtWidgets.QVBoxLayout()
        side.addWidget(self.keypad)
        self.reconnect_btn = QtWidgets.QPushButton("Reconnect")
        self.reconnect_btn.setFocusPolicy(Qt.NoFocus)
        self.reconnect_btn.clicked.connect(self.reconnect)
        side.addWidget(self.reconnect_btn)
        hint = QtWidgets.QLabel("H or ? for keys")
        hint.setStyleSheet("color:#777")
        side.addWidget(hint)
        central = QtWidgets.QWidget()
        lay = QtWidgets.QHBoxLayout(central)
        lay.addWidget(self.view, 1)
        sidew = QtWidgets.QWidget()
        sidew.setLayout(side)
        sidew.setFixedWidth(230)
        lay.addWidget(sidew, 0, Qt.AlignTop)
        self.setCentralWidget(central)

        self.state_lbl = QtWidgets.QLabel("idle")
        self.stats_lbl = QtWidgets.QLabel("")
        self.input_lbl = QtWidgets.QLabel("")
        sb = self.statusBar()
        sb.addWidget(self.state_lbl, 1)
        sb.addPermanentWidget(self.input_lbl)
        sb.addPermanentWidget(self.stats_lbl)

        self.help = QtWidgets.QLabel(HELP_TEXT, self.view)
        self.help.setStyleSheet("background:rgba(0,0,0,200);color:white;padding:12px;border-radius:6px")
        self.help.adjustSize()
        self.help.move(10, 10)
        self.help.hide()

        for seq, fn in (("Ctrl+T", self.type_text), ("Ctrl+S", self.screenshot),
                        ("Ctrl+R", self.reconnect), ("Ctrl+K", self.keyframe)):
            QtWidgets.QShortcut(QtGui.QKeySequence(seq), self, fn)
        self.held = set()
        self.timer = QtCore.QTimer(self, interval=1000, timeout=self._tick)
        self.timer.start()
        self.reconnect()

    # ---------------------------------------------------------- connection
    def reconnect(self):
        if self.client:
            self.client.stop()
            self.client.deleteLater()
        self.client = MirrorClient(self.host, self.port, self.quality, self.recorder, self.fmt)
        self.client.formatChanged.connect(self._on_format, Qt.QueuedConnection)
        self.client.frameReady.connect(self._on_frame, Qt.QueuedConnection)
        self.client.stateChanged.connect(self.state_lbl.setText, Qt.QueuedConnection)
        self.client.capsReady.connect(self._on_caps, Qt.QueuedConnection)
        self.client.reply.connect(self._on_reply, Qt.QueuedConnection)
        self.client.start()

    def _on_caps(self, caps):
        caps = caps.get("caps", caps)
        inp = caps.get("input") or {}
        state = inp.get("state", "unsupported")
        self.input_ok = state == "ok"
        touch = bool(inp.get("touch")) and self.input_ok
        self.keypad.set_layout(Keypad.LAYOUT_TOUCH if touch else Keypad.LAYOUT)
        self.keypad.setEnabled(self.input_ok)
        self.view.touch = self._touch if touch else None
        self.input_lbl.setText(("input: %s%s" % (state, " + touch" if touch else ""))
                               if self.input_ok
                               else "input %s: %s" % (state, inp.get("detail", "")))

    def _touch(self, action, x, y):
        if self.client and self.input_ok:
            self.client.send_touch(action, x, y)

    def _on_reply(self, op, result):
        if isinstance(result, str):
            self.statusBar().showMessage("%s failed: %s" % (op, result), 4000)

    def _on_format(self, fmt):
        self.stream_format = fmt

    def _recorder_log(self, msg):
        print("symcast: " + msg, file=sys.stderr)

    def keyframe(self):
        if self.client:
            self.client.request_keyframe()

    def _on_frame(self):
        frame = self.client.take_frame() if self.client else None
        if not frame:
            return
        img = Recorder.to_qimage(frame)
        if img.isNull():
            return
        self.last_jpeg = frame[1] if frame[0] == "jpeg" else None
        self.last_image = img
        self.frame_size = (img.width(), img.height())
        self._fps_frames += 1
        self.view.set_image(img)

    def _tick(self):
        now = time.time()
        self.fps = self._fps_frames / max(now - self._fps_t, 1e-3)
        self._fps_frames, self._fps_t = 0, now
        size = "%dx%d" % self.frame_size if self.frame_size else "-"
        fmt = self.stream_format or "-"
        rec = "  REC" if self.recorder else ""
        self.stats_lbl.setText("%.1f fps  %s  %s%s" % (self.fps, size, fmt, rec))

    # --------------------------------------------------------------- input
    def keyPressEvent(self, ev):
        text = ev.text()
        if text in ("h", "H", "?") and not ev.modifiers() & Qt.ControlModifier:
            self.help.adjustSize()
            self.help.setVisible(not self.help.isVisible())
            return
        if text == "*":
            mapped = ("star", False)
        elif text == "#":
            mapped = ("hash", False)
        else:
            mapped = KEYMAP.get(ev.key())
        if not mapped or not self.client or not self.input_ok:
            return super().keyPressEvent(ev)
        name, hold = mapped
        if hold:
            if ev.isAutoRepeat() or name in self.held:
                return
            self.held.add(name)
            self.client.send_key(name, "down")
        else:
            self.client.send_key(name, "press")

    def keyReleaseEvent(self, ev):
        mapped = KEYMAP.get(ev.key())
        if mapped and mapped[1] and not ev.isAutoRepeat() and mapped[0] in self.held:
            self.held.discard(mapped[0])
            if self.client:
                self.client.send_key(mapped[0], "up")
            return
        super().keyReleaseEvent(ev)

    def type_text(self):
        if not self.client or not self.input_ok:
            return
        text, ok = QtWidgets.QInputDialog.getText(self, "Send text", "Text (max 256):")
        if ok and text:
            self.client.send_text(text)

    def screenshot(self):
        if not self.last_jpeg and self.last_image is None:
            return None
        d = os.path.expanduser("~/Pictures")
        if not os.path.isdir(d):
            d = os.getcwd()
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        if self.last_jpeg:
            path = os.path.join(d, "symcast-%s.jpg" % stamp)
            with open(path, "wb") as fh:
                fh.write(self.last_jpeg)
        else:
            # rgb565z frames are lossless: keep them that way.
            path = os.path.join(d, "symcast-%s.png" % stamp)
            self.last_image.save(path, "PNG")
        self.statusBar().showMessage("saved " + path, 4000)
        return path

    # --------------------------------------------------------- drag and drop
    def dragEnterEvent(self, ev):
        if ev.mimeData().hasUrls() and any(u.isLocalFile() for u in ev.mimeData().urls()):
            ev.acceptProposedAction()
        else:
            ev.ignore()

    def dragMoveEvent(self, ev):
        self.dragEnterEvent(ev)

    def dropEvent(self, ev):
        paths = [u.toLocalFile() for u in ev.mimeData().urls() if u.isLocalFile()]
        paths = [p for p in paths if os.path.isfile(p)]
        if not paths:
            self.statusBar().showMessage("drop files (not folders) to send them to the phone", 4000)
            return
        ev.acceptProposedAction()
        self.drops.handle(paths)

    def closeEvent(self, ev):
        if self.client:
            self.client.stop()
        if self.recorder:
            self.recorder.close()
        super().closeEvent(ev)

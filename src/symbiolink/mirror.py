"""symcast: live screen mirror + keypad for SymbioLink phones (PyQt5).

Network runs on two plain threads (reader + writer) owned by MirrorClient;
results reach the GUI only through Qt signals, so the GUI never blocks.
Frames are coalesced: the reader keeps only the newest JPEG and the GUI pulls
it, so a slow GUI drops stale frames instead of queueing them.
"""

import datetime
import json
import os
import queue
import shutil
import socket
import subprocess
import threading
import time

from PyQt5 import QtCore, QtGui, QtWidgets

from . import proto
from .device import connect

KEY_NAMES = ["up", "down", "left", "right", "select", "lsk", "rsk", "call", "end",
             "menu", "clear", "backspace", "0", "1", "2", "3", "4", "5", "6", "7",
             "8", "9", "star", "hash"]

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
Ctrl+T &nbsp; type text<br>
Ctrl+S &nbsp; screenshot<br>
Ctrl+R &nbsp; reconnect<br>
H or ? &nbsp; toggle this help"""


class Recorder:
    """MJPEG AVI via ffmpeg when available, else a directory of JPEGs."""

    def __init__(self, path, fps=10):
        self.path = path
        self.proc = None
        self.count = 0
        if shutil.which("ffmpeg"):
            self.proc = subprocess.Popen(
                ["ffmpeg", "-loglevel", "error", "-y", "-f", "mjpeg", "-r", str(fps),
                 "-i", "-", "-c:v", "copy", path],
                stdin=subprocess.PIPE)
        else:
            self.dir = os.path.splitext(path)[0] + "_frames"
            os.makedirs(self.dir, exist_ok=True)

    def add(self, jpeg):
        self.count += 1
        if self.proc:
            try:
                self.proc.stdin.write(jpeg)
            except OSError:
                pass
        else:
            with open(os.path.join(self.dir, "%06d.jpg" % self.count), "wb") as fh:
                fh.write(jpeg)

    def close(self):
        if self.proc:
            try:
                self.proc.stdin.close()
                self.proc.wait(timeout=10)
            except (OSError, subprocess.TimeoutExpired):
                self.proc.kill()
            self.proc = None


class MirrorClient(QtCore.QObject):
    """Connection + stream. Thread-safe public methods; results via signals."""

    frameReady = QtCore.pyqtSignal()          # pull with take_frame()
    stateChanged = QtCore.pyqtSignal(str)     # connecting/streaming/disconnected/...
    capsReady = QtCore.pyqtSignal(dict)
    reply = QtCore.pyqtSignal(str, object)    # op, result dict or error string
    streamEnded = QtCore.pyqtSignal(str)

    def __init__(self, host, port, quality=50, recorder=None):
        super().__init__()
        self.host, self.port, self.quality = host, port, quality
        self.recorder = recorder
        self._lock = threading.Lock()
        self._latest = None
        self._signalled = False
        self._dev = None
        self._sendq = None
        self._stream_seq = None
        self._pending = {}       # seq -> op
        self._gen = 0
        self.frames = 0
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

    def send_key(self, name, action="press"):
        self._submit("input.key", {"key": name, "action": action})

    def send_text(self, text):
        self._submit("input.text", {"text": text[:256]})

    def take_frame(self):
        with self._lock:
            jpeg, self._latest, self._signalled = self._latest, None, False
        return jpeg

    # ----------------------------------------------------------- internals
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

    def _run(self, gen):
        self.stateChanged.emit("connecting to %s" % self.where())
        try:
            dev = connect(self.host, self.port, timeout=8.0)
            caps = dev.caps()
        except Exception as exc:  # noqa: BLE001
            if gen == self._gen:
                self.stateChanged.emit("disconnected: %s" % exc)
            return
        self.capsReady.emit(caps)
        with self._lock:
            self._pending = {}
            dev._send_json(proto.TYPE_REQ, {"op": "screen.stream", "args": {
                "quality": self.quality, "interval_ms": 0, "max_frames": 0}})
            self._stream_seq = dev.seq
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
                        self._on_jpeg(fr.payload)
                    elif fr.ftype == proto.TYPE_ERR:
                        reason = fr.json.get("error", "stream error")
                        now = time.time()
                        restarts = [t for t in restarts if now - t < 60] + [now]
                        if len(restarts) <= 5:
                            # Restart the stream on the same connection.
                            self.stateChanged.emit("stream restarted after: %s" % reason)
                            with self._lock:
                                dev._send_json(proto.TYPE_REQ, {"op": "screen.stream", "args": {
                                    "quality": self.quality, "interval_ms": 0, "max_frames": 0}})
                                self._stream_seq = dev.seq
                            continue
                        self.streamEnded.emit(reason)
                        break
                    elif fr.json.get("end"):
                        reason = "stream ended (%s frames)" % fr.json.get("frames")
                        self.streamEnded.emit(reason)
                        break
                    continue
                with self._lock:
                    op = self._pending.pop(fr.seq, "?")
                payload = fr.json if fr.ftype in (proto.TYPE_RES, proto.TYPE_ERR) else {}
                if op == "screen.stream.stop":
                    reason = "stopped (%s frames)" % payload.get("frames")
                    self.stopped.set()
                    break
                if fr.ftype == proto.TYPE_ERR:
                    self.reply.emit(op, payload.get("error", "error"))
                else:
                    self.reply.emit(op, payload)
        except (OSError, proto.ProtocolError, ValueError) as exc:
            reason = "disconnected: %s" % exc
        finally:
            self._stream_seq = None
            self.stopped.set()
            if self._sendq is q:
                self.stop(graceful=False)
            if gen == self._gen:
                self.stateChanged.emit(reason)

    def _on_jpeg(self, jpeg):
        self.frames += 1
        if self.recorder:
            self.recorder.add(jpeg)
        with self._lock:
            self._latest = jpeg
            emit = not self._signalled
            self._signalled = True
        if emit:
            self.frameReady.emit()


class ScreenView(QtWidgets.QWidget):
    def __init__(self, scale):
        super().__init__()
        self.scale = scale
        self.image = None
        self.setMinimumSize(int(240 * scale), int(320 * scale))
        self.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Expanding)

    def set_image(self, img):
        self.image = img
        self.update()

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
    HOLD = {"up", "down", "left", "right", "select", "clear"}
    COLORS = {"call": "#2e7d32", "end": "#c62828", "select": "#1565c0"}

    def __init__(self, client_getter):
        super().__init__()
        self.client = client_getter
        grid = QtWidgets.QGridLayout(self)
        grid.setSpacing(4)
        for r, row in enumerate(self.LAYOUT):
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
                grid.addWidget(b, r, c)
        grid.setRowStretch(len(self.LAYOUT), 1)

    def _send(self, key, action):
        cl = self.client()
        if cl:
            cl.send_key(key, action)


class MirrorWindow(QtWidgets.QMainWindow):
    def __init__(self, host, port, scale=2.0, quality=50, record=None):
        super().__init__()
        self.setWindowTitle("symcast - %s" % (host if host.startswith("usb") else "%s:%d" % (host, port)))
        self.host, self.port, self.quality = host, port, quality
        self.recorder = Recorder(record) if record else None
        self.client = None
        self.last_jpeg = None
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
                        ("Ctrl+R", self.reconnect)):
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
        self.client = MirrorClient(self.host, self.port, self.quality, self.recorder)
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
        self.keypad.setEnabled(self.input_ok)
        self.input_lbl.setText("input: %s" % state if self.input_ok
                               else "input %s: %s" % (state, inp.get("detail", "")))

    def _on_reply(self, op, result):
        if isinstance(result, str):
            self.statusBar().showMessage("%s failed: %s" % (op, result), 4000)

    def _on_frame(self):
        jpeg = self.client.take_frame() if self.client else None
        if not jpeg:
            return
        img = QtGui.QImage.fromData(jpeg, "JPG")
        if img.isNull():
            return
        self.last_jpeg = jpeg
        self.frame_size = (img.width(), img.height())
        self._fps_frames += 1
        self.view.set_image(img)

    def _tick(self):
        now = time.time()
        self.fps = self._fps_frames / max(now - self._fps_t, 1e-3)
        self._fps_frames, self._fps_t = 0, now
        size = "%dx%d" % self.frame_size if self.frame_size else "-"
        self.stats_lbl.setText("%.1f fps  %s" % (self.fps, size))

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
        if not self.last_jpeg:
            return None
        d = os.path.expanduser("~/Pictures")
        if not os.path.isdir(d):
            d = os.getcwd()
        path = os.path.join(d, "symcast-%s.jpg" % datetime.datetime.now().strftime("%Y%m%d-%H%M%S"))
        with open(path, "wb") as fh:
            fh.write(self.last_jpeg)
        self.statusBar().showMessage("saved " + path, 4000)
        return path

    def closeEvent(self, ev):
        if self.client:
            self.client.stop()
        if self.recorder:
            self.recorder.close()
        super().closeEvent(ev)

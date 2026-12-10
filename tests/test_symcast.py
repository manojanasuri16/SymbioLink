#!/usr/bin/env python3
"""Headless symcast test against the fake phone (needs PyQt5).

    QT_QPA_PLATFORM=offscreen python3 tests/test_symcast.py
Set SYMCAST_PREVIEW=/path.png to also save a window grab.
"""

import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "src"))
sys.path.insert(0, HERE)

from PyQt5 import QtCore, QtWidgets  # noqa: E402
from fake_phone import FakePhone  # noqa: E402
from symbiolink.mirror import MirrorWindow  # noqa: E402

APP = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def pump_until(cond, timeout=10.0):
    end = time.time() + timeout
    while time.time() < end:
        APP.processEvents(QtCore.QEventLoop.AllEvents, 50)
        if cond():
            return True
        time.sleep(0.01)
    return False


class MirrorTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.port = free_port()
        self.phone = FakePhone(self.tmp, self.port).start()

    def tearDown(self):
        self.phone.stop()

    def test_stream_key_stop(self):
        win = MirrorWindow("127.0.0.1", self.port, scale=2)
        win.show()
        frames = []
        win.client.frameReady.connect(lambda: frames.append(1))
        self.assertTrue(pump_until(lambda: win.client.frames >= 5), "no frames")
        self.assertTrue(pump_until(lambda: win.frame_size is not None))
        self.assertEqual(win.frame_size, (240, 320))
        self.assertTrue(win.input_ok)
        replies = []
        win.client.reply.connect(lambda op, r: replies.append((op, r)))
        win.client.send_key("select", "press")
        win.client.send_key("up", "down")
        win.client.send_key("up", "up")
        win.client.send_text("hello")
        self.assertTrue(pump_until(lambda: len(replies) >= 4), replies)
        self.assertEqual(self.phone.keys[:3], [("select", "press"), ("up", "down"), ("up", "up")])
        self.assertEqual(self.phone.texts, ["hello"])
        win.client.send_key("bogus")
        self.assertTrue(pump_until(lambda: len(replies) >= 5))
        self.assertIsInstance(replies[-1][1], str)
        pump_until(lambda: False, 1.2)  # let the fps counter tick
        preview = os.environ.get("SYMCAST_PREVIEW")
        if preview:
            win._tick()
            win.grab().save(preview)
        client = win.client
        win.close()
        self.assertTrue(client.stopped.is_set())
        n = client.frames
        pump_until(lambda: False, 0.5)
        self.assertEqual(client.frames, n, "frames after stop")
        self.assertIsNone(self.phone._stream)
        print("frames received: %d" % n)


class TouchTest(unittest.TestCase):
    """A touch-screen phone: touch keypad, mouse = finger (0.7.0)."""

    def test_view_to_frame(self):
        from symbiolink.mirror import view_to_frame
        # 360x640 frame in a 720x640 view: scale 1, centred at x 180
        self.assertEqual(view_to_frame(720, 640, 360, 640, 180, 0), (0, 0))
        self.assertEqual(view_to_frame(720, 640, 360, 640, 539, 639), (359, 639))
        self.assertIsNone(view_to_frame(720, 640, 360, 640, 100, 10))
        # landscape 640x360 in a 320x320 view: scale 0.5, centred at y 70
        self.assertEqual(view_to_frame(320, 320, 640, 360, 160, 160), (320, 180))
        self.assertIsNone(view_to_frame(320, 320, 640, 360, 10, 10))
        self.assertIsNone(view_to_frame(0, 0, 640, 360, 0, 0))

    def test_mouse_sends_touch(self):
        tmp = tempfile.mkdtemp()
        port = free_port()
        phone = FakePhone(tmp, port, touch=True).start()
        self.addCleanup(phone.stop)
        win = MirrorWindow("127.0.0.1", port, scale=1)
        win.show()
        self.addCleanup(win.close)
        self.assertTrue(pump_until(lambda: win.frame_size is not None), "no frames")
        self.assertTrue(pump_until(lambda: win.view.touch is not None), "touch not enabled")
        labels = [b.text() for b in win.keypad.buttons]
        self.assertIn("Vol +", labels)
        self.assertNotIn("2 abc", labels)
        win.view.resize(240, 320)            # the frame fills it: 1:1 pixels
        from PyQt5 import QtGui
        from PyQt5.QtCore import QPoint, Qt

        def mouse(kind, x, y, button=Qt.LeftButton, buttons=Qt.LeftButton):
            ev = QtGui.QMouseEvent(kind, QPoint(x, y), button, buttons, Qt.NoModifier)
            QtWidgets.QApplication.sendEvent(win.view, ev)

        win.view.MOVE_MS = 0
        mouse(QtCore.QEvent.MouseButtonPress, 10, 20)
        mouse(QtCore.QEvent.MouseMove, 30, 40, Qt.NoButton)
        mouse(QtCore.QEvent.MouseButtonRelease, 30, 40, Qt.LeftButton, Qt.NoButton)
        self.assertTrue(pump_until(lambda: len(phone.touches) >= 3), phone.touches)
        self.assertEqual(phone.touches, [("down", 10, 20), ("move", 30, 40), ("up", 30, 40)])

    def test_keypad_phone_has_no_mouse_touch(self):
        tmp = tempfile.mkdtemp()
        port = free_port()
        phone = FakePhone(tmp, port).start()
        self.addCleanup(phone.stop)
        win = MirrorWindow("127.0.0.1", port, scale=1)
        win.show()
        self.addCleanup(win.close)
        self.assertTrue(pump_until(lambda: win.frame_size is not None), "no frames")
        pump_until(lambda: False, 0.3)
        self.assertIsNone(win.view.touch)
        self.assertIn("2 abc", [b.text() for b in win.keypad.buttons])


class FormatTest(unittest.TestCase):
    """rgb565z by default, JPEG fallback for old phones, keyframes, recording,
    drag and drop."""

    def start(self, **kw):
        self.tmp = tempfile.mkdtemp()
        self.port = free_port()
        self.phone = FakePhone(self.tmp, self.port, **kw).start()
        self.addCleanup(self.phone.stop)

    def window(self, **kw):
        win = MirrorWindow("127.0.0.1", self.port, scale=1, **kw)
        win.show()
        self.addCleanup(win.close)
        return win

    def test_rgb565z_default(self):
        self.start()
        win = self.window()
        self.assertTrue(pump_until(lambda: win.client.frames >= 4), "no frames")
        self.assertTrue(pump_until(lambda: win.frame_size is not None))
        self.assertEqual(self.phone.stream_format, "rgb565z")
        self.assertEqual(win.client.format, "rgb565z")
        self.assertEqual(win.frame_size, (240, 320))
        self.assertIsNone(win.last_jpeg)
        self.assertEqual(win.client.delta_errors, 0)
        # The framebuffer matches what the phone drew (lossless).
        fb = win.client.fb
        self.assertTrue(fb.valid)
        self.assertEqual(fb.keyframes, 1)
        # Deltas are much smaller than the full 150 KB screen.
        self.assertLess(sorted(self.phone.delta_pieces)[len(self.phone.delta_pieces) // 2],
                        240 * 320 * 2 // 4)
        win.keyframe()
        self.assertTrue(pump_until(lambda: fb.keyframes >= 2), "no keyframe after request")
        self.assertEqual(self.phone.keyframe_requests, 1)
        d = tempfile.mkdtemp()
        os.environ["HOME"] = d
        path = win.screenshot()
        self.assertTrue(path.endswith(".png"), path)

    def test_jpeg_fallback_old_phone(self):
        self.start(formats=["jpeg"])
        win = self.window()
        self.assertTrue(pump_until(lambda: win.client.frames >= 3), "no frames")
        self.assertTrue(pump_until(lambda: win.frame_size is not None))
        self.assertEqual(self.phone.stream_format, "jpeg")
        self.assertEqual(win.client.format, "jpeg")
        self.assertIsNotNone(win.last_jpeg)

    def test_lost_sync_requests_keyframe(self):
        self.start()
        win = self.window()
        self.assertTrue(pump_until(lambda: win.client.frames >= 2))
        win.client.fb.valid = False          # as if a piece had been lost
        self.assertTrue(pump_until(lambda: win.client.fb.keyframes >= 2), "no resync")
        self.assertGreaterEqual(win.client.delta_errors, 1)
        n = win.client.frames
        self.assertTrue(pump_until(lambda: win.client.frames > n + 2))

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg")
    def test_record_mp4_vfr(self):
        self.start()
        out = os.path.join(tempfile.mkdtemp(), "rec.mp4")
        win = self.window(record=out)
        self.assertTrue(pump_until(lambda: win.client.frames >= 12), "no frames")
        client = win.client
        win.close()
        n = win.recorder.count
        self.assertGreaterEqual(n, 10)
        probe = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "v", "-show_entries",
             "frame=pts_time", "-of", "csv=p=0", out], capture_output=True, text=True)
        times = [float(t.strip(",")) for t in probe.stdout.split() if t.strip(",")]
        self.assertEqual(len(times), n)
        gaps = [b - a for a, b in zip(times, times[1:])]
        # ~15 fps from the fake phone: real gaps, not a fixed 25/30 fps grid
        self.assertTrue(all(g > 0 for g in gaps), gaps)
        self.assertGreater(times[-1], 0.3)
        self.assertGreaterEqual(client.frames, n)

    def test_record_without_ffmpeg(self):
        from symbiolink import mirror
        self.start()
        out = os.path.join(tempfile.mkdtemp(), "rec.mp4")
        real = mirror.shutil.which
        mirror.shutil.which = lambda name: None
        try:
            win = self.window(record=out)
        finally:
            mirror.shutil.which = real
        self.assertTrue(pump_until(lambda: win.client.frames >= 3))
        win.close()
        frames = os.path.splitext(out)[0] + "_frames"
        names = sorted(os.listdir(frames))
        self.assertIn("timestamps.txt", names)
        self.assertIn("000001.jpg", names)

    def test_drop_push_and_install(self):
        self.start()
        win = self.window()
        self.assertTrue(pump_until(lambda: win.client.frames >= 2))
        src = tempfile.mkdtemp()
        doc = os.path.join(src, "notes.txt")
        with open(doc, "wb") as fh:
            fh.write(b"x" * 70000)
        sis = os.path.join(src, "app.sis")
        with open(sis, "wb") as fh:
            fh.write(bytes.fromhex("7a1a2010") + b"\0" * 4 + bytes.fromhex("44040010") + b"\0" * 100)
        msgs = []
        win.drops.message.connect(lambda t, ms: msgs.append(t))
        win.drops.handle([doc, sis])
        self.assertTrue(pump_until(lambda: any("installed" in m or "failed" in m
                                                for m in msgs), 20), msgs)
        self.assertTrue(any("pushed to E:" in m for m in msgs), msgs)
        with open(os.path.join(self.tmp, "notes.txt"), "rb") as fh:
            self.assertEqual(len(fh.read()), 70000)
        self.assertIn("10000444", self.phone.installed)
        self.assertEqual(self.phone.install_log[-1][0], "10000444")
        # the stream kept going through it
        n = win.client.frames
        self.assertTrue(pump_until(lambda: win.client.frames > n))


if __name__ == "__main__":
    unittest.main(verbosity=2)

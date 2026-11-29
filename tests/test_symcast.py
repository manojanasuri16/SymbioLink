#!/usr/bin/env python3
"""Headless symcast test against the fake phone (needs PyQt5).

    QT_QPA_PLATFORM=offscreen python3 tests/test_symcast.py
Set SYMCAST_PREVIEW=/path.png to also save a window grab.
"""

import os
import socket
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


if __name__ == "__main__":
    unittest.main(verbosity=2)

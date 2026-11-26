#!/usr/bin/env python3
"""Offline tests: SB/1 framing plus the full symadb client path against a fake
phone. Runs with plain python3, no hardware and no third-party packages.

    python3 tests/test_proto.py
"""

import os
import socket
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "pc"))
sys.path.insert(0, HERE)

from symbridge import proto  # noqa: E402
from symbridge.device import Device, RemoteError, connect  # noqa: E402
from fake_phone import FakePhone  # noqa: E402


class Framing(unittest.TestCase):
    def test_roundtrip(self):
        a, b = socket.socketpair()
        try:
            a.sendall(proto.pack(proto.TYPE_REQ, 7, b'{"op":"hello"}'))
            frame = proto.read_frame(b)
            self.assertEqual(frame.ftype, proto.TYPE_REQ)
            self.assertEqual(frame.seq, 7)
            self.assertEqual(frame.json, {"op": "hello"})
        finally:
            a.close()
            b.close()

    def test_crc_is_checked(self):
        a, b = socket.socketpair()
        try:
            raw = bytearray(proto.pack(proto.TYPE_DATA, 1, b"payload"))
            raw[-1] ^= 0xFF
            a.sendall(bytes(raw))
            with self.assertRaises(proto.ProtocolError):
                proto.read_frame(b)
        finally:
            a.close()
            b.close()

    def test_bad_magic_is_rejected(self):
        a, b = socket.socketpair()
        try:
            a.sendall(b"XX" + proto.pack(proto.TYPE_REQ, 0, b"")[2:])
            with self.assertRaises(proto.ProtocolError):
                proto.read_frame(b)
        finally:
            a.close()
            b.close()

    def test_oversized_payload_is_refused(self):
        with self.assertRaises(proto.ProtocolError):
            proto.pack(proto.TYPE_DATA, 0, b"x" * (proto.MAX_PAYLOAD + 1))


class ClientAgainstFakePhone(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.phone = FakePhone(self.tmp.name)
        self.phone.start()
        self.dev = connect("127.0.0.1", self.phone.port)

    def tearDown(self):
        self.dev.close()
        self.phone.stop()
        self.tmp.cleanup()

    def test_hello_reports_device_and_caps(self):
        info = self.dev.hello_info
        self.assertEqual(info["proto"], 1)
        self.assertIn("model", info["device"])
        self.assertIn("screen", info["caps"])

    def test_caps_roundtrip(self):
        caps = self.dev.caps()["caps"]
        self.assertEqual(caps["screen"]["state"], "ok")
        self.assertEqual(caps["input"]["state"], "unsupported")

    def test_info_and_battery(self):
        info = self.dev.info()
        self.assertEqual(info["screen"]["width"], 240)
        self.assertEqual(self.dev.battery()["percent"], 77)

    def test_ls_lists_the_root(self):
        with open(os.path.join(self.tmp.name, "note.txt"), "wb") as fh:
            fh.write(b"hello")
        names = [e["name"] for e in self.dev.ls("C:\\")["entries"]]
        self.assertIn("note.txt", names)

    def test_push_then_pull_roundtrip(self):
        blob = bytes(range(256)) * 900  # ~225 KB, several DATA frames
        self.dev.write_file("C:\\Data\\big.bin", data=blob)
        on_disk = os.path.join(self.tmp.name, "Data", "big.bin")
        self.assertEqual(os.path.getsize(on_disk), len(blob))
        self.assertEqual(self.dev.read_file("C:\\Data\\big.bin"), blob)

    def test_screencap_transfers_jpeg_bytes(self):
        head, blob = self.dev.screencap()
        self.assertEqual(head["mime"], "image/jpeg")
        self.assertEqual(len(blob), head["size"])
        self.assertEqual(blob[:2], b"\xff\xd8")

    def test_unknown_op_is_a_remote_error(self):
        with self.assertRaises(RemoteError):
            self.dev.request("does.not.exist")


class SymadbCli(unittest.TestCase):
    """The real executable, run as a user would run it."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.phone = FakePhone(self.tmp.name)
        self.phone.start()
        self.out = tempfile.TemporaryDirectory()
        self.env = dict(os.environ, XDG_CONFIG_HOME=os.path.join(self.out.name, "cfg"))
        self.address = "127.0.0.1:%d" % self.phone.port

    def tearDown(self):
        self.phone.stop()
        self.tmp.cleanup()
        self.out.cleanup()

    def run_cli(self, *argv):
        import subprocess

        proc = subprocess.run(
            [sys.executable, os.path.join(ROOT, "pc", "symadb")] + list(argv),
            capture_output=True, text=True, env=self.env, timeout=60,
        )
        return proc.returncode, proc.stdout + proc.stderr

    def test_connect_and_shell_info(self):
        code, text = self.run_cli("connect", self.address)
        self.assertEqual(code, 0, text)
        self.assertIn("connected to", text)
        code, text = self.run_cli("shell", "info")
        self.assertEqual(code, 0, text)
        self.assertIn("Fake N79", text)

    def test_push_and_pull_through_the_cli(self):
        src = os.path.join(self.out.name, "upload.txt")
        with open(src, "w", encoding="utf-8") as fh:
            fh.write("hello from the CLI")
        code, text = self.run_cli("-s", self.address, "push", src, "C:\\Data\\upload.txt")
        self.assertEqual(code, 0, text)
        dst = os.path.join(self.out.name, "back.txt")
        code, text = self.run_cli("-s", self.address, "pull", "C:\\Data\\upload.txt", dst)
        self.assertEqual(code, 0, text)
        with open(dst, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "hello from the CLI")

    def test_screencap_writes_a_file(self):
        path = os.path.join(self.out.name, "shot.jpg")
        code, text = self.run_cli("-s", self.address, "screencap", path)
        self.assertEqual(code, 0, text)
        self.assertGreater(os.path.getsize(path), 100)


if __name__ == "__main__":
    unittest.main(verbosity=2)

#!/usr/bin/env python3
"""Offline tests: SL/1 framing plus the full symdb client path against a fake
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
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, HERE)

from symbiolink import proto  # noqa: E402
from symbiolink.device import Device, RemoteError, connect  # noqa: E402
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
        self.assertEqual(caps["input"]["state"], "ok")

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


class PtyPhone:
    """FakePhone logic on the master side of a pty, standing in for the
    phone's USB CDC-ACM port + symbiolink_usb.exe relay. The client opens the slave
    side with SerialTransport, exactly like /dev/ttyACM0."""

    def __init__(self, root):
        import threading

        self.phone = FakePhone(root)
        self.master, self.slave = os.openpty()
        self.path = os.ttyname(self.slave)
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    # socket-alike over the master fd for FakePhone.handle()
    def recv(self, n):
        try:
            return os.read(self.master, n)
        except OSError:
            return b""

    def sendall(self, data):
        view = memoryview(data)
        while len(view):
            view = view[os.write(self.master, view):]

    def _serve(self):
        try:
            self.phone.handle(self)
        except Exception:
            pass

    def stop(self):
        for fd in (self.master, self.slave):
            try:
                os.close(fd)
            except OSError:
                pass


class ClientOverUsbPty(ClientAgainstFakePhone):
    """Every client test again, over the serial transport."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.pty = PtyPhone(self.tmp.name)
        self.phone = self.pty.phone
        self.dev = connect("usb:" + self.pty.path, 0)

    def tearDown(self):
        self.dev.close()
        self.pty.stop()
        self.tmp.cleanup()

    def test_transport_is_serial(self):
        from symbiolink.transport import SerialTransport

        self.assertIsInstance(self.dev.transport, SerialTransport)
        self.assertIs(self.dev.transport.sock, self.dev.transport)

    def test_shutdown_wakes_a_blocked_reader(self):
        t = self.dev.transport
        t.settimeout(None)
        t.shutdown()
        self.assertEqual(t.recv(10), b"")


class SerialTransportErrors(unittest.TestCase):
    def test_permission_denied_explains_the_group(self):
        from symbiolink.transport import SerialTransport

        if os.geteuid() == 0:
            self.skipTest("root can open anything")
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "ttyACM9")
            open(path, "wb").close()
            os.chmod(path, 0)
            with self.assertRaises(PermissionError) as ctx:
                SerialTransport(path).open()
            self.assertIn("usermod -aG uucp", str(ctx.exception))

    def test_probe_skips_a_silent_port(self):
        from symbiolink.device import connect_usb

        silent_m, silent_s = os.openpty()
        tmp = tempfile.TemporaryDirectory()
        good = PtyPhone(tmp.name)
        try:
            import symbiolink.device as devmod

            orig = devmod.find_usb_ports
            devmod.find_usb_ports = lambda: [os.ttyname(silent_s), good.path]
            try:
                dev = connect_usb(None, probe_timeout=0.5)
            finally:
                devmod.find_usb_ports = orig
            self.assertEqual(dev.transport.path, good.path)
            self.assertIn("model", dev.hello_info["device"])
            dev.close()
        finally:
            good.stop()
            os.close(silent_m)
            os.close(silent_s)
            tmp.cleanup()

    def test_vendor_filter_ignores_non_nokia(self):
        from symbiolink import transport

        orig = transport._usb_vendor
        orig_glob = transport.glob.glob
        transport._usb_vendor = lambda name: {"ttyACM0": "1d6b", "ttyACM1": "0421"}.get(name)
        transport.glob.glob = lambda pat: ["/dev/ttyACM0", "/dev/ttyACM1"]
        try:
            self.assertEqual(transport.find_usb_ports(), ["/dev/ttyACM1"])
        finally:
            transport._usb_vendor = orig
            transport.glob.glob = orig_glob


class SymdbCli(unittest.TestCase):
    """The real executable, run as a user would run it."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.phone = FakePhone(self.tmp.name)
        self.phone.start()
        self.out = tempfile.TemporaryDirectory()
        self.env = dict(os.environ, XDG_CONFIG_HOME=os.path.join(self.out.name, "cfg"))
        src = os.path.join(ROOT, "src")
        self.env["PYTHONPATH"] = src + os.pathsep + self.env.get("PYTHONPATH", "")
        self.address = "127.0.0.1:%d" % self.phone.port

    def tearDown(self):
        self.phone.stop()
        self.tmp.cleanup()
        self.out.cleanup()

    def run_cli(self, *argv):
        import subprocess

        proc = subprocess.run(
            [sys.executable, "-m", "symbiolink.cli"] + list(argv),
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

    def test_input_key_and_text(self):
        code, text = self.run_cli("-s", self.address, "input", "key", "menu", "select")
        self.assertEqual(code, 0, text)
        code, text = self.run_cli("-s", self.address, "input", "text", "hello", "N79")
        self.assertEqual(code, 0, text)
        self.assertEqual(self.phone.keys, [("menu", "press"), ("select", "press")])
        self.assertEqual(self.phone.texts, ["hello N79"])

    def test_shell_mkdir_and_rm(self):
        code, text = self.run_cli("-s", self.address, "shell", "mkdir", "C:\\Data\\newdir")
        self.assertEqual(code, 0, text)
        code, text = self.run_cli("-s", self.address, "shell", "ls", "C:\\Data\\")
        self.assertIn("newdir", text)
        code, text = self.run_cli("-s", self.address, "shell", "rm", "C:\\Data\\newdir")
        self.assertEqual(code, 0, text)
        code, text = self.run_cli("-s", self.address, "shell", "ls", "C:\\Data\\")
        self.assertNotIn("newdir", text)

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


    def test_connect_usb_is_remembered(self):
        pty = PtyPhone(self.tmp.name)
        try:
            code, text = self.run_cli("connect", "--usb", pty.path)
            self.assertEqual(code, 0, text)
            self.assertIn("connected to USB " + pty.path, text)
            with open(os.path.join(self.out.name, "cfg", "symbiolink", "state.json")) as fh:
                self.assertIn("usb:" + pty.path, fh.read())
            code, text = self.run_cli("shell", "info")
            self.assertEqual(code, 0, text)
            self.assertIn("240", text)
        finally:
            pty.stop()

    def test_version(self):
        from symbiolink import __version__
        code, text = self.run_cli("--version")
        self.assertEqual(code, 0, text)
        self.assertIn(__version__, text)

    def test_sis_path_points_at_the_bundled_installer(self):
        code, text = self.run_cli("sis-path")
        self.assertEqual(code, 0, text)
        path = text.strip()
        self.assertTrue(path.endswith("SymbioLink.sis"), path)
        self.assertTrue(os.path.isfile(path), path)

    def test_setup_udev_prints_rule_and_commands(self):
        code, text = self.run_cli("setup-udev")
        self.assertEqual(code, 0, text)
        self.assertIn("udevadm control --reload", text)
        self.assertIn("/etc/udev/rules.d/70-symbiolink.rules", text)

    def test_install_app_pushes_the_sis(self):
        code, text = self.run_cli("-s", self.address, "install-app")
        self.assertEqual(code, 0, text)
        self.assertIn("SymbioLink.sis on the phone to install", text)
        from symbiolink.cli import sis_path
        dev = connect("127.0.0.1", self.phone.port)
        try:
            blob = dev.read_file("C:\\Data\\SymbioLink.sis")
        finally:
            dev.close()
        with open(sis_path(), "rb") as fh:
            self.assertEqual(blob, fh.read())


if __name__ == "__main__":
    unittest.main(verbosity=2)

#!/usr/bin/env python3
"""symdb feature commands (notify, sms, contacts, shell py, camera, audio,
backup/restore, logcat of all logs) against the fake phone."""

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, HERE)

from symbiolink import events  # noqa: E402
from symbiolink.device import connect  # noqa: E402
from fake_phone import FakePhone, TINY_JPEG  # noqa: E402


class FeatureCli(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.phone = FakePhone(self.tmp.name, port=0)
        self.phone.start()
        self.port = self.phone.sock.getsockname()[1]
        self.out = tempfile.TemporaryDirectory()
        self.env = dict(os.environ, XDG_CONFIG_HOME=os.path.join(self.out.name, "cfg"))
        self.env["PYTHONPATH"] = os.path.join(ROOT, "src") + os.pathsep + self.env.get("PYTHONPATH", "")
        self.address = "127.0.0.1:%d" % self.port

    def tearDown(self):
        self.phone.stop()
        self.tmp.cleanup()
        self.out.cleanup()

    def cli(self, *argv, stdin=None):
        proc = subprocess.run([sys.executable, "-m", "symbiolink.cli", "-s", self.address]
                              + list(argv), capture_output=True, text=True, env=self.env,
                              timeout=60, input=stdin)
        return proc.returncode, proc.stdout, proc.stderr

    def p(self, name):
        return os.path.join(self.out.name, name)

    def test_events_listen_yields_pending_and_pushed(self):
        self.phone.push_event({"type": "missed_call", "number": "+1"})
        dev = connect("127.0.0.1", self.port)
        try:
            it = events.listen(dev)
            self.assertEqual(next(it)["type"], "missed_call")
            threading.Timer(0.2, self.phone.push_event,
                            [{"type": "sms", "from": "+2", "text": "hi"}]).start()
            ev = next(it)
            self.assertEqual(events.describe(ev), ("SMS from +2", "hi"))
        finally:
            dev.close()

    def test_events_poll(self):
        self.phone.push_event({"type": "sms", "from": "+3", "text": "x"})
        dev = connect("127.0.0.1", self.port)
        try:
            self.assertEqual(events.poll(dev)[0]["from"], "+3")
            self.assertEqual(events.poll(dev), [])
        finally:
            dev.close()

    def test_sms_list_and_guarded_send(self):
        code, out, err = self.cli("sms", "list")
        self.assertEqual(code, 0, err)
        self.assertIn("+100", out)
        self.assertIn("hello", out)
        code, out, err = self.cli("sms", "send", "+123", "hi", "there")
        self.assertEqual(code, 1)
        self.assertIn("--yes", err)
        self.assertFalse(getattr(self.phone, "sms_sent", []))
        code, out, err = self.cli("sms", "send", "+123", "hi", "there", "--yes")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.phone.sms_sent, [("+123", "hi there")])

    def test_contacts_export_list_import(self):
        code, out, err = self.cli("contacts", "list")
        self.assertIn("Ann Doe", out)
        vcf = self.p("c.vcf")
        code, out, err = self.cli("contacts", "export", vcf)
        self.assertEqual(code, 0, err)
        with open(vcf, "rb") as fh:
            self.assertIn(b"BEGIN:VCARD", fh.read())
        code, out, err = self.cli("contacts", "import", vcf)
        self.assertEqual(code, 0, err)
        self.assertEqual(len(self.phone.vcf_imported), 1)

    def test_shell_py(self):
        code, out, err = self.cli("shell", "py", "-c", "6*7")
        self.assertEqual(code, 0, err)
        self.assertEqual(out.strip(), "42")
        code, out, err = self.cli("shell", "py", stdin="x = 2\nprint(x + 1)\nx\n")
        self.assertEqual(code, 0, err)
        self.assertIn("3", out)
        self.assertIn("2", out)
        code, out, err = self.cli("shell", "py", "-c", "1/0")
        self.assertEqual(code, 1)
        self.assertIn("ZeroDivisionError", err)

    def test_clip_get_set(self):
        code, out, err = self.cli("clip", "set", "hello", "phone")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.phone.clipboard, "hello phone")
        code, out, err = self.cli("clip", "get")
        self.assertEqual(code, 0, err)
        self.assertEqual(out, "hello phone")
        code, out, err = self.cli("clip", "set", "-", stdin="line1\nline2 é\n")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.phone.clipboard, "line1\nline2 é\n")
        code, out, err = self.cli("clip", "set", "-", stdin="one line\n")
        self.assertEqual(self.phone.clipboard, "one line")
        code, out, err = self.cli("clip", "get", "--json")
        self.assertEqual(json.loads(out)["text"], "one line")
        code, out, err = self.cli("clip", "set")
        self.assertNotEqual(code, 0)

    def test_daemon_status_app_off_on(self):
        code, out, err = self.cli("daemon", "status")
        self.assertEqual(code, 0, err)
        self.assertIn("SymbioLink app", out)
        code, out, err = self.cli("daemon", "app")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.phone.app_py_calls, 0)      # the app answers: nothing to do
        self.phone.server = "symbiolinkd 0.6.0"
        code, out, err = self.cli("daemon", "status")
        self.assertIn("background server", out)
        code, out, err = self.cli("daemon", "app")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.phone.app_py_calls, 1)
        self.assertIn("reconnect", err)
        code, out, err = self.cli("daemon", "off")
        self.assertEqual(code, 0, err)
        code, out, err = self.cli("daemon", "on")
        self.assertEqual(code, 0, err)
        code, out, err = self.cli("daemon", "boot-app", "on")
        self.assertEqual(code, 0, err)
        code, out, err = self.cli("daemon", "boot-app")
        self.assertNotEqual(code, 0)

    def test_is_daemon(self):
        from symbiolink import featurecli
        self.assertTrue(featurecli.is_daemon({"server": "symbiolinkd 0.6.0"}))
        self.assertTrue(featurecli.is_daemon({"daemon": True}))
        self.assertFalse(featurecli.is_daemon({"server": "symbiolink 0.6.0"}))
        self.assertFalse(featurecli.is_daemon(None))

    def test_camera_and_audio(self):
        code, out, err = self.cli("camera", "snap", self.p("a.jpg"), "--size", "320x240")
        self.assertEqual(code, 0, err)
        with open(self.p("a.jpg"), "rb") as fh:
            self.assertEqual(fh.read(), TINY_JPEG)
        code, out, err = self.cli("audio", "record", self.p("r.wav"), "--seconds", "0.1")
        self.assertEqual(code, 0, err)
        with open(self.p("r.wav"), "rb") as fh:
            self.assertTrue(fh.read().startswith(b"RIFF"))

    def test_backup_and_restore(self):
        data = os.path.join(self.tmp.name, "Data", "sub")
        os.makedirs(data)
        with open(os.path.join(data, "a.txt"), "wb") as fh:
            fh.write(b"A" * 300000)   # big: pulled in log.read chunks
        with open(os.path.join(self.tmp.name, "Data", "b.txt"), "wb") as fh:
            fh.write(b"bee")
        bdir = self.p("bk")
        code, out, err = self.cli("backup", bdir)
        self.assertEqual(code, 0, err)
        self.assertIn("backed up 2 files", out)
        with open(os.path.join(bdir, "files", "C", "Data", "sub", "a.txt"), "rb") as fh:
            self.assertEqual(len(fh.read()), 300000)
        with open(os.path.join(bdir, "sms.json"), encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["inbox"][0]["text"], "hello")
        self.assertTrue(os.path.isfile(os.path.join(bdir, "contacts.vcf")))
        os.remove(os.path.join(data, "a.txt"))
        code, out, err = self.cli("restore", bdir)
        self.assertEqual(code, 0, err)
        self.assertIn("restored 2 files", out)
        self.assertIn("sms: not restored", out)
        self.assertEqual(os.path.getsize(os.path.join(data, "a.txt")), 300000)

    def test_logcat_without_path_shows_all_logs(self):
        os.makedirs(os.path.join(self.tmp.name, "Data"), exist_ok=True)
        with open(os.path.join(self.tmp.name, "Data", "app_log.txt"), "w") as fh:
            fh.write("app line\n")
        with open(os.path.join(self.tmp.name, "symbiolink_crash_log.txt"), "w") as fh:
            fh.write("Traceback boom\n")
        code, out, err = self.cli("logcat")
        self.assertEqual(code, 0, err)
        self.assertIn("[app_log.txt] app line", out)
        self.assertIn("[symbiolink_crash_log.txt] Traceback boom", out)


if __name__ == "__main__":
    unittest.main()

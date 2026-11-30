#!/usr/bin/env python3
"""symbiolinkd's JSON reader/writer (phone/native/symbiolinkd/src/sljson.cpp)
compiled for the PC against tests/native/shim/e32base.h and checked with the
json module: what the daemon writes must parse on the PC, and what the PC
sends must parse in the daemon. Skipped without g++."""

import json
import os
import shutil
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SRC = os.path.join(ROOT, "phone", "native", "symbiolinkd", "src")


@unittest.skipUnless(shutil.which("g++"), "g++ not installed")
class DaemonJson(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.exe = os.path.join(cls.tmp.name, "json_driver")
        subprocess.run(["g++", "-std=c++11", "-I", os.path.join(HERE, "native", "shim"),
                        "-I", SRC, os.path.join(HERE, "native", "json_driver.cpp"),
                        os.path.join(SRC, "sljson.cpp"), "-o", cls.exe], check=True)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def run_driver(self, *args, stdin=""):
        return subprocess.run([self.exe] + list(args), input=stdin.encode("utf-8"),
                              capture_output=True, check=True).stdout.decode("utf-8")

    def test_writer_output_is_json(self):
        obj = json.loads(self.run_driver("sample"))
        self.assertEqual(obj["text"], "h\u00e9l\u20ac\n\"\\\x01\U0001F600")
        self.assertEqual(obj["big"], 4294967296)
        self.assertEqual(obj["arr"], ["a", 1, None, {"k": "v"}, []])
        self.assertEqual(obj["nested"], {"x": {"f": False}, "y": "C:\\Data"})
        self.assertEqual(obj["empty_obj"], {})

    def test_requests_round_trip(self):
        reqs = [
            {"op": "hello", "args": {"client": "symdb", "proto": 1, "hello": 2,
                                     "pc_id": "0123456789abcdef"}},
            {"op": "fs.write", "args": {"path": "E:\\Data\\caf\u00e9 \u4e2d.txt", "size": 70000}},
            {"op": "input.text", "args": {"text": "a\"b\\c\nd\t\u20ac\U0001F600"}},
            {"op": "screen.stream", "args": {"quality": 50, "interval_ms": 0,
                                             "format": "rgb565z", "force": True}},
            {"op": "x", "args": {"list": [1, -2, [], {}, None, False, 3.5e2]}},
            {"op": "caps"},
        ]
        lines = "\n".join(json.dumps(r, ensure_ascii=a) for r in reqs for a in (True, False))
        out = self.run_driver("roundtrip", stdin=lines + "\n").splitlines()
        objs = [l for l in out if not l.startswith("#")]
        self.assertEqual(len(objs), 2 * len(reqs))
        for i, line in enumerate(objs):
            want = reqs[i // 2]
            if want["op"] == "x":
                want = {"op": "x", "args": {"list": [1, -2, [], {}, None, False, 350]}}
            self.assertEqual(json.loads(line), want)
        ints = [l for l in out if l.startswith("#int")]
        self.assertIn("#int size=70000 quality=-1 missing=77 bool_force=0", ints)
        self.assertIn("#int size=-1 quality=50 missing=77 bool_force=1", ints)

    def test_bad_input_is_rejected(self):
        bad = ['{"op": "a"', '{"op": }', '[1,]', '{"a" 1}', '"\\u12"', '{} x', '']
        out = self.run_driver("roundtrip", stdin="\n".join(bad) + "\n").splitlines()
        self.assertEqual(out, ["PARSE-ERROR"] * len(bad))


if __name__ == "__main__":
    unittest.main()

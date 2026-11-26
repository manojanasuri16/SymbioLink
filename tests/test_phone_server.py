#!/usr/bin/env python2
# Tests for the device-side Python (Python 2.2 syntax, run here on Python 2.7):
# framing, mini JSON and the command handlers with a fake platform.
#
#   ..\..\retrosend\tools\mamba\py27\bin\python2 tests/test_phone_server.py
#
# The handlers talk to a platform object, so the whole command layer can be
# exercised without PyS60 or a phone.

import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, 'phone', 'server'))

import minijson  # noqa: E402
import proto  # noqa: E402
import handlers  # noqa: E402


class FakeImage(object):
    data = '\xff\xd8fake-jpeg-bytes\xff\xd9'

    def save(self, path):
        fh = open(path, 'wb')
        fh.write(self.data)
        fh.close()


class FakePlatform(object):
    def __init__(self, tmp):
        self.tmp = tmp

    def info(self):
        return {'model': 'Nokia N79', 'platform': 'fake',
                'screen': {'width': 240, 'height': 320, 'touch': False}}

    def battery(self):
        return {'percent': 55, 'charging': False}

    def battery_capability(self):
        return {'state': 'ok', 'detail': 'fake'}

    def screen_capability(self):
        return {'state': 'ok', 'detail': 'fake'}

    def screen_image(self):
        return FakeImage(), 240, 320

    def screen_source(self):
        return 'fake'

    def temp_path(self, name):
        return os.path.join(self.tmp, name)

    def extra_capabilities(self):
        return {}


class MiniJson(unittest.TestCase):
    def test_everything_roundtrips(self):
        value = {'ok': True, 'n': 7, 'f': 1.5, 'none': None,
                 'list': [1, 'two', False], 'nested': {'a': ['b']}}
        self.assertEqual(minijson.loads(minijson.dumps(value)), value)

    def test_output_is_ascii(self):
        text = minijson.dumps({'path': u'C:\\Data\\caf\xe9.txt'})
        self.assertEqual(text, '{"path":"C:\\\\Data\\\\caf\\u00e9.txt"}')

    def test_broken_json_is_rejected(self):
        self.assertRaises(minijson.JSONError, minijson.loads, '{"a":')


class Framing(unittest.TestCase):
    def test_frame_roundtrip(self):
        blob = proto.pack(proto.TYPE_REQ, 42, '{"op":"hello"}')
        frames = proto.Parser().feed(blob)
        self.assertEqual(len(frames), 1)
        self.assertEqual(frames[0].seq, 42)
        self.assertEqual(frames[0].payload, '{"op":"hello"}')

    def test_two_frames_in_one_read(self):
        data = proto.pack(proto.TYPE_REQ, 1, 'a') + proto.pack(proto.TYPE_DATA, 2, 'bb')
        frames = proto.Parser().feed(data)
        self.assertEqual(len(frames), 2)
        self.assertEqual(frames[1].payload, 'bb')

    def test_byte_at_a_time(self):
        data = proto.pack(proto.TYPE_REQ, 9, '{"op":"info"}')
        parser = proto.Parser()
        seen = []
        for i in range(len(data)):
            seen.extend(parser.feed(data[i]))
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0].payload, '{"op":"info"}')

    def test_corrupt_payload_is_rejected(self):
        blob = proto.pack(proto.TYPE_REQ, 1, 'payload')
        blob = blob[:-1] + chr(ord(blob[-1]) ^ 0xFF)
        self.assertRaises(ValueError, proto.Parser().feed, blob)

    def test_payload_too_large_is_rejected(self):
        self.assertRaises(ValueError, proto.pack, proto.TYPE_DATA, 0,
                          'x' * (proto.MAX_PAYLOAD + 1))


class HandlersTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.h = handlers.Handlers(FakePlatform(self.tmp), 'test 0.1')

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_hello_and_caps(self):
        result, payload = self.h.dispatch('hello', {})
        self.assertEqual(result['proto'], 1)
        self.assertEqual(result['device']['model'], 'Nokia N79')
        self.assertIsNone(payload)
        self.assertEqual(result['caps']['input']['state'], 'blocked')

    def test_unknown_op(self):
        self.assertRaises(handlers.Unsupported, self.h.dispatch, 'rm.rf', {})

    def test_fs_write_read_and_list(self):
        path = os.path.join(self.tmp, 'notes.txt')
        self.h.dispatch('fs.write', {'path': path, 'size': 5})
        self.h.fs_write_chunk('hello')
        result, _ = self.h.dispatch('fs.write.end', {'path': path, 'size': 5})
        self.assertEqual(result['size'], 5)

        result, data = self.h.dispatch('fs.read', {'path': path})
        self.assertEqual(data, 'hello')

        result, _ = self.h.dispatch('fs.list', {'path': self.tmp})
        names = [e['name'] for e in result['entries']]
        self.assertEqual(names, ['notes.txt'])

    def test_write_size_mismatch_is_reported(self):
        path = os.path.join(self.tmp, 'short.bin')
        self.h.dispatch('fs.write', {'path': path, 'size': 10})
        self.h.fs_write_chunk('abc')
        self.assertRaises(handlers.Unsupported, self.h.dispatch,
                          'fs.write.end', {'path': path, 'size': 10})

    def test_screen_capture_returns_jpeg_bytes(self):
        result, data = self.h.dispatch('screen.capture', {})
        self.assertEqual(result['mime'], 'image/jpeg')
        self.assertEqual(result['width'], 240)
        self.assertEqual(len(data), result['size'])
        self.assertEqual(data[:2], '\xff\xd8')

    def test_mkdir_and_rm(self):
        folder = os.path.join(self.tmp, 'Data', 'Sub')
        self.h.dispatch('fs.mkdir', {'path': folder})
        self.assertTrue(os.path.isdir(folder))
        self.h.dispatch('fs.rm', {'path': folder})
        self.assertFalse(os.path.exists(folder))


if __name__ == '__main__':
    unittest.main()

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
sys.path.insert(0, os.path.join(ROOT, 'phone', 'devices'))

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

    keys = []
    chars = []
    jpeg_size = 1000

    def screen_jpeg(self, quality):
        self.last_quality = quality
        size = self.jpeg_size
        if quality < 50:
            size = size / 4
        return '\xff\xd8' + 'x' * size + '\xff\xd9', 240, 320

    def input_capability(self):
        return {'state': 'ok', 'detail': 'fake'}

    def inject_key(self, scan, action):
        self.keys.append((scan, action))

    # 0.5.0: packages, apps, processes (tuples as _symbiolink returns them)
    install_rc = 0
    installs = []
    uninstalls = []
    killed = []
    started = []

    def native_capability(self, func, cap, what):
        return {'state': 'ok', 'detail': what}

    def install(self, path, drive, overwrite=1):
        self.installs.append((path, drive, overwrite))
        return self.install_rc

    def uninstall(self, uidhex):
        self.uninstalls.append(uidhex)
        return 0

    def apps(self):
        return [('e7a3d601', u'SymbioLink', u'C:\\sys\\bin\\SymbioLink_0xe7a3d601.exe'),
                ('10005a22', u'Calculator', u'Z:\\sys\\bin\\calcsoft.exe'),
                ('10005901', u'Clock', u'Z:\\sys\\bin\\clock.exe'),
                ('10005902', u'Clock world', u'Z:\\sys\\bin\\clockw.exe')]

    def start_app(self, uidhex):
        self.started.append(uidhex)
        return 0

    def procs(self):
        return [(u'ekern.exe[100041af]0001', '100041af', 400, 3, 0),
                (u'SysAp.exe[100058f3]0001', '100058f3', 300, 3, 0),
                (u'SymbioLink_0xe7a3d601[e7a3d601]0001', 'e7a3d601', 350, 3, 1),
                (u'symbiolink_usb.exe[e7a3d5f8]0001', 'e7a3d5f8', 350, 3, 0),
                (u'calcsoft.exe[10005a22]0001', '10005a22', 350, 3, 0),
                (u'dead.exe[10005a99]0001', '10005a99', 350, 0, 0)]

    def kill_proc(self, fullname):
        self.killed.append(fullname)
        return 0

    # 0.5.1: self-update through symbiolink_updater.exe
    updater_missing = 0
    uptime = 45

    def start_updater(self, path, drive, uidhex):
        if self.updater_missing:
            raise OSError('KErrNotFound')
        self.updater_starts.append((path, drive, uidhex))

    def uptime_s(self):
        return self.uptime

    def send_char(self, code):
        self.chars.append(code)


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


class Crc(unittest.TestCase):
    """The pure-Python CRC32 must agree with the reference implementation.

    Without this the two sides can drift apart silently: the framing tests on
    each side would still pass while the phone rejected every PC frame.
    """

    def test_matches_binascii(self):
        import binascii
        import random
        cases = ['', 'a', '{"op":"hello"}',
                 '{"op":"hello","args":{"client":"symdb","proto":1}}']
        rand = random.Random(1234)
        for length in range(0, 200):
            cases.append(''.join(chr(rand.randint(0, 255)) for _ in range(length)))
        for text in cases:
            self.assertEqual(proto.crc32(text) & 0xFFFFFFFF,
                             binascii.crc32(text) & 0xFFFFFFFF,
                             'crc32 differs for %r' % text[:24])

    def test_pair_matches_binascii(self):
        import binascii
        for text in ['', 'a', '{"op":"hello"}',
                     '{"op":"hello","args":{"client":"symdb","proto":1}}']:
            ref = binascii.crc32(text) & 0xFFFFFFFF
            self.assertEqual(proto.crc32_pair(text), ((ref >> 16) & 0xFFFF, ref & 0xFFFF))

    def test_immune_to_signed_32bit_wrap(self):
        """The phone's PyS60 wraps ints to signed 32 bits.

        Re-run the table and the update loop with every intermediate folded
        through that wrapping and require the same answer, which is what the
        half-register implementation is for: the N79 rejected valid frames
        until the CRC stopped using 32-bit intermediaries.
        """
        import random

        def s32(value):
            value &= 0xFFFFFFFF
            return value - 0x100000000 if value & 0x80000000 else value

        hi_rows, lo_rows = [], []
        for i in range(256):
            hi, lo = 0, i
            for _ in range(8):
                low_bit = s32(lo) & 1
                carry = s32((s32(hi) & 1) << 15)
                hi = s32(hi) >> 1
                lo = s32(carry | (s32(lo) >> 1))
                if low_bit:
                    hi = s32(0xEDB8 ^ hi)
                    lo = s32(0x8320 ^ lo)
            hi_rows.append(hi)
            lo_rows.append(lo)

        rand = random.Random(99)
        for length in [0, 1, 14, 51, 137, 300]:
            text = ''.join(chr(rand.randint(0, 255)) for _ in range(length))
            hi, lo = 0xFFFF, 0xFFFF
            for ch in text:
                k = s32(lo ^ ord(ch)) & 0xFF
                hi, lo = (s32((s32(hi) >> 8) ^ hi_rows[k]),
                          s32((((s32(hi) & 0xFF) << 8) | (s32(lo) >> 8)) ^ lo_rows[k]))
            self.assertEqual((s32(hi ^ 0xFFFF), s32(lo ^ 0xFFFF)),
                             proto.crc32_pair(text))

    def test_known_value(self):
        self.assertEqual(proto.crc32('{"op":"hello"}') & 0xFFFFFFFF, 0x4f11dbf1)
        self.assertEqual(proto.crc32('{"op":"hello","args":{"client":"symdb","proto":1}}')
                         & 0xFFFFFFFF, 0x9674022f)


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
        self.assertEqual(result['caps']['input']['state'], 'ok')
        self.assertTrue('select' in result['caps']['input']['keys'])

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

    def test_screen_frame(self):
        result, data = self.h.dispatch('screen.frame', {'quality': 60})
        self.assertEqual(result['quality'], 60)
        self.assertEqual(len(data), result['size'])
        self.assertEqual(data[:2], '\xff\xd8')

    def test_screen_frame_shrinks_to_fit(self):
        self.h.platform.jpeg_size = 70000
        result, data = self.h.dispatch('screen.frame', {'quality': 80})
        self.assertTrue(len(data) <= 65536)
        self.assertTrue(result['quality'] < 50)

    def test_screen_stream_settings(self):
        result, data = self.h.dispatch('screen.stream', {'interval_ms': 100})
        self.assertEqual(result['interval_ms'], 100)
        self.assertEqual(result['quality'], handlers.DEFAULT_QUALITY)
        self.assertEqual(data, None)

    def test_screen_stream_format(self):
        # no screen_formats on the platform (old .pyd): always jpeg
        result, _ = self.h.dispatch('screen.stream', {'format': 'rgb565z'})
        self.assertEqual(result['format'], 'jpeg')
        self.assertEqual(result['mime'], 'image/jpeg')
        self.h.platform.screen_formats = lambda: ['rgb565z', 'jpeg']
        result, _ = self.h.dispatch('screen.stream', {'format': 'rgb565z'})
        self.assertEqual(result['format'], 'rgb565z')
        result, _ = self.h.dispatch('screen.stream', {})
        self.assertEqual(result['format'], 'jpeg')
        result, _ = self.h.dispatch('screen.stream', {'format': 'h264'})
        self.assertEqual(result['format'], 'jpeg')
        calls = []
        self.h.platform.screen_delta = lambda full: calls.append(full) or ['Z...']
        self.assertEqual(self.h.encode_delta(1), ['Z...'])
        self.assertEqual(calls, [1])
        freed = []
        self.h.platform.delta_free = lambda: freed.append(1)
        self.h.stream_stopped()
        self.assertEqual(freed, [1])

    def test_input_key(self):
        self.h.platform.keys = []
        result, _ = self.h.dispatch('input.key', {'key': 'Select'})
        self.assertEqual(result['scan'], 0xA7)
        self.h.dispatch('input.key', {'key': '5', 'action': 'down'})
        self.assertEqual(self.h.platform.keys, [(0xA7, 0), (0x35, 1)])
        self.assertRaises(handlers.Unsupported, self.h.dispatch,
                          'input.key', {'key': 'nope'})

    def test_touch_unsupported_without_touch_platform(self):
        caps = self.h.dispatch('caps', {})[0]['caps']
        self.assertEqual(caps['input']['touch'], False)
        self.assertRaises(handlers.Unsupported, self.h.dispatch,
                          'input.tap', {'x': 1, 'y': 2})

    def test_touch_ops(self):
        events = []
        p = self.h.platform
        p.touch_capability = lambda: {'state': 'ok', 'detail': 'fake'}
        p.inject_pointer = lambda x, y, a: events.append((x, y, a))
        try:
            caps = self.h.dispatch('caps', {})[0]['caps']
            self.assertEqual(caps['input']['touch'], True)
            self.h.dispatch('input.tap', {'x': 10, 'y': 600})
            self.assertEqual(events, [(10, 600, 0), (10, 600, 2)])
            del events[:]
            self.h.dispatch('input.touch', {'action': 'move', 'x': '5', 'y': 6})
            self.assertEqual(events, [(5, 6, 1)])
            del events[:]
            res = self.h.dispatch('input.swipe', {'x1': 0, 'y1': 0, 'x2': 100,
                                                  'y2': 50, 'duration_ms': 40})[0]
            self.assertEqual(res['duration_ms'], 40)
            self.assertEqual(events[0], (0, 0, 0))
            self.assertEqual(events[-1], (100, 50, 2))
            self.assertEqual(events[-2], (100, 50, 1))
            del events[:]
            # long press: same point, no moves
            self.h.dispatch('input.swipe', {'x1': 7, 'y1': 8, 'x2': 7, 'y2': 8,
                                            'duration_ms': 20})
            self.assertEqual(events, [(7, 8, 0), (7, 8, 2)])
            self.assertRaises(handlers.Unsupported, self.h.dispatch,
                              'input.touch', {'action': 'press', 'x': 1, 'y': 1})
            self.assertRaises(handlers.Unsupported, self.h.dispatch,
                              'input.tap', {'x': 'a', 'y': 1})
        finally:
            del p.touch_capability
            del p.inject_pointer

    def test_key_names_follow_device_profile(self):
        import n808
        self.h.platform.device = n808.DEVICE
        try:
            names = self.h.dispatch('caps', {})[0]['caps']['input']['keys']
            self.assertEqual(names, ['call', 'camera', 'end', 'focus', 'menu',
                                     'voldown', 'volup'])
            # every key still works
            self.h.platform.keys = []
            self.h.dispatch('input.key', {'key': 'volup'})
            self.assertEqual(self.h.platform.keys, [(0xA2, 0)])
        finally:
            del self.h.platform.device
        self.assertTrue(n808.matches('Nokia 808 PureView'))
        self.assertTrue(n808.matches('Nokia RM-807'))
        self.assertFalse(n808.matches('Nokia N79'))

    def test_screen_capture_too_big_is_reencoded(self):
        old = FakeImage.data
        FakeImage.data = 'x' * (handlers.FRAME_LIMIT + 1)
        try:
            head, data = self.h.dispatch('screen.capture', {})
            self.assertTrue(len(data) <= handlers.FRAME_LIMIT)
        finally:
            FakeImage.data = old

    def test_input_text(self):
        self.h.platform.chars = []
        result, _ = self.h.dispatch('input.text', {'text': u'hi'})
        self.assertEqual(result['sent'], 2)
        self.assertEqual(self.h.platform.chars, [104, 105])

    def test_mkdir_and_rm(self):
        folder = os.path.join(self.tmp, 'Data', 'Sub')
        self.h.dispatch('fs.mkdir', {'path': folder})
        self.assertTrue(os.path.isdir(folder))
        self.h.dispatch('fs.rm', {'path': folder})
        self.assertFalse(os.path.exists(folder))


def write_sis(path, uid_bytes):
    fh = open(path, 'wb')
    fh.write('\x7a\x1a\x20\x10' + '\0\0\0\0' + uid_bytes + 'payload')
    fh.close()


class AdbOpsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.p = FakePlatform(self.tmp)
        self.p.installs, self.p.uninstalls, self.p.killed, self.p.started = [], [], [], []
        self.p.updater_starts = []
        self.p.install_rc = 0
        self.h = handlers.Handlers(self.p, 'test 0.5')

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_sis_uid(self):
        path = os.path.join(self.tmp, 'a.sis')
        write_sis(path, '\x01\xd6\xa3\xe7')
        self.assertEqual(handlers.sis_uid(path), 'e7a3d601')
        fh = open(path, 'wb'); fh.write('nope'); fh.close()
        self.assertEqual(handlers.sis_uid(path), None)

    def test_norm_uid(self):
        self.assertEqual(handlers.norm_uid('0xE7A3D601'), 'e7a3d601')
        self.assertEqual(handlers.norm_uid('5a22'), '00005a22')
        self.assertRaises(handlers.Unsupported, handlers.norm_uid, 'xyz')
        self.assertRaises(handlers.Unsupported, handlers.norm_uid, '123456789')

    def test_install_other_package(self):
        path = os.path.join(self.tmp, 'b.sis')
        write_sis(path, '\xcd\xab\x00\x20')
        res, _ = self.h.dispatch('pkg.install', {'path': path, 'drive': 'e'})
        self.assertEqual(res['ok'], True)
        self.assertEqual(res['uid'], '2000abcd')
        self.assertEqual(res['result'], 'ok')
        self.assertEqual(self.p.installs, [(path, 'E', 1)])
        self.assertEqual(self.h.after_reply, None)

    def test_install_error_is_mapped(self):
        path = os.path.join(self.tmp, 'c.sis')
        write_sis(path, '\xcd\xab\x00\x20')
        self.p.install_rc = -30475
        res, _ = self.h.dispatch('pkg.install', {'path': path})
        self.assertEqual(res['ok'], False)
        self.assertEqual(res['code'], -30475)
        self.assertTrue(res['result'].find('Open4All') >= 0)

    def test_install_bad_args(self):
        self.assertRaises(handlers.Unsupported, self.h.dispatch, 'pkg.install', {})
        self.assertRaises(handlers.Unsupported, self.h.dispatch, 'pkg.install',
                          {'path': os.path.join(self.tmp, 'missing.sis')})
        path = os.path.join(self.tmp, 'd.sis')
        write_sis(path, '\xcd\xab\x00\x20')
        self.assertRaises(handlers.Unsupported, self.h.dispatch, 'pkg.install',
                          {'path': path, 'drive': 'D'})

    def test_install_self_hands_over_to_updater(self):
        self.p.updater_starts = []
        self.p.killed = []
        path = os.path.join(self.tmp, 'self.sis')
        write_sis(path, '\x01\xd6\xa3\xe7')
        res, _ = self.h.dispatch('pkg.install', {'path': path, 'drive': 'E'})
        self.assertEqual(res['ok'], True)
        self.assertEqual(res['self'], True)
        self.assertEqual(res['detail'], 'handing over to the updater, reconnect in ~40 s')
        self.assertEqual(self.p.installs, [])       # not yet: after the reply
        self.assertEqual(self.p.updater_starts, [])
        out = self.h.after_reply()
        self.assertEqual(out['exit'], 1)            # the server exits now
        self.assertEqual(self.p.updater_starts, [(path, 'E', 'e7a3d601')])
        self.assertEqual(self.p.installs, [])       # the updater installs
        self.assertEqual(self.p.killed, [])         # and stops the relay itself

    def test_install_self_without_updater_falls_back(self):
        self.p.updater_missing = 1
        self.p.killed = []
        path = os.path.join(self.tmp, 'self.sis')
        write_sis(path, '\x01\xd6\xa3\xe7')
        res, _ = self.h.dispatch('pkg.install', {'path': path, 'drive': 'C'})
        self.assertEqual(res['self'], True)
        out = self.h.after_reply()
        self.assertEqual(out['exit'], 0)
        self.assertEqual(out['code'], 0)
        self.assertTrue(out['error'].find('updater not started') >= 0)
        self.assertEqual(self.p.installs, [(path, 'C', 1)])
        # the USB relay is stopped first so its exe can be replaced
        self.assertEqual(self.p.killed, [u'symbiolink_usb.exe[e7a3d5f8]0001'])

    def test_info_reports_uptime_and_boot_start(self):
        res, _ = self.h.dispatch('info', {})
        self.assertEqual(res['uptime_s'], 45)
        self.assertEqual(res['started_at_boot'], True)
        self.p.uptime = 4000
        h = handlers.Handlers(self.p, 'symbiolink test')
        res, _ = h.dispatch('info', {})
        self.assertEqual(res['uptime_s'], 4000)
        self.assertEqual(res['started_at_boot'], False)

    def test_proc_kill_by_exe_or_caption(self):
        for name in ('Calcsoft', 'CALCSOFT.EXE', 'Calculator'):
            self.p.killed = []
            res, _ = self.h.dispatch('proc.kill', {'name': name})
            self.assertEqual(res['killed'], [u'calcsoft.exe[10005a22]0001'])
        self.assertRaises(handlers.Unsupported, self.h.dispatch, 'proc.kill',
                          {'name': 'SymbioLink'})

    def test_uninstall(self):
        res, _ = self.h.dispatch('pkg.uninstall', {'uid': '0x10005A22'})
        self.assertEqual(res['ok'], True)
        self.assertEqual(self.p.uninstalls, ['10005a22'])
        self.assertRaises(handlers.Unsupported, self.h.dispatch, 'pkg.uninstall',
                          {'uid': 'e7a3d601'})

    def test_app_list_and_start(self):
        res, _ = self.h.dispatch('app.list', {})
        self.assertEqual(len(res['apps']), 4)
        self.assertEqual(res['apps'][1]['caption'], u'Calculator')
        res, _ = self.h.dispatch('app.start', {'name': 'calc'})
        self.assertEqual(res['uid'], '10005a22')
        res, _ = self.h.dispatch('app.start', {'name': 'clock'})   # exact match wins
        self.assertEqual(res['uid'], '10005901')
        self.assertRaises(handlers.Unsupported, self.h.dispatch, 'app.start', {'name': 'zzz'})
        res, _ = self.h.dispatch('app.start', {'uid': '0x10005a22'})
        self.assertEqual(self.p.started, ['10005a22', '10005901', '10005a22'])

    def test_proc_list(self):
        res, _ = self.h.dispatch('proc.list', {})
        names = [p['name'] for p in res['procs']]
        self.assertTrue(u'calcsoft.exe[10005a22]0001' in names)
        me = [p for p in res['procs'] if p['self']][0]
        self.assertEqual(me['sid'], 'e7a3d601')
        dead = [p for p in res['procs'] if p['sid'] == '10005a99'][0]
        self.assertEqual(dead['running'], False)
        self.assertEqual(dead['exit_type'], 'kill')

    def test_proc_kill_rules(self):
        res, _ = self.h.dispatch('proc.kill', {'name': 'calcsoft.exe'})
        self.assertEqual(res['killed'], [u'calcsoft.exe[10005a22]0001'])
        self.assertRaises(handlers.Unsupported, self.h.dispatch, 'proc.kill',
                          {'uid': 'e7a3d601'})
        self.assertRaises(handlers.Unsupported, self.h.dispatch, 'proc.kill',
                          {'uid': 'e7a3d601', 'force': True})
        self.assertRaises(handlers.Unsupported, self.h.dispatch, 'proc.kill',
                          {'name': 'sysap'})
        res, _ = self.h.dispatch('proc.kill', {'name': 'sysap', 'force': True})
        self.assertEqual(res['killed'], [u'SysAp.exe[100058f3]0001'])
        self.assertRaises(handlers.Unsupported, self.h.dispatch, 'proc.kill',
                          {'uid': '10005a99'})   # not running

    def test_reboot_is_reported_unavailable(self):
        try:
            self.h.dispatch('sys.reboot', {})
        except handlers.Unsupported, e:
            self.assertTrue(str(e).find('RStarterSession') >= 0)
        else:
            self.fail('sys.reboot should raise')
        caps = self.h.dispatch('caps', {})[0]['caps']
        self.assertEqual(caps['reboot']['state'], 'unsupported')
        for key in ('install', 'apps', 'processes', 'kill', 'logs', 'bootstart'):
            self.assertTrue(caps.has_key(key))

    def test_log_read_and_list(self):
        path = os.path.join(self.tmp, 'x_log.txt')
        fh = open(path, 'wb'); fh.write('0123456789'); fh.close()
        res, data = self.h.dispatch('log.read', {'path': path, 'offset': 3, 'max': 4})
        self.assertEqual(data, '3456')
        self.assertEqual(res['offset'], 7)
        self.assertEqual(res['file_size'], 10)
        res, data = self.h.dispatch('log.read', {'path': path, 'offset': -2})
        self.assertEqual(data, '89')
        res, data = self.h.dispatch('log.read', {'path': path, 'offset': 10})
        self.assertEqual(data, '')
        self.assertEqual(res['size'], 0)
        res, data = self.h.dispatch('log.read', {'path': path, 'offset': 50})   # truncated
        self.assertEqual(data, '0123456789')
        self.assertRaises(handlers.Unsupported, self.h.dispatch, 'log.read',
                          {'path': os.path.join(self.tmp, 'none.txt')})
        old = handlers.LOG_DIRS
        handlers.LOG_DIRS = [self.tmp + os.sep]
        try:
            res, _ = self.h.dispatch('log.list', {})
        finally:
            handlers.LOG_DIRS = old
        self.assertEqual([e['size'] for e in res['logs']], [10])

    def test_bootstart_flag(self):
        old = handlers.BOOT_OFF_FLAG
        handlers.BOOT_OFF_FLAG = os.path.join(self.tmp, 'boot_off.txt')
        try:
            self.assertEqual(self.h.dispatch('sys.bootstart', {})[0]['enabled'], True)
            self.h.dispatch('sys.bootstart', {'enable': False})
            self.assertTrue(os.path.exists(handlers.BOOT_OFF_FLAG))
            self.assertEqual(self.h.bootstart_state()['enabled'], False)
            self.h.dispatch('sys.bootstart', {'enable': True})
            self.assertFalse(os.path.exists(handlers.BOOT_OFF_FLAG))
        finally:
            handlers.BOOT_OFF_FLAG = old


class UsbCapability(unittest.TestCase):
    def setUp(self):
        sys.path.insert(0, os.path.join(ROOT, 'phone', 'platforms'))
        import s60v3
        self.p = s60v3.S60v3Platform()

    def test_unverified_before_start(self):
        self.assertEqual(self.p.extra_capabilities()['usb']['state'], 'unverified')

    def test_reports_relay_state(self):
        self.p.usb_state = ('ok', 'relay started (symbiolink_usb.exe)')
        usb = self.p.extra_capabilities()['usb']
        self.assertEqual(usb['state'], 'ok')
        self.assertTrue(usb['detail'].find('relay started') >= 0)



class TouchPlatform(unittest.TestCase):
    """s60v3 touch plumbing over a fake native module (0.7.0)."""

    class Native(object):
        def __init__(self, geo, caps):
            self.geo, self.caps, self.sent = geo, caps, []

        def screen_geometry(self):
            return self.geo

        def capabilities(self):
            return self.caps

        def inject_pointer(self, x, y, a):
            self.sent.append((x, y, a))
            return 0

        def device_facts(self):
            return {'display_w': 640, 'display_h': 360, 'rotation': 1, 'touch': 1}

    def setUp(self):
        sys.path.insert(0, os.path.join(ROOT, 'phone', 'platforms'))
        import s60v3
        self.s60v3 = s60v3
        self.p = s60v3.S60v3Platform()

    def test_model_808(self):
        self.assertEqual(self.s60v3.model_from_firmware('V 113.010.1508 RM-807 (c) Nokia'),
                         'Nokia 808 PureView')

    def test_touch_states(self):
        self.p.native = None
        self.assertEqual(self.p.touch_capability()['state'], 'unsupported')
        self.p.native = self.Native((240, 320, 0, 0), ('SwEvent',))
        self.assertEqual(self.p.touch_capability()['state'], 'unsupported')
        self.p.native = self.Native((360, 640, 0, 1), ())
        self.assertEqual(self.p.touch_capability()['state'], 'blocked')
        self.p.native = self.Native((360, 640, 0, 1), ('SwEvent',))
        self.assertEqual(self.p.touch_capability()['state'], 'ok')
        self.p.inject_pointer(3, 4, 2)
        self.assertEqual(self.p.native.sent, [(3, 4, 2)])

    def test_info_reports_rotation_and_touch(self):
        self.p.native = self.Native((640, 360, 1, 1), ('SwEvent',))
        screen = self.p.info()['screen']
        self.assertEqual((screen['width'], screen['height']), (640, 360))
        self.assertEqual(screen['rotation'], 90)
        self.assertTrue(screen['touch'])



class FakeCanvas(object):
    def __init__(self, w, h):
        self.size = (w, h)
        self.texts = []
        self.boxes = 0

    def clear(self, color):
        self.texts = []

    def text(self, pos, s, fill=None, font=None):
        assert type(s) is type(u'')
        x, y = pos
        assert -2000 < x < 4000 and -4000 < y < 8000, pos
        self.texts.append(s)

    def rectangle(self, box, outline=None, fill=None, width=1):
        self.boxes = self.boxes + 1

    def ellipse(self, box, outline=None, fill=None):
        pass

    def line(self, pts, outline=None, width=1):
        pass


class FakeAuth(object):
    def __init__(self):
        self.keys = {'aa11': ['k', 'manjaro-pc'], 'bb22': ['k', 'thinkpad']}
        self.pairing = None

    def paired(self):
        out = [(k, self.keys[k][1]) for k in self.keys.keys()]
        out.sort()
        return out


class FakePlat(object):
    usb_state = ('ok', 'relay')


class FakeApp(object):
    def __init__(self):
        self.pair_code = None
        self.conn = None
        self.sess = None
        self.sock = object()
        self.port = 47020
        self.announce_on = 1
        self.bt_channel = None
        self.rx = self.tx = 0
        self.status = u'listening'
        self.lines = [u'usb relay started', u'listening on 47020']
        self.auth = FakeAuth()
        self.platform = FakePlat()
        self.calls = []
        self.bt = 0

    def version_text(self):
        return u'0.7.1'

    def bt_enabled(self):
        return self.bt

    def __getattr__(self, name):
        # start_usb, toggle_announce, bt_on, choose_port ... are recorded
        if name.startswith('__'):
            raise AttributeError(name)
        return lambda *a, **k: self.calls.append((name,) + a)


class Screen(unittest.TestCase):
    """phone/server/ui.py on 240x320, 360x640 and 640x360 (0.7.1)."""

    def setUp(self):
        import ui
        self.ui_mod = ui
        self.app = FakeApp()
        self.app.handlers = handlers.Handlers(FakePlatform(tempfile.mkdtemp()), 'x')
        self.ui = ui.Ui(self.app)

    def draw_all(self, w, h):
        c = FakeCanvas(w, h)
        for tab in (0, 1, 2):
            self.ui.tab = tab
            self.ui.draw(c, w, h)
            self.assertTrue(c.texts)
        self.ui.page = 'paired'
        self.ui.draw(c, w, h)
        self.assertTrue(u'manjaro-pc' in c.texts)
        self.ui.page = None
        self.ui.tab = 0
        return c

    def test_all_views_all_sizes(self):
        self.app.conn = object()
        self.app.sess = {'pc_id': 'aa11', 'via': 'usb', 'trusted': 1}
        for _ in range(25):
            self.app.rx = self.app.rx + 5000
            self.ui.sample()
        self.ui.note_op('input.tap', {'x': 3, 'y': 4})
        for w, h in ((240, 320), (360, 640), (640, 360), (320, 240)):
            c = self.draw_all(w, h)
            self.ui.draw(c, w, h)
            self.assertTrue(u'Connected' in c.texts)
            if w >= 360 or w < h:
                self.assertTrue(u'manjaro-pc over USB' in c.texts, (w, h))
        self.assertEqual(len(self.ui.traffic), self.ui_mod.BARS)

    def test_keys_tabs_and_select(self):
        c = FakeCanvas(240, 320)
        self.ui.draw(c, 240, 320)
        # Status: focus starts on the Wi-Fi chip, Select toggles announce
        self.assertEqual(self.ui.key('select'), 1)
        self.assertEqual(self.app.calls[-1], ('toggle_announce',))
        self.ui.key('left')
        self.assertEqual(self.ui.tab, 2)
        self.ui.key('right')
        self.ui.key('right')
        self.assertEqual(self.ui.tab, 1)
        self.ui.key('right')
        self.ui.draw(c, 240, 320)
        for _ in range(10):
            self.ui.key('down')
            self.ui.draw(c, 240, 320)
        self.assertEqual(self.ui.order[self.ui.focus[2]][0], 'set:paired')
        self.ui.key('select')
        self.assertEqual(self.ui.page, 'paired')
        self.ui.draw(c, 240, 320)
        self.ui.key('select')               # first PC's forget target
        self.assertEqual(self.app.calls[-1], ('forget_one', 'aa11'))
        self.assertEqual(self.ui.back(), 1)
        self.assertEqual(self.ui.page, None)
        self.assertEqual(self.ui.back(), 0)

    def test_scroll_keeps_focus_visible(self):
        c = FakeCanvas(640, 360)
        self.ui.tab = 2
        self.ui.draw(c, 640, 360)
        for _ in range(7):
            self.ui.key('down')
            self.ui.draw(c, 640, 360)
        box = self.ui.order[self.ui.focus[2]][1]
        self.assertTrue(box[3] <= self.ui.area[1], (box, self.ui.area))
        self.assertTrue(self.ui.scroll[2] > 0)

    def test_touch_taps_and_drag(self):
        c = FakeCanvas(360, 640)
        self.ui.draw(c, 360, 640)
        # tap the Settings tab
        self.ui.pointer('down', 300, 620)
        self.assertEqual(self.ui.pointer('up', 300, 620), 1)
        self.assertEqual(self.ui.tab, 2)
        self.ui.draw(c, 360, 640)
        x1, y1, x2, y2, action = [h for h in self.ui.hits if h[4] == 'set:bt'][0]
        self.ui.pointer('down', x1 + 5, y1 + 5)
        self.ui.pointer('up', x1 + 5, y1 + 5)
        self.assertEqual(self.app.calls[-1], ('bt_on',))
        # a drag scrolls (landscape Settings overflows) and does not tap
        c = FakeCanvas(640, 360)
        self.ui.draw(c, 640, 360)
        n = len(self.app.calls)
        self.ui.pointer('down', 100, 200)
        self.ui.pointer('drag', 100, 120)
        self.ui.pointer('up', 100, 120)
        self.assertEqual(len(self.app.calls), n)
        self.assertTrue(self.ui.scroll[2] > 0)

    def test_pairing_sheet(self):
        self.app.pair_code = u'482 913'
        self.app.auth.pairing = {'name': 'manjaro-pc'}
        c = FakeCanvas(360, 640)
        self.ui.draw(c, 360, 640)
        for d in u'482913':
            self.assertTrue(d in c.texts)
        self.assertTrue(u'Pair with manjaro-pc?' in c.texts)
        # modal: tabs are not hit, left/right do nothing, select cancels
        self.assertEqual([h[4] for h in self.ui.hits], ['pair:cancel'])
        self.assertEqual(self.ui.key('left'), 0)
        self.ui.key('select')
        self.assertEqual(self.app.calls[-1], ('cancel_pairing',))
        c = FakeCanvas(240, 320)
        self.ui.draw(c, 240, 320)

    def test_op_detail(self):
        d = self.ui_mod.op_detail
        self.assertEqual(d('fs.write', {'path': 'E:\\a'}), u'E:\\a')
        self.assertEqual(d('input.text', {'text': u'abc'}), u'3 characters')
        self.assertEqual(d('input.swipe', {'x1': 1, 'y1': 2, 'x2': 3, 'y2': 4}), u'1,2 to 3,4')
        self.assertEqual(d('caps', {}), u'')


if __name__ == '__main__':
    unittest.main()

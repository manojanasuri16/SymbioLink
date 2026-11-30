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


if __name__ == '__main__':
    unittest.main()

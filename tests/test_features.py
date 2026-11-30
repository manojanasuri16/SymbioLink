#!/usr/bin/env python2
# Device-side feature ops (phone/server/features.py) with fake PyS60 modules.
#   python2 tests/test_features.py

import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, 'phone', 'server'))
sys.path.insert(0, os.path.join(ROOT, 'phone', 'devices'))
sys.path.insert(0, os.path.join(ROOT, 'phone', 'lib'))
sys.path.insert(0, HERE)

import features  # noqa: E402
import handlers  # noqa: E402
from test_phone_server import FakePlatform  # noqa: E402


class Obj(object):
    pass


class FakeTimer(object):
    def __init__(self):
        self.pending = None

    def after(self, s, cb):
        self.pending = (s, cb)

    def cancel(self):
        self.pending = None


def make_mods(tmp):
    m = {}
    e32 = Obj()
    e32.timers = []

    def mk():
        t = FakeTimer()
        e32.timers.append(t)
        return t
    e32.Ao_timer = mk
    m['e32'] = e32

    inbox = Obj()
    inbox.EInbox, inbox.ESent, inbox.EOutbox, inbox.EDraft = 1, 2, 3, 4
    msgs = {1: {10: (u'+111', u'hi', 100, 1), 11: (u'+222', u'newer', 200, 0)},
            2: {20: (u'+333', u'sent one', 150, 0)}}

    class Inbox(object):
        def __init__(self, folder=1):
            self.f = msgs[folder]
            inbox.last = self

        def sms_messages(self):
            return self.f.keys()

        def address(self, i):
            return self.f[i][0]

        def content(self, i):
            return self.f[i][1]

        def time(self, i):
            return self.f[i][2]

        def unread(self, i):
            return self.f[i][3]

        def bind(self, cb):
            inbox.cb = cb
    inbox.Inbox = Inbox
    inbox.msgs = msgs
    m['inbox'] = inbox

    logs = Obj()
    logs.missed = [{'number': u'+999', 'name': u'Old', 'time': 50}]
    logs.calls = lambda mode='in': logs.missed
    m['logs'] = logs

    messaging = Obj()
    messaging.sent = []
    messaging.sms_send = lambda n, t: messaging.sent.append((n, t))
    m['messaging'] = messaging

    contacts = Obj()

    class Field(object):
        def __init__(self, v):
            self.value = v

    class Contact(object):
        def __init__(self, title, num):
            self.title = title
            self.num = num

        def find(self, t):
            if t == 'mobile_number':
                return [Field(self.num)]
            return []

    class Db(object):
        imported = []

        def keys(self):
            return [1, 2]

        def __getitem__(self, k):
            return {1: Contact(u'Ann', u'+1'), 2: Contact(u'Bob', u'+2')}[k]

        def export_vcards(self, ids):
            return 'BEGIN:VCARD\r\nFN:Ann\r\nEND:VCARD\r\n' * len(ids)

        def import_vcards(self, data):
            Db.imported.append(data)
            return [7]
    contacts.Db = Db
    contacts.open = lambda: Db()
    m['contacts'] = contacts

    class Img(object):
        def save(self, path, quality=75):
            fh = open(path, 'wb')
            fh.write('\xff\xd8jpeg\xff\xd9')
            fh.close()
    camera = Obj()
    camera.image_sizes = lambda: [(640, 480), (1600, 1200)]
    camera.take_photo = lambda size=None, position=0: Img()
    camera.release = lambda: None
    m['camera'] = camera
    m['_camera'] = Obj()

    audio = Obj()

    class Sound(object):
        def open(path):
            s = Sound()
            s.path = path
            audio.last = s
            return s
        open = staticmethod(open)

        def record(self):
            fh = open(self.path, 'wb')
            fh.write('RIFFdata')
            fh.close()

        def stop(self):
            self.stopped = 1

        def close(self):
            pass
    audio.Sound = Sound
    m['audio'] = audio
    return m


class FeatureOps(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.h = handlers.Handlers(FakePlatform(self.tmp), 'test')
        self.m = make_mods(self.tmp)
        self.h.fmods = self.m
        self.pushed = []
        self.h.event_push = lambda seq, obj: self.pushed.append((seq, obj))
        self.conn = object()
        self.h.event_conn = lambda: self.conn
        features.SNAP_PATH = os.path.join(self.tmp, 'snap.jpg')
        features.REC_PATH = os.path.join(self.tmp, 'rec.wav')

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_caps_report_features(self):
        caps = self.h.dispatch('caps', {})[0]['caps']
        for k in ('events', 'sms', 'sms_send', 'contacts', 'camera', 'audio', 'py'):
            self.assertEqual(caps[k]['state'], 'ok', k)
        self.h.fmods = {}
        caps = self.h.dispatch('caps', {})[0]['caps']
        self.assertEqual(caps['sms']['state'], 'unsupported')
        self.assertEqual(caps['events']['state'], 'unsupported')

    def test_sms_list_newest_first(self):
        res, _ = self.h.dispatch('sms.list', {'limit': 1})
        self.assertEqual(res['total'], 2)
        self.assertEqual(res['messages'][0]['text'], u'newer')
        res, _ = self.h.dispatch('sms.list', {'folder': 'sent'})
        self.assertEqual(res['messages'][0]['address'], u'+333')
        self.assertRaises(handlers.Unsupported, self.h.dispatch, 'sms.list',
                          {'folder': 'junk'})

    def test_sms_send_needs_confirm(self):
        self.assertRaises(handlers.Unsupported, self.h.dispatch, 'sms.send',
                          {'number': '123', 'text': u'x'})
        self.assertRaises(handlers.Unsupported, self.h.dispatch, 'sms.send',
                          {'number': '12a', 'text': u'x', 'confirm': True})
        self.h.dispatch('sms.send', {'number': '+123', 'text': u'x', 'confirm': True})
        self.assertEqual(self.m['messaging'].sent, [('+123', u'x')])

    def test_events_push_sms_and_missed_call(self):
        res, _ = self.h.dispatch('events.subscribe', {'_seq': 9})
        self.assertEqual(res['push'], True)
        self.m['inbox'].msgs[1][12] = (u'+444', u'yo', 300, 1)
        self.m['inbox'].cb(12)
        self.assertEqual(self.pushed[0][0], 9)
        self.assertEqual(self.pushed[0][1]['type'], 'sms')
        self.assertEqual(self.pushed[0][1]['text'], u'yo')
        self.m['logs'].missed.append({'number': u'+555', 'name': u'', 'time': 60})
        timer = self.m['e32'].timers[0]
        timer.pending[1]()
        self.assertEqual(self.pushed[1][1]['type'], 'missed_call')
        self.assertEqual(self.pushed[1][1]['number'], u'+555')
        # old missed call is not reported again
        self.assertEqual(len(self.pushed), 2)
        # subscriber gone: queued, not pushed
        self.conn = None
        self.m['inbox'].cb(12)
        self.assertEqual(len(self.pushed), 2)
        res, _ = self.h.dispatch('events.poll', {})
        self.assertEqual(len(res['events']), 3)
        self.assertEqual(self.h.dispatch('events.poll', {})[0]['events'], [])

    def test_contacts(self):
        res, _ = self.h.dispatch('contacts.list', {})
        self.assertEqual(res['contacts'][1], {'id': 2, 'name': u'Bob', 'numbers': [u'+2']})
        res, data = self.h.dispatch('contacts.export', {})
        self.assertEqual(res['count'], 2)
        self.assertEqual(data.count('BEGIN:VCARD'), 2)
        path = os.path.join(self.tmp, 'in.vcf')
        open(path, 'wb').write(data)
        res, _ = self.h.dispatch('contacts.import', {'path': path, 'remove': True})
        self.assertEqual(res['imported'], 1)
        self.assertFalse(os.path.exists(path))

    def test_py_exec_persistent_namespace(self):
        res, _ = self.h.dispatch('py.exec', {'code': u'x = 6\nprint "out", x'})
        self.assertEqual(res['ok'], True)
        self.assertEqual(res['out'], 'out 6\n')
        res, _ = self.h.dispatch('py.exec', {'code': u'x * 7'})
        self.assertEqual(res['result'], '42')
        res, _ = self.h.dispatch('py.exec', {'code': u'1/0'})
        self.assertEqual(res['ok'], False)
        self.assertTrue(res['error'].find('ZeroDivisionError') >= 0)
        res, _ = self.h.dispatch('py.exec', {'code': u'def ('})
        self.assertTrue(res['error'].find('SyntaxError') >= 0)
        res, _ = self.h.dispatch('py.exec', {'code': u'x', 'reset': True})
        self.assertTrue(res['error'].find('NameError') >= 0)

    def test_camera_snap(self):
        res, data = self.h.dispatch('camera.snap', {})
        self.assertEqual(data, '\xff\xd8jpeg\xff\xd9')
        self.assertEqual(res['width'], 640)
        self.assertRaises(handlers.Unsupported, self.h.dispatch, 'camera.snap',
                          {'size': [1, 1]})

    def test_audio_record(self):
        res, _ = self.h.dispatch('audio.record', {'seconds': 2})
        self.assertEqual(self.h.dispatch('audio.status', {})[0]['recording'], True)
        self.assertRaises(handlers.Unsupported, self.h.dispatch, 'audio.record', {})
        self.m['e32'].timers[-1].pending[1]()
        st = self.h.dispatch('audio.status', {})[0]
        self.assertEqual(st['recording'], False)
        self.assertEqual(st['size'], 8)
        self.assertEqual(self.m['audio'].last.stopped, 1)


class ClipboardOps(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        plat = FakePlatform(self.tmp)
        plat.clip = [u'']

        def clip_set(text, plat=plat):
            plat.clip[0] = text

        plat.clip_get = lambda plat=plat: plat.clip[0]
        plat.clip_set = clip_set
        self.plat = plat
        self.h = handlers.Handlers(plat, 'test')

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def test_ops_registered_and_caps(self):
        self.assertTrue('clip.get' in self.h.OPS and 'clip.set' in self.h.OPS)
        caps = self.h.caps({})[0]['caps']
        self.assertEqual(caps['clipboard']['state'], 'ok')

    def test_set_then_get(self):
        res = self.h.dispatch('clip.set', {'text': u'hi \u00e9\nthere'})[0]
        self.assertEqual(res['length'], 10)
        res = self.h.dispatch('clip.get', {})[0]
        self.assertEqual(res['text'], u'hi \u00e9\nthere')
        self.assertEqual(res['length'], 10)

    def test_limits(self):
        self.assertRaises(handlers.Unsupported, self.h.dispatch, 'clip.set', {})
        self.assertRaises(handlers.Unsupported, self.h.dispatch, 'clip.set',
                          {'text': u'x' * 20000})
        self.plat.clip[0] = u'y' * 20000
        res = self.h.dispatch('clip.get', {})[0]
        self.assertTrue(res['truncated'])
        self.assertEqual(res['length'], 20000)
        self.assertEqual(len(res['text']), 16384)

    def test_no_native(self):
        h = handlers.Handlers(FakePlatform(self.tmp), 'test')
        self.assertRaises(handlers.Unsupported, h.dispatch, 'clip.get', {})
        self.assertEqual(h.caps({})[0]['caps']['clipboard']['state'], 'unsupported')


class CrashHelper(unittest.TestCase):
    def test_excepthook_writes_log(self):
        import symbiolink_crash
        tmp = tempfile.mkdtemp()
        try:
            path = os.path.join(tmp, 'crash_log.txt')
            symbiolink_crash.PATHS = [path]
            old = sys.excepthook
            symbiolink_crash.install(u'TestApp')
            symbiolink_crash._old_hook[0] = lambda *a: None
            try:
                try:
                    raise ValueError('boom')
                except ValueError:
                    sys.excepthook(*sys.exc_info())
            finally:
                sys.excepthook = old
            text = open(path).read()
            self.assertTrue(text.find('TestApp crash') >= 0)
            self.assertTrue(text.find('ValueError: boom') >= 0)
            f = symbiolink_crash.guard(lambda: 1 / 0, 'cb')
            self.assertRaises(ZeroDivisionError, f)
            self.assertTrue(open(path).read().find('in cb') >= 0)
        finally:
            shutil.rmtree(tmp)


if __name__ == '__main__':
    unittest.main()

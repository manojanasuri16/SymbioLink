#!/usr/bin/env python2
# Phone-side tests (Python 2.7 running the Python 2.2 phone code) for the
# 0.6 link layer: pairing and authentication (auth.py), the probation
# connection and the auth gate in linkserver.py, and port forwarding
# (tunnel.py). PyS60 modules and callback sockets are replaced by fakes.
#
#   ../../retrosend/tools/mamba/py27/bin/python2 tests/test_phone_link.py

import os
import shutil
import sys
import tempfile
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, 'phone', 'server'))
sys.path.insert(0, os.path.join(ROOT, 'phone', 'devices'))


class Obj(object):
    pass


# ------------------------------------------------------------ PyS60 fakes
def install_fakes():
    e32 = types.ModuleType('e32')

    class Timer(object):
        def after(self, s, cb):
            self.pending = (s, cb)

        def cancel(self):
            self.pending = None

    class Lock(object):
        def wait(self):
            pass

        def signal(self):
            pass
    e32.Ao_timer = Timer
    e32.Ao_lock = Lock
    e32.started = []
    e32.start_exe = lambda name, cmd: e32.started.append((name, cmd))
    e32.reset_inactivity = lambda: None
    sys.modules['e32'] = e32

    appuifw = types.ModuleType('appuifw')
    appuifw.app = Obj()
    appuifw.notes = []
    appuifw.note = lambda text, kind='info': appuifw.notes.append(text)
    appuifw.query = lambda *a: 1
    appuifw.selection_list = lambda items: 0

    class Canvas(object):
        def __init__(self, redraw_callback=None):
            self.size = (240, 320)

        def bind(self, *a):
            pass

        def clear(self, *a):
            pass

        def text(self, *a, **k):
            pass
    appuifw.Canvas = Canvas
    sys.modules['appuifw'] = appuifw

    kc = types.ModuleType('key_codes')
    kc.EKeySelect = 63557
    sys.modules['key_codes'] = kc

    gui = types.ModuleType('globalui')
    gui.notes = []
    gui.global_note = lambda text, kind='info': gui.notes.append(text)
    sys.modules['globalui'] = gui

    s60 = types.ModuleType('s60v3')

    class Platform(object):
        def __init__(self, log=None, device=None):
            self.usb_state = None

        def info(self):
            return {'model': 'Nokia N79', 'screen': {'width': 240, 'height': 320}}

        def screen_capability(self):
            return {'state': 'ok', 'detail': 'fake'}

        def battery_capability(self):
            return {'state': 'ok', 'detail': 'fake'}

        def input_capability(self):
            return {'state': 'ok', 'detail': 'fake'}

        def extra_capabilities(self):
            return {}

        def uptime_s(self):
            return 1000
    s60.S60v3Platform = Platform
    sys.modules['s60v3'] = s60
    return e32, gui


E32, GUI = install_fakes()

import auth as auth_mod  # noqa: E402
import minijson  # noqa: E402
import proto  # noqa: E402
import tunnel as tunnel_mod  # noqa: E402

TMP = tempfile.mkdtemp(prefix='symbiolink-phone-')
auth_mod.STORE_DIRS = [os.path.join(TMP, 'store') + os.sep]
_SB_NO_MAIN = 1
import __builtin__  # noqa: E402
__builtin__._SB_NO_MAIN = 1
import linkserver  # noqa: E402


class FakeConn(object):
    """A PyS60 callback socket: recv(n, flags, cb) parks cb, send returns at
    once (synchronous result, as the server also accepts)."""

    def __init__(self):
        self.sent = ''
        self.recv_cb = None
        self.shut = 0
        self.parser = proto.Parser()

    def recv(self, n, flags, cb):
        self.recv_cb = cb

    def send(self, data, flags, cb):
        self.sent = self.sent + data
        return len(data)

    def shutdown(self, how):
        self.shut = 1

    def feed(self, data):
        cb, self.recv_cb = self.recv_cb, None
        if cb is None:
            raise AssertionError('no recv armed')
        cb(data)

    def frames(self):
        out = self.parser.feed(self.sent)
        self.sent = ''
        return out


def req(seq, op, **args):
    return proto.pack(proto.TYPE_REQ, seq, minijson.dumps({'op': op, 'args': args}))


def reply(conn):
    frames = conn.frames()
    out = []
    for f in frames:
        if f.ftype in (proto.TYPE_RES, proto.TYPE_ERR):
            out.append((f.ftype, f.seq, minijson.loads(f.payload)))
        else:
            out.append((f.ftype, f.seq, f.payload))
    return out


def pc_spake2(w, x):
    P, G, M, N, MINV, NINV = auth_mod.group()
    X = (pow(G, x, P) * pow(M, long(w), P)) % P
    return X


def pc_finish(w, x, Y):
    P, G, M, N, MINV, NINV = auth_mod.group()
    return pow((Y * pow(NINV, long(w), P)) % P, x, P)


class Base(unittest.TestCase):
    def setUp(self):
        shutil.rmtree(os.path.join(TMP, 'store'), True)
        self.b = linkserver.Bridge()
        self.b.redraw = lambda *a: None

    def connect(self, via='tcp'):
        c = FakeConn()
        self.b.on_accept((c, ('0.0.0.0', 0)), via)
        self.b.arm_recv()
        return c

    def ask(self, conn, seq, op, **args):
        conn.feed(req(seq, op, **args))
        if self.b.probe is not None and self.b.probe['conn'] is conn:
            pass
        elif self.b.conn is conn:
            self.b.arm_recv()
        return reply(conn)

    def pair(self, conn, pc_id='0011223344556677', code=None):
        r = self.ask(conn, 1, 'hello', client='t', proto=1, hello=2)
        self.assertEqual(r[0][2]['auth']['state'], 'required')
        r = self.ask(conn, 2, 'pair.begin', pc_id=pc_id, name='laptop')
        self.assertEqual(r[0][0], proto.TYPE_RES, r)
        shown = self.b.pair_code
        w = int((code or shown).replace(' ', ''))
        x = long(0x1234567)
        X = pc_spake2(w, x)
        r = self.ask(conn, 3, 'pair.exchange', x=auth_mod.long_hex(X))
        self.assertEqual(r[0][0], proto.TYPE_RES, r)
        Y = auth_mod.hex_long(r[0][2]['y'])
        Z = pc_finish(w, x, Y)
        phone_id = self.b.auth.phone_id
        k, phone_conf, pc_conf, key = auth_mod.pair_keys(
            pc_id, phone_id, w, auth_mod.long_hex(X), auth_mod.long_hex(Y), auth_mod.long_hex(Z))
        ok = (r[0][2]['confirm'] == phone_conf)
        r = self.ask(conn, 4, 'pair.confirm', confirm=ok and pc_conf or '0' * 32)
        return ok, r, key


class AuthGate(Base):
    def test_unpaired_is_refused_old_client_too(self):
        c = self.connect()
        r = self.ask(c, 1, 'fs.list', path='C:\\')
        self.assertEqual(r[0][0], proto.TYPE_ERR)
        self.assertTrue(r[0][2]['error'].find('not paired') >= 0)
        r = self.ask(c, 2, 'hello', client='old', proto=1)
        self.assertEqual(r[0][0], proto.TYPE_ERR)
        self.assertTrue(r[0][2]['error'].find('too old') >= 0)
        c.feed(proto.pack(proto.TYPE_DATA, 3, 'x'))
        self.assertEqual(reply(c)[0][0], proto.TYPE_ERR)

    def test_pairing_then_commands_and_saved_key(self):
        c = self.connect()
        ok, r, key = self.pair(c)
        self.assertTrue(ok)
        self.assertEqual(r[0][0], proto.TYPE_RES, r)
        self.assertEqual(GUI.notes[-1].find('pairing code') >= 0, True)
        self.assertEqual(self.b.pair_code, None)
        self.b.arm_recv()
        r = self.ask(c, 5, 'caps')
        self.assertEqual(r[0][0], proto.TYPE_RES)
        self.assertTrue(r[0][2]['caps'].has_key('auth'))
        # the key survives a restart of the app
        again = auth_mod.Auth()
        self.assertEqual(again.keys['0011223344556677'][0], key)

    def test_wrong_code_three_times_locks(self):
        c = self.connect()
        shown = None
        for i in range(3):
            if i == 0:
                ok, r, key = self.pair(c, code='000000')
                shown = self.b.pair_code
            else:
                x = long(99)
                X = pc_spake2(1, x)
                self.ask(c, 10 + i, 'pair.exchange', x=auth_mod.long_hex(X))
                r = self.ask(c, 20 + i, 'pair.confirm', confirm='0' * 32)
            self.assertEqual(r[0][0], proto.TYPE_ERR)
        self.assertTrue(r[0][2]['error'].find('no tries left') >= 0, r)
        r = self.ask(c, 30, 'pair.begin', pc_id='0011223344556677')
        self.assertTrue(r[0][2]['error'].find('locked') >= 0, r)
        self.assertEqual(self.b.auth.keys, {})

    def test_challenge_response(self):
        c = self.connect()
        ok, r, key = self.pair(c)
        self.b.drop_client()
        c2 = self.connect()
        r = self.ask(c2, 1, 'hello', client='t', proto=1, hello=2,
                     pc_id='0011223344556677')
        a = r[0][2]['auth']
        self.assertEqual(a['paired'], 1)
        mac, answer = auth_mod.auth_macs(key, a['challenge'], 'ab' * 16,
                                         '0011223344556677', a['phone_id'])
        r = self.ask(c2, 2, 'auth', pc_id='0011223344556677', nonce='ab' * 16, mac='00' * 16)
        self.assertEqual(r[0][0], proto.TYPE_ERR)
        # the challenge changed after the failed attempt: the old MAC is stale
        r = self.ask(c2, 3, 'auth', pc_id='0011223344556677', nonce='ab' * 16, mac=mac)
        self.assertEqual(r[0][0], proto.TYPE_ERR)
        r = self.ask(c2, 4, 'hello', client='t', proto=1, hello=2)
        a = r[0][2]['auth']
        mac, answer = auth_mod.auth_macs(key, a['challenge'], 'ab' * 16,
                                         '0011223344556677', a['phone_id'])
        r = self.ask(c2, 5, 'auth', pc_id='0011223344556677', nonce='ab' * 16, mac=mac)
        self.assertEqual(r[0][0], proto.TYPE_RES, r)
        self.assertEqual(r[0][2]['mac'], answer)
        r = self.ask(c2, 6, 'battery')
        self.assertNotEqual(r[0][2].get('error', '').find('not paired'), 0)

    def test_relay_token_trusts_usb_first_frame_only(self):
        token = self.b.auth.relay_token
        self.b.start_usb()
        self.assertEqual(E32.started[-1], (u'symbiolink_usb.exe', unicode(token)))
        c = self.connect()
        c.feed(req(0, 'link.relay', token=token))
        self.assertEqual(reply(c), [])              # no answer to the relay
        self.b.arm_recv()
        r = self.ask(c, 1, 'hello', client='t', proto=1, hello=2)
        self.assertEqual(r[0][2]['auth']['state'], 'ok')
        self.assertEqual(r[0][2]['auth']['trusted'], 1)
        r = self.ask(c, 2, 'pair.begin', pc_id='0011223344556677')
        self.assertEqual(r[0][2]['code_required'], False)
        # not as a later frame, nor with a wrong token
        self.b.drop_client()
        c2 = self.connect()
        self.ask(c2, 1, 'hello', client='t', proto=1, hello=2)
        c2.feed(req(0, 'link.relay', token=token))
        self.b.arm_recv()
        r = self.ask(c2, 2, 'info')
        self.assertEqual(r[0][0], proto.TYPE_ERR)
        self.b.drop_client()
        c3 = self.connect()
        c3.feed(req(0, 'link.relay', token='00' * 16))
        self.b.arm_recv()
        r = self.ask(c3, 2, 'info')
        self.assertEqual(r[0][0], proto.TYPE_ERR)

    def test_probe_cannot_kick_an_authenticated_client(self):
        token = self.b.auth.relay_token
        c = self.connect()
        c.feed(req(0, 'link.relay', token=token))
        self.b.arm_recv()
        intruder = FakeConn()
        self.b.on_accept((intruder, ('0.0.0.0', 0)))
        self.assertTrue(self.b.conn is c)
        r = self.ask(intruder, 1, 'fs.list', path='C:\\')
        self.assertEqual(r[0][0], proto.TYPE_ERR)
        self.assertTrue(self.b.conn is c)
        # the relay reconnecting (new session) replaces the old one at once
        relay2 = FakeConn()
        self.b.on_accept((relay2, ('0.0.0.0', 0)))
        self.assertTrue(intruder.shut)               # one probe at a time
        relay2.feed(req(0, 'link.relay', token=token) + req(1, 'hello', client='t',
                                                               proto=1, hello=2))
        self.assertTrue(self.b.conn is relay2)
        self.assertTrue(c.shut)
        r = reply(relay2)
        self.assertEqual(r[0][2]['auth']['state'], 'ok')
        self.b.arm_recv()
        r = self.ask(relay2, 2, 'caps')
        self.assertEqual(r[0][0], proto.TYPE_RES, r)

    def test_forget_all(self):
        c = self.connect()
        self.pair(c)
        self.assertEqual(len(self.b.auth.keys), 1)
        self.b.forget_paired()
        self.assertEqual(self.b.auth.keys, {})
        self.assertTrue(c.shut)

    def test_announcement_has_the_phone_id(self):
        sent = []

        class U(object):
            def sendto(self, data, flags, addr):
                sent.append(data)
        self.b.udp = U()
        self.b.announce()
        info = minijson.loads(sent[0])
        self.assertEqual(info['id'], self.b.auth.phone_id)


# ------------------------------------------------------------- tunnels
class FakeSock(object):
    created = []

    def __init__(self, *a):
        self.sent = ''
        self.recv_cb = None
        self.connect_cb = None
        self.accept_cb = None
        self.bound = None
        self.shut = 0
        self.send_sync = 1
        FakeSock.created.append(self)

    def connect(self, addr, cb):
        self.addr = addr
        self.connect_cb = cb

    def bind(self, addr):
        self.bound = addr

    def listen(self, n):
        pass

    def accept(self, cb):
        self.accept_cb = cb

    def recv(self, n, flags, cb):
        self.recv_cb = cb

    def send(self, data, flags, cb):
        self.sent = self.sent + data
        return len(data)

    def shutdown(self, how):
        self.shut = 1


class FakeSocketModule(object):
    AF_INET = 2
    SOCK_STREAM = 1

    def socket(self, *a):
        return FakeSock()

    def gethostbyname(self, host):
        if host == 'nowhere':
            raise IOError('no such host')
        return '10.0.0.5'


class Tunnels(Base):
    def setUp(self):
        Base.setUp(self)
        tunnel_mod.socket = FakeSocketModule()
        FakeSock.created = []
        self.c = self.connect()
        self.c.feed(req(0, 'link.relay', token=self.b.auth.relay_token))
        self.b.arm_recv()

    def test_forward_open_data_ack_close(self):
        r = self.ask(self.c, 5, 'chan.open', id=1, host='example.com', port=80)
        self.assertEqual(r, [])                        # answered once connected
        s = FakeSock.created[-1]
        self.assertEqual(s.addr, ('10.0.0.5', 80))
        s.connect_cb(None)
        r = reply(self.c)
        self.assertEqual((r[0][0], r[0][1], r[0][2]['id']), (proto.TYPE_RES, 5, 1))
        # PC -> phone: written and acknowledged
        self.c.feed(proto.pack(proto.TYPE_CHAN, 1, 'GET / HTTP/1.0\r\n\r\n'))
        self.b.arm_recv()
        self.assertEqual(s.sent, 'GET / HTTP/1.0\r\n\r\n')
        r = reply(self.c)
        self.assertEqual((r[0][0], r[0][1], r[0][2]), (proto.TYPE_ACK, 1, '18'))
        # phone -> PC
        s.recv_cb('HTTP/1.0 200 OK\r\n')
        r = reply(self.c)
        self.assertEqual((r[0][0], r[0][1], r[0][2]), (proto.TYPE_CHAN, 1, 'HTTP/1.0 200 OK\r\n'))
        # remote end closes: empty CHAN to the PC
        s.recv_cb('')
        r = reply(self.c)
        self.assertEqual((r[0][0], r[0][1], r[0][2]), (proto.TYPE_CHAN, 1, ''))
        self.assertTrue(s.shut)
        self.assertEqual(self.b.tunnels.chans, {})

    def test_window_pauses_reads_until_ack(self):
        self.ask(self.c, 5, 'chan.open', id=2, host='127.0.0.1', port=7)
        s = FakeSock.created[-1]
        s.connect_cb(None)
        reply(self.c)
        block = 'x' * 8192
        for i in range(tunnel_mod.WINDOW / 8192):
            cb, s.recv_cb = s.recv_cb, None
            cb(block)
        self.assertEqual(s.recv_cb, None)              # paused at the window
        reply(self.c)
        self.c.feed(proto.pack(proto.TYPE_ACK, 2, str(tunnel_mod.WINDOW)))
        self.assertNotEqual(s.recv_cb, None)           # resumed

    def test_open_errors(self):
        r = self.ask(self.c, 5, 'chan.open', id=1, host='nowhere', port=80)
        self.assertEqual(r[0][0], proto.TYPE_ERR)
        r = self.ask(self.c, 6, 'chan.open', id=40000, host='x', port=80)
        self.assertEqual(r[0][0], proto.TYPE_ERR)
        for cid in range(1, tunnel_mod.MAX_CHANNELS + 1):
            self.ask(self.c, 10 + cid, 'chan.open', id=cid, host='a', port=80)
        r = self.ask(self.c, 20, 'chan.open', id=99, host='a', port=80)
        self.assertTrue(r[0][2]['error'].find('too many') >= 0)
        s = FakeSock.created[-1]
        s.connect_cb((IOError, IOError('refused')))
        r = reply(self.c)
        self.assertEqual(r[0][0], proto.TYPE_ERR)

    def test_reverse_listen_accept_and_drop(self):
        r = self.ask(self.c, 7, 'chan.listen', port=8080)
        self.assertEqual(r[0][2]['port'], 8080)
        lis = FakeSock.created[-1]
        self.assertEqual(lis.bound, ('127.0.0.1', 8080))
        app = FakeSock()
        lis.accept_cb((app, '1.0.0.127'))
        r = reply(self.c)
        self.assertEqual((r[0][1], r[0][2]['event'], r[0][2]['id']), (7, 'accept', 0x8000))
        app.recv_cb('CONNECT a:443 HTTP/1.1\r\n\r\n')
        r = reply(self.c)
        self.assertEqual((r[0][0], r[0][1]), (proto.TYPE_CHAN, 0x8000))
        # the PC goes away: channels close, the port refuses connections
        self.b.drop_client()
        self.assertTrue(app.shut)
        late = FakeSock()
        lis.accept_cb((late, '1.0.0.127'))
        self.assertTrue(late.shut)
        # a new client listens again on the same socket
        c2 = self.connect()
        c2.feed(req(0, 'link.relay', token=self.b.auth.relay_token))
        self.b.arm_recv()
        r = self.ask(c2, 3, 'chan.listen', port=8080)
        self.assertEqual(r[0][0], proto.TYPE_RES)
        self.assertTrue(FakeSock.created[-1] is late)  # no new socket was made

    def test_chan_frames_need_auth(self):
        self.b.drop_client()
        c = self.connect()
        r = self.ask(c, 1, 'chan.open', id=1, host='a', port=80)
        self.assertEqual(r[0][0], proto.TYPE_ERR)
        c.feed(proto.pack(proto.TYPE_CHAN, 1, 'x'))
        self.assertEqual(reply(c), [])


class Vectors(unittest.TestCase):
    def test_same_keys_as_the_pc(self):
        # numbers from tests/test_link.py (symbiolink.auth on Python 3)
        P, G, M, N, MINV, NINV = auth_mod.group()
        x = long(0x1234567890abcdef1234567890abcdef)
        X = (pow(G, x, P) * pow(M, long(123456), P)) % P
        Y, Z = auth_mod.spake2_phone(long(0xfedcba0987654321fedcba0987654321), 123456, X)
        keys = auth_mod.pair_keys('0011223344556677', '8899aabbccddeeff', 123456,
                                  auth_mod.long_hex(X), auth_mod.long_hex(Y),
                                  auth_mod.long_hex(Z))
        self.assertEqual(keys[1:], ('337ceeeebb7d8e2a410fbfb74bad8d76',
                                    'e201cef656fad5e24c6e46429405bd68',
                                    '6adc9c8c169f7e4b1b10db44e4941efe'))
        self.assertEqual(auth_mod.auth_macs('00112233445566778899aabbccddeeff', 'c' * 32,
                                            'd' * 32, '0011223344556677', '8899aabbccddeeff'),
                         ('1f014083204f330e9c3a4ae2d0b3f077',
                          '97146252b9c05b1f49817c65da75f3db'))

    def test_hmac_md5_rfc2104(self):
        self.assertEqual(auth_mod.hexlify(auth_mod.hmac_md5('\x0b' * 16, 'Hi There')),
                         '9294727a3638bb1c13f48ef8158bfc9d')
        self.assertEqual(auth_mod.hexlify(auth_mod.hmac_md5('Jefe', 'what do ya want for nothing?')),
                         '750c783e6ab0b503eaa86e310a5db738')


if __name__ == '__main__':
    try:
        unittest.main()
    finally:
        shutil.rmtree(TMP, True)

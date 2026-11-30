"""Pairing, authentication, port forwarding, target selection and the
libusb transport, against tests/fake_link.py (no phone needed)."""

import http.server
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, HERE)

from fake_link import FakeLinkPhone  # noqa: E402
from symbiolink import auth as A  # noqa: E402
from symbiolink import proto, targets, transport, tunnel  # noqa: E402
from symbiolink.device import RemoteError, connect  # noqa: E402


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class EchoServer:
    def __init__(self):
        self.srv = socket.socket()
        self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.srv.bind(("127.0.0.1", 0))
        self.srv.listen(8)
        self.port = self.srv.getsockname()[1]
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        while True:
            try:
                c, _ = self.srv.accept()
            except OSError:
                return
            threading.Thread(target=self._echo, args=(c,), daemon=True).start()

    def _echo(self, c):
        with c:
            while True:
                d = c.recv(65536)
                if not d:
                    return
                c.sendall(d)

    def close(self):
        self.srv.close()


def recv_exact(sock, n, timeout=10):
    sock.settimeout(timeout)
    out = b""
    while len(out) < n:
        d = sock.recv(n - len(out))
        if not d:
            break
        out += d
    return out


class Crypto(unittest.TestCase):
    def test_constants_match_the_phone(self):
        src = open(os.path.join(ROOT, "phone", "server", "auth.py")).read()
        for name in ("P_HEX", "M_HEX", "N_HEX", "MINV_HEX", "NINV_HEX"):
            start = src.index(name + " = (")
            body = src[start:src.index(")", start)]
            text = "".join(part.split("'")[1] for part in body.split("\n")[1:] if "'" in part)
            self.assertEqual(int(text, 16), int(getattr(A, name), 16), name)
        self.assertEqual(A.M * A.MINV % A.P, 1)
        self.assertEqual(A.N * A.NINV % A.P, 1)

    def test_spake2_agrees_and_wrong_code_differs(self):
        x, X = A.spake2_pc_start(123456)
        y = 0xabcdef
        Y, z_phone = A.spake2_phone(y, 123456, X)
        self.assertEqual(A.spake2_pc_finish(x, 123456, Y), z_phone)
        Y2, z2 = A.spake2_phone(y, 654321, X)
        self.assertNotEqual(A.spake2_pc_finish(x, 123456, Y2), z2)

    def test_vectors_shared_with_the_phone_test(self):
        # Same numbers as tests/test_phone_link.py (Python 2, phone code).
        x, X = A.spake2_pc_start(123456, x=0x1234567890abcdef1234567890abcdef)
        Y, Z = A.spake2_phone(0xfedcba0987654321fedcba0987654321, 123456, X)
        keys = A.pair_keys("0011223344556677", "8899aabbccddeeff", 123456,
                           A.long_hex(X), A.long_hex(Y), A.long_hex(Z))
        self.assertEqual(keys[1:], ("337ceeeebb7d8e2a410fbfb74bad8d76",
                                    "e201cef656fad5e24c6e46429405bd68",
                                    "6adc9c8c169f7e4b1b10db44e4941efe"))
        self.assertEqual(A.auth_macs("00112233445566778899aabbccddeeff", "c" * 32, "d" * 32,
                                     "0011223344556677", "8899aabbccddeeff"),
                         ("1f014083204f330e9c3a4ae2d0b3f077",
                          "97146252b9c05b1f49817c65da75f3db"))

    def test_code_parsing(self):
        self.assertEqual(A.code_to_w("012 345"), 12345)
        with self.assertRaises(A.AuthError):
            A.code_to_w("12345")


class Base(unittest.TestCase):
    phone_kw = {}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = tempfile.TemporaryDirectory()
        self.old_cfg = os.environ.get("XDG_CONFIG_HOME")
        os.environ["XDG_CONFIG_HOME"] = self.cfg.name
        kw = dict(code=123456)
        kw.update(self.phone_kw)
        self.phone = FakeLinkPhone(self.tmp.name, port=free_port(), **kw)
        self.phone.start()
        self.addr = "127.0.0.1:%d" % self.phone.port

    def tearDown(self):
        self.phone.stop()
        if self.old_cfg is None:
            os.environ.pop("XDG_CONFIG_HOME", None)
        else:
            os.environ["XDG_CONFIG_HOME"] = self.old_cfg
        self.tmp.cleanup()
        self.cfg.cleanup()

    def pair(self, code="123 456"):
        dev = connect(self.addr, 0, hello=False)
        store = A.KeyStore()
        dev.hello(pc_id=store.pc_id)
        try:
            return A.pair(dev, store, lambda info: code)
        finally:
            dev.close()

    def cli(self, *argv, stdin=None):
        env = dict(os.environ, PYTHONPATH=os.path.join(ROOT, "src"))
        proc = subprocess.run([sys.executable, "-m", "symbiolink.cli", "-s", self.addr] + list(argv),
                              capture_output=True, text=True, env=env, timeout=60, input=stdin)
        return proc.returncode, proc.stdout + proc.stderr


class Pairing(Base):
    def test_unpaired_client_is_refused(self):
        with self.assertRaises(A.NotPaired):
            connect(self.addr, 0)
        dev = connect(self.addr, 0, hello=False)
        dev.hello()
        with self.assertRaises(RemoteError) as cm:
            dev.request("fs.list", path="C:\\")
        self.assertIn("not paired", str(cm.exception))
        dev.close()

    def test_old_client_gets_a_clear_error(self):
        dev = connect(self.addr, 0, hello=False)
        with self.assertRaises(RemoteError) as cm:
            dev.request("hello", client="symdb", proto=1)
        self.assertIn("too old", str(cm.exception))
        dev.close()

    def test_pair_then_authenticated_session(self):
        phone_id = self.pair()
        self.assertEqual(phone_id, self.phone.phone_id)
        dev = connect(self.addr, 0)
        self.assertEqual(dev.auth_info["state"], "ok")
        self.assertIn("caps", dev.hello_info)
        self.assertIn("entries", dev.ls("C:\\"))
        dev.close()

    def test_wrong_code_fails_and_does_not_store(self):
        with self.assertRaises(A.AuthError):
            self.pair("000 001")
        self.assertEqual(self.phone.keys, {})
        self.assertIsNone(A.KeyStore().key_for(self.phone.phone_id))

    def test_wrong_key_is_refused(self):
        self.pair()
        store = A.KeyStore()
        store.store(self.phone.phone_id, "00" * 16)
        with self.assertRaises(RemoteError) as cm:
            connect(self.addr, 0)
        self.assertIn("authentication failed", str(cm.exception))

    def test_fake_phone_cannot_impersonate(self):
        # A phone that accepts any MAC but does not know the key: the PC
        # must reject its answer.
        self.pair()
        self.phone.op_auth = lambda seq, args: self.phone.send_json(
            proto.TYPE_RES, seq, {"ok": True, "mac": "11" * 16})
        with self.assertRaises(A.AuthError) as cm:
            connect(self.addr, 0)
        self.assertIn("not the phone", str(cm.exception))

    def test_cli_pair_info_unpair(self):
        rc, out = self.cli("shell", "info")
        self.assertEqual(rc, 2, out)
        self.assertIn("symdb pair", out)
        rc, out = self.cli("pair", "--code", "123456")
        self.assertEqual(rc, 0, out)
        self.assertIn("paired", out)
        rc, out = self.cli("shell", "info")
        self.assertEqual(rc, 0, out)
        rc, out = self.cli("paired")
        self.assertIn(self.phone.phone_id, out)
        rc, out = self.cli("unpair")
        self.assertEqual(rc, 0, out)
        self.assertEqual(self.phone.keys, {})
        rc, out = self.cli("shell", "info")
        self.assertEqual(rc, 2, out)

    def test_cli_pair_reads_code_from_stdin(self):
        rc, out = self.cli("pair", stdin="123456\n")
        self.assertEqual(rc, 0, out)


class TrustedUsb(Base):
    phone_kw = {"trusted": True}

    def test_pairing_needs_no_code_and_commands_work_unpaired(self):
        dev = connect(self.addr, 0)
        self.assertTrue(dev.auth_info["trusted"])
        dev.close()
        rc, out = self.cli("pair")
        self.assertEqual(rc, 0, out)
        self.assertIn("without a code", out)
        self.assertEqual(self.phone.shown_codes, [])


class OpenServer(Base):
    phone_kw = {"require_auth": False}

    def test_pair_on_server_without_pairing(self):
        # require_auth False still reports auth (state ok); a 0.5 server
        # has no auth object at all: emulate by dropping it.
        orig = self.phone.op_hello

        def old_hello(seq, args):
            self.phone.send_json(proto.TYPE_RES, seq, {"ok": True, "proto": 1,
                                                        "server": "symbiolink 0.5.9",
                                                        "device": {"model": "x"}})
        self.phone.op_hello = old_hello
        dev = connect(self.addr, 0)
        self.assertEqual(dev.auth_info, {})
        dev.close()
        rc, out = self.cli("pair", "--code", "123456")
        self.assertEqual(rc, 1, out)
        self.assertIn("no pairing", out)
        self.phone.op_hello = orig


class Tunnels(Base):
    phone_kw = {"trusted": True}

    def setUp(self):
        super().setUp()
        self.echo = EchoServer()
        self.dev = connect(self.addr, 0)
        self.mux = tunnel.Mux(self.dev, log=lambda m: None)

    def tearDown(self):
        self.mux.close()
        self.echo.close()
        super().tearDown()

    def test_forward_echo_large(self):
        fwd = tunnel.Forward(self.mux, ("127.0.0.1", 0), "127.0.0.1", self.echo.port)
        blob = os.urandom(300000)          # several windows
        with socket.create_connection(fwd.local) as c:
            threading.Thread(target=c.sendall, args=(blob,), daemon=True).start()
            self.assertEqual(recv_exact(c, len(blob)), blob)
        fwd.close()

    def test_forward_two_channels_and_close(self):
        fwd = tunnel.Forward(self.mux, ("127.0.0.1", 0), "127.0.0.1", self.echo.port)
        a = socket.create_connection(fwd.local)
        b = socket.create_connection(fwd.local)
        a.sendall(b"alpha")
        b.sendall(b"beta")
        self.assertEqual(recv_exact(b, 4), b"beta")
        self.assertEqual(recv_exact(a, 5), b"alpha")
        a.close()
        b.close()
        deadline = time.time() + 5
        while (self.mux.chans or self.phone.chans) and time.time() < deadline:
            time.sleep(0.05)
        self.assertEqual(self.mux.chans, {})
        self.assertEqual(self.phone.chans, {})

    def test_forward_to_unreachable_closes_local(self):
        fwd = tunnel.Forward(self.mux, ("127.0.0.1", 0), "127.0.0.1", free_port())
        with socket.create_connection(fwd.local) as c:
            c.settimeout(10)
            self.assertEqual(c.recv(10), b"")

    def test_reverse_echo(self):
        pport = free_port()
        tunnel.Reverse(self.mux, pport, ("127.0.0.1", self.echo.port))
        with socket.create_connection(("127.0.0.1", pport)) as c:
            c.sendall(b"hello reverse")
            self.assertEqual(recv_exact(c, 13), b"hello reverse")

    def test_proxy_http_and_connect(self):
        class H(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                body = ("path=%s host=%s" % (self.path, self.headers.get("Host"))).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass
        web = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=web.serve_forever, daemon=True).start()
        px = tunnel.Proxy()
        pport = free_port()
        tunnel.Reverse(self.mux, pport, px.server_address)
        try:
            with socket.create_connection(("127.0.0.1", pport)) as c:
                c.sendall(b"GET http://127.0.0.1:%d/a?b=1 HTTP/1.1\r\nHost: 127.0.0.1:%d\r\n"
                          b"Proxy-Connection: keep-alive\r\n\r\n" % (web.server_port, web.server_port))
                c.settimeout(10)
                data = b""
                while True:
                    d = c.recv(4096)
                    if not d:
                        break
                    data += d
            self.assertIn(b"200", data.split(b"\r\n")[0])
            self.assertIn(b"path=/a?b=1", data)
            with socket.create_connection(("127.0.0.1", pport)) as c:
                c.sendall(b"CONNECT 127.0.0.1:%d HTTP/1.1\r\n\r\n" % self.echo.port)
                head = b""
                while not head.endswith(b"\r\n\r\n"):
                    head += recv_exact(c, 1)
                self.assertIn(b"200", head)
                c.sendall(b"tls-bytes")
                self.assertEqual(recv_exact(c, 9), b"tls-bytes")
        finally:
            web.shutdown()
            px.shutdown()

    def test_link_drop_ends_mux(self):
        self.phone._conn.shutdown(socket.SHUT_RDWR)
        self.assertTrue(self.mux.closed.wait(5))


class Specs(unittest.TestCase):
    def test_normalize(self):
        self.assertEqual(targets.normalize_spec("3F2A9C0D11E4B7A8"), "id:3f2a9c0d11e4b7a8")
        self.assertEqual(targets.normalize_spec("00:1d:fd:8a:ad:44"), "bt:00:1D:FD:8A:AD:44")
        self.assertEqual(targets.normalize_spec("00:1d:fd:8a:ad:44/3"), "bt:00:1D:FD:8A:AD:44/3")
        self.assertEqual(targets.normalize_spec("192.168.1.8"), "192.168.1.8")
        self.assertEqual(targets.normalize_spec("usb"), "usb")

    def test_bt_spec(self):
        t = transport.BtTransport.from_spec("bt:00:1d:fd:8a:ad:44/5")
        self.assertEqual((t.addr, t.channel), ("00:1D:FD:8A:AD:44", 5))
        self.assertIsNone(transport.BtTransport.from_spec("bt:00:1D:FD:8A:AD:44").channel)
        with self.assertRaises(ValueError):
            transport.BtTransport.from_spec("bt:nope")

    def test_parse_tcp(self):
        self.assertEqual(tunnel.parse_tcp("tcp:8080"), ("127.0.0.1", 8080))
        self.assertEqual(tunnel.parse_tcp("example.com:80", need_host=True), ("example.com", 80))
        with self.assertRaises(ValueError):
            tunnel.parse_tcp("tcp:80", need_host=True)


class SelectById(Base):
    phone_kw = {"trusted": True}

    def test_id_resolves_to_last_address(self):
        dev = connect(self.addr, 0)      # notes nothing: not paired yet
        dev.close()
        self.pair()
        connect(self.addr, 0).close()    # remembers "last" for the paired phone
        self.assertEqual(A.KeyStore().phones()[self.phone.phone_id]["last"], self.addr)
        dev = connect("id:" + self.phone.phone_id, 0)
        self.assertEqual(dev.phone_id, self.phone.phone_id)
        dev.close()
        rc, out = self.cli("devices", "--no-probe", "--wait", "0.2")
        self.assertIn(rc, (0, 1))


# ------------------------------------------------------------- libusb
class FakeEp:
    def __init__(self, addr):
        self.bEndpointAddress = addr


class FakeIntf:
    def __init__(self, num, cls, sub=0, proto_=0, alt=0, eps=()):
        self.bInterfaceNumber = num
        self.bInterfaceClass = cls
        self.bInterfaceSubClass = sub
        self.bInterfaceProtocol = proto_
        self.bAlternateSetting = alt
        self.eps = list(eps)
        self.bNumEndpoints = len(self.eps)

    def __iter__(self):
        return iter(self.eps)


class FakeCfg(list):
    def __getitem__(self, key):
        if isinstance(key, tuple):
            for i in self:
                if (i.bInterfaceNumber, i.bAlternateSetting) == key:
                    return i
            raise KeyError(key)
        return list.__getitem__(self, key)


def fake_usb_module(cfg, inbox, outbox):
    usb = types.ModuleType("usb")
    core = types.ModuleType("usb.core")
    util = types.ModuleType("usb.util")

    class USBError(Exception):
        errno = None

    class USBTimeoutError(USBError):
        pass

    class NoBackendError(Exception):
        pass

    class Dev:
        bus, address = 1, 7
        ctrl = []

        def get_active_configuration(self):
            return cfg

        def set_configuration(self):
            pass

        def is_kernel_driver_active(self, n):
            return n in (12, 13)

        def detach_kernel_driver(self, n):
            pass

        def attach_kernel_driver(self, n):
            pass

        def set_interface_altsetting(self, interface, alternate_setting):
            pass

        def ctrl_transfer(self, *a):
            Dev.ctrl.append(a[:4])

    class InEp(FakeEp):
        def read(self, n, timeout):
            if inbox:
                return bytearray(inbox.pop(0))
            time.sleep(timeout / 1000.0)
            raise USBTimeoutError("timeout")

    class OutEp(FakeEp):
        def write(self, data, timeout):
            outbox.append(bytes(data))
            return len(data)

    for i in cfg:
        i.eps = [InEp(e.bEndpointAddress) if e.bEndpointAddress & 0x80 else OutEp(e.bEndpointAddress)
                 for e in i.eps]
    core.USBError, core.USBTimeoutError, core.NoBackendError = USBError, USBTimeoutError, NoBackendError
    core.find = lambda find_all=False, idVendor=None, **kw: [Dev()]
    util.ENDPOINT_IN, util.ENDPOINT_OUT = 0x80, 0x00
    util.endpoint_direction = lambda a: a & 0x80
    util.find_descriptor = lambda intf, custom_match: next((e for e in intf if custom_match(e)), None)
    util.claim_interface = util.release_interface = lambda d, n: None
    util.dispose_resources = lambda d: None
    usb.core, usb.util = core, util
    return usb, Dev


class UsbLib(unittest.TestCase):
    def n82_config(self):
        # the N82 in PC Suite mode: ACM::0 = 10/11 (protocol 1), ACM::1 = 12/13 (255)
        return FakeCfg([
            FakeIntf(3, 10, alt=0), FakeIntf(3, 10, alt=1, eps=[FakeEp(0x82), FakeEp(0x03)]),
            FakeIntf(10, 2, 2, 1, eps=[FakeEp(0x84)]),
            FakeIntf(11, 10, eps=[FakeEp(0x8B), FakeEp(0x0C)]),
            FakeIntf(12, 2, 2, 255, eps=[FakeEp(0x85)]),
            FakeIntf(13, 10, eps=[FakeEp(0x8C), FakeEp(0x0D)]),
        ])

    def test_picks_the_vendor_protocol_port_and_moves_bytes(self):
        inbox, outbox = [], []
        usb, Dev = fake_usb_module(self.n82_config(), inbox, outbox)
        saved = {k: sys.modules.get(k) for k in ("usb", "usb.core", "usb.util")}
        sys.modules.update({"usb": usb, "usb.core": usb.core, "usb.util": usb.util})
        try:
            t = transport.UsbLibTransport(None, timeout=1.0).open()
            self.assertEqual((t.comm, t.data), (12, 13))
            self.assertIn((0x21, 0x22, 3, 12), Dev.ctrl)       # DTR|RTS up
            t.sendall(b"x" * 20000)
            self.assertEqual(b"".join(outbox), b"x" * 20000)
            inbox.append(b"abcdef")
            self.assertEqual(t.recv(4), b"abcd")
            self.assertEqual(t.recv(4), b"ef")
            with self.assertRaises(socket.timeout):
                t.recv(4)
            t.close()
            self.assertIn((0x21, 0x22, 0, 12), Dev.ctrl)       # DTR|RTS down
        finally:
            for k, v in saved.items():
                if v is None:
                    sys.modules.pop(k, None)
                else:
                    sys.modules[k] = v

    def test_missing_pyusb_explains_the_extra(self):
        saved = sys.modules.get("usb")
        sys.modules["usb"] = None
        try:
            with self.assertRaises(OSError) as cm:
                transport.UsbLibTransport().open()
            self.assertIn("symbiolink[usb]", str(cm.exception))
        finally:
            if saved is None:
                sys.modules.pop("usb", None)
            else:
                sys.modules["usb"] = saved


if __name__ == "__main__":
    unittest.main()

"""FakePhone with the 0.6 link features: pairing/auth and port forwarding.

Mirrors phone/server/auth.py and tunnel.py closely enough to test the PC
side (symdb pair/unpair, the challenge-response, forward/reverse/proxy).
The SPAKE2 and HMAC math is shared with the PC (symbiolink.auth); the phone
implementation is cross-checked with fixed vectors in test_phone_link.py.
"""

import hmac
import os
import secrets
import socket
import sys
import threading

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))

from symbiolink import auth as A  # noqa: E402
from symbiolink import proto  # noqa: E402

from fake_phone import FakePhone  # noqa: E402

OPEN_OPS = ("hello", "auth", "pair.begin", "pair.exchange", "pair.confirm", "link.relay")


class FakeLinkPhone(FakePhone):
    def __init__(self, root, require_auth=True, trusted=False, code=None, **kw):
        super().__init__(root, **kw)
        self.require_auth = require_auth
        self.trusted = trusted              # pretend every client is the USB relay
        self.fixed_code = code              # e.g. 123456 for tests
        self.phone_id = secrets.token_hex(8)
        self.keys = {}                      # pc_id -> key hex
        self.shown_codes = []
        self.pairing = None
        self.chans = {}
        self.listeners = {}
        self.next_rev = 0x8000

    # ------------------------------------------------------------ session
    def handle(self, conn):
        self.sess = {"authed": not self.require_auth or self.trusted,
                     "trusted": self.trusted, "challenge": secrets.token_hex(16),
                     "pc_id": None}
        try:
            super().handle(conn)
        finally:
            for ch in list(self.chans.values()):
                self._close_chan(ch, notify=False)
            for lis in self.listeners.values():
                lis["active"] = False

    def _handle(self, conn):
        while True:
            frame = proto.read_frame(conn)
            if frame.ftype in (proto.TYPE_CHAN, proto.TYPE_ACK):
                if self.sess["authed"]:
                    self.on_chan_frame(frame)
                continue
            if frame.ftype == proto.TYPE_DATA:
                if not self.sess["authed"]:
                    self.send_json(proto.TYPE_ERR, frame.seq, {"error": "not paired"})
                    continue
                self.on_data(frame.payload)
            elif frame.ftype == proto.TYPE_REQ:
                self.on_request(frame)
            else:
                self.send_json(proto.TYPE_ERR, frame.seq, {"error": "unexpected frame"})

    def on_request(self, frame):
        op = (frame.json or {}).get("op")
        if not self.sess["authed"] and op not in OPEN_OPS:
            self.send_json(proto.TYPE_ERR, frame.seq, {
                "error": "not paired: this PC is not paired with the phone (run 'symdb pair')"})
            return
        super().on_request(frame)

    # --------------------------------------------------------------- auth
    def op_hello(self, seq, args):
        if not self.sess["authed"] and int(args.get("hello", 1)) < 2:
            self.send_json(proto.TYPE_ERR, seq, {"error": "pairing required: this "
                                                 "symdb/symcast is too old"})
            return
        if self.sess["authed"]:
            res = {"ok": True, "proto": 1, "server": self.server,
                   "device": {"model": self.model, "platform": "fake", "screen": [240, 320]},
                   "caps": self.caps()}
        else:
            res = {"ok": True, "proto": 1, "server": self.server,
                   "device": {"model": self.model}}
        res["hello"] = 2
        res["auth"] = {"state": "ok" if self.sess["authed"] else "required",
                       "phone_id": self.phone_id, "challenge": self.sess["challenge"],
                       "paired": args.get("pc_id") in self.keys,
                       "trusted": self.sess["trusted"], "via": "fake"}
        self.send_json(proto.TYPE_RES, seq, res)

    def op_auth(self, seq, args):
        pc_id = args.get("pc_id")
        challenge, self.sess["challenge"] = self.sess["challenge"], secrets.token_hex(16)
        key = self.keys.get(pc_id)
        if key is None:
            raise ValueError("not paired: this PC is not paired with the phone")
        want, answer = A.auth_macs(key, challenge, args.get("nonce"), pc_id, self.phone_id)
        if not hmac.compare_digest(want, str(args.get("mac"))):
            raise ValueError("authentication failed: the pairing key does not match")
        self.sess["authed"] = True
        self.sess["pc_id"] = pc_id
        self.send_json(proto.TYPE_RES, seq, {"ok": True, "mac": answer, "phone_id": self.phone_id})

    def op_pair_begin(self, seq, args):
        w = 0 if self.sess["trusted"] else (
            self.fixed_code if self.fixed_code is not None else secrets.randbelow(1000000))
        self.pairing = {"w": w, "pc_id": args["pc_id"], "tries": 0, "key": None}
        if not self.sess["trusted"]:
            self.shown_codes.append("%06d" % w)
        self.send_json(proto.TYPE_RES, seq, {"ok": True, "phone_id": self.phone_id,
                                             "code_required": not self.sess["trusted"],
                                             "tries": 3, "expires_s": 120})

    def op_pair_exchange(self, seq, args):
        p = self.pairing
        if p is None:
            raise ValueError("no pairing in progress")
        p["tries"] += 1
        if p["tries"] > 3:
            self.pairing = None
            raise ValueError("too many wrong codes: run symdb pair again")
        x_pub = int(args["x"], 16)
        y = secrets.randbits(256)
        y_pub, z = A.spake2_phone(y, p["w"], x_pub)
        _k, phone_conf, pc_conf, key = A.pair_keys(p["pc_id"], self.phone_id, p["w"],
                                                   A.long_hex(x_pub), A.long_hex(y_pub),
                                                   A.long_hex(z))
        p["pc_conf"], p["key"] = pc_conf, key
        self.send_json(proto.TYPE_RES, seq, {"ok": True, "y": A.long_hex(y_pub),
                                             "confirm": phone_conf})

    def op_pair_confirm(self, seq, args):
        p = self.pairing
        if p is None or not p.get("key"):
            raise ValueError("pair.exchange first")
        if args.get("confirm") != p["pc_conf"]:
            p["key"] = None
            if p["tries"] >= 3:
                self.pairing = None
                raise ValueError("wrong code; no tries left: run symdb pair again")
            raise ValueError("wrong code (%d of 3 tries left)" % (3 - p["tries"]))
        self.keys[p["pc_id"]] = p["key"]
        self.sess["authed"] = True
        self.sess["pc_id"] = p["pc_id"]
        self.pairing = None
        self.send_json(proto.TYPE_RES, seq, {"ok": True, "phone_id": self.phone_id})

    def op_pair_list(self, seq, args):
        self.send_json(proto.TYPE_RES, seq, {"ok": True, "pcs": [
            {"pc_id": k, "name": "pc", "self": k == self.sess["pc_id"]} for k in self.keys]})

    def op_pair_forget(self, seq, args):
        if args.get("all"):
            n = len(self.keys)
            self.keys.clear()
        else:
            n = 1 if self.keys.pop(args.get("pc_id") or self.sess["pc_id"], None) else 0
        self.send_json(proto.TYPE_RES, seq, {"ok": True, "forgotten": n})

    def op_link_relay(self, seq, args):
        pass                                    # no reply, like the phone

    # ------------------------------------------------------------ tunnels
    def op_chan_open(self, seq, args):
        cid = int(args["id"])
        try:
            sock = socket.create_connection((args.get("host", "127.0.0.1"), int(args["port"])), 5)
        except OSError as exc:
            raise ValueError("connect %s:%s failed: %s" % (args.get("host"), args["port"], exc))
        self._add_chan(cid, sock)
        self.send_json(proto.TYPE_RES, seq, {"ok": True, "id": cid})

    def op_chan_listen(self, seq, args):
        port = int(args["port"])
        lis = self.listeners.get(port)
        if lis is None:
            srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                srv.bind(("127.0.0.1", port))
            except OSError as exc:
                raise ValueError("listen on 127.0.0.1:%d failed: %s" % (port, exc))
            srv.listen(4)
            lis = self.listeners[port] = {"sock": srv}
            threading.Thread(target=self._accept_loop, args=(port,), daemon=True).start()
        lis["seq"], lis["active"] = seq, True
        self.send_json(proto.TYPE_RES, seq, {"ok": True, "port": port})

    def _accept_loop(self, port):
        lis = self.listeners[port]
        while not self._stop.is_set():
            try:
                conn, _ = lis["sock"].accept()
            except OSError:
                return
            if not lis.get("active"):
                conn.close()
                continue
            cid = self.next_rev
            self.next_rev += 1
            self._add_chan(cid, conn, announce=(lis["seq"], port))

    def _add_chan(self, cid, sock, announce=None):
        ch = {"id": cid, "sock": sock, "open": True}
        self.chans[cid] = ch
        if announce is not None:
            self.send_json(proto.TYPE_RES, announce[0],
                           {"ok": True, "event": "accept", "id": cid, "port": announce[1]})
        threading.Thread(target=self._chan_reader, args=(ch,), daemon=True).start()

    def _chan_reader(self, ch):
        while ch["open"]:
            try:
                data = ch["sock"].recv(8192)
            except OSError:
                data = b""
            if not data:
                self._close_chan(ch, notify=True)
                return
            try:
                self.send_frame(proto.TYPE_CHAN, ch["id"], data)
            except OSError:
                return

    def on_chan_frame(self, frame):
        ch = self.chans.get(frame.seq)
        if ch is None or frame.ftype == proto.TYPE_ACK:
            return
        if not frame.payload:
            self._close_chan(ch, notify=False)
            return
        try:
            ch["sock"].sendall(frame.payload)
        except OSError:
            self._close_chan(ch, notify=True)
            return
        self.send_frame(proto.TYPE_ACK, ch["id"], str(len(frame.payload)).encode())

    def _close_chan(self, ch, notify):
        if not ch["open"]:
            return
        ch["open"] = False
        self.chans.pop(ch["id"], None)
        if notify:
            try:
                self.send_frame(proto.TYPE_CHAN, ch["id"], b"")
            except OSError:
                pass
        try:
            ch["sock"].shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        ch["sock"].close()

    def stop(self):
        for lis in self.listeners.values():
            try:
                lis["sock"].close()
            except OSError:
                pass
        super().stop()

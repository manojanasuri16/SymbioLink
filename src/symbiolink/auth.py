"""Pairing and authentication, PC side (see phone/server/auth.py).

Pairing: SPAKE2 over the RFC 3526 2048-bit MODP group, password = the
6-digit code the phone shows (no code over the trusted USB relay). Later
connections: mutual HMAC-MD5 challenge-response with the stored key.

Keys live in ``~/.config/symbiolink/keys.json``::

    {"pc_id": "<16 hex>", "phones": {"<phone_id>": {"key": "<32 hex>",
     "model": "Nokia N79", "paired_at": 1764460800, "last": "usb"}}}
"""

import hashlib
import hmac
import json
import os
import secrets
import socket
import time

HELLO_VERSION = 2
PAIRING = "spake2-modp2048-md5"

P_HEX = (
    "ffffffffffffffffc90fdaa22168c234c4c6628b80dc1cd129024e088a67cc74"
    "020bbea63b139b22514a08798e3404ddef9519b3cd3a431b302b0a6df25f1437"
    "4fe1356d6d51c245e485b576625e7ec6f44c42e9a637ed6b0bff5cb6f406b7ed"
    "ee386bfb5a899fa5ae9f24117c4b1fe649286651ece45b3dc2007cb8a163bf05"
    "98da48361c55d39a69163fa8fd24cf5f83655d23dca3ad961c62f356208552bb"
    "9ed529077096966d670c354e4abc9804f1746c08ca18217c32905e462e36ce3b"
    "e39e772c180e86039b2783a2ec07a28fb5c55df06f4c52c9de2bcbf695581718"
    "3995497cea956ae515d2261898fa051015728e5a8aacaa68ffffffffffffffff"
)
M_HEX = (
    "829a7ed84d9f47d4e0f16ff9a08909309b6c425e0516b6f281ffb516a6d84d5e"
    "bbf0b2c429e2cee53c9cb1c2390246cf55b901c65e8aa0acc5b97df73b4fb0b4"
    "f13069181ab5ae87e95bc9d174bf5c7ab62b8834060860529b0de0cb9d70cb7a"
    "d4125c813425fc25c2852807edaf164fdac8ecce74c489d7ae429bce7fafd098"
    "76ecd1b4d44f0c4302ee3570dc7d3a7e45d6877590e6f7cbc36774a5206be08f"
    "aab430fef424cef6638615a6dc306bad545852a0578446ffbaebf4e1fc3626ef"
    "c670ebdf24fc03e6b022c5e3762da751070df2755634a796bfd91bc9deb73898"
    "038ed944e8815a7e32504c5262167b16e91d839cca1f0dfb51378c1b0bf927ba"
)
N_HEX = (
    "559398e2d731a59021e536be32d835fed63dfa72de24c2d45be719e436a47c72"
    "5ac9e337e96d71b7cdef6935d084cb6cdba6cb3bd29f07cd9b5ac61bcad92de0"
    "f354c68cc1233ddef6fd56a5b0dc3912f97a06d8a164ee31159beb7fe6281825"
    "a2d4528a8afefcb1710b36b8ce743dd6954a19ed8db726d2d417111c3958abf8"
    "963f1fca0e586f5277697fd9bb1b044bd446352248d6c9fb8a4d417904f658e9"
    "b09832fc808a5d47c67ae4afa0329bfda2404a3ddb6d32d9b1ef668a281f2f38"
    "4c0002736754cc8473d502569efe26a58d0e892a3db153d1adfef5b4e973a846"
    "447903eb9bfe0a88fe91070b7dffcb70c0dcdb659276e039befd46a0678dff1"
)
MINV_HEX = (
    "87091ce42a28c99871059ebeb29b706e4c9924a6d5996a42fd9720a3bbd3ce06"
    "f58831ae55ac369d7b4b18017e76b596c635f1218ef5d95d8c516c0aede69406"
    "fb7ba713dd556af63a8f1fd8991d48455c46cd98938fe5951a7af1278176a35e"
    "8497ee6fb2ab7e5c63c5a2b86f9d70c005bd5d76e2d2d727b1d35864fcc69b77"
    "7bb722754b703d2ef26d7a0751e02aac15c8a151aef4157f958442974a0d6fce"
    "8ee7b972cae8519b323d6b62a37ecb85c0d5611e91f6da6ad31718a759a4e2b1"
    "7892f4b93ca758109d51e870835f910c05bcb20729e13531dd751c44bfb9ac93"
    "7d9ec7450eac70f2faf9a0cd4f48c1ceda8a44e53866529630ce9ad9f8b31bee"
)
NINV_HEX = (
    "518e88258f73bfa3ad25085f92719f432781d93a72417dbdcd68d0aef76b01ef"
    "b2f10adbc9f5b3baa72007657d84ef73465a4dc7423e6a1600d41502ebcf5f8a"
    "f2147587a673cf6f8e4abfe5e8e7d779e52831a4fb95eb32eaf7c08f99f66c30"
    "38abd2bc32f8aedb94c81d2c8bb68913a2b47dda9da196af2755c06a5672d9bd"
    "902f152844286d1d0cfc28fdee0a92251324a6c797b7418d8536e1b7a34be32c"
    "402e7c6f61b21b86900682dff0d8f5bbf842ba72308c92d99b214b616fb4fab0"
    "8881889bab5c9cbd0e1173aeab1fe98a29e0841abae9af98a68cab4010b88bbd"
    "2b5b74a1c498eae68de08879bde4d4d687bb0927384122339e647d3f120147fe"
)
P = int(P_HEX, 16)
G = 2
M = int(M_HEX, 16)
N = int(N_HEX, 16)
MINV = int(MINV_HEX, 16)
NINV = int(NINV_HEX, 16)


class AuthError(Exception):
    pass


class NotPaired(AuthError):
    pass


def hmac_md5(key, msg):
    return hmac.new(key, msg.encode("ascii") if isinstance(msg, str) else msg,
                    hashlib.md5).digest()


def long_hex(value):
    return format(value, "x")


def spake2_pc_start(w, x=None):
    """(x, X) for password w: X = G^x * M^w mod P."""
    if x is None:
        x = secrets.randbits(256) | 1
    return x, (pow(G, x, P) * pow(M, w, P)) % P


def spake2_pc_finish(x, w, y_pub):
    if not 1 < y_pub < P - 1:
        raise AuthError("bad public value from the phone")
    z = pow((y_pub * pow(NINV, w, P)) % P, x, P)
    if not 1 < z < P - 1:
        raise AuthError("bad shared value")
    return z


def spake2_phone(y, w, x_pub):
    """The phone's side (used by tests/fake_phone.py)."""
    if not 1 < x_pub < P - 1:
        raise AuthError("bad public value")
    y_pub = (pow(G, y, P) * pow(N, w, P)) % P
    z = pow((x_pub * pow(MINV, w, P)) % P, y, P)
    return y_pub, z


def pair_keys(pc_id, phone_id, w, x_hex, y_hex, z_hex):
    """(transcript key, phone confirm, pc confirm, long-term key hex) -
    byte-for-byte the same as phone/server/auth.py pair_keys."""
    t = "symbiolink-pair-1|%s|%s|%d|%s|%s|%s" % (pc_id, phone_id, w, x_hex, y_hex, z_hex)
    k = hashlib.md5(t.encode("ascii")).digest()
    return (k, hmac_md5(k, "phone-confirm").hex(), hmac_md5(k, "pc-confirm").hex(),
            hmac_md5(k, "long-term-key").hex())


def auth_macs(key_hex, challenge, nonce, pc_id, phone_id):
    key = bytes.fromhex(key_hex)
    pc = hmac_md5(key, "auth1|%s|%s|%s|%s" % (challenge, nonce, pc_id, phone_id))
    phone = hmac_md5(key, "auth2|%s|%s|%s|%s" % (nonce, challenge, phone_id, pc_id))
    return pc.hex(), phone.hex()


def code_to_w(code):
    digits = "".join(c for c in str(code) if c.isdigit())
    if len(digits) != 6:
        raise AuthError("the code has 6 digits (e.g. 123 456)")
    return int(digits)


# -------------------------------------------------------------- key store
def keys_path():
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
    return os.path.join(base, "symbiolink", "keys.json")


class KeyStore:
    def __init__(self, path=None):
        self.path = path or keys_path()
        self.data = {}
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                self.data = json.load(fh)
        except (OSError, ValueError):
            self.data = {}
        self.data.setdefault("phones", {})

    @property
    def pc_id(self):
        if not self.data.get("pc_id"):
            self.data["pc_id"] = secrets.token_hex(8)
            self.save()
        return self.data["pc_id"]

    def key_for(self, phone_id):
        entry = self.data["phones"].get(phone_id or "")
        return entry.get("key") if entry else None

    def phones(self):
        return dict(self.data["phones"])

    def store(self, phone_id, key, **extra):
        entry = self.data["phones"].setdefault(phone_id, {})
        entry.update({"key": key, "paired_at": int(time.time())})
        entry.update({k: v for k, v in extra.items() if v is not None})
        self.save()

    def note(self, phone_id, **extra):
        """Remember non-secret facts (model, last address) about a paired phone."""
        entry = self.data["phones"].get(phone_id)
        if entry is None:
            return
        changed = False
        for k, v in extra.items():
            if v is not None and entry.get(k) != v:
                entry[k] = v
                changed = True
        if changed:
            self.save()

    def forget(self, phone_id):
        removed = self.data["phones"].pop(phone_id, None) is not None
        if removed:
            self.save()
        return removed

    def save(self):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(self.data, fh, indent=2, sort_keys=True)
            fh.write("\n")
        os.replace(tmp, self.path)


def pc_name():
    try:
        return socket.gethostname()[:40] or "pc"
    except OSError:
        return "pc"


# ------------------------------------------------------------- handshakes
def authenticate(device, store, auth):
    """Answer the phone's hello challenge. Returns the phone's reply."""
    phone_id = auth.get("phone_id")
    key = store.key_for(phone_id)
    if not key:
        raise NotPaired(
            "this PC is not paired with the phone (id %s): run 'symdb pair' "
            "and type the code the phone shows" % phone_id)
    nonce = secrets.token_hex(16)
    want_pc, want_phone = auth_macs(key, auth["challenge"], nonce, store.pc_id, phone_id)
    res = device.request("auth", pc_id=store.pc_id, nonce=nonce, mac=want_pc)
    if not hmac.compare_digest(str(res.get("mac", "")), want_phone):
        raise AuthError("the phone answered with a wrong MAC: it is not the "
                        "phone this PC paired with (id %s)" % phone_id)
    return res


def pair(device, store, ask_code, name=None):
    """Run the pairing exchange on an open (hello'd) device.

    ask_code(info) returns the code typed by the user, or None to give up;
    it is called again after a wrong code while tries remain."""
    begin = device.request("pair.begin", pc_id=store.pc_id, name=name or pc_name())
    phone_id = begin["phone_id"]
    tries = int(begin.get("tries", 3))
    for attempt in range(tries):
        if begin.get("code_required", True):
            code = ask_code(begin)
            if code is None:
                raise AuthError("pairing cancelled")
            w = code_to_w(code)
        else:
            w = 0
        x, x_pub = spake2_pc_start(w)
        res = device.request_slow("pair.exchange", 60.0, x=long_hex(x_pub))
        y_pub = int(res["y"], 16)
        z = spake2_pc_finish(x, w, y_pub)
        _k, phone_conf, pc_conf, key = pair_keys(store.pc_id, phone_id, w, long_hex(x_pub),
                                                 long_hex(y_pub), long_hex(z))
        if hmac.compare_digest(str(res.get("confirm", "")), phone_conf):
            device.request("pair.confirm", confirm=pc_conf)
            model = ((device.hello_info or {}).get("device") or {}).get("model")
            store.store(phone_id, key, model=model)
            return phone_id
        # Wrong code: tell the phone (it counts the attempt) and retry.
        try:
            device.request("pair.confirm", confirm="0" * 32)
        except Exception as exc:  # RemoteError: "wrong code (n tries left)"
            if "no tries left" in str(exc) or "run symdb pair" in str(exc):
                raise AuthError("wrong code; the phone stopped this pairing "
                                "(wait 30 s, then run symdb pair again)")
        if attempt + 1 < tries:
            print("wrong code, try again (%d left)" % (tries - attempt - 1))
    raise AuthError("wrong code; the phone stopped this pairing (wait 30 s, then "
                    "run symdb pair again)")

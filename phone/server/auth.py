# Pairing and per-connection authentication for the SymbioLink server
# (PyS60 1.4.5 = Python 2.2: no hmac, no sha, no os.urandom, ints wrap at
# 32 bits; md5 and long integers are what the runtime offers).
#
# Pairing (once per PC) is SPAKE2 over the RFC 3526 2048-bit MODP group with
# the 6-digit code shown on the phone as the password, so
#  - someone sniffing the Wi-Fi learns nothing (Diffie-Hellman),
#  - an active attacker gets one guess per attempt (3 attempts per code),
#  - the code itself is never sent.
# Over the USB relay (proven by a per-install token, see link.relay) the code
# is skipped: the cable is the proof of physical access.
#
# Every later connection: the phone puts a fresh challenge in `hello`, the PC
# answers with HMAC-MD5(key, ...) and checks the phone's HMAC back (mutual).
# HMAC-MD5 is still a sound MAC (its security does not rest on MD5 collision
# resistance); PyS60 1.4.5 has no sha module.
#
# This authenticates who may send commands. It does not encrypt the session
# or MAC every frame (docs/PROTOCOL.md, "Pairing and security").

import md5
import os
import time

APP_UID = 'e7a3d601'
STORE_DIRS = ['C:\\private\\' + APP_UID + '\\', 'C:\\Data\\symbiolink\\']
KEYS_NAME = 'symbiolink_keys.txt'
ID_NAME = 'symbiolink_id.txt'
SEED_NAME = 'symbiolink_seed.bin'

PAIR_TIMEOUT_S = 120
PAIR_TRIES = 3
PAIR_COOLDOWN_S = 30
AUTH_FAILS_MAX = 5
HELLO_VERSION = 2            # hello args "hello": 2 = this client knows pairing
MAX_PCS = 16

# ops an unauthenticated connection may use
OPEN_OPS = ('hello', 'auth', 'pair.begin', 'pair.exchange', 'pair.confirm',
            'link.relay')

NOT_PAIRED = ("not paired: this PC is not paired with the phone "
              "(run 'symdb pair' and type the code the phone shows)")
OLD_CLIENT = ("pairing required: this symdb/symcast is too old for "
              "SymbioLink 0.6 (pip install -U symbiolink), then run "
              "'symdb pair'")


class AuthError(Exception):
    pass


# ------------------------------------------------------------------ helpers
def hexlify(data):
    out = []
    for ch in data:
        out.append('%02x' % ord(ch))
    return ''.join(out)


def unhexlify(text):
    text = str(text)
    if len(text) % 2:
        raise ValueError('odd-length hex')
    out = []
    i = 0
    while i < len(text):
        out.append(chr(int(text[i:i + 2], 16)))
        i = i + 2
    return ''.join(out)


def hmac_md5(key, msg):
    if len(key) > 64:
        key = md5.new(key).digest()
    key = key + '\x00' * (64 - len(key))
    ipad = []
    opad = []
    for ch in key:
        ipad.append(chr(ord(ch) ^ 0x36))
        opad.append(chr(ord(ch) ^ 0x5c))
    inner = md5.new(''.join(ipad) + msg).digest()
    return md5.new(''.join(opad) + inner).digest()


def same(a, b):
    """Compare without stopping at the first difference."""
    a = str(a)
    b = str(b)
    if len(a) != len(b):
        return 0
    diff = 0
    for i in range(len(a)):
        diff = diff | (ord(a[i]) ^ ord(b[i]))
    return diff == 0


def long_hex(value):
    """Canonical text of a long: lower-case hex, no 0x, no L, no leading 0."""
    text = hex(value)
    if text[:2] == '0x' or text[:2] == '0X':
        text = text[2:]
    if text[-1:] == 'L' or text[-1:] == 'l':
        text = text[:-1]
    text = text.lower()
    while len(text) > 1 and text[0] == '0':
        text = text[1:]
    return text


def hex_long(text):
    text = str(text).strip().lower()
    for ch in text:
        if '0123456789abcdef'.find(ch) < 0:
            raise ValueError('not hex')
    if not text or len(text) > 600:
        raise ValueError('bad length')
    return long(text, 16)


def clean_id(value, size=32):
    text = str(value or '').lower()
    for ch in text:
        if '0123456789abcdef'.find(ch) < 0:
            raise AuthError('bad id')
    if len(text) < 8 or len(text) > size:
        raise AuthError('bad id')
    return text


def clean_name(value):
    try:
        if type(value) is type(u''):
            value = value.encode('utf-8')
    except Exception:
        value = 'pc'
    text = str(value or 'pc')
    out = []
    for ch in text[:40]:
        if ord(ch) < 32 or ch == ' ':
            out.append('_')
        else:
            out.append(ch)
    return ''.join(out) or 'pc'


# ---------------------------------------------------------------- the group
# RFC 3526 group 14 (2048-bit safe prime), generator 2. M and N are squares
# of hash-derived numbers (nobody knows their discrete logs): SPAKE2's
# blinding elements. MINV/NINV are their inverses mod P, precomputed so the
# phone never needs a 2048-bit exponent (src/symbiolink/auth.py has the same
# numbers; tests check they match).
P_HEX = (
    'ffffffffffffffffc90fdaa22168c234c4c6628b80dc1cd129024e088a67cc74'
    '020bbea63b139b22514a08798e3404ddef9519b3cd3a431b302b0a6df25f1437'
    '4fe1356d6d51c245e485b576625e7ec6f44c42e9a637ed6b0bff5cb6f406b7ed'
    'ee386bfb5a899fa5ae9f24117c4b1fe649286651ece45b3dc2007cb8a163bf05'
    '98da48361c55d39a69163fa8fd24cf5f83655d23dca3ad961c62f356208552bb'
    '9ed529077096966d670c354e4abc9804f1746c08ca18217c32905e462e36ce3b'
    'e39e772c180e86039b2783a2ec07a28fb5c55df06f4c52c9de2bcbf695581718'
    '3995497cea956ae515d2261898fa051015728e5a8aacaa68ffffffffffffffff'
)
M_HEX = (
    '829a7ed84d9f47d4e0f16ff9a08909309b6c425e0516b6f281ffb516a6d84d5e'
    'bbf0b2c429e2cee53c9cb1c2390246cf55b901c65e8aa0acc5b97df73b4fb0b4'
    'f13069181ab5ae87e95bc9d174bf5c7ab62b8834060860529b0de0cb9d70cb7a'
    'd4125c813425fc25c2852807edaf164fdac8ecce74c489d7ae429bce7fafd098'
    '76ecd1b4d44f0c4302ee3570dc7d3a7e45d6877590e6f7cbc36774a5206be08f'
    'aab430fef424cef6638615a6dc306bad545852a0578446ffbaebf4e1fc3626ef'
    'c670ebdf24fc03e6b022c5e3762da751070df2755634a796bfd91bc9deb73898'
    '038ed944e8815a7e32504c5262167b16e91d839cca1f0dfb51378c1b0bf927ba'
)
N_HEX = (
    '559398e2d731a59021e536be32d835fed63dfa72de24c2d45be719e436a47c72'
    '5ac9e337e96d71b7cdef6935d084cb6cdba6cb3bd29f07cd9b5ac61bcad92de0'
    'f354c68cc1233ddef6fd56a5b0dc3912f97a06d8a164ee31159beb7fe6281825'
    'a2d4528a8afefcb1710b36b8ce743dd6954a19ed8db726d2d417111c3958abf8'
    '963f1fca0e586f5277697fd9bb1b044bd446352248d6c9fb8a4d417904f658e9'
    'b09832fc808a5d47c67ae4afa0329bfda2404a3ddb6d32d9b1ef668a281f2f38'
    '4c0002736754cc8473d502569efe26a58d0e892a3db153d1adfef5b4e973a846'
    '447903eb9bfe0a88fe91070b7dffcb70c0dcdb659276e039befd46a0678dff1'
)
MINV_HEX = (
    '87091ce42a28c99871059ebeb29b706e4c9924a6d5996a42fd9720a3bbd3ce06'
    'f58831ae55ac369d7b4b18017e76b596c635f1218ef5d95d8c516c0aede69406'
    'fb7ba713dd556af63a8f1fd8991d48455c46cd98938fe5951a7af1278176a35e'
    '8497ee6fb2ab7e5c63c5a2b86f9d70c005bd5d76e2d2d727b1d35864fcc69b77'
    '7bb722754b703d2ef26d7a0751e02aac15c8a151aef4157f958442974a0d6fce'
    '8ee7b972cae8519b323d6b62a37ecb85c0d5611e91f6da6ad31718a759a4e2b1'
    '7892f4b93ca758109d51e870835f910c05bcb20729e13531dd751c44bfb9ac93'
    '7d9ec7450eac70f2faf9a0cd4f48c1ceda8a44e53866529630ce9ad9f8b31bee'
)
NINV_HEX = (
    '518e88258f73bfa3ad25085f92719f432781d93a72417dbdcd68d0aef76b01ef'
    'b2f10adbc9f5b3baa72007657d84ef73465a4dc7423e6a1600d41502ebcf5f8a'
    'f2147587a673cf6f8e4abfe5e8e7d779e52831a4fb95eb32eaf7c08f99f66c30'
    '38abd2bc32f8aedb94c81d2c8bb68913a2b47dda9da196af2755c06a5672d9bd'
    '902f152844286d1d0cfc28fdee0a92251324a6c797b7418d8536e1b7a34be32c'
    '402e7c6f61b21b86900682dff0d8f5bbf842ba72308c92d99b214b616fb4fab0'
    '8881889bab5c9cbd0e1173aeab1fe98a29e0841abae9af98a68cab4010b88bbd'
    '2b5b74a1c498eae68de08879bde4d4d687bb0927384122339e647d3f120147fe'
)

_GROUP = []


def group():
    """(P, G, M, N, MINV, NINV) as longs, parsed once."""
    if not _GROUP:
        _GROUP.append(hex_long(P_HEX))
        _GROUP.append(long(2))
        _GROUP.append(hex_long(M_HEX))
        _GROUP.append(hex_long(N_HEX))
        _GROUP.append(hex_long(MINV_HEX))
        _GROUP.append(hex_long(NINV_HEX))
    return _GROUP


def spake2_phone(y, w, x_pub):
    """Phone side: (Y, Z) for secret exponent y, password w and the PC's X."""
    P, G, M, N, MINV, NINV = group()
    if x_pub <= 1 or x_pub >= P - 1:
        raise AuthError('bad public value')
    big_y = (pow(G, y, P) * pow(N, long(w), P)) % P
    z = pow((x_pub * pow(MINV, long(w), P)) % P, y, P)
    if z <= 1 or z >= P - 1:
        raise AuthError('bad shared value')
    return big_y, z


def pair_keys(pc_id, phone_id, w, x_hex, y_hex, z_hex):
    """(transcript key, phone confirm, pc confirm, long-term key hex)."""
    t = 'symbiolink-pair-1|%s|%s|%d|%s|%s|%s' % (pc_id, phone_id, w,
                                                  x_hex, y_hex, z_hex)
    k = md5.new(t).digest()
    return (k, hexlify(hmac_md5(k, 'phone-confirm')),
            hexlify(hmac_md5(k, 'pc-confirm')),
            hexlify(hmac_md5(k, 'long-term-key')))


def auth_macs(key_hex, challenge, nonce, pc_id, phone_id):
    """(mac the PC must send, mac the phone answers with)."""
    key = unhexlify(key_hex)
    pc = hmac_md5(key, 'auth1|%s|%s|%s|%s' % (challenge, nonce, pc_id, phone_id))
    phone = hmac_md5(key, 'auth2|%s|%s|%s|%s' % (nonce, challenge, phone_id, pc_id))
    return hexlify(pc), hexlify(phone)


# ------------------------------------------------------------------ entropy
class Pool(object):
    """MD5 entropy pool. PyS60 has no os.urandom: the pool mixes a seed kept
    across runs, clock jitter, free RAM and the arrival times of every chunk
    the server receives (stir() from on_recv)."""

    def __init__(self, path=None):
        self.path = path
        self.counter = 0
        self.state = md5.new('symbiolink pool').digest()
        seed = ''
        if path:
            try:
                fh = open(path, 'rb')
                try:
                    seed = fh.read(64)
                finally:
                    fh.close()
            except Exception:
                seed = ''
        self.stir(seed)
        try:
            import sysinfo
            self.stir(repr(sysinfo.free_ram()))
            self.stir(repr(sysinfo.free_drivespace()))
        except Exception:
            pass
        last = time.clock()
        for i in range(48):
            now = time.clock()
            self.stir('%d %r %r %d' % (i, now - last, time.time(), id(object())))
            last = now
        self.save()

    def stir(self, extra=''):
        self.state = md5.new(self.state + str(extra) + repr(time.time()) +
                             repr(time.clock())).digest()

    def read(self, n):
        out = ''
        while len(out) < n:
            self.counter = self.counter + 1
            out = out + md5.new(self.state + 'out%d' % self.counter).digest()
            self.stir('r')
        self.save()
        return out[:n]

    def save(self):
        if not self.path:
            return
        try:
            fh = open(self.path, 'wb')
            fh.write(md5.new(self.state + 'save').digest() +
                     md5.new(self.state + 'save2').digest())
            fh.close()
        except Exception:
            pass


# --------------------------------------------------------------------- auth
class Auth(object):
    def __init__(self, log=None, dirs=None, notify=None, enabled=1):
        self.log = log or (lambda msg: None)
        self.notify = notify or (lambda text: None)
        self.enabled = enabled
        self.dir = self._pick_dir(dirs or STORE_DIRS)
        self.pool = Pool(self._path(SEED_NAME))
        self.keys = {}               # pc_id -> [key_hex, name]
        self.phone_id = None
        self.relay_token = None
        self.pairing = None
        self.cooldown_until = 0
        self._load_ids()
        self._load_keys()

    # ------------------------------------------------------------- storage
    def _pick_dir(self, dirs):
        for d in dirs:
            try:
                if not os.path.isdir(d):
                    os.makedirs(d)
                probe = d + 'symbiolink_probe.tmp'
                fh = open(probe, 'w')
                fh.write('x')
                fh.close()
                os.remove(probe)
                return d
            except Exception:
                continue
        return None

    def _path(self, name):
        if self.dir is None:
            return None
        return self.dir + name

    def _load_ids(self):
        path = self._path(ID_NAME)
        try:
            fh = open(path, 'r')
            try:
                parts = fh.read().split()
            finally:
                fh.close()
            self.phone_id = clean_id(parts[0], 16)
            self.relay_token = clean_id(parts[1], 32)
            return
        except Exception:
            pass
        self.phone_id = hexlify(self.pool.read(8))
        self.relay_token = hexlify(self.pool.read(16))
        try:
            fh = open(path, 'w')
            fh.write('%s %s\n' % (self.phone_id, self.relay_token))
            fh.close()
        except Exception, e:
            self.log(u'auth: could not save the phone id: %s' % str(e))

    def _load_keys(self):
        self.keys = {}
        try:
            fh = open(self._path(KEYS_NAME), 'r')
            try:
                lines = fh.readlines()
            finally:
                fh.close()
        except Exception:
            return
        for line in lines:
            parts = line.split()
            if len(parts) < 2:
                continue
            try:
                pc_id = clean_id(parts[0])
                key = clean_id(parts[1])
            except AuthError:
                continue
            name = 'pc'
            if len(parts) > 2:
                name = parts[2]
            self.keys[pc_id] = [key, name]

    def _save_keys(self):
        path = self._path(KEYS_NAME)
        if path is None:
            raise AuthError('no writable folder for the pairing keys')
        fh = open(path, 'w')
        try:
            for pc_id in self.keys.keys():
                key, name = self.keys[pc_id]
                fh.write('%s %s %s\n' % (pc_id, key, name))
        finally:
            fh.close()

    def paired(self):
        """[(pc_id, name)] of the paired PCs."""
        out = []
        for pc_id in self.keys.keys():
            out.append((pc_id, self.keys[pc_id][1]))
        out.sort()
        return out

    def forget(self, pc_id=None):
        """Forget one PC, or all of them (pc_id None). Returns the count."""
        if pc_id is None:
            n = len(self.keys)
            self.keys = {}
        elif self.keys.has_key(pc_id):
            del self.keys[pc_id]
            n = 1
        else:
            n = 0
        self._save_keys()
        return n

    # ------------------------------------------------------------- sessions
    def random_hex(self, nbytes):
        return hexlify(self.pool.read(nbytes))

    def session(self, via='tcp'):
        sess = {'authed': 0, 'trusted': 0, 'via': via, 'pc_id': None,
                'challenge': self.random_hex(16), 'fails': 0, 'frames': 0,
                'name': None}
        if not self.enabled:
            sess['authed'] = 1
            sess['trusted'] = 1
        return sess

    def allowed(self, sess, op):
        return sess['authed'] or op in OPEN_OPS

    def denied_text(self, sess):
        if sess.get('old_client'):
            return OLD_CLIENT
        return NOT_PAIRED

    def end_session(self, sess):
        """The connection went away: cancel a pairing it had started."""
        if self.pairing is not None and self.pairing['sess'] is sess:
            self.pairing = None
            self.notify(None)

    def hello_fields(self, sess, args):
        """The `auth` object of a hello reply. Raises AuthError for an old
        client on a connection that would need pairing."""
        sess['name'] = args.get('client')
        if not sess['authed'] and int(args.get('hello', 1)) < HELLO_VERSION:
            sess['old_client'] = 1
            raise AuthError(OLD_CLIENT)
        state = 'required'
        if sess['authed']:
            state = 'ok'
        pc_id = args.get('pc_id')
        known = 0
        try:
            known = self.keys.has_key(clean_id(pc_id))
        except AuthError:
            known = 0
        return {'state': state, 'phone_id': self.phone_id,
                'challenge': sess['challenge'], 'paired': known and 1 or 0,
                'trusted': sess['trusted'] and 1 or 0, 'via': sess['via'],
                'methods': ['hmac-md5'], 'pairing': 'spake2-modp2048-md5'}

    # ------------------------------------------------------------ dispatch
    def handle(self, sess, op, args):
        """Result dict for an auth op, None for no reply (link.relay)."""
        if op == 'auth':
            return self.op_auth(sess, args)
        if op == 'pair.begin':
            return self.op_pair_begin(sess, args)
        if op == 'pair.exchange':
            return self.op_pair_exchange(sess, args)
        if op == 'pair.confirm':
            return self.op_pair_confirm(sess, args)
        if op == 'pair.list':
            out = []
            for pc_id, name in self.paired():
                out.append({'pc_id': pc_id, 'name': name,
                            'self': pc_id == sess['pc_id']})
            return {'ok': True, 'pcs': out, 'phone_id': self.phone_id}
        if op == 'pair.forget':
            if args.get('all'):
                n = self.forget(None)
            else:
                n = self.forget(clean_id(args.get('pc_id') or sess['pc_id']))
            return {'ok': True, 'forgotten': n}
        if op == 'link.relay':
            self.op_link_relay(sess, args)
            return None
        raise AuthError('unknown auth op %r' % op)

    OPS = ('auth', 'pair.begin', 'pair.exchange', 'pair.confirm', 'pair.list',
           'pair.forget', 'link.relay')

    def op_link_relay(self, sess, args):
        # Only as the very first frame: symbiolink_usb.exe sends it before it
        # relays any byte from the cable. The token was handed to the relay
        # on its command line; nobody on the Wi-Fi can know it.
        if sess['frames'] > 1:
            self.log(u'auth: link.relay ignored (not the first frame)')
            return
        if self.relay_token and same(str(args.get('token', '')), self.relay_token):
            sess['trusted'] = 1
            sess['authed'] = 1
            sess['via'] = 'usb'
            self.log(u'auth: USB relay session (trusted)')
        else:
            self.log(u'auth: link.relay with a wrong token')

    def op_auth(self, sess, args):
        if sess['fails'] >= AUTH_FAILS_MAX:
            raise AuthError('too many failed attempts on this connection')
        pc_id = clean_id(args.get('pc_id'))
        nonce = clean_id(args.get('nonce'))
        entry = self.keys.get(pc_id)
        challenge = sess['challenge']
        # one challenge per attempt
        sess['challenge'] = self.random_hex(16)
        if entry is None:
            sess['fails'] = sess['fails'] + 1
            raise AuthError(NOT_PAIRED)
        want, answer = auth_macs(entry[0], challenge, nonce, pc_id, self.phone_id)
        if not same(str(args.get('mac', '')).lower(), want):
            sess['fails'] = sess['fails'] + 1
            self.log(u'auth: wrong MAC from %s' % pc_id)
            raise AuthError('authentication failed: the pairing key does not '
                            'match (pair again: symdb pair)')
        sess['authed'] = 1
        sess['pc_id'] = pc_id
        self.log(u'auth: %s (%s) authenticated' % (entry[1], pc_id))
        return {'ok': True, 'mac': answer, 'phone_id': self.phone_id,
                'name': entry[1]}

    def op_pair_begin(self, sess, args):
        now = time.time()
        pc_id = clean_id(args.get('pc_id'))
        name = clean_name(args.get('name'))
        if now < self.cooldown_until and not sess['trusted']:
            raise AuthError('pairing locked for %d s after wrong codes'
                            % int(self.cooldown_until - now + 1))
        p = self.pairing
        if p is not None and p['sess'] is not sess and now < p['expires']:
            raise AuthError('another pairing is in progress, try again in %d s'
                            % int(p['expires'] - now + 1))
        if len(self.keys) >= MAX_PCS and not self.keys.has_key(pc_id):
            raise AuthError('too many paired PCs (%d): forget some on the phone'
                            % MAX_PCS)
        if sess['trusted']:
            w = 0
        else:
            raw = self.pool.read(3)
            w = ((ord(raw[0]) << 16) | (ord(raw[1]) << 8) | ord(raw[2])) % 1000000
        self.pairing = {'sess': sess, 'w': w, 'pc_id': pc_id, 'name': name,
                        'expires': now + PAIR_TIMEOUT_S, 'tries': 0, 'k': None}
        if not sess['trusted']:
            self.log(u'pairing requested by %s' % name)
            self.notify(u'%03d %03d' % (w / 1000, w % 1000))
        return {'ok': True, 'phone_id': self.phone_id,
                'code_required': not sess['trusted'], 'expires_s': PAIR_TIMEOUT_S,
                'tries': PAIR_TRIES, 'pairing': 'spake2-modp2048-md5'}

    def _pairing_for(self, sess):
        p = self.pairing
        if p is None or p['sess'] is not sess:
            raise AuthError('no pairing in progress (pair.begin first)')
        if time.time() > p['expires']:
            self.pairing = None
            self.notify(None)
            raise AuthError('the pairing code expired: run symdb pair again')
        return p

    def op_pair_exchange(self, sess, args):
        p = self._pairing_for(sess)
        p['tries'] = p['tries'] + 1
        if p['tries'] > PAIR_TRIES:
            self._fail_pairing()
            raise AuthError('too many wrong codes: run symdb pair again')
        try:
            x_pub = hex_long(args.get('x'))
        except ValueError:
            raise AuthError('bad public value')
        y = hex_long(self.random_hex(32))
        big_y, z = spake2_phone(y, p['w'], x_pub)
        x_hex = long_hex(x_pub)
        y_hex = long_hex(big_y)
        k, phone_conf, pc_conf, key = pair_keys(p['pc_id'], self.phone_id, p['w'],
                                                x_hex, y_hex, long_hex(z))
        p['pc_conf'] = pc_conf
        p['key'] = key
        return {'ok': True, 'y': y_hex, 'confirm': phone_conf}

    def _fail_pairing(self):
        self.pairing = None
        self.cooldown_until = time.time() + PAIR_COOLDOWN_S
        self.notify(None)
        self.log(u'pairing failed: wrong codes')

    def op_pair_confirm(self, sess, args):
        p = self._pairing_for(sess)
        if not p.get('key'):
            raise AuthError('pair.exchange first')
        if not same(str(args.get('confirm', '')).lower(), p['pc_conf']):
            p['key'] = None
            if p['tries'] >= PAIR_TRIES:
                self._fail_pairing()
                raise AuthError('wrong code; no tries left: run symdb pair again')
            raise AuthError('wrong code (%d of %d tries left)'
                            % (PAIR_TRIES - p['tries'], PAIR_TRIES))
        self.keys[p['pc_id']] = [p['key'], p['name']]
        self._save_keys()
        self.pairing = None
        self.notify(None)
        sess['authed'] = 1
        sess['pc_id'] = p['pc_id']
        self.log(u'paired with %s (%s)' % (p['name'], p['pc_id']))
        return {'ok': True, 'phone_id': self.phone_id, 'paired': True}

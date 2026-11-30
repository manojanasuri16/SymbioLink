# SL/1 framing on the phone: same 16-byte header as pc/symbiolink/proto.py,
# written without struct, binascii or zlib (PyS60 1.4.5 has none of them
# reliably). Python 2.2 compatible.

MAGIC = 'SL'
VERSION = 1
HEADER_LEN = 16
MAX_PAYLOAD = 65536

TYPE_REQ = 0
TYPE_RES = 1
TYPE_DATA = 2
TYPE_ERR = 3
TYPE_CHAN = 4    # port forwarding bytes, seq = channel id (tunnel.py)
TYPE_ACK = 5     # port forwarding credit, payload = decimal byte count

# CRC32 (reflected, polynomial 0xEDB88320) with the state held as two 16-bit
# halves instead of one 32-bit number.
#
# This is not micro-optimisation, it is a correctness requirement. PyS60 1.4.5
# on the Nokia N79 wraps integer arithmetic to signed 32 bits: 0xEDB88320
# becomes negative, `crc >> 8` sign-extends, and `& 0xFFFFFFFF` is a no-op
# because the value is already a 32-bit int. The result was a CRC that looked
# plausible but rejected every correct frame from the PC. Every intermediate
# above stays below 2**24, so no signed-32-bit wrap can ever touch it.
POLY_HI = 0xEDB8
POLY_LO = 0x8320

_tbl_hi = None
_tbl_lo = None


def _table():
    global _tbl_hi, _tbl_lo
    if _tbl_hi is None:
        hi_rows = []
        lo_rows = []
        for i in range(256):
            hi = 0
            lo = i
            for k in range(8):
                low_bit = lo & 1
                carry = (hi & 1) << 15
                hi = hi >> 1
                lo = carry | (lo >> 1)
                if low_bit:
                    hi = POLY_HI ^ hi
                    lo = POLY_LO ^ lo
            hi_rows.append(hi)
            lo_rows.append(lo)
        _tbl_hi = hi_rows
        _tbl_lo = lo_rows
    return _tbl_hi, _tbl_lo


_fast_crc = None
try:
    import _symbiolink as _sln
    if hasattr(_sln, 'crc32'):
        _fast_crc = _sln.crc32
except:
    _fast_crc = None


def crc32_pair(data):
    """CRC32 of `data` as (high_16_bits, low_16_bits).

    Native _symbiolink.crc32 when the pyd is loaded (the pure-Python loop below
    runs ~25 KB/s on the N79 and was the bridge's throughput limit)."""
    if _fast_crc is not None:
        return _fast_crc(data)
    return _crc32_pair_py(data)


def _crc32_pair_py(data):
    t_hi, t_lo = _table()
    hi = 0xFFFF
    lo = 0xFFFF
    for i in range(len(data)):
        k = (lo ^ ord(data[i])) & 0xFF
        # state >> 8, then xor the table entry
        hi, lo = ((hi >> 8) ^ t_hi[k],
                  (((hi & 0xFF) << 8) | (lo >> 8)) ^ t_lo[k])
    return hi ^ 0xFFFF, lo ^ 0xFFFF


def crc32(data):
    """The CRC as one number (for tests and the on-screen self-test)."""
    hi, lo = crc32_pair(data)
    return (hi << 16) | lo


def hexdump(text, limit=20):
    """First `limit` bytes as hex, for diagnostics on the phone (no binascii)."""
    out = []
    count = len(text)
    if count > limit:
        count = limit
    for i in range(count):
        out.append('%02x' % ord(text[i]))
    return ' '.join(out)


def _u32(value):
    value = value & 0xFFFFFFFF
    return (chr((value >> 24) & 0xFF) + chr((value >> 16) & 0xFF) +
            chr((value >> 8) & 0xFF) + chr(value & 0xFF))


def _u16(value):
    return chr((value >> 8) & 0xFF) + chr(value & 0xFF)


def _read_u16(text, at):
    return (ord(text[at]) << 8) | ord(text[at + 1])


def _read_u32(text, at):
    return ((ord(text[at]) << 24) | (ord(text[at + 1]) << 16) |
            (ord(text[at + 2]) << 8) | ord(text[at + 3]))


def pack(ftype, seq, payload):
    # minijson.dumps can return unicode (e.g. a unicode model name); joining
    # it with the binary header raised UnicodeError on the phone (0.2.1).
    if type(payload) is type(u''):
        payload = payload.encode('utf-8')
    if len(payload) > MAX_PAYLOAD:
        raise ValueError('payload too large')
    crc_hi, crc_lo = crc32_pair(payload)
    return (MAGIC + chr(VERSION) + chr(ftype) + _u32(seq) +
            _u32(len(payload)) + _u16(crc_hi) + _u16(crc_lo) + payload)


class Frame(object):
    def __init__(self, ftype, seq, payload):
        self.ftype = ftype
        self.seq = seq
        self.payload = payload

    def __repr__(self):
        return '<Frame %d seq=%d len=%d>' % (self.ftype, self.seq, len(self.payload))


class Parser(object):
    """Feed socket chunks in, get complete frames out.

    TCP gives no message boundaries, so partial headers, partial payloads and
    several frames in one read all have to work.
    """

    def __init__(self):
        self.buf = ''

    def feed(self, data):
        if data:
            self.buf = self.buf + data
        frames = []
        while len(self.buf) >= HEADER_LEN:
            head = self.buf[:HEADER_LEN]
            if self.buf[0] != MAGIC[0] or self.buf[1] != MAGIC[1]:
                raise ValueError('not an SL/1 stream')
            if ord(self.buf[2]) != VERSION:
                raise ValueError('unsupported protocol version %d' % ord(self.buf[2]))
            ftype = ord(self.buf[3])
            seq = _read_u32(self.buf, 4)
            size = _read_u32(self.buf, 8)
            crc_hi = _read_u16(self.buf, 12)
            crc_lo = _read_u16(self.buf, 14)
            if size > MAX_PAYLOAD:
                raise ValueError('payload length %d too large' % size)
            if len(self.buf) < HEADER_LEN + size:
                break
            payload = self.buf[HEADER_LEN:HEADER_LEN + size]
            self.buf = self.buf[HEADER_LEN + size:]
            got_hi, got_lo = crc32_pair(payload)
            if got_hi != crc_hi or got_lo != crc_lo:
                raise ValueError(
                    'CRC mismatch: size=%d len=%d type=%s want=%04x%04x ' \
                    'got=%04x%04x hdr=[%s] body=[%s]' %
                    (size, len(payload), type(payload).__name__, crc_hi, crc_lo,
                     got_hi, got_lo, hexdump(head), hexdump(payload, 64)))
            frames.append(Frame(ftype, seq, payload))
        return frames

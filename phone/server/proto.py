# SB/1 framing on the phone: same 16-byte header as pc/symbridge/proto.py,
# written without struct, binascii or zlib (PyS60 1.4.5 has none of them
# reliably). Python 2.2 compatible.

MAGIC = 'SB'
VERSION = 1
HEADER_LEN = 16
MAX_PAYLOAD = 65536

TYPE_REQ = 0
TYPE_RES = 1
TYPE_DATA = 2
TYPE_ERR = 3

_crc_table = None


def _table():
    global _crc_table
    if _crc_table is None:
        rows = []
        for i in range(256):
            c = i
            for k in range(8):
                if c & 1:
                    c = 0xEDB88320 ^ (c >> 1)
                else:
                    c = c >> 1
            rows.append(c)
        _crc_table = rows
    return _crc_table


def crc32(data):
    table = _table()
    crc = 0xFFFFFFFF
    for i in range(len(data)):
        crc = table[(crc ^ ord(data[i])) & 0xFF] ^ (crc >> 8)
    return crc ^ 0xFFFFFFFF


def _u32(value):
    value = value & 0xFFFFFFFF
    return (chr((value >> 24) & 0xFF) + chr((value >> 16) & 0xFF) +
            chr((value >> 8) & 0xFF) + chr(value & 0xFF))


def _read_u32(text, at):
    return ((ord(text[at]) << 24) | (ord(text[at + 1]) << 16) |
            (ord(text[at + 2]) << 8) | ord(text[at + 3]))


def pack(ftype, seq, payload):
    if len(payload) > MAX_PAYLOAD:
        raise ValueError('payload too large')
    return (MAGIC + chr(VERSION) + chr(ftype) + _u32(seq) +
            _u32(len(payload)) + _u32(crc32(payload)) + payload)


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
            if self.buf[0] != 'S' or self.buf[1] != 'B':
                raise ValueError('not an SB/1 stream')
            if ord(self.buf[2]) != VERSION:
                raise ValueError('unsupported protocol version %d' % ord(self.buf[2]))
            ftype = ord(self.buf[3])
            seq = _read_u32(self.buf, 4)
            size = _read_u32(self.buf, 8)
            crc = _read_u32(self.buf, 12)
            if size > MAX_PAYLOAD:
                raise ValueError('payload length %d too large' % size)
            if len(self.buf) < HEADER_LEN + size:
                break
            payload = self.buf[HEADER_LEN:HEADER_LEN + size]
            self.buf = self.buf[HEADER_LEN + size:]
            if crc32(payload) != crc:
                raise ValueError('payload CRC mismatch')
            frames.append(Frame(ftype, seq, payload))
        return frames

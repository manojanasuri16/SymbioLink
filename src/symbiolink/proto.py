"""SL/1 frame codec (PC side).

Wire format, 16-byte header, all integers big-endian:

    offset 0   'S' 'L'
    offset 2   version      (1 byte, currently 1)
    offset 3   frame type   (1 byte, see TYPE_*)
    offset 4   sequence     (4 bytes, sender's counter, echoed in responses)
    offset 8   payload size (4 bytes)
    offset 12  crc32(payload)
    offset 16  payload

JSON control frames are UTF-8; DATA frames carry raw bytes. CRC32 covers the
payload only; the header is protected by the size limit and the magic/version
check. MAX_PAYLOAD keeps a corrupted length field from allocating the world.
"""

import binascii
import json
import struct

MAGIC = b"SL"
VERSION = 1
HEADER = struct.Struct(">2sBBIII")
HEADER_LEN = HEADER.size
MAX_PAYLOAD = 65536

TYPE_REQ = 0
TYPE_RES = 1
TYPE_DATA = 2
TYPE_ERR = 3
TYPE_CHAN = 4   # port forwarding: seq = channel id, payload = bytes, empty = close
TYPE_ACK = 5    # port forwarding credit: payload = ASCII decimal byte count

TYPE_NAMES = {
    TYPE_REQ: "req",
    TYPE_RES: "res",
    TYPE_DATA: "data",
    TYPE_ERR: "err",
    TYPE_CHAN: "chan",
    TYPE_ACK: "ack",
}


class ProtocolError(Exception):
    """The peer sent something that is not a valid SL/1 frame."""


class Frame:
    __slots__ = ("ftype", "seq", "payload")

    def __init__(self, ftype, seq, payload):
        self.ftype = ftype
        self.seq = seq
        self.payload = payload

    @property
    def json(self):
        try:
            return json.loads(self.payload.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise ProtocolError("bad JSON payload: %s" % exc)

    def __repr__(self):
        return "<Frame %s seq=%d len=%d>" % (
            TYPE_NAMES.get(self.ftype, self.ftype),
            self.seq,
            len(self.payload),
        )


def pack(ftype, seq, payload=b""):
    if not isinstance(payload, (bytes, bytearray)):
        raise TypeError("payload must be bytes")
    payload = bytes(payload)
    if len(payload) > MAX_PAYLOAD:
        raise ProtocolError("payload too large (%d > %d)" % (len(payload), MAX_PAYLOAD))
    crc = binascii.crc32(payload) & 0xFFFFFFFF
    return HEADER.pack(MAGIC, VERSION, ftype, seq & 0xFFFFFFFF, len(payload), crc) + payload


def json_bytes(obj):
    return json.dumps(obj, separators=(",", ":")).encode("utf-8")


def pack_json(ftype, seq, obj):
    return pack(ftype, seq, json_bytes(obj))


def read_exact(sock, n):
    """Read exactly n bytes or raise ProtocolError('connection closed')."""
    chunks = []
    got = 0
    while got < n:
        block = sock.recv(n - got)
        if not block:
            raise ProtocolError("connection closed by peer")
        chunks.append(block)
        got += len(block)
    return b"".join(chunks)


def read_frame(sock):
    head = read_exact(sock, HEADER_LEN)
    magic, version, ftype, seq, length, crc = HEADER.unpack(head)
    if magic != MAGIC:
        raise ProtocolError("not an SL/1 stream (magic %r)" % magic)
    if version != VERSION:
        raise ProtocolError("unsupported protocol version %d" % version)
    if length > MAX_PAYLOAD:
        raise ProtocolError("payload length %d exceeds %d" % (length, MAX_PAYLOAD))
    payload = read_exact(sock, length) if length else b""
    if (binascii.crc32(payload) & 0xFFFFFFFF) != crc:
        raise ProtocolError("payload CRC mismatch")
    return Frame(ftype, seq, payload)


def read_frame_resync(sock, max_skip=262144):
    """Like read_frame, but first skips bytes up to the next 'SL' + version.

    For the USB cable: a session can begin with the tail of an earlier
    session's reply (bytes the phone queued after that PC program went
    away). A CRC or header error raises ProtocolError; the caller may call
    again to resync on the next header."""
    want = MAGIC + bytes([VERSION])
    window = b""
    count = 0
    while window != want:
        window = (window + read_exact(sock, 1))[-3:]
        count += 1
        if count > max_skip:
            raise ProtocolError("no SL/1 header in %d bytes" % count)
    rest = read_exact(sock, HEADER_LEN - 3)
    magic, version, ftype, seq, length, crc = HEADER.unpack(want + rest)
    if ftype not in TYPE_NAMES or length > MAX_PAYLOAD:
        raise ProtocolError("bad SL/1 header while resyncing")
    payload = read_exact(sock, length) if length else b""
    if (binascii.crc32(payload) & 0xFFFFFFFF) != crc:
        raise ProtocolError("payload CRC mismatch")
    return Frame(ftype, seq, payload)


def chunk(data, size=32768):
    """Split bytes into DATA-sized pieces."""
    if not data:
        return [b""]
    return [data[i:i + size] for i in range(0, len(data), size)]

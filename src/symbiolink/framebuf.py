"""rgb565z: the delta screen stream (see docs/PROTOCOL.md, screen.stream).

The phone (_symbiolink.pyd capture_delta) sends the changed part of the
screen as zlib-compressed RGB565 rectangles, packed into DATA payloads of at
most 65536 bytes:

    payload  u8 'Z' | u8 flags | u16 frame | u16 w | u16 h | u16 nrects | u16 piece
    rect     u16 x | u16 y | u16 w | u16 h | u32 zlen | zlen bytes zlib(RGB565 LE rows)

all little-endian. flags: 1 = keyframe (covers the whole screen), 2 = last
piece of this frame. FrameBuffer applies payloads to a local copy of the
screen; encode() is the reference encoder (fake phone, tests) and does the
same banding as the native code.
"""

import struct
import sys
import zlib

MAGIC = 0x5A          # 'Z'
FLAG_KEY = 1
FLAG_END = 2
HEAD = struct.Struct("<BBHHHHH")
RECT = struct.Struct("<HHHHI")
BAND_ROWS = 16
MAX_RECT_RAW = 32768
MAX_PAYLOAD = 65536


class DeltaError(Exception):
    """A payload that cannot be applied (corrupt, or a delta with no keyframe)."""


def is_delta(payload):
    return len(payload) >= HEAD.size and payload[0] == MAGIC


class FrameBuffer:
    """The PC copy of the phone screen, RGB565 little-endian, rows packed."""

    def __init__(self):
        self.width = 0
        self.height = 0
        self.buf = None
        self.valid = False      # False until a keyframe arrived
        self.frame = None       # frame number of the last applied piece
        self.keyframes = 0

    def apply(self, payload):
        """Apply one payload; True when it completed a frame."""
        if not is_delta(payload):
            raise DeltaError("not an rgb565z payload")
        magic, flags, frame, w, h, nrects, _piece = HEAD.unpack_from(payload, 0)
        if w <= 0 or h <= 0 or w > 4096 or h > 4096:
            raise DeltaError("bad screen size %dx%d" % (w, h))
        if flags & FLAG_KEY:
            if (w, h) != (self.width, self.height) or self.buf is None:
                self.width, self.height = w, h
                self.buf = bytearray(w * h * 2)
            self.valid = True
            if _piece == 0:
                self.keyframes += 1
        elif not self.valid or (w, h) != (self.width, self.height):
            self.valid = False
            raise DeltaError("delta without a keyframe")
        at = HEAD.size
        stride = w * 2
        buf = self.buf
        try:
            for _ in range(nrects):
                x, y, rw, rh, zlen = RECT.unpack_from(payload, at)
                at += RECT.size
                if x + rw > w or y + rh > h or rw == 0 or rh == 0:
                    raise DeltaError("rect %d,%d %dx%d outside %dx%d" % (x, y, rw, rh, w, h))
                if at + zlen > len(payload):
                    raise DeltaError("rect data runs past the payload")
                raw = zlib.decompress(payload[at:at + zlen])
                at += zlen
                rb = rw * 2
                if len(raw) != rb * rh:
                    raise DeltaError("rect data is %d bytes, want %d" % (len(raw), rb * rh))
                if rw == w:
                    buf[y * stride:(y + rh) * stride] = raw
                else:
                    off = y * stride + x * 2
                    for r in range(rh):
                        buf[off:off + rb] = raw[r * rb:(r + 1) * rb]
                        off += stride
        except (struct.error, zlib.error) as exc:
            self.valid = False
            raise DeltaError(str(exc))
        except DeltaError:
            self.valid = False
            raise
        self.frame = frame
        return bool(flags & FLAG_END)

    def snapshot(self):
        """bytes of the whole screen in host-order RGB565 (QImage.Format_RGB16)."""
        data = bytes(self.buf)
        if sys.byteorder == "big":
            import array
            a = array.array("H", data)
            a.byteswap()
            data = a.tobytes()
        return data


# --------------------------------------------------------------- encoder
def rgb888_to_565(rgb):
    """RGB888 bytes -> RGB565 little-endian bytes (slow; tests and the fake phone)."""
    out = bytearray(len(rgb) // 3 * 2)
    j = 0
    for i in range(0, len(rgb) - 2, 3):
        v = ((rgb[i] & 0xF8) << 8) | ((rgb[i + 1] & 0xFC) << 3) | (rgb[i + 2] >> 3)
        out[j] = v & 0xFF
        out[j + 1] = v >> 8
        j += 2
    return bytes(out)


def _band_span(prev, cur, w, y, rows):
    stride = w * 2
    x0, x1 = w, -1
    for r in range(y, y + rows):
        a = cur[r * stride:(r + 1) * stride]
        b = prev[r * stride:(r + 1) * stride]
        if a == b:
            continue
        lo = 0
        while lo < x0 and a[lo * 2:lo * 2 + 2] == b[lo * 2:lo * 2 + 2]:
            lo += 1
        x0 = min(x0, lo)
        hi = w - 1
        while hi > x1 and a[hi * 2:hi * 2 + 2] == b[hi * 2:hi * 2 + 2]:
            hi -= 1
        x1 = max(x1, hi)
    return (x0, x1) if x1 >= 0 else None


def encode(prev, cur, w, h, frame, key=False, level=1):
    """Payloads that turn prev into cur (both RGB565 LE, w*h*2 bytes).

    [] when nothing changed; a keyframe (key=True or prev None) covers all.
    Same banding and packing as capture_delta in _symbiolink.cpp.
    """
    key = key or prev is None
    rects = []
    run = None      # [y, rows, x0, x1]
    for y in range(0, h, BAND_ROWS):
        rows = min(BAND_ROWS, h - y)
        span = (0, w - 1) if key else _band_span(prev, cur, w, y, rows)
        if span and run:
            ux0, ux1 = min(span[0], run[2]), max(span[1], run[3])
            if (ux1 - ux0 + 1) * 2 * (run[1] + rows) <= MAX_RECT_RAW:
                run[1] += rows
                run[2], run[3] = ux0, ux1
                continue
        if run:
            rects.append(tuple(run))
            run = None
        if span:
            run = [y, rows, span[0], span[1]]
    if run:
        rects.append(tuple(run))
    if not rects:
        return []
    stride = w * 2
    flags = FLAG_KEY if key else 0
    pieces, body, count = [], bytearray(), 0

    def flush(last):
        head = HEAD.pack(MAGIC, flags | (FLAG_END if last else 0), frame & 0xFFFF,
                         w, h, count, len(pieces))
        pieces.append(head + bytes(body))

    for y, rows, x0, x1 in rects:
        rw = x1 - x0 + 1
        raw = b"".join(cur[(y + r) * stride + x0 * 2:(y + r) * stride + (x1 + 1) * 2]
                       for r in range(rows))
        z = zlib.compress(raw, level)
        if HEAD.size + len(body) + RECT.size + len(z) > MAX_PAYLOAD:
            flush(False)
            body, count = bytearray(), 0
        body += RECT.pack(x0, y, rw, rows, len(z)) + z
        count += 1
    flush(True)
    return pieces

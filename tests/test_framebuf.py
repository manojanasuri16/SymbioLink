#!/usr/bin/env python3
"""rgb565z delta stream: reference encoder <-> FrameBuffer decoder."""

import os
import random
import struct
import sys
import unittest
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "src"))

from symbiolink import framebuf  # noqa: E402

W, H = 240, 320


def screen(seed=0):
    return bytes(((i * 7 + seed) & 0xFF) for i in range(W * H * 2))


def paint(buf, x, y, w, h, value):
    b = bytearray(buf)
    for r in range(y, y + h):
        for c in range(x, x + w):
            b[(r * W + c) * 2] = value & 0xFF
            b[(r * W + c) * 2 + 1] = value >> 8
    return bytes(b)


def apply_all(fb, pieces):
    done = [fb.apply(p) for p in pieces]
    return done


class FrameBufferTest(unittest.TestCase):
    def test_keyframe_roundtrip(self):
        cur = screen(3)
        pieces = framebuf.encode(None, cur, W, H, 1)
        self.assertTrue(all(len(p) <= framebuf.MAX_PAYLOAD for p in pieces))
        fb = framebuf.FrameBuffer()
        done = apply_all(fb, pieces)
        self.assertEqual(done[-1], True)
        self.assertFalse(any(done[:-1]))
        self.assertEqual(bytes(fb.buf), cur)
        self.assertEqual((fb.width, fb.height), (W, H))
        self.assertEqual(pieces[0][1] & framebuf.FLAG_KEY, framebuf.FLAG_KEY)

    def test_unchanged_is_empty(self):
        cur = screen(1)
        self.assertEqual(framebuf.encode(cur, cur, W, H, 2), [])

    def test_small_change_sends_small_rect(self):
        prev = screen(1)
        cur = paint(prev, 100, 40, 10, 5, 0xF800)
        pieces = framebuf.encode(prev, cur, W, H, 2)
        self.assertEqual(len(pieces), 1)
        magic, flags, frame, w, h, n, piece = framebuf.HEAD.unpack_from(pieces[0])
        self.assertEqual((flags, frame, n, piece), (framebuf.FLAG_END, 2, 1, 0))
        x, y, rw, rh, zlen = framebuf.RECT.unpack_from(pieces[0], framebuf.HEAD.size)
        self.assertEqual((x, y, rw, rh), (100, 32, 10, 16))   # one 16-row band
        fb = framebuf.FrameBuffer()
        apply_all(fb, framebuf.encode(None, prev, W, H, 1))
        self.assertTrue(apply_all(fb, pieces)[-1])
        self.assertEqual(bytes(fb.buf), cur)

    def test_noise_splits_into_pieces(self):
        rnd = random.Random(5)
        cur = bytes(rnd.getrandbits(8) for _ in range(W * H * 2))
        pieces = framebuf.encode(None, cur, W, H, 1)
        self.assertGreater(len(pieces), 2)
        self.assertTrue(all(len(p) <= framebuf.MAX_PAYLOAD for p in pieces))
        self.assertEqual([framebuf.HEAD.unpack_from(p)[6] for p in pieces],
                         list(range(len(pieces))))
        fb = framebuf.FrameBuffer()
        apply_all(fb, pieces)
        self.assertEqual(bytes(fb.buf), cur)

    def test_sequence_of_deltas(self):
        fb = framebuf.FrameBuffer()
        prev = None
        cur = screen(0)
        for n in range(1, 8):
            pieces = framebuf.encode(prev, cur, W, H, n)
            apply_all(fb, pieces)
            self.assertEqual(bytes(fb.buf), cur)
            prev = cur
            cur = paint(cur, (n * 29) % 200, (n * 37) % 280, 30, 30, n * 1111)

    def test_delta_without_keyframe(self):
        prev = screen(1)
        cur = paint(prev, 0, 0, 4, 4, 1)
        fb = framebuf.FrameBuffer()
        with self.assertRaises(framebuf.DeltaError):
            fb.apply(framebuf.encode(prev, cur, W, H, 2)[0])
        self.assertFalse(fb.valid)

    def test_corrupt_rect(self):
        fb = framebuf.FrameBuffer()
        apply_all(fb, framebuf.encode(None, screen(1), W, H, 1))
        bad = framebuf.HEAD.pack(framebuf.MAGIC, framebuf.FLAG_END, 2, W, H, 1, 0)
        bad += framebuf.RECT.pack(0, 0, 10, 10, 5) + b"xxxxx"
        with self.assertRaises(framebuf.DeltaError):
            fb.apply(bad)
        self.assertFalse(fb.valid)
        # out of bounds
        fb2 = framebuf.FrameBuffer()
        apply_all(fb2, framebuf.encode(None, screen(1), W, H, 1))
        z = zlib.compress(b"\0" * 200)
        bad = framebuf.HEAD.pack(framebuf.MAGIC, framebuf.FLAG_END, 2, W, H, 1, 0)
        bad += framebuf.RECT.pack(235, 0, 10, 10, len(z)) + z
        with self.assertRaises(framebuf.DeltaError):
            fb2.apply(bad)

    def test_not_delta(self):
        self.assertFalse(framebuf.is_delta(b"\xff\xd8\xff\xe0" + b"\0" * 20))
        self.assertTrue(framebuf.is_delta(struct.pack("<BBHHHHH", 0x5A, 3, 1, 1, 1, 0, 0)))

    def test_rgb888_to_565(self):
        self.assertEqual(framebuf.rgb888_to_565(bytes([255, 0, 0, 0, 0, 255])),
                         bytes([0x00, 0xF8, 0x1F, 0x00]))


if __name__ == "__main__":
    unittest.main(verbosity=2)

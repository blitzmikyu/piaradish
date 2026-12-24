"""Game-data-free tests for piaradish/mcg.py — the LZSS decoder, the
row-unrotation machinery, and the mask-guided bustup derotation.

NOTE (2026-12-24, updated): the bustup encoding is RESOLVED — rows are
circularly rotated per-row and recovered through the sibling silhouette
mask; see the module comment in piaradish/mcg.py.  unrotate_rows is the
fallback approximation for maskless files, not the primary path.  These
tests pin the behavior of both paths with synthetic data.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from piaradish.mcg import (
    lzss_decode, unrotate_rows, needs_unrotate, _vertical_coherence,
    mask_guided_derotate, UNROTATE_IMPROVEMENT_THRESHOLD)


def encode_lzss_literals(data):
    """Minimal literal-only encoder matching the decoder's bit order:
    control byte LSB-first, bit set = literal."""
    out = bytearray()
    i = 0
    while i < len(data):
        chunk = data[i:i + 8]
        out.append((1 << len(chunk)) - 1)
        out += chunk
        i += len(chunk)
    return bytes(out)


class LzssTests(unittest.TestCase):
    def test_literal_roundtrip(self):
        payload = bytes(range(256))
        enc = encode_lzss_literals(payload)
        dec = lzss_decode(enc, len(payload))
        self.assertEqual(dec, payload)

    def test_output_length_cap(self):
        payload = bytes(range(100))
        enc = encode_lzss_literals(payload)
        dec = lzss_decode(enc, 40)
        self.assertEqual(len(dec), 40)
        self.assertEqual(dec, payload[:40])

    def test_empty_input(self):
        self.assertEqual(lzss_decode(b'', 100), b'')

    def test_match_copy(self):
        # control 0b00000011: bits 0,1 literals 'A','B'; bit 2 clear => match.
        # match word: displacement q=6 (ring positions hold 0 initially),
        # count high nibble 0 => len 3.  Ring starts zeroed so copies zeros.
        # literals 'A','B' occupy ring 0xfee,0xfef; choose displacement that
        # reads back 'A': after writing 2 literals pos = 0xff0, displacement
        # for q so that ring[q]='A': q = 0xfee.
        ctrl = 0b00000011
        stream = bytes([ctrl, ord('A'), ord('B'), 0xee, 0x0f])
        dec = lzss_decode(stream, 5)
        self.assertEqual(dec[:2], b'AB')
        # overlapping copy: q walks 0xfee,0xfef,0xff0 - the third byte reads
        # ring[0xff0] which the copy itself just wrote with 'A', so the
        # expansion is the correct LZSS overlap pattern A,B,A,B,A.
        self.assertEqual(dec[2:], b'ABA')


class UnrotateTests(unittest.TestCase):
    def _mkrows(self, rows, stride, rot_offsets):
        """Build a stream whose rows are rotations of a smooth gradient."""
        base = bytes((x * 2) % 256 for x in range(stride))
        out = bytearray()
        for y in range(rows):
            r = rot_offsets[y % len(rot_offsets)] % stride
            row = base[stride - r:] + base[:stride - r] if r else base
            # slight per-row intensity shift so rows differ vertically
            row = bytes((v + y) % 256 for v in row)
            out += row
        return bytes(out)

    def test_identity_passthrough_small(self):
        self.assertEqual(unrotate_rows(b'\x01\x02', 2, 1), b'\x01\x02')

    def test_rows_below_two_passthrough(self):
        data = b'\x09\x08\x07\x06'
        self.assertEqual(unrotate_rows(data, 4, 1), data)

    def test_smooth_gradient_converges(self):
        # rows of a horizontal gradient rotated by varying offsets: the
        # solver should reduce vertical delta vs the scrambled input.
        stride = 64
        rows = 12
        data = self._mkrows(rows, stride, [0, 7, 13, 3, 21, 9, 0, 17, 5, 11, 2, 19])
        before = _vertical_coherence(data, stride, rows)
        fixed = unrotate_rows(data, stride, rows)
        after = _vertical_coherence(fixed, stride, rows)
        self.assertGreaterEqual(after, before)

    def test_output_length_preserved(self):
        stride = 48
        rows = 8
        data = self._mkrows(rows, stride, [0, 5, 9, 2])
        fixed = unrotate_rows(data, stride, rows)
        self.assertEqual(len(fixed), len(data))

    def test_coherence_metric_range(self):
        stride = 32
        rows = 4
        same = bytes([7] * stride * rows)
        self.assertEqual(_vertical_coherence(same, stride, rows), 1.0)
        # alternating rows of two values: zero exact vertical agreement
        alt = bytearray()
        for y in range(rows):
            alt += bytes([1 if y % 2 else 2] * stride)
        self.assertEqual(_vertical_coherence(bytes(alt), stride, rows), 0.0)

    def test_needs_unrotate_gate(self):
        stride = 32
        rows = 6
        uniform = bytes([5] * stride * rows)
        # uniform data has perfect coherence — never needs unrotate
        self.assertFalse(needs_unrotate(uniform, stride, rows))

    def test_threshold_constant_documented(self):
        # pin the gate constant; the value is load-bearing for correct files
        self.assertEqual(UNROTATE_IMPROVEMENT_THRESHOLD, 0.10)


class MaskGuidedDerotateTests(unittest.TestCase):
    """Synthetic round-trip: build a correct image, rotate its rows, verify
    the mask-guided recovery restores the original byte-exactly."""

    def _sprite(self, w, h):
        """A synthetic opaque-blob sprite: rows carry a centred ellipse-ish
        blob of varying-width content, value 1 elsewhere (transparent key in
        the stream encoding)."""
        rows = []
        maskrows = []
        for y in range(h):
            # blob half-width grows then shrinks
            hw = int((w // 3) * (1 - abs(y - h / 2) / (h / 2)) + 2)
            cx = w // 2
            row = bytearray([1] * w)
            mrow = bytearray(w)
            for x in range(max(0, cx - hw), min(w, cx + hw)):
                row[x] = 10 + (x + y) % 200  # non-1 content
                mrow[x] = 0x10  # opaque in the mask encoding
            rows.append(bytes(row))
            maskrows.append(bytes(mrow))
        return rows, maskrows

    def test_roundtrip_exact(self):
        w, h = 40, 30
        rows, maskrows = self._sprite(w, h)
        # rotate each row by a pseudo-random per-row amount, stream order
        rots = [(y * 37 + 11) % w for y in range(h)]
        stream = bytearray()
        for y in range(h):
            r = rots[y]
            row = rows[y]
            # rotated stream row: stream[x] = orig[(x + r) % w] inversion:
            # the recovery uses corrected[x] = stream[(x + rot) % w], so build
            # stream[x] = orig[(x - r) mod w]... use the same form as the
            # recovery inverse: stream[(x+r)%w] pattern means we must store
            # stream[x] = orig[(x - r) % w] so that reading at (x+r) recovers
            # orig[x].
            stream += bytes(row[(x - r) % w] for x in range(w))
        stride = w  # already aligned
        mask = b''.join(maskrows)
        out = mask_guided_derotate(bytes(stream), stride, w, h, mask, w)
        self.assertIsNotNone(out)
        # after recovery: content pixels match the original artwork where
        # opaque; transparent stream-1 pixels are remapped to key index 0.
        for y in range(h):
            for x in range(w):
                got = out[y * stride + x]
                if maskrows[y][x]:
                    self.assertEqual(got, rows[y][x], f"opaque pixel {x},{y}")
                else:
                    self.assertEqual(got, 0, f"transparent pixel {x},{y}")

    def test_unrotated_file_returns_none(self):
        # a stream whose rows already agree with the mask at rotation 0
        # must pass through as 'not rotated' (None) so correctly-encoded
        # files are never mangled.
        w, h = 24, 10
        rows, maskrows = self._sprite(w, h)
        stream = b''.join(rows)
        mask = b''.join(maskrows)
        out = mask_guided_derotate(stream, w, w, h, mask, w)
        self.assertIsNone(out)

    def test_dimension_mismatch_returns_none(self):
        w, h = 24, 10
        rows, maskrows = self._sprite(w, h)
        stream = b''.join(rows)
        # mask too short
        out = mask_guided_derotate(stream, w, w, h, b'\x10' * 10, w)
        self.assertIsNone(out)


if __name__ == '__main__':
    unittest.main()

"""Game-data-free tests for piaradish/mcg.py — the LZSS decoder and the
row-unrotation machinery.

NOTE (2026-12-24): the per-row rotation model implemented by unrotate_rows
is REFUTED for the transparent bustup family — see
docs/pia3-sprite-decode-analysis-2.md.  These tests pin the behavior of the
machinery as-implemented (a vertical-smoothness approximation) so the
eventual correct bustup-encoding implementation has a differential target.
They deliberately do NOT assert that unrotated output is correct artwork.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from piaradish.mcg import (
    lzss_decode, unrotate_rows, needs_unrotate, _vertical_coherence,
    UNROTATE_IMPROVEMENT_THRESHOLD)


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


if __name__ == '__main__':
    unittest.main()

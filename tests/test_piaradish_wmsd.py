"""Game-data-free tests for the WMSD music container decoder."""
import os
import struct
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from piaradish.wmsd import WmsdFile, WmsdError, to_smf, _varlen  # noqa: E402


def build_wmsd(records, setup=b'', division=10, trailer=0):
    """records: list of (delta, extra, status, data1, data2)"""
    events_offset = 0x1F4
    header_end = 0x1E0
    body = bytearray(events_offset)
    body[:4] = b'WMSD'
    struct.pack_into('<I', body, 0x10, division)
    struct.pack_into('<I', body, 0x14, 0x8001)
    struct.pack_into('<I', body, 0x18, 1)
    ev = bytearray()
    for delta, extra, st, d1, d2 in records:
        ev += struct.pack('<III', delta, extra, st | (d1 << 8) | (d2 << 16))
    events_end = events_offset + len(ev)
    struct.pack_into('<I', body, 4, header_end)
    struct.pack_into('<I', body, 8, events_offset)
    struct.pack_into('<I', body, 0xC, events_end + trailer)
    return bytes(body) + bytes(ev) + bytes(trailer) + bytes(36)


class WmsdTests(unittest.TestCase):
    def test_bad_magic(self):
        with self.assertRaises(WmsdError):
            WmsdFile(b'XXXX' + b'\0' * 100)

    def test_parse_events(self):
        data = build_wmsd([
            (0, 0, 0x90, 60, 127),
            (10, 0, 0x90, 60, 0),
        ])
        w = WmsdFile(data)
        evs = w.events()
        self.assertEqual(len(evs), 2)
        self.assertEqual(evs[0].status, 0x90)
        self.assertEqual(evs[0].data1, 60)
        self.assertEqual(evs[0].data2, 127)
        self.assertEqual(evs[1].delta, 10)

    def test_zero_padding_dropped(self):
        data = build_wmsd([(0, 0, 0x90, 60, 127), (0, 0, 0, 0, 0)])
        w = WmsdFile(data)
        self.assertEqual(len(w.events()), 1)

    def test_smf_shape(self):
        data = build_wmsd([
            (0, 0, 0xC0, 5, 0),
            (0, 0, 0x90, 60, 127),
            (240, 0, 0x90, 60, 0),
        ])
        w = WmsdFile(data)
        smf = to_smf(w)
        self.assertEqual(smf[:4], b'MThd')
        self.assertIn(b'MTrk', smf)
        # type-0 single track, division default 60
        fmt, ntrk, div = struct.unpack_from('>HHH', smf, 8)
        self.assertEqual(fmt, 0)
        self.assertEqual(ntrk, 1)

    def test_smf_program_change_single_data_byte(self):
        data = build_wmsd([(0, 0, 0xC5, 42, 0)])
        w = WmsdFile(data)
        smf = to_smf(w)
        self.assertIn(bytes((0xC5, 42)), smf)

    def test_varlen_encoding(self):
        self.assertEqual(_varlen(0), b'\x00')
        self.assertEqual(_varlen(0x7F), b'\x7f')
        self.assertEqual(_varlen(0x80), b'\x81\x00')
        self.assertEqual(_varlen(240), b'\x81\x70')

    def test_trailer_tolerance(self):
        # corpus files carry 0/4/8-byte zero trailers before events_end
        data = build_wmsd([(0, 0, 0x90, 60, 100)], trailer=8)
        w = WmsdFile(data)
        self.assertEqual(len(w.events()), 1)

    def test_division_hint_read(self):
        data = build_wmsd([(0, 0, 0x90, 60, 100)], division=8)
        w = WmsdFile(data)
        self.assertEqual(w.division_hint, 8)


if __name__ == '__main__':
    unittest.main()

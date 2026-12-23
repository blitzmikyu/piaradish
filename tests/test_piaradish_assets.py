"""Game-data-free tests for the piaradish voice decoder (tools/piaradish/assets.py)."""
import os
import struct
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))

from piaradish.assets import (
    VOICE_ADJ, VOICE_STEP, VOICE_RATE, decode_voice, decode_voice_bytes, pcm_fnv64)


class VoiceTests(unittest.TestCase):
    def test_tables_shape(self):
        self.assertEqual(len(VOICE_ADJ), 16)
        self.assertEqual(len(VOICE_STEP), 89)
        self.assertEqual(VOICE_STEP[0], 7)
        self.assertEqual(VOICE_STEP[-1], 32767)
        self.assertEqual(VOICE_RATE, 22050)

    def test_silence_input_decodes_near_zero(self):
        out = decode_voice(bytes(100))
        self.assertEqual(len(out), 200)
        self.assertTrue(all(-32768 <= s <= 32767 for s in out))

    def test_alternating_max_nibbles_clamped(self):
        out = decode_voice(b'\x77' * 200)
        self.assertEqual(len(out), 400)
        self.assertLessEqual(max(out), 32767)
        self.assertGreater(out[-1], 32000)

    def test_negative_zero_nibbles_hold(self):
        out = decode_voice(b'\x88' * 50)
        self.assertTrue(all(s == 0 for s in out))

    def test_sample_count_is_twice_input(self):
        for n in (1, 7, 100):
            self.assertEqual(len(decode_voice(bytes(n))), 2 * n)

    def test_high_nibble_first_order(self):
        out = decode_voice(b'\x70')
        self.assertEqual(len(out), 2)
        out2 = decode_voice(b'\x07')
        self.assertNotEqual(out, out2)
        self.assertGreater(out[0], out2[0])

    def test_decode_bytes_roundtrip_length(self):
        raw = decode_voice_bytes(b'\x45' * 30)
        self.assertEqual(len(raw), 120)
        vals = struct.unpack('<60h', raw)
        self.assertEqual(len(vals), 60)

    def test_known_vector(self):
        # byte 0x00 -> nibbles 0,0: delta 0 both times, predictor holds 0
        self.assertEqual(decode_voice(b'\x00'), [0, 0])
        # byte 0x10: first nibble 1 -> idx clamps to 0, d=(1*7)>>2=1, p=1
        # second nibble 0 -> d=0, p holds 1
        out = decode_voice(b'\x10')
        self.assertEqual(out[0], 1)
        self.assertEqual(out[1], 1)

    def test_fnv64_deterministic(self):
        a = pcm_fnv64([0, 1, -1, 32767, -32768])
        b = pcm_fnv64([0, 1, -1, 32767, -32768])
        self.assertEqual(a, b)
        self.assertEqual(len(a), 16)
        c = pcm_fnv64([0, 1, -1, 32767, -32767])
        self.assertNotEqual(a, c)

    def test_index_clamping(self):
        # long run of 0xFF nibbles drives index up; must clamp at 88 not crash
        out = decode_voice(b'\xff' * 500)
        self.assertEqual(len(out), 1000)
        self.assertTrue(all(-32768 <= s <= 32767 for s in out))


if __name__ == '__main__':
    unittest.main()

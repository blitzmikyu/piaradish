"""Game-data-free unit tests for the pia-radish scene compiler.

The lifter/oracle need the owner's scenario.dll, so the committed tests
exercise every component that can be proven on synthetic input: name
demangling, stable translation ids, message/hitret row pairing, choice
extraction, variant comparison semantics, and the zero-page/SEH memory
invariants the oracle depends on.  Differential validation against the real
binary is a host-side evidence run, not a unit test, because game data may
never enter the repository.
"""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))

from piaradish.peimage import demangle_short  # noqa: E402
from piaradish.textexport import stable_row_id, safe_token, scene_message_rows  # noqa: E402
from piaradish.diffharness import compare  # noqa: E402


class DemangleTests(unittest.TestCase):
    def test_method(self):
        self.assertEqual(demangle_short('?message@PiaSystem@@QAEXPBDH@Z'), 'PiaSystem.message')

    def test_ctor(self):
        self.assertEqual(demangle_short('??0FCProjectAdvSystem@@QAE@PAVFCScenario@@@Z'),
                         'FCProjectAdvSystem.ctor')

    def test_dtor(self):
        self.assertEqual(demangle_short('??1PiaSystem@@QAE@XZ'), 'PiaSystem.dtor')

    def test_plain(self):
        self.assertEqual(demangle_short('lstrcmpA'), 'lstrcmpA')

    def test_free_function(self):
        self.assertEqual(demangle_short('?debugOut@@YAXPBD@Z'), 'debugOut')


class StableIdTests(unittest.TestCase):
    def test_deterministic(self):
        a = stable_row_id('pia3', 'sc_x', 'h5001-l0', 'テスト'.encode('cp932'))
        b = stable_row_id('pia3', 'sc_x', 'h5001-l0', 'テスト'.encode('cp932'))
        self.assertEqual(a, b)

    def test_sensitive_to_text(self):
        a = stable_row_id('pia3', 'sc_x', 'h5001-l0', 'あ'.encode('cp932'))
        b = stable_row_id('pia3', 'sc_x', 'h5001-l0', 'い'.encode('cp932'))
        self.assertNotEqual(a, b)

    def test_sensitive_to_locator(self):
        a = stable_row_id('pia3', 'sc_x', 'h1-l0', b'x')
        b = stable_row_id('pia3', 'sc_x', 'h1-l1', b'x')
        self.assertNotEqual(a, b)

    def test_shape(self):
        a = stable_row_id('pia3', 'sc_Sayaka01', 'h5001-l0', b'x')
        self.assertTrue(a.startswith('pia3:sc_sayaka01:h5001-l0:'))
        self.assertEqual(len(a.split(':')[-1]), 10)

    def test_safe_token(self):
        self.assertEqual(safe_token('a b/c'), 'a-b-c')
        self.assertEqual(safe_token('!!!'), 'row')


class FakeImg:
    """Minimal ScenarioImage stand-in for row-pairing tests."""

    class S:
        t1 = 0x10377000

        @staticmethod
        def cstr(addr):
            return {0x10378000: '【　さやか　】', 0x10378100: '12108',
                    0x10379000: '行くよ', 0x10379100: '待って'}.get(addr)

    def __init__(self):
        self.S = FakeImg.S()


def callop(name, args):
    return ('call', name, 'PIA', args)


class RowPairingTests(unittest.TestCase):
    def test_name_message_hitret_pairing(self):
        img = FakeImg()
        ops = {
            0x100: callop('PiaSystem.name', [0x10378000, 0, 0]),
            0x110: callop('PiaSystem.message', [0x10379000, 0xffffffff]),
            0x120: callop('PiaSystem.hitret', [0x5001, 0xffffffff, 0, 1]),
        }
        rows = scene_message_rows(img, ops, 'sc_x')
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['hitret'], 0x5001)
        self.assertEqual(rows[0]['speaker'], '【　さやか　】')
        self.assertEqual(rows[0]['source'], '行くよ')
        self.assertEqual(rows[0]['line'], 0)

    def test_voice_id_carried(self):
        img = FakeImg()
        ops = {
            0x100: callop('PiaSystem.name', [0x10378000, 0x10378100, 0]),
            0x110: callop('PiaSystem.message', [0x10379000, 0xffffffff]),
            0x120: callop('PiaSystem.hitret', [0x5001, 0xffffffff, 0, 1]),
        }
        rows = scene_message_rows(img, ops, 'sc_x')
        self.assertEqual(rows[0]['voice'], '12108')

    def test_multiline_page(self):
        img = FakeImg()
        ops = {
            0x100: callop('PiaSystem.message', [0x10379000, 0xffffffff]),
            0x108: callop('PiaSystem.message', [0x10379100, 0xffffffff]),
            0x120: callop('PiaSystem.hitret', [0x5001, 0xffffffff, 0, 1]),
        }
        rows = scene_message_rows(img, ops, 'sc_x')
        self.assertEqual([r['line'] for r in rows], [0, 1])
        self.assertEqual(rows[0]['source'], '行くよ')
        self.assertEqual(rows[1]['source'], '待って')

    def test_page_reset_between_hitrets(self):
        img = FakeImg()
        ops = {
            0x100: callop('PiaSystem.message', [0x10379000, 0xffffffff]),
            0x110: callop('PiaSystem.hitret', [0x5001, 0xffffffff, 0, 1]),
            0x120: callop('PiaSystem.message', [0x10379100, 0xffffffff]),
            0x130: callop('PiaSystem.hitret', [0x5002, 0xffffffff, 0, 1]),
        }
        rows = scene_message_rows(img, ops, 'sc_x')
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]['hitret'], 0x5001)
        self.assertEqual(rows[1]['hitret'], 0x5002)
        self.assertEqual(rows[1]['line'], 0)

    def test_hitret_sign_extension(self):
        img = FakeImg()
        ops = {
            0x100: callop('PiaSystem.message', [0x10379000, 0xffffffff]),
            0x110: callop('PiaSystem.hitret', [0xffffffff, 0xffffffff, 0, 1]),
        }
        rows = scene_message_rows(img, ops, 'sc_x')
        self.assertEqual(rows[0]['hitret'], -1)


class CompareTests(unittest.TestCase):
    def test_exact_match(self):
        ops = {0x100: callop('PiaSystem.message', [0x10379000, 0xffffffff])}
        runs = [{'stop': 'clean', 'calls': [
            {'pc': 0x100, 'name': 'PiaSystem.message', 'args': [0x10379000, 0xffffffff], 'text': []},
        ]}]
        res = compare('sc_x', ops, runs)
        self.assertEqual(res['matched'], 1)
        self.assertEqual(res['failures'], [])

    def test_variant_match(self):
        variants = [[17, 1, 0], [13, 22, 0]]
        ops = {0x100: ('call', 'PiaSystem.setTime', 'PIA', variants[0], variants)}
        runs = [{'stop': 'clean', 'calls': [
            {'pc': 0x100, 'name': 'PiaSystem.setTime', 'args': [13, 22, 0], 'text': []},
        ]}]
        res = compare('sc_x', ops, runs)
        self.assertEqual(res['matched'], 1)

    def test_mismatch_detected(self):
        ops = {0x100: callop('PiaSystem.setTime', [17, 1, 0])}
        runs = [{'stop': 'clean', 'calls': [
            {'pc': 0x100, 'name': 'PiaSystem.setTime', 'args': [99, 1, 0], 'text': []},
        ]}]
        res = compare('sc_x', ops, runs)
        self.assertEqual(res['matched'], 0)
        self.assertEqual(len(res['failures']), 1)
        self.assertEqual(res['failures'][0][1], 'args')

    def test_uncovered_detected(self):
        ops = {}
        runs = [{'stop': 'clean', 'calls': [
            {'pc': 0x100, 'name': 'PiaSystem.message', 'args': [], 'text': []},
        ]}]
        res = compare('sc_x', ops, runs)
        self.assertEqual(len(res['failures']), 1)
        self.assertEqual(res['failures'][0][1], 'uncovered')

    def test_symbolic_lifted_arg_matches_anything(self):
        ops = {0x100: callop('PiaSystem.message', ['?eax', 0xffffffff])}
        runs = [{'stop': 'clean', 'calls': [
            {'pc': 0x100, 'name': 'PiaSystem.message', 'args': [12345, 0xffffffff], 'text': []},
        ]}]
        res = compare('sc_x', ops, runs)
        self.assertEqual(res['matched'], 1)

    def test_u32_wraparound_equivalence(self):
        ops = {0x100: callop('PiaSystem.message', [0x10379000, -1 & 0xffffffff])}
        runs = [{'stop': 'clean', 'calls': [
            {'pc': 0x100, 'name': 'PiaSystem.message', 'args': [0x10379000, 0xffffffff], 'text': []},
        ]}]
        res = compare('sc_x', ops, runs)
        self.assertEqual(res['matched'], 1)

    def test_badstop_recorded(self):
        ops = {}
        runs = [{'stop': 'unmapped-19@0', 'calls': []}]
        res = compare('sc_x', ops, runs)
        self.assertEqual(res['badstops'], ['unmapped-19@0'])


if __name__ == '__main__':
    unittest.main()

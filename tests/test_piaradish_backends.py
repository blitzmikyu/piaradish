"""Game-data-free unit tests for the unified backend abstraction (phase A of
the unified multi-backend architecture).

Covers: the ExecutionBackend interface contract, the backend-agnostic
ChainHost, the scenedll backend's delegation shape, the MES grammar parser
(synthetic scripts — no game data), the MRG reader on synthetic archives,
and the mesvm backend's parse-level execution behaviour.  Real-corpus
validation (401/401 parse, byte-identical replay) is host-side evidence,
not a unit test, because it needs the owner's game trees.
"""
import struct
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))

from piaradish.backend import ExecutionBackend  # noqa: E402
from piaradish.enginecore import EngineCore  # noqa: E402
from piaradish.host import ChainHost  # noqa: E402
from piaradish.mesparse import ParseError, parse_script, iter_text_ops  # noqa: E402


def build_mes(ops_bytes, magic=b'ADVWin32 1.00  \0'):
    """Assemble a synthetic MES script: magic + size block + op bytes."""
    hdrsize = 0x20
    body = ops_bytes
    fsize = hdrsize + len(body)
    hdr = magic + struct.pack('4xII4x', fsize, hdrsize)
    assert len(hdr) == 0x20
    return hdr + body


def op_text(bts):
    """0x11 text op with a NUL-terminated byte string."""
    return b'\x11' + bts + b'\0'


def op_jmp(target):
    return b'\x03\xe4' + struct.pack('<I', target)


def op_param(opcode, *params):
    """Parameterized op: opcode followed by tagged operand bytes."""
    out = bytes([opcode])
    for tag, payload in params:
        out += bytes([tag]) + payload
    return out


class MesParseTests(unittest.TestCase):
    def test_magic_detection(self):
        data = build_mes(b'\x02', b'ADVWin32 1.00  \0')
        profile, ops = parse_script(data)
        self.assertEqual(profile, 'advwin32')
        data = build_mes(b'\x02', b'SmartAdv 1.00  \0')
        profile, ops = parse_script(data)
        self.assertEqual(profile, 'smartadv')

    def test_bad_magic_raises(self):
        with self.assertRaises(ParseError):
            parse_script(b'NOPE' + b'\0' * 100)

    def test_text_op_decode(self):
        data = build_mes(op_text('テスト'.encode('cp932')) + b'\x02')
        profile, ops = parse_script(data)
        texts = list(iter_text_ops(ops))
        self.assertEqual(len(texts), 1)
        self.assertEqual(texts[0][1], 'テスト')

    def test_jump_op_decode(self):
        data = build_mes(op_jmp(0x1234) + b'\x02')
        profile, ops = parse_script(data)
        self.assertEqual(ops[0][1], 0x03)
        self.assertEqual(ops[0][2], 0x1234)

    def test_opcode_ceiling_enforced(self):
        # opcode 0x7d exceeds the advwin32 ceiling 0x7b: the documented
        # SmartAdv extension shape — parse must fail honestly
        data = build_mes(bytes([0x7d, 0xe2, 1]) + b'\x02')
        with self.assertRaises(ParseError):
            parse_script(data)

    def test_parametrized_op_operands(self):
        # op 0x5e with two cstring operands (mirrors the real startup.mes
        # shape: title string + module string)
        body = op_param(0x5e, (0xe5, b'TITLE\0'), (0xe5, b'MOD\0')) + b'\x02'
        data = build_mes(body)
        profile, ops = parse_script(data)
        self.assertEqual(ops[0][1], 0x5e)
        paras = ops[0][2]
        self.assertEqual(len(paras), 2)
        self.assertEqual(paras[0], ('str', b'TITLE'))
        self.assertEqual(paras[1], ('str', b'MOD'))

    def test_bracket_expression_decode(self):
        # 0x13 bracket: u8 operand then terminator 01
        body = b'\x13\xe2\x2a\x01' + b'\x02'
        data = build_mes(body)
        profile, ops = parse_script(data)
        self.assertEqual(ops[0][1], 0x13)
        self.assertEqual(ops[0][2], [('u8', 0x2a)])

    def test_smartadv_extension_ops_parse(self):
        # smartadv ceiling 0x7e: 0x7c/0x7d parse as parameterized ops with
        # the same self-delimiting operand scan (sub-opcode u8 first for 7d)
        body = bytes([0x7d, 0xe2, 9, 0xe2, 0]) + bytes([0x7c]) + b'\x02'
        data = build_mes(body, b'SmartAdv 1.00  \0')
        profile, ops = parse_script(data)
        self.assertEqual(profile, 'smartadv')
        self.assertEqual(ops[0][1], 0x7d)
        self.assertEqual(ops[0][2], [('u8', 9), ('u8', 0)])
        self.assertEqual(ops[1][1], 0x7c)

    def test_smartadv_ceiling_default_per_profile(self):
        # the same bytes fail under advwin32 but pass under smartadv —
        # the ceiling is profile-selected, not global
        body = bytes([0x7d, 0xe2, 1]) + b'\x02'
        with self.assertRaises(ParseError):
            parse_script(build_mes(body, b'ADVWin32 1.00  \0'))
        profile, ops = parse_script(build_mes(body, b'SmartAdv 1.00  \0'))
        self.assertEqual(ops[0][1], 0x7d)

    def test_smartadv_ceiling_still_enforced(self):
        # 0x7f is beyond even the smartadv ceiling (the interpreter's
        # handler table is 0x7f entries 0x00-0x7e)
        body = bytes([0x7f, 0xe2, 1]) + b'\x02'
        with self.assertRaises(ParseError):
            parse_script(build_mes(body, b'SmartAdv 1.00  \0'))

    def test_jump_target_base(self):
        # jump target = operand + position of the e4 tag byte (off+1),
        # recovered from smartadv.dll FUN_10009790 and boundary-validated
        # 87,756/87,756 on the pia1 corpus
        from piaradish.mesparse import jump_target
        data = build_mes(op_jmp(5) + b'\x02', b'SmartAdv 1.00  \0')
        profile, ops = parse_script(data)
        off, opcode, operand = ops[0]
        self.assertEqual(jump_target(off, operand), 5 + off + 1)

    def test_eudc_decodes_to_pua(self):
        # game-font glyph pair 0xEC 0x41 (the corpus 'kiss heart' glyph)
        # maps deterministically into the BMP private-use area rather than
        # U+FFFD; standard text unaffected
        from piaradish.mesparse import decode_cp932_eudc
        self.assertEqual(decode_cp932_eudc('テスト'.encode('cp932')), 'テスト')
        decoded = decode_cp932_eudc(b'\x82\xa0\xec\x41')
        self.assertEqual(decoded[0], 'あ')
        self.assertTrue(0xF000 <= ord(decoded[1]) <= 0xF4FF)
        # deterministic + distinct per byte pair
        self.assertNotEqual(decode_cp932_eudc(b'\xec\x41'), decode_cp932_eudc(b'\xec\x4a'))
        # no replacement chars anywhere in the corpus glyph pairs
        self.assertNotIn('\ufffd', decode_cp932_eudc(b'\xec\x41\xeb\xbd\x85\x41'))

    def test_eudc_roundtrip_distinct(self):
        # every unmapped byte pair gets a distinct private-use codepoint
        from piaradish.mesparse import _eudc_pua
        seen = set()
        for lead in (0xEB, 0xEC, 0xEF):
            for trail in (0x40, 0x41, 0x4A, 0xBD, 0xFA):
                pua = _eudc_pua(lead, trail)
                self.assertIsNotNone(pua)
                self.assertNotIn(pua, seen)
                seen.add(pua)
        # the standard-area hole maps to its documented slot, distinct
        # from the game-font rows
        hole = _eudc_pua(0x85, 0x41)
        self.assertEqual(hole, 0xF240)
        self.assertNotIn(hole, seen)


class BackendInterfaceTests(unittest.TestCase):
    def test_abstract_backend_unimplemented(self):
        core = EngineCore()
        be = ExecutionBackend(core)
        with self.assertRaises(NotImplementedError):
            be.run_unit('x')
        with self.assertRaises(NotImplementedError):
            be.load_unit('x')
        self.assertIsNone(be.chain_error('x', 'y'))
        self.assertIsNone(be.entry_unit())

    def test_core_is_backend_owned_reference(self):
        core = EngineCore()
        be = ExecutionBackend(core)
        self.assertIs(be.core, core)

    def test_describe_shape(self):
        d = ExecutionBackend(EngineCore()).describe()
        self.assertIn('backend_id', d)
        self.assertIn('generation', d)


class FakeBackend(ExecutionBackend):
    """A minimal scripted backend proving ChainHost is backend-agnostic."""

    backend_id = 'fake'

    def __init__(self, core, units):
        super().__init__(core)
        self.units = units  # name -> (next_unit, exit)

    def load_unit(self, unit):
        if unit in self.units:
            return self.units[unit]
        raise KeyError(unit)

    def run_unit(self, unit):
        nxt, exitr = self.units[unit]
        if nxt:
            self.core.state.next_scene = nxt
        return {'scene': unit, 'ins': 1, 'exit': exitr}


class ChainHostTests(unittest.TestCase):
    def test_chain_follows_mailbox(self):
        core = EngineCore()
        be = FakeBackend(core, {
            'a': ('b', 'ret'),
            'b': ('c', 'ret'),
            'c': (None, 'ret'),
        })
        host = ChainHost(be)
        chain = host.run('a')
        self.assertEqual([c['scene'] for c in chain], ['a', 'b', 'c'])

    def test_missing_unit_terminates(self):
        core = EngineCore()
        be = FakeBackend(core, {'a': ('missing', 'ret')})
        host = ChainHost(be)
        chain = host.run('a')
        self.assertEqual(chain[-1]['error'], 'missing-export')

    def test_chain_error_hook(self):
        class Guarded(FakeBackend):
            def chain_error(self, next_unit, next_module):
                if next_module:
                    return 'foreign-module'
                return None

        core = EngineCore()
        be = Guarded(core, {'a': ('b', 'ret'), 'b': (None, 'ret')})
        host = ChainHost(be)
        # no module set: chain proceeds fine
        chain = host.run('a')
        self.assertEqual(len(chain), 2)

    def test_frame_boundary_applies_deferred_time(self):
        class Timey(FakeBackend):
            def run_unit(self, unit):
                meta = super().run_unit(unit)
                self.core.state.pending_time = (12, 30)
                return meta

        core = EngineCore()
        be = Timey(core, {'a': (None, 'ret')})
        host = ChainHost(be)
        chain = host.run('a')
        self.assertTrue(chain[0].get('pending_applied'))
        self.assertEqual(core.state.ints[0x20], 12)
        self.assertEqual(core.state.ints[0x21], 30)
        self.assertIsNone(core.state.pending_time)


class MesVmBackendTests(unittest.TestCase):
    def _backend_with(self, scripts):
        """A mesvm backend fed synthetic scripts without an MRG archive."""
        from piaradish.backends.mesvm import MesVmBackend

        class MemArchive:
            flavor = 'synthetic'

            def __init__(self, scripts):
                self._s = scripts
                self.byname = {k.upper(): k for k in scripts}

            def names(self):
                return list(self._s)

            def read(self, key):
                return self._s[self.byname[key.upper()]]

        return MesVmBackend(MemArchive(scripts), EngineCore())

    def test_text_walk_emits_core_messages(self):
        script = build_mes(op_text('行一'.encode('cp932')) + op_text('行二'.encode('cp932')) + b'\x02')
        be = self._backend_with({'T.MES': script})
        meta = be.run_unit('T.MES')
        self.assertEqual(meta['text_ops'], 2)
        msgs = [t for t in be.core.trace if t['name'] == 'PiaSystem.message']
        self.assertEqual(len(msgs), 2)
        self.assertEqual(msgs[0]['args'][0], '行一')

    def test_unconditional_jump_followed(self):
        # layout: jmp -> skips a text op, lands on the second
        skip = op_text('スキップ'.encode('cp932'))
        land = op_text('着地'.encode('cp932'))
        # hdrsize 0x20; jmp is 6 bytes so target = 0x20 + 6 + len(skip)
        target = 0x20 + 6 + len(skip)
        script = build_mes(op_jmp(target) + skip + land + b'\x02')
        be = self._backend_with({'T.MES': script})
        meta = be.run_unit('T.MES')
        self.assertEqual(meta['jumps_taken'], 1)
        self.assertEqual(meta['text_ops'], 1)
        msgs = [t for t in be.core.trace if t['name'] == 'PiaSystem.message']
        self.assertEqual(msgs[0]['args'][0], '着地')

    def test_unknown_opcode_honest_stop(self):
        script = build_mes(op_param(0x5e, (0xe5, b'X\0')) + op_text('y'.encode('ascii')) + b'\x02')
        be = self._backend_with({'T.MES': script})
        meta = be.run_unit('T.MES')
        self.assertTrue(meta['exit'].startswith('unimplemented-op:5e'))
        self.assertEqual(meta['stop_opcode'], '5e')
        # no text emitted: the stop precedes it
        self.assertEqual(meta['text_ops'], 0)

    def test_missing_unit_keyerror(self):
        be = self._backend_with({})
        with self.assertRaises(KeyError):
            be.run_unit('NOPE.MES')
        self.assertFalse(be.has_unit('NOPE.MES'))

    def test_chain_host_runs_mesvm(self):
        """The unified host drives the mesvm backend with no backend
        special-casing — the multi-backend architecture proof."""
        script = build_mes(op_text('一'.encode('cp932')) + b'\x02')
        be = self._backend_with({'STARTUP.MES': script})
        host = ChainHost(be)
        chain = host.run('STARTUP.MES')
        self.assertEqual(chain[0]['scene'], 'STARTUP.MES')
        self.assertEqual(chain[0]['exit'], 'end-op')

    def test_entry_unit_startup(self):
        script = build_mes(b'\x02')
        be = self._backend_with({'STARTUP.MES': script})
        self.assertEqual(be.entry_unit(), 'STARTUP.MES')

    def test_describe_reports_parse_level(self):
        be = self._backend_with({})
        d = be.describe()
        self.assertEqual(d['backend_id'], 'mesvm')
        self.assertIn('parse-level', d['delivery'])


class ScenedllBackendShapeTests(unittest.TestCase):
    def test_interface_surface(self):
        from piaradish.backends.scenedll import ScenedllBackend
        self.assertEqual(ScenedllBackend.backend_id, 'scenedll')
        # foreign-dll chain rule is backend-specific and lives on the backend
        be = ScenedllBackend.__new__(ScenedllBackend)
        self.assertEqual(be.chain_error('x', 'other.dll'), 'foreign-dll:other.dll')
        self.assertIsNone(be.chain_error('x', 'scenario.dll'))
        self.assertIsNone(be.chain_error('x', None))
        self.assertEqual(be.entry_unit(), 'sc_start')

    def test_hostdriver_adapter_exists(self):
        from piaradish.interp import HostDriver
        from piaradish.host import ChainHost
        # the adapter still exists for phase-2 consumers
        self.assertTrue(callable(HostDriver))
        self.assertTrue(callable(ChainHost))


if __name__ == '__main__':
    unittest.main()

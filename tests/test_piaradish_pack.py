"""Game-data-free unit tests for the translation-pack lane.

Covers: the piaradish-pack-v1 format roundtrip (zip and directory), the
emission-key algebra, the TextResolver rendering policy ({name}, PUA
glyphs), the mesvm display-line merge emission contract, pack-driven
display-line substitution, fragment suppression, and choice-caption
substitution through the bracket rewrite.  All fixtures are synthetic —
no game data, no production content.
"""
import struct
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from piaradish.enginecore import EngineCore  # noqa: E402
from piaradish.pack import (TranslationPack, mes_line_key, mes_choice_key,  # noqa: E402
                            pia3_key, PACK_FORMAT)
from piaradish.presentation import TextResolver  # noqa: E402
from piaradish.backends.mesvm import MesVmBackend  # noqa: E402


def build_mes(ops_bytes, magic=b'ADVWin32 1.00  \0'):
    hdrsize = 0x20
    body = ops_bytes
    fsize = hdrsize + len(body)
    hdr = magic + struct.pack('4xII4x', fsize, hdrsize)
    return hdr + body


def op_text(bts):
    return b'\x11' + bts + b'\0'


def op_insert():
    """0x38 name-insert op with a vare8 operand."""
    return b'\x38\xe8\x05\x00'


class MemArchive:
    flavor = 'synthetic'

    def __init__(self, scripts):
        self._s = scripts
        self.byname = {k.upper(): k for k in scripts}

    def names(self):
        return list(self._s)

    def read(self, key):
        return self._s[self.byname[key.upper()]]


def backend_with(scripts, pack=None):
    return MesVmBackend(MemArchive(scripts), EngineCore(), pack=pack)


class KeyAlgebraTests(unittest.TestCase):
    def test_mes_keys(self):
        self.assertEqual(mes_line_key('7M28D.MES', 0x115), 'mes:7m28d.mes:off115-t')
        self.assertEqual(mes_choice_key('AM001.MES', 0xe41), 'mes:am001.mes:ce41-c')

    def test_pia3_key(self):
        self.assertEqual(pia3_key('sc_open01', 0x100086f6), 'pia3:sc_open01:p100086f6')


class PackRoundtripTests(unittest.TestCase):
    def _pack(self):
        pack = TranslationPack({'format': PACK_FORMAT, 'game': 'pia2', 'version': '0.1.0',
                                'pua_policy': 'keep'})
        pack.lines['mes:7m28d.mes:off115-t'] = 'Hello {name}, welcome back.'
        pack.line_ids['mes:7m28d.mes:off115-t'] = 'pia2:7m28d.mes:off115-t:abcdef0123'
        pack.lines['mes:7m28d.mes:off120-t'] = ''  # frag suppression (no id)
        pack.choices['mes:7m28d.mes:c1ab-c'] = (3, 'Go to the restaurant')
        pack.choice_ids['mes:7m28d.mes:c1ab-c'] = 'pia2:7m28d.mes:c1ab-c:abcdef0124'
        return pack

    def test_zip_roundtrip(self):
        import tempfile, os
        pack = self._pack()
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, 'test.piapack')
            pack.save(path)
            loaded = TranslationPack.load(path)
        self.assertEqual(loaded.lines['mes:7m28d.mes:off115-t'], 'Hello {name}, welcome back.')
        self.assertEqual(loaded.lines['mes:7m28d.mes:off120-t'], '')
        self.assertNotIn('mes:7m28d.mes:off120-t', loaded.line_ids)
        self.assertEqual(loaded.choices['mes:7m28d.mes:c1ab-c'], (3, 'Go to the restaurant'))
        self.assertEqual(loaded.manifest['game'], 'pia2')
        self.assertEqual(loaded.manifest['format'], PACK_FORMAT)

    def test_line_and_choice_queries(self):
        pack = self._pack()
        self.assertEqual(pack.line_override('mes:7m28d.mes:off115-t'), 'Hello {name}, welcome back.')
        self.assertIsNone(pack.line_override('mes:other:off0-t'))
        self.assertEqual(pack.choice_override('mes:7m28d.mes:c1ab-c'), (3, 'Go to the restaurant'))
        self.assertIsNone(pack.choice_override('mes:other:c0-c'))


class ResolverPolicyTests(unittest.TestCase):
    def test_name_interpolation(self):
        tr = TextResolver({'k': 'Hey {name}, hi'}, player_name='Yuusuke')
        self.assertEqual(tr.present('k', 'jp'), 'Hey Yuusuke, hi')

    def test_name_interpolates_originals_too(self):
        # a partial pack: untranslated rows pass through but {name} still renders
        tr = TextResolver({}, player_name='Yuusuke')
        self.assertEqual(tr.present('missing', '{name}くん'), 'Yuusukeくん')

    def test_pua_keep_default(self):
        tr = TextResolver({'k': 'love  end'})
        self.assertEqual(tr.present('k', 'x'), 'love  end')

    def test_pua_map_policy(self):
        tr = TextResolver({'k': 'love  end'}, pua_map={'': '<3'})
        self.assertEqual(tr.present('k', 'x'), 'love <3 end')

    def test_resolver_from_pack(self):
        pack = TranslationPack({'game': 'pia2', 'pua_policy': 'keep'})
        pack.lines['mes:x:off1-t'] = 'substituted'
        tr = pack.resolver(player_name='Aki')
        self.assertEqual(tr.present('mes:x:off1-t', '日本語'), 'substituted')
        self.assertIs(tr.pack, pack)


class DisplayLineMergeTests(unittest.TestCase):
    def test_plain_concatenation(self):
        script = build_mes(op_text('abc'.encode()) + op_text('def'.encode()) + b'\x02')
        be = backend_with({'T.MES': script})
        be.run_unit('T.MES')
        msgs = [t for t in be.core.trace if t['name'] == 'PiaSystem.message']
        self.assertEqual(len(msgs), 1)
        self.assertEqual(msgs[0]['args'][0], 'abcdef')

    def test_insert_merges_with_name_token(self):
        script = build_mes(op_text('それじゃ'.encode('cp932')) + op_insert()
                           + op_text('クン'.encode('cp932')) + b'\x02')
        be = backend_with({'T.MES': script})
        be.run_unit('T.MES')
        msgs = [t for t in be.core.trace if t['name'] == 'PiaSystem.message']
        self.assertEqual(len(msgs), 1)
        self.assertEqual(msgs[0]['args'][0], 'それじゃ{name}クン')

    def test_control_op_breaks_line(self):
        # a bracket expression between text ops closes the line — two lines
        bracket = b'\xe7\x05\x00\xcb\x01'  # ints[5] = ... trivial
        script = build_mes(op_text('one'.encode()) + b'\x13' + bracket
                           + op_text('two'.encode()) + b'\x02')
        be = backend_with({'T.MES': script})
        be.run_unit('T.MES')
        msgs = [t for t in be.core.trace if t['name'] == 'PiaSystem.message']
        self.assertEqual(len(msgs), 2)
        self.assertEqual(msgs[0]['args'][0], 'one')
        self.assertEqual(msgs[1]['args'][0], 'two')

    def test_emission_keys_line_start(self):
        script = build_mes(op_text('x'.encode()) + op_text('y'.encode()) + b'\x02')
        be = backend_with({'T.MES': script})
        be.run_unit('T.MES')
        msgs = [t for t in be.core.trace if t['name'] == 'PiaSystem.message']
        self.assertEqual(msgs[0]['ret']['key'], 'mes:t.mes:off20-t')

    def test_no_key_when_unit_has_none(self):
        # key is present but resolution is a presentation decision — backend
        # tags unconditionally, resolver decides
        script = build_mes(op_text('x'.encode()) + b'\x02')
        be = backend_with({'T.MES': script})
        be.run_unit('T.MES')
        msgs = [t for t in be.core.trace if t['name'] == 'PiaSystem.message']
        self.assertIn('key', msgs[0]['ret'])


class PackSubstitutionTests(unittest.TestCase):
    def test_display_line_substitution(self):
        script = build_mes(op_text('jp-one'.encode()) + b'\x13\xe7\x05\x00\xcb\x01'
                           + op_text('jp-two'.encode()) + b'\x02')
        pack = TranslationPack({'game': 'pia2'})
        pack.lines['mes:t.mes:off20-t'] = 'EN-ONE'
        be = backend_with({'T.MES': script}, pack=pack)
        be.run_unit('T.MES')
        msgs = [t['args'][0] for t in be.core.trace if t['name'] == 'PiaSystem.message']
        self.assertEqual(msgs, ['EN-ONE', 'jp-two'])

    def test_merged_line_substitution_suppresses_fragments(self):
        # a two-op line whose pack entry substitutes the whole line: the
        # continuation op must NOT emit Japanese after the substitution
        script = build_mes(op_text('frag-one-'.encode()) + op_text('frag-two'.encode()) + b'\x02')
        pack = TranslationPack({'game': 'pia2'})
        pack.lines['mes:t.mes:off20-t'] = 'WHOLE ENGLISH LINE'
        be = backend_with({'T.MES': script}, pack=pack)
        be.run_unit('T.MES')
        msgs = [t['args'][0] for t in be.core.trace if t['name'] == 'PiaSystem.message']
        self.assertEqual(msgs, ['WHOLE ENGLISH LINE'])

    def test_unkeyed_lines_pass_through(self):
        script = build_mes(op_text('jp'.encode()) + b'\x02')
        pack = TranslationPack({'game': 'pia2'})
        be = backend_with({'T.MES': script}, pack=pack)
        be.run_unit('T.MES')
        msgs = [t['args'][0] for t in be.core.trace if t['name'] == 'PiaSystem.message']
        self.assertEqual(msgs, ['jp'])

    def test_choice_caption_substitution(self):
        # 0x13 bracket: vare8(3) str('メニュー') opcb — the caption write shape
        bracket = b'\xe8\x03\x00' + b'\xe5' + 'メニュー'.encode('cp932') + b'\0' + b'\xcb\x01'
        script = build_mes(b'\x13' + bracket + b'\x02')
        key = 'mes:t.mes:c20-c'
        pack = TranslationPack({'game': 'pia2'})
        pack.choices[key] = (3, 'English Caption')
        be = backend_with({'T.MES': script}, pack=pack)
        be.run_unit('T.MES')
        self.assertEqual(be.vm.strs[3], 'English Caption')

    def test_choice_caption_control_untouched(self):
        bracket = b'\xe8\x03\x00' + b'\xe5' + 'メニュー'.encode('cp932') + b'\0' + b'\xcb\x01'
        script = build_mes(b'\x13' + bracket + b'\x02')
        be = backend_with({'T.MES': script})  # no pack
        be.run_unit('T.MES')
        self.assertEqual(be.vm.strs[3], 'メニュー')

    def test_smartadv_stray_merge(self):
        # pia1 profile: consecutive text ops outside 0x7c merge identically
        script = build_mes(op_text('aa'.encode()) + op_text('bb'.encode()) + b'\x02',
                           b'SmartAdv 1.00  \0')
        be = backend_with({'T.MES': script})
        be.run_unit('T.MES')
        msgs = [t for t in be.core.trace if t['name'] == 'PiaSystem.message']
        self.assertEqual(len(msgs), 1)
        self.assertEqual(msgs[0]['args'][0], 'aabb')

    def test_smartadv_7c_inline_merge(self):
        # the 0x7c display unit: text ops inside the inline consumption merge
        # into ONE display line keyed at the unit's first text op
        body = (op_param7c()
                + op_text('part-one-'.encode())
                + op_text('part-two'.encode())
                + b'\x05'
                + b'\x02')
        script = build_mes(body, b'SmartAdv 1.00  \0')
        be = backend_with({'T.MES': script})
        be.run_unit('T.MES')
        msgs = [t for t in be.core.trace if t['name'] == 'PiaSystem.message']
        self.assertEqual(len(msgs), 1)
        self.assertEqual(msgs[0]['args'][0], 'part-one-part-two')


def op_param7c():
    """0x7c display-context op: vare8(1) vare6(1024) u32(0)."""
    return bytes([0x7c]) + b'\xe8\x01\x00' + b'\xe6\x00\x04' + b'\xe4\x00\x00\x00\x00'


class SmartadvPackTests(unittest.TestCase):
    def test_7c_pack_substitution(self):
        body = (op_param7c()
                + op_text('jp-part-'.encode())
                + op_text('jp-tail'.encode())
                + b'\x05' + b'\x02')
        script = build_mes(body, b'SmartAdv 1.00  \0')
        # the first text op's offset: 0x20 + len(0x7c op bytes)
        first_text_off = 0x20 + len(op_param7c())
        key = 'mes:t.mes:off%x-t' % first_text_off
        pack = TranslationPack({'game': 'pia1'})
        pack.lines[key] = 'WHOLE ENGLISH'
        be = backend_with({'T.MES': script}, pack=pack)
        be.run_unit('T.MES')
        msgs = [t['args'][0] for t in be.core.trace if t['name'] == 'PiaSystem.message']
        self.assertEqual(msgs, ['WHOLE ENGLISH'])
        self.assertEqual(len(msgs), 1)


class VoicePackTests(unittest.TestCase):
    """The voice overlay extension: voice.jsonl + voice/<clip>.opus members
    keying audio to display-line emission keys."""

    def _voice_pack(self):
        pack = TranslationPack({'game': 'pia1', 'version': '0.1.0-pcfx-voice'})
        pack.voice['mes:call03.mec:off38b-t'] = {
            'clip': 'v026_c96308', 'vidx': 26, 'lba': 96308,
            'byte_len': 20000, 'dur': 5.287,
        }
        pack.voice_blobs['v026_c96308'] = b'OggS' + b'\x00' * 100
        return pack

    def test_zip_roundtrip_voice(self):
        import tempfile, os
        pack = self._voice_pack()
        with tempfile.TemporaryDirectory() as td:
            p = os.path.join(td, 'x.piapack')
            pack.save(p)
            back = TranslationPack.load(p)
        ent = back.voice_entry('mes:call03.mec:off38b-t')
        self.assertIsNotNone(ent)
        self.assertEqual(ent['clip'], 'v026_c96308')
        self.assertEqual(ent['vidx'], 26)
        self.assertEqual(ent['dur'], 5.287)
        blob = back.voice_opus('v026_c96308')
        self.assertIsNotNone(blob)
        self.assertTrue(blob.startswith(b'OggS'))

    def test_dir_roundtrip_voice(self):
        import tempfile, os, json as js
        pack = self._voice_pack()
        with tempfile.TemporaryDirectory() as td:
            os.makedirs(os.path.join(td, 'voice'))
            with open(os.path.join(td, 'manifest.json'), 'w') as f:
                js.dump({'format': PACK_FORMAT, 'game': 'pia1'}, f)
            with open(os.path.join(td, 'lines.jsonl'), 'w') as f:
                f.write('')
            with open(os.path.join(td, 'voice.jsonl'), 'w') as f:
                f.write(js.dumps({'key': 'mes:k:off1-t', 'clip': 'c1', 'vidx': 1}) + '\n')
            with open(os.path.join(td, 'voice', 'c1.opus'), 'wb') as f:
                f.write(b'OggS-payload')
            back = TranslationPack.load(td)
        self.assertEqual(back.voice_entry('mes:k:off1-t')['clip'], 'c1')
        self.assertEqual(back.voice_opus('c1'), b'OggS-payload')

    def test_voice_absent_without_pack_member(self):
        pack = TranslationPack({'game': 'pia1'})
        self.assertIsNone(pack.voice_entry('mes:x:off1-t'))
        self.assertIsNone(pack.voice_opus('nope'))

    def test_presenter_voice_directive(self):
        # the presenter fires voice directives at keyed line emission
        from piaradish.presenter import Presenter
        pack = self._voice_pack()
        tr = pack.resolver()
        pres = Presenter(None, game_root=None, text_resolver=tr)
        fired = []
        pres.voice_sink = lambda entry, key: fired.append(key)
        key = 'mes:call03.mec:off38b-t'
        pres.feed('PiaSystem.message', ('jp text', -1), ret={'key': key})
        pres.feed('PiaSystem.message', ('unkeyed', -1), ret={'key': 'mes:other:off9-t'})
        pres.feed('PiaSystem.message', ('nokey', -1))
        self.assertEqual(len(pres.voice_log), 1)
        self.assertEqual(pres.voice_log[0]['key'], key)
        self.assertEqual(pres.voice_log[0]['clip'], 'v026_c96308')
        self.assertEqual(fired, [key])


class VoiceTakeTests(unittest.TestCase):
    """Whole-take playback semantics (piaradish-pack voice 0.2.0): the PC-FX
    phone conversation tapes play fire-and-continue — text advances freely,
    per-line directives during a playing take are suppressed, a new take
    supersedes the playing one."""

    def _sink(self):
        from piaradish.voiceplay import PackVoiceSink
        pack = TranslationPack({'game': 'pia1', 'version': '0.2.0-pcfx-voice'})
        pack.voice_blobs['takeconv0'] = b'OggS' + b'\x00' * 100
        pack.voice_blobs['line1'] = b'OggS' + b'\x00' * 100
        return PackVoiceSink(pack, enabled=False)

    def test_take_directive_logged_as_take(self):
        sink = self._sink()
        sink({'clip': 'takeconv0', 'mode': 'take'}, 'mes:chrcall0.mec:offdf0-t')
        self.assertEqual(sink.played[-1],
                         ('takeconv0', 'mes:chrcall0.mec:offdf0-t', 'take'))

    def test_perline_suppressed_during_take(self):
        # a playing take suppresses subsequent per-line directives — the take
        # already carries the whole conversation's audio
        sink = self._sink()
        sink._take_active = True

        class FakeChannel:
            def get_busy(self):
                return True
        sink._channel = FakeChannel()
        sink({'clip': 'line1'}, 'mes:chrcall0.mec:off10f2-t')
        self.assertEqual(sink.played[-1],
                         ('line1', 'mes:chrcall0.mec:off10f2-t', 'suppressed-by-take'))

    def test_new_take_supersedes_playing_take(self):
        # advancing into the next conversation restarts the tape — the new
        # take directive is NOT suppressed
        sink = self._sink()
        sink._take_active = True

        class FakeChannel:
            def get_busy(self):
                return True
        sink._channel = FakeChannel()
        sink({'clip': 'takeconv0', 'mode': 'take'}, 'mes:chrcall0.mec:off1943-t')
        self.assertEqual(sink.played[-1],
                         ('takeconv0', 'mes:chrcall0.mec:off1943-t', 'take'))

    def test_perline_plays_after_take_completed(self):
        # natural completion: channel no longer busy — per-line voice plays
        sink = self._sink()
        sink._take_active = True

        class FakeChannel:
            def get_busy(self):
                return False
        sink._channel = FakeChannel()
        sink({'clip': 'line1'}, 'mes:call03.mec:off38b-t')
        self.assertEqual(sink.played[-1], ('line1', 'mes:call03.mec:off38b-t', 'line'))

    def test_stop_clears_take_state(self):
        sink = self._sink()
        sink._take_active = True
        sink.stop()
        self.assertFalse(sink._take_active)


if __name__ == '__main__':
    unittest.main()

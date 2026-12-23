"""Game-data-free unit tests for tools/pia_mes_translation_batch.py.

Extraction correctness against synthetic op streams — the real corpus
validation lives in the workspace's extract-summary/validate evidence.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'tools'))

from pia_mes_translation_batch import (
    NAME_TOKEN, assemble_lines_precise, calendar_meta, extract_script_rows,
    stable_row_id,
)


def cp932(text):
    return text.encode('cp932')


def text_op(off, text):
    return (off, 0x11, cp932(text))


def op(off, opcode, operand=0):
    return (off, opcode, operand)


class CalendarMetaTests(unittest.TestCase):
    def test_day_script(self):
        meta = calendar_meta('7M28D.MES')
        self.assertEqual(meta, {'month': 7, 'day': 28, 'slot': 'day'})

    def test_night_script(self):
        meta = calendar_meta('8M01DN.MES')
        self.assertEqual(meta['slot'], 'night')
        self.assertEqual(meta['month'], 8)
        self.assertEqual(meta['day'], 1)

    def test_event_script(self):
        meta = calendar_meta('7M28EVT0.MES')
        self.assertEqual(meta['slot'], 'event')
        self.assertEqual(meta['event_index'], 0)

    def test_event_no_index(self):
        meta = calendar_meta('7M29EVT.MES')
        self.assertEqual(meta['slot'], 'event')
        self.assertEqual(meta['event_index'], 0)

    def test_side_scripts(self):
        self.assertEqual(calendar_meta('AOI01.MEC'), {'section': 'side-script'})
        self.assertEqual(calendar_meta('STARTUP.MES'), {'section': 'startup'})
        self.assertEqual(calendar_meta('SAVE.MEC'), {'section': 'system-save'})


class AssemblyTests(unittest.TestCase):
    def test_simple_content_line(self):
        lines = assemble_lines_precise([text_op(0x10, 'こんにちは'), op(0x20, 0x02)])
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0]['shape'], 'content')
        self.assertEqual(lines[0]['text'], 'こんにちは')

    def test_full_label_is_label(self):
        lines = assemble_lines_precise([
            text_op(0x10, '【　葵　】\n'),
            text_op(0x20, 'おはよう'),
        ])
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[0]['shape'], 'label')
        self.assertEqual(lines[1]['shape'], 'content')

    def test_split_protagonist_label_merges(self):
        # the structural substitution: 【　+ 0x38 + 　】\n
        lines = assemble_lines_precise([
            text_op(0x10, '【\u3000'),
            op(0x15, 0x38, [('vare8', 101), ('u8', 0)]),
            text_op(0x18, '\u3000】\n'),
            text_op(0x20, 'うーん'),
        ])
        labels = [l for l in lines if l['shape'] == 'label']
        self.assertEqual(len(labels), 1)
        self.assertIn(NAME_TOKEN, labels[0]['text'])
        # content is separate
        content = [l for l in lines if l['shape'] == 'content']
        self.assertEqual(len(content), 1)
        self.assertEqual(content[0]['text'], 'うーん')

    def test_label_not_swallowed_by_content(self):
        # the original extraction defect: label+content merging into one line
        lines = assemble_lines_precise([
            text_op(0x10, '【\u3000'),
            op(0x15, 0x38),
            text_op(0x18, '\u3000】\n'),
            text_op(0x20, 'すう・・・'),
        ])
        self.assertEqual(lines[0]['shape'], 'label')
        self.assertEqual(lines[1]['shape'], 'content')
        self.assertNotIn('【', lines[1]['text'])

    def test_inline_name_insert(self):
        # それじゃ+0x38+クン、… → one content line with {name}
        lines = assemble_lines_precise([
            text_op(0x10, 'それじゃ'),
            op(0x18, 0x38),
            text_op(0x1c, 'クン、またね'),
        ])
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0]['text'], 'それじゃ%sクン、またね' % NAME_TOKEN)

    def test_consecutive_texts_merge_without_token(self):
        lines = assemble_lines_precise([
            text_op(0x10, 'なんか、昨夜の記憶が'),
            text_op(0x20, 'あやふやだ・・・。'),
        ])
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0]['text'], 'なんか、昨夜の記憶があやふやだ・・・。')

    def test_control_op_breaks_run(self):
        lines = assemble_lines_precise([
            text_op(0x10, '一行目'),
            op(0x15, 0x2a, [('u8', 7)]),
            text_op(0x20, '二行目'),
        ])
        self.assertEqual(len(lines), 2)


class ExtractRowsTests(unittest.TestCase):
    def test_speaker_attachment(self):
        ops = [
            text_op(0x10, '【　葵　】\n'),
            text_op(0x20, 'おはようございます'),
            text_op(0x30, '【\u3000'),
            op(0x35, 0x38),
            text_op(0x38, '\u3000】\n'),
            text_op(0x40, 'おはよう'),
        ]
        rows, notes = extract_script_rows('pia2', 'TEST.MES', ops)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]['speaker'], '葵')
        self.assertEqual(rows[1]['speaker'], NAME_TOKEN)
        self.assertEqual(notes['substitution_labels'], 1)

    def test_choice_row(self):
        ops = [
            (0x10, 0x13, [('vare8', 10), ('str', cp932('考えておく')), ('opcb', -203)]),
        ]
        rows, notes = extract_script_rows('pia2', 'TEST.MES', ops)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['kind'], 'choice')
        self.assertEqual(rows[0]['jp'], '考えておく')

    def test_voice_linkage(self):
        # dominant corpus pattern: 5a(str) -> 13 -> 05 -> 04 -> 05 -> 13 -> 11
        ops = [
            text_op(0x10, '【　葵　】\n'),
            (0x20, 0x5a, [('str', cp932('T728D001.wav')), ('u8', 0)]),
            (0x30, 0x13, [('vare6', 1), ('u8', 0), ('opcb', -203)]),
            op(0x38, 0x05),
            op(0x39, 0x04, 0x500),
            op(0x3e, 0x05),
            (0x3f, 0x13, [('vare6', 1), ('u8', 0), ('opcb', -203)]),
            text_op(0x50, 'んんっ・・・'),
        ]
        rows, notes = extract_script_rows('pia2', 'TEST.MES', ops)
        voiced = [r for r in rows if r['voice']]
        self.assertEqual(len(voiced), 1)
        self.assertEqual(voiced[0]['voice'], 'T728D001.wav')
        self.assertEqual(voiced[0]['jp'], 'んんっ・・・')
        self.assertEqual(notes['voice_linked'], 1)

    def test_empty_choice_caption_not_row(self):
        ops = [
            (0x10, 0x13, [('vare8', 12), ('str', cp932('')), ('opcb', -203)]),
        ]
        rows, notes = extract_script_rows('pia2', 'TEST.MES', ops)
        self.assertEqual(len(rows), 0)

    def test_row_id_deterministic(self):
        a = stable_row_id('pia2', 'X.MES', 'off10-t', cp932('テスト'))
        b = stable_row_id('pia2', 'X.MES', 'off10-t', cp932('テスト'))
        self.assertEqual(a, b)
        c = stable_row_id('pia2', 'X.MES', 'off10-t', cp932('テスト2'))
        self.assertNotEqual(a, c)

    def test_byte_offsets_preserved(self):
        ops = [text_op(0x123, 'テスト')]
        rows, _ = extract_script_rows('pia2', 'TEST.MES', ops)
        self.assertEqual(rows[0]['byte_offset'], '0x123')


if __name__ == '__main__':
    unittest.main()

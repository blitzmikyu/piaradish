"""Game-data-free unit tests for tools/pia_mes_translation_batch.py.

Extraction correctness against synthetic op streams — the real corpus
validation lives in the workspace's extract-summary/validate evidence.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))

from tools.pia_mes_translation_batch import (
    NAME_TOKEN, assemble_lines_precise, calendar_meta, check_markup,
    extract_script_rows, ingest_game, stable_row_id, validate_output_item,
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


# ---------------------------------------------------------------------------
# ingest validation helpers (game-data-free)
# ---------------------------------------------------------------------------

def make_source_rows():
    """Synthetic canonical source row table in the corpus's shape."""
    rows = []
    texts = [
        'おはようございます',
        'それじゃ%sクン、またね' % NAME_TOKEN,
        '一行目\n二行目',
        '同じ文',
        '同じ文',
        '違う文',
    ]
    for idx, jp in enumerate(texts, 1):
        rows.append({
            'row': idx,
            'id': 'pia2:test.mes:off%x-t:%010x' % (idx * 0x10, idx),
            'game': 'pia2',
            'script': 'TEST.MES',
            'kind': 'line',
            'byte_offset': '0x%x' % (idx * 0x10),
            'seq': idx,
            'speaker': '',
            'speaker_label': '',
            'voice': '',
            'jp': jp,
        })
    return rows


class OutputItemValidationTests(unittest.TestCase):
    def setUp(self):
        self.rows = make_source_rows()

    def validate(self, item):
        return validate_output_item(item, self.rows, False)

    def test_clean_row_accepted(self):
        row_number, source, en = self.validate({'row': 1, 'id': self.rows[0]['id'], 'en': 'Good morning'})
        self.assertEqual(row_number, 1)
        self.assertEqual(en, 'Good morning')

    def test_japanese_rejected(self):
        with self.assertRaises(ValueError):
            self.validate({'row': 1, 'id': self.rows[0]['id'], 'en': 'hello 世界'})

    def test_nonascii_punctuation_rejected(self):
        with self.assertRaises(ValueError):
            self.validate({'row': 1, 'id': self.rows[0]['id'], 'en': 'he said “hi”'})

    def test_empty_en_rejected(self):
        with self.assertRaises(ValueError):
            self.validate({'row': 1, 'id': self.rows[0]['id'], 'en': '  '})

    def test_id_mismatch_rejected(self):
        with self.assertRaises(ValueError):
            self.validate({'row': 1, 'id': 'pia2:test.mes:off10-t:ffffffffff', 'en': 'x'})

    def test_row_out_of_range_rejected(self):
        with self.assertRaises(ValueError):
            self.validate({'row': 99, 'id': self.rows[0]['id'], 'en': 'x'})

    def test_edge_newline_rejected(self):
        with self.assertRaises(ValueError):
            self.validate({'row': 3, 'id': self.rows[2]['id'], 'en': 'line\n'})

    def test_newline_budget_enforced(self):
        # row 3 source has exactly one \n — one break accepted, two rejected
        row_number, _source, _en = self.validate({'row': 3, 'id': self.rows[2]['id'], 'en': 'one\ntwo'})
        self.assertEqual(row_number, 3)
        with self.assertRaises(ValueError):
            self.validate({'row': 3, 'id': self.rows[2]['id'], 'en': 'one\ntwo\nthree'})
        # rows with zero source newlines reject any newline
        with self.assertRaises(ValueError):
            self.validate({'row': 1, 'id': self.rows[0]['id'], 'en': 'a\nb'})

    def test_pua_and_name_token_survive_ascii_gate(self):
        en = 'ok %s and  glyph' % NAME_TOKEN
        row_number, _s, out = validate_output_item({'row': 2, 'id': self.rows[1]['id'], 'en': en}, self.rows, False)
        self.assertEqual(out, en)

    def test_optional_echo_fields_must_match(self):
        with self.assertRaises(ValueError):
            self.validate({'row': 1, 'id': self.rows[0]['id'], 'en': 'x', 'jp': '全然違う'})
        row_number, _s, _e = self.validate({
            'row': 1, 'id': self.rows[0]['id'], 'en': 'x',
            'jp': self.rows[0]['jp'], 'speaker': '', 'kind': 'line'})
        self.assertEqual(row_number, 1)


class MarkupCheckTests(unittest.TestCase):
    def test_matching_name_token_clean(self):
        self.assertEqual(check_markup('それじゃ{name}クン', 'see you {name}'), [])

    def test_dropped_name_token_warns(self):
        warnings = check_markup('それじゃ{name}クン', 'see you')
        self.assertTrue(any('name-token' in w for w in warnings))

    def test_extra_name_token_warns(self):
        warnings = check_markup('plain line', 'has {name}')
        self.assertTrue(any('name-token' in w for w in warnings))

    def test_pua_multiset_checked(self):
        self.assertEqual(check_markup('textx', 'textx'), [])
        warnings = check_markup('textx', 'textx')
        self.assertTrue(any('pua-glyph' in w for w in warnings))

    def test_unbalanced_braces_warn(self):
        warnings = check_markup('plain', 'broken {name')
        self.assertTrue(any('braces' in w for w in warnings))


class IngestGameTests(unittest.TestCase):
    """End-to-end ingest against a synthetic workspace copy — no game data."""

    def setUp(self):
        import tempfile
        self.tmp = tempfile.TemporaryDirectory()
        root = os.path.join(self.tmp.name, 'workspace')
        ws = os.path.join(root, 'pia2')
        os.makedirs(ws)
        import json as _json
        rows = make_source_rows()
        with open(os.path.join(ws, 'source-ja.jsonl'), 'w', encoding='utf-8') as fp:
            for row in rows:
                fp.write(_json.dumps(row, ensure_ascii=False) + '\n')
        self.root = root
        self.ws = ws
        self.rows = rows
        self.json = _json

    def tearDown(self):
        self.tmp.cleanup()

    def write_batch(self, entries, name='batch-001.output.json'):
        path = os.path.join(self.tmp.name, name)
        with open(path, 'w', encoding='utf-8') as fp:
            self.json.dump({'game': 'pia2', 'batch': 1, 'rows': entries}, fp, ensure_ascii=False)
        return path

    def read_drafts(self):
        out = []
        with open(os.path.join(self.ws, 'draft-en.jsonl'), encoding='utf-8') as fp:
            for line in fp:
                if line.strip():
                    out.append(self.json.loads(line))
        return out

    def test_ingest_writes_explicit_and_autofill(self):
        from pathlib import Path
        batch = self.write_batch([
            {'row': 1, 'id': self.rows[0]['id'], 'en': 'Good morning'},
            {'row': 4, 'id': self.rows[3]['id'], 'en': 'Same line'},
        ])
        result = ingest_game('pia2', Path(self.root), Path(batch))
        self.assertEqual(result['ingested'], 2)
        self.assertEqual(result['explicit_machine_rows'], 2)
        # row 5 shares row 4's source text -> autofilled
        self.assertEqual(result['autofill_rows'], 1)
        drafts = self.read_drafts()
        by_id = {d['id']: d for d in drafts}
        self.assertEqual(by_id[self.rows[4]['id']]['machine'], 'Same line')
        self.assertTrue(by_id[self.rows[4]['id']]['autofill'])
        self.assertEqual(by_id[self.rows[4]['id']]['autofill_donor_row'], 4)
        self.assertNotIn('autofill', by_id[self.rows[4 - 1]['id']])
        # merged table covers every source row
        merged_path = os.path.join(self.ws, 'merged-en.jsonl')
        merged = [self.json.loads(l) for l in open(merged_path, encoding='utf-8') if l.strip()]
        self.assertEqual(len(merged), len(self.rows))
        self.assertEqual([m['id'] for m in merged], [r['id'] for r in self.rows])

    def test_autofill_disabled_by_flag(self):
        from pathlib import Path
        batch = self.write_batch([
            {'row': 4, 'id': self.rows[3]['id'], 'en': 'Same line'},
        ])
        result = ingest_game('pia2', Path(self.root), Path(batch), autofill=False)
        self.assertEqual(result['autofill_rows'], 0)
        drafts = self.read_drafts()
        self.assertEqual(len(drafts), 1)

    def test_conflict_rejected_without_overwrite(self):
        from pathlib import Path
        batch = self.write_batch([{'row': 1, 'id': self.rows[0]['id'], 'en': 'first'}])
        ingest_game('pia2', Path(self.root), Path(batch))
        batch2 = self.write_batch([{'row': 1, 'id': self.rows[0]['id'], 'en': 'different'}], 'batch-002.output.json')
        with self.assertRaises(ValueError):
            ingest_game('pia2', Path(self.root), Path(batch2))
        result = ingest_game('pia2', Path(self.root), Path(batch2), overwrite=True)
        self.assertEqual(result['ingested'], 1)

    def test_duplicate_row_in_batch_rejected(self):
        from pathlib import Path
        batch = self.write_batch([
            {'row': 1, 'id': self.rows[0]['id'], 'en': 'first'},
            {'row': 1, 'id': self.rows[0]['id'], 'en': 'again'},
        ])
        with self.assertRaises(ValueError):
            ingest_game('pia2', Path(self.root), Path(batch))

    def test_strict_markup_rejects_dropped_name_token(self):
        from pathlib import Path
        batch = self.write_batch([
            {'row': 2, 'id': self.rows[1]['id'], 'en': 'see you later'},
        ])
        # non-strict: accepted with warning
        result = ingest_game('pia2', Path(self.root), Path(batch))
        self.assertTrue(result['markup_warnings'])
        batch2 = self.write_batch([
            {'row': 2, 'id': self.rows[1]['id'], 'en': 'see you later'},
        ], 'batch-strict.output.json')
        with self.assertRaises(ValueError):
            ingest_game('pia2', Path(self.root), Path(batch2), overwrite=True, strict_markup=True)

    def test_wrapper_and_bare_array_shapes(self):
        from pathlib import Path
        entries = [{'row': 1, 'id': self.rows[0]['id'], 'en': 'Good morning'}]
        bare = os.path.join(self.tmp.name, 'bare.json')
        with open(bare, 'w', encoding='utf-8') as fp:
            self.json.dump(entries, fp, ensure_ascii=False)
        result = ingest_game('pia2', Path(self.root), Path(bare))
        self.assertEqual(result['ingested'], 1)

    def test_production_summary_updated(self):
        from pathlib import Path
        batch = self.write_batch([{'row': 1, 'id': self.rows[0]['id'], 'en': 'Good morning'}])
        ingest_game('pia2', Path(self.root), Path(batch))
        summary = self.json.load(open(os.path.join(self.ws, 'production-summary.json'), encoding='utf-8'))
        self.assertEqual(summary['machine_rows'], 1)
        self.assertEqual(summary['translation_status'], 'machine-draft-in-progress')
        self.assertIn('last_ingest_utc', summary)


if __name__ == '__main__':
    unittest.main()

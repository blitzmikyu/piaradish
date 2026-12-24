#!/usr/bin/env python3
"""Batch-ready translation workspace tooling for the pia-mes VM family
(Pia Carrot 2 / ADVWin32 generation; Pia Carrot 1 / SmartAdv when the
0x7d+ extension grammar lands).

Pia2 scripts are tokenized bytecode inside MES.MRG, parsed by the
corpus-proven grammar in ``tools/piaradish/mesparse.py`` (401/401 scripts
parse clean — reproduced here as an extraction invariant).  Text reaches
the screen through ``0x11`` text ops whose runs form display lines:
consecutive text ops separated only by op ``0x38`` (the name-insert op,
which interpolates the player-chosen protagonist name) merge into one
row with the ``{name}`` token at the insertion point.  Voice playback is
opcode ``0x5a`` (first string param = WAV filename); choices are ``0x13``
bracket expressions of the ``vare8/str`` shape.

Format facts discovered during extraction (beyond the generation
analysis):

* **Protagonist substitution labels**: the protagonist's speaker label is
  never a literal string.  Scripts emit ``「【　」``, then op 0x38 inserts
  the player name, then ``「　】\n」`` — 5,011 occurrences across 278 of
  the 401 scripts.  The extractor merges these into the canonical speaker
  ``{name}`` (never translated as a literal).
* **Inline interpolation**: the same text-0x38-text pattern appears
  *inside* dialogue lines (83 occurrences corpus-wide), e.g.
  ``それじゃ`` + name + ``クン、…``.  Rows carry ``{name}`` at the splice.
* **PUA glyph**: ``\ue01e`` appears in 21 rows — a private-use glyph
  rendered by the game font (observed in romantic/exclamation contexts).
  Preserved verbatim; translation production replaces it per glossary
  decision (it is unrepresentable in ASCII English).
* **Embedded newlines**: 1,500+ rows contain ``\n`` — hard line breaks
  inside a single message page.  Preserved verbatim.
* **Multi-line pages**: consecutive text ops without intervening control
  flow are separate display lines appended to the same page.  They are
  exported as individual rows (page regrouping is a presentation decision
  — same shape as the pia3/binary-pot export conventions).
* **Voice linkage**: 7,285 rows carry a voice WAV.  Voice refs resolve
  through the ``5a(str wav) -> 13 -> 05 -> 04 -> 05 -> 13 -> 11(text)``
  sequence that dominates the corpus (7,074/7,493 refs); the extractor
  uses a window scan from each 5a ref to the first content text op,
  stopping at the next voice ref.  Non-dialogue WAVs (Clockx.wav effects,
  WORK/BGM-ish names) never link and are counted in extraction notes.

Calendar structure: script names are date-explicit (`7M28D` = July 28 day,
`7M28DN` = night, `7M28EVT0` = event slot, `AOI01.MEC` etc. heroine/event
side-scripts).  Every row carries month/day/slot or section metadata —
a raising-sim walkthrough consumes this.

Speaker labels are not rows: they attach to following content lines as
``speaker``/``speaker_label`` metadata.  ``Xの声`` vs ``X`` label variants
are preserved verbatim — they distinguish voiced-in-person vs
voice-over/telephone delivery and matter for voice casting review.

Row shape (JSONL)::

    {"row": 1, "id": "pia2:7m28d.mes:off115-t:xxxxxxxxxx",
     "game": "pia2", "script": "7M28D.MES", "kind": "line",
     "byte_offset": "0x115", "seq": 3,
     "speaker": "{name}", "speaker_label": "【　{name}　】",
     "voice": "", "jp": "すう・・・すぅ・・・・・・。",
     "month": 7, "day": 28, "slot": "day"}
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

# Self-bootstrap: when invoked as ``python3 tools/pia_mes_translation_batch.py``
# from any cwd, resolve the in-repo piaradish package relative to this file so
# no PYTHONPATH export is needed.  An externally installed/provided package
# still wins when the in-repo tree is absent (e.g. embedded use).
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if os.path.isdir(os.path.join(_REPO_ROOT, 'piaradish')):
    sys.path.insert(0, _REPO_ROOT)

from piaradish.mrg import MrgArchive
from piaradish.mesparse import ParseError, parse_script, text_of

BATCH_FILE_RE = re.compile(r'^batch-(\d{3})\.input\.json$')
DEFAULT_MAX_ROWS = 250
DEFAULT_MAX_SOURCE_CHARACTERS = 8000

JP_RE = re.compile('[぀-ヿ㐀-䶿一-鿿＀-￯]')
PUA_RE = re.compile('[\\ue000-\\uf8ff]')
INLINE_TOKEN_RE = re.compile(r'\{[^{}]*\}')

NAME_TOKEN = '{name}'

GAMES = {
    'pia2': {
        'archive': 'MES.MRG',
        'profile': 'advwin32',
        'tree': 'pia-carrot-2',
    },
    'pia1': {
        'archive': 'dat/p1_scmes.mrg',
        'profile': 'smartadv',
        'tree': 'pia-carrot-1',
    },
}

CAL_RE = re.compile(r'^(\d+)M(\d+)(D|DN|EVT\d*)?$', re.I)


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace('+00:00', 'Z')


def write_jsonl(path: Path, rows) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('w', encoding='utf-8', newline='\n') as fp:
        for row in rows:
            fp.write(json.dumps(row, ensure_ascii=False, separators=(',', ':')) + '\n')


def read_jsonl(path: Path) -> list:
    rows = []
    with path.open('r', encoding='utf-8') as fp:
        for line in fp:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def safe_token(text: str) -> str:
    out = re.sub(r'[^A-Za-z0-9_.-]+', '-', text).strip('-')
    return out or 'row'


def stable_row_id(game: str, script: str, locator: str, raw: bytes) -> str:
    key = (game + '\0' + script + '\0' + locator + '\0').encode('utf-8') + raw
    digest = hashlib.sha256(key).hexdigest()[:10]
    return '%s:%s:%s:%s' % (game, safe_token(script.lower()), safe_token(locator), digest)


PIA1_AM_RE = re.compile(r'^AM(\d+)([ABITX])?$', re.I)


def calendar_meta(script: str) -> dict:
    stem = script.upper().rsplit('.', 1)[0]
    m = CAL_RE.match(stem)
    if m:
        meta = {'month': int(m.group(1)), 'day': int(m.group(2))}
        slot = (m.group(3) or '').upper()
        if slot == 'D':
            meta['slot'] = 'day'
        elif slot == 'DN':
            meta['slot'] = 'night'
        elif slot.startswith('EVT'):
            meta['slot'] = 'event'
            meta['event_index'] = int(slot[3:] or 0)
        return meta
    # pia1 smartadv naming: AMnnn = morning/date-keyed day scripts with a
    # variant suffix letter (B = the common second-half variant, A rare,
    # I/T/X event variants); heroine files are name-keyed (SATOMI03,
    # SYOUKO01, SIHO02, YUKIKO00, MOVE24H = movement-map slots, ARB* =
    # part-time-job (arbeit) event scripts, CHRCALL*/CHRDATA* = heroine
    # call/phone systems, CALL* = telephone, OMAKE* = bonus).
    am = PIA1_AM_RE.match(stem)
    if am:
        meta = {'day_index': int(am.group(1)), 'section': 'calendar'}
        variant = am.group(2)
        if variant:
            meta['variant'] = variant
        return meta
    if stem.startswith('ARB'):
        return {'section': 'arbeit'}
    if stem.startswith('MOVE'):
        return {'section': 'movement'}
    if stem.startswith(('CHRCALL', 'CHRDATA')):
        return {'section': 'heroine-call-system'}
    if stem.startswith('CALL'):
        return {'section': 'telephone'}
    if stem.startswith('OMAKE'):
        return {'section': 'omake'}
    if stem in ('STARTUP', 'SYSINIT'):
        return {'section': 'startup'}
    if stem.startswith('SROOL'):
        return {'section': 'system-scroll'}
    if stem.startswith('SAVE'):
        return {'section': 'system-save'}
    if stem.startswith('_'):
        return {'section': 'system'}
    if re.match(r'^(SATOMI|SYOUKO|SIHO|YUKIKO|YUKARI|KIYOMI|REIKA|RUMI|SAORI)', stem):
        return {'section': 'heroine-script'}
    return {'section': 'side-script'}


def decode_str(b) -> str:
    if isinstance(b, bytes):
        return b.decode('cp932', errors='replace')
    return b


# ---------------------------------------------------------------------------
# display-line assembly
# ---------------------------------------------------------------------------

LABEL_FULL_RE = re.compile(r'^【(.+)】\n?$', re.S)
LABEL_OPEN = '【\u3000'
LABEL_CLOSE = '\u3000】\n'


def assemble_display_lines(ops):
    """Walk the op stream in order, assembling display lines.

    A display line is a run of 0x11 text ops joined by op 0x38 name-insert
    interpolation.  Any other opcode breaks the run.  Labels (`【name】`)
    are their own pseudo-lines.  Returns a list of dicts in op order::

        {"shape": "label"|"content"|"empty", "text": str, "start_off": int,
         "end_off": int, "offsets": [int], "inserts": int}
    """
    lines = []
    cur = None  # dict being accumulated

    def close():
        nonlocal cur
        if cur is not None:
            lines.append(cur)
            cur = None

    for off, opcode, operand in ops:
        if opcode == 0x11:
            text = text_of(operand)
            if cur is None:
                cur = {'texts': [text], 'start_off': off, 'end_off': off,
                       'offsets': [off], 'inserts': 0}
            else:
                cur['texts'].append(text)
                cur['end_off'] = off
                cur['offsets'].append(off)
            continue
        if opcode == 0x38 and cur is not None:
            cur['inserts'] += 1
            continue
        # any other op closes the current run
        close()
    close()

    out = []
    for line in lines:
        parts = []
        ti = 0
        inserts = line['inserts']
        # rebuild with {name} tokens: insertions sit between consecutive
        # text ops in order — inserts count == len(texts)-1 when every gap
        # is an interpolation; extra inserts are impossible in practice.
        for idx, t in enumerate(line['texts']):
            parts.append(t)
            if idx < len(line['texts']) - 1:
                parts.append(NAME_TOKEN)
        # verify: gaps without interpolation exist when consecutive text
        # ops had no 0x38 between them (rare) — fall back: recompute by
        # walking offsets.  We track it precisely instead:
        line['parts'] = parts  # placeholder, fixed by caller logic below
        out.append(line)
    return out


def assemble_lines_precise(ops):
    """Precise variant: track exactly which gaps carry a 0x38 insert."""
    lines = []
    cur = None

    def close():
        nonlocal cur
        if cur is not None:
            lines.append(cur)
            cur = None

    for off, opcode, operand in ops:
        if opcode == 0x11:
            text = text_of(operand)
            # speaker labels never merge with neighbouring lines: they are
            # the runtime's name-plate op, emitted as their own unit even
            # when no control opcode intervenes in the token stream.  A
            # label closes any open content run, and the first text op
            # after a completed label starts a fresh run.
            is_label_piece = (
                LABEL_FULL_RE.match(text) is not None
                or text == LABEL_OPEN
                or (cur is not None and cur.get('label_open') and text in (LABEL_CLOSE, '\u3000】'))
            )
            if cur is not None and cur.get('label_open') and cur['texts'][-1] == LABEL_OPEN:
                # inside a split protagonist label: append whatever comes
                cur['texts'].append(text)
                cur['end_off'] = off
                cur['offsets'].append(off)
                cur['gap_insert'].append(cur.pop('pending_insert', False))
                continue
            if text == LABEL_OPEN:
                close()
                cur = {'texts': [text], 'gap_insert': [], 'start_off': off,
                       'end_off': off, 'offsets': [off], 'label_open': True}
                continue
            if LABEL_FULL_RE.match(text) is not None:
                close()
                cur = {'texts': [text], 'gap_insert': [], 'start_off': off,
                       'end_off': off, 'offsets': [off], 'label_full': True}
                close()
                continue
            if cur is not None and cur.get('label_open'):
                # split label finished (close piece was appended above);
                # this text starts a fresh content run
                close()
            if cur is None:
                cur = {'texts': [text], 'gap_insert': [], 'start_off': off,
                       'end_off': off, 'offsets': [off]}
            else:
                cur['texts'].append(text)
                cur['end_off'] = off
                cur['offsets'].append(off)
                cur['gap_insert'].append(cur.pop('pending_insert', False))
            continue
        if opcode == 0x38 and cur is not None:
            cur['pending_insert'] = True
            continue
        close()
    close()

    out = []
    for line in lines:
        pieces = []
        for idx, t in enumerate(line['texts']):
            if idx > 0 and line['gap_insert'][idx - 1]:
                pieces.append(NAME_TOKEN)
            pieces.append(t)
        text = ''.join(pieces)
        shape = 'empty'
        if text.strip():
            shape = 'label' if LABEL_FULL_RE.match(text) else 'content'
        line['text'] = text
        line['shape'] = shape
        out.append(line)
    return out


# ---------------------------------------------------------------------------
# smartadv (pia1) row extraction
# ---------------------------------------------------------------------------
#
# The SmartAdv generation delivers text differently from advwin32:
#
# * **No 0x38 name-insert op and no 【label】 pseudo-lines** — the speaker
#   name is a string operand written to string-variable vare8[0] by a
#   ``0x13 vare8(0) str(NAME) ...opcb`` bracket assignment, then rendered
#   into the name plate framed by the PUA glyphs \ue00e/\ue00f (the
#   ``\ue00e\u3000``/``\u3000\ue00f`` bracket strings — 13,508 occurrences,
#   exactly matching the 0x7c-op count).  The extractor tracks the most
#   recent vare8[0] string assignment linearly through the op stream; this
#   is a heuristic approximation of the true dataflow (a static single
#   pass, no branching) but covers 16,521/16,990 text ops corpus-wide, and
#   rows carry ``speaker`` verbatim or empty.
# * **Op 0x7c(vare8 1, vare6 1024, u32 N)** fires once per display line
#   right before its text op(s); the u32 is a running positional line index
#   (0,1,2,3... per script).  It is preserved on the row as ``line_index``
#   — exactly the positional key a future PC-FX-derived voice pack needs to
#   key lines (the analysis doc's positional-structure requirement).
# * **Speaker label variants**: plain names (裕介/さとみ/志保...) vs
#   ``Xの声`` voice-over variants vs the pseudo-speakers 心の声 (inner
#   monologue) and 擬音 (sound-effect caption) — all preserved verbatim.
# * **Markup**: ``<2>`` emphasis/rubi marker (78 occurrences, always at
#   line start — e.g. ``<2>って雑誌か・・・``), PUA glyphs \ue086 (7 rows)
#   and \ue01e (3 rows, same glyph family as pia2), embedded ``\n`` hard
#   breaks.  All preserved verbatim.
# * Consecutive 0x11 text ops in one run are separate display lines of one
#   page — exported as individual rows, same convention as pia2.

NAMEPLATE_FRAGMENTS = ('\ue00e\u3000', '\u3000\ue00f', '\n', '')


def extract_script_rows_smartadv(game: str, script: str, ops) -> tuple:
    rows = []
    notes = {
        'speaker_tracked': 0,
        'speaker_untracked': 0,
        'line_indexed': 0,
        'multi_op_lines': 0,
        'pseudo_speaker_rows': 0,
    }
    opseq = list(ops)
    # pass 1: linear speaker tracking — most recent vare8(0) str assignment
    # that is not a nameplate fragment.  Also track the latest 0x7c line index.
    speaker_by_off = {}
    lineindex_by_off = {}
    last_sp = ''
    last_li = None
    for off, opcode, operand in opseq:
        if opcode == 0x13 and isinstance(operand, list) and len(operand) >= 2:
            if operand[0] == ('vare8', 0) and operand[1][0] == 'str':
                t = decode_str(operand[1][1])
                if t not in NAMEPLATE_FRAGMENTS:
                    last_sp = t
        elif opcode == 0x7c and isinstance(operand, list) and len(operand) == 3:
            if operand[2][0] == 'u32':
                last_li = operand[2][1]
        elif opcode == 0x11:
            speaker_by_off[off] = last_sp
            lineindex_by_off[off] = last_li

    # pass 2: assemble display lines — runs of consecutive 0x11 ops
    lines = []
    cur = None

    def close():
        nonlocal cur
        if cur is not None:
            lines.append(cur)
            cur = None

    for off, opcode, operand in opseq:
        if opcode == 0x11:
            text = text_of(operand)
            if cur is None:
                cur = {'texts': [text], 'start_off': off, 'end_off': off, 'offsets': [off]}
            else:
                cur['texts'].append(text)
                cur['end_off'] = off
                cur['offsets'].append(off)
            continue
        close()
    close()

    seq = 0
    for line in lines:
        text = ''.join(line['texts'])
        if not text.strip():
            continue
        seq += 1
        sp = speaker_by_off.get(line['start_off'], '')
        li = lineindex_by_off.get(line['start_off'])
        raw = text.encode('cp932', 'replace')
        row = {
            'game': game,
            'script': script,
            'kind': 'line',
            'byte_offset': '0x%x' % line['start_off'],
            'seq': seq,
            'speaker': sp,
            'speaker_label': sp,
            'voice': '',
            'jp': text,
        }
        if li is not None:
            row['line_index'] = li
            notes['line_indexed'] += 1
        if len(line['texts']) > 1:
            notes['multi_op_lines'] += 1
            row['parts'] = len(line['texts'])
        if sp:
            notes['speaker_tracked'] += 1
            if sp in ('心の声', '擬音'):
                notes['pseudo_speaker_rows'] += 1
        else:
            notes['speaker_untracked'] += 1
        row['id'] = stable_row_id(game, script, 'off%x-t' % line['start_off'], raw)
        rows.append(row)

    # choices/menu captions: string writes to vare8 slots OTHER than slot 0
    # (slot 0 is the speaker-name channel).  Shape recovered from the shop
    # menus (MOVE02F.MES etc.): ``13 vare8(3) str(CAPTION) opcc`` writes the
    # caption into the menu-line string variable; caption strings carry a
    # trailing ``\n`` in the menu shape, stripped for the row but noted.
    choice_rows = []
    for off, opcode, operand in opseq:
        if opcode == 0x13 and isinstance(operand, list) and len(operand) >= 2:
            first = operand[0]
            if first[0] == 'vare8' and first[1] != 0 and operand[1][0] == 'str':
                caption = decode_str(operand[1][1])
                if caption.strip() and caption not in NAMEPLATE_FRAGMENTS:
                    stripped = caption.strip('\n')
                    # resource channels share the same vare8-nonzero write
                    # shape (.MCG/.mp2/Back06/Carrot12/Chr22/Omake01 are
                    # asset/module references written through slots 6/9/10).
                    # Translatable captions carry Japanese characters and no
                    # file-extension/dot — filter on content, not slot, so
                    # the rule survives slot reuse across scripts.
                    has_japanese = any(ord(ch) > 0x2fff or 0x3040 <= ord(ch) <= 0x30ff
                                       for ch in stripped)
                    if stripped.strip() and has_japanese and '.' not in stripped \
                            and not stripped.startswith(('Back', 'Carrot', 'Chr', 'Omake', 'Miss')):
                        raw = stripped.encode('cp932', 'replace')
                        choice_rows.append({
                            'game': game,
                            'script': script,
                            'kind': 'choice',
                            'byte_offset': '0x%x' % off,
                            'speaker': '',
                            'speaker_label': '',
                            'voice': '',
                            'jp': stripped,
                            'menu_slot': first[1],
                            'id': stable_row_id(game, script, 'c%x-c' % off, raw),
                        })
    rows.extend(choice_rows)
    notes['choice_rows'] = len(choice_rows)
    rows.sort(key=lambda r: int(r['byte_offset'], 16))
    for idx, row in enumerate(rows):
        row['seq'] = idx + 1
    return rows, notes


def extract_script_rows(game: str, script: str, ops) -> tuple:
    """Walk one script emitting rows.  Returns (rows, notes)."""
    rows = []
    seq = 0
    speaker = ''
    speaker_label = ''
    speaker_pending = False  # a label line was just seen; next content line takes it

    lines = assemble_lines_precise(ops)
    line_by_startoff = {}
    for line in lines:
        line_by_startoff[line['start_off']] = line

    n_sub_labels = 0
    n_inline_insert = 0
    n_merged_lines = 0

    # emit rows in display-line order
    content_lines = []
    for line in lines:
        if line['shape'] == 'empty':
            continue
        if line['shape'] == 'label':
            body = LABEL_FULL_RE.match(line['text']).group(1).strip('　 ')
            speaker = body
            speaker_label = line['text'].replace('\n', '')
            if body == NAME_TOKEN or NAME_TOKEN in line['text']:
                speaker = NAME_TOKEN
                n_sub_labels += 1
            speaker_pending = True
            continue
        # content line
        if len(line['texts']) > 1 or line['gap_insert']:
            n_merged_lines += 1
            if NAME_TOKEN in line['text']:
                n_inline_insert += 1
        content_lines.append((line, speaker, speaker_label))
        speaker_pending = False

    for line, sp, spl in content_lines:
        seq += 1
        raw = line['text'].encode('cp932', 'replace')
        row = {
            'game': game,
            'script': script,
            'kind': 'line',
            'byte_offset': '0x%x' % line['start_off'],
            'seq': seq,
            'speaker': sp,
            'speaker_label': spl,
            'voice': '',
            'jp': line['text'],
        }
        row['id'] = stable_row_id(game, script, 'off%x-t' % line['start_off'], raw)
        rows.append(row)

    # choices: 0x13 vare8/str brackets in op order, interleaved by byte
    # offset — merge into rows by re-sorting on (byte position in stream)
    choice_rows = []
    for off, opcode, operand in ops:
        if opcode == 0x13 and isinstance(operand, list):
            kinds = [k for k, v in operand]
            if 'str' in kinds and 'vare8' in kinds:
                caption = None
                for kind, val in operand:
                    if kind == 'str':
                        caption = decode_str(val)
                        break
                if caption and caption.strip():
                    raw = caption.encode('cp932', 'replace')
                    choice_rows.append({
                        'game': game,
                        'script': script,
                        'kind': 'choice',
                        'byte_offset': '0x%x' % off,
                        'speaker': '',
                        'speaker_label': '',
                        'voice': '',
                        'jp': caption,
                        'id': stable_row_id(game, script, 'c%x-c' % off, raw),
                    })
    rows.extend(choice_rows)
    rows.sort(key=lambda r: int(r['byte_offset'], 16))
    for idx, row in enumerate(rows):
        row['seq'] = idx + 1

    # voice linkage: scan forward from each 5a(str) to first content text
    # line start offset, stop at next voice ref.
    rowby_off = {int(r['byte_offset'], 16): r for r in rows if r['kind'] == 'line'}
    opseq = list(ops)
    voice_links = 0
    voice_unlinked = 0
    for i, (off, opcode, operand) in enumerate(opseq):
        if opcode != 0x5a or not isinstance(operand, list) or not operand:
            continue
        if operand[0][0] != 'str':
            continue
        wav = decode_str(operand[0][1])
        linked = False
        for k in range(i + 1, min(i + 10, len(opseq))):
            o2, c2, p2 = opseq[k]
            if c2 == 0x5a and isinstance(p2, list) and p2 and p2[0][0] == 'str':
                break  # another voice ref before any text
            if c2 == 0x11:
                # content text op: is it a line START (not a merge fragment)?
                target = rowby_off.get(o2)
                if target is not None and not target['voice']:
                    target['voice'] = wav
                    voice_links += 1
                    linked = True
                break
        if not linked:
            voice_unlinked += 1

    notes = {
        'voice_linked': voice_links,
        'voice_unlinked': voice_unlinked,
        'substitution_labels': n_sub_labels,
        'inline_name_inserts': n_inline_insert,
        'merged_lines': n_merged_lines,
        'display_lines': len(lines),
    }
    return rows, notes


def extract_game(game: str, game_dir: Path, workspace: Path,
                 max_rows: int, max_chars: int) -> dict:
    spec = GAMES[game]
    arc_path = game_dir / spec['archive']
    if not arc_path.is_file():
        raise SystemExit('%s: missing %s' % (game, arc_path))
    arc = MrgArchive(str(arc_path))
    names = sorted(n for n in arc.names() if n.upper().endswith(('.MES', '.MEC')))
    if not names:
        raise SystemExit('%s: no .MES/.MEC entries in %s' % (game, arc_path))

    ws = workspace / game
    rows_out = []
    file_stats = {}
    parse_failures = []
    total_notes = {'voice_linked': 0, 'voice_unlinked': 0, 'substitution_labels': 0,
                   'inline_name_inserts': 0, 'merged_lines': 0, 'display_lines': 0}
    for name in names:
        data = arc.read(name)
        try:
            profile, ops = parse_script(data)
        except ParseError as failure:
            parse_failures.append({'script': name, 'error': str(failure)})
            continue
        if spec['profile'] == 'smartadv':
            rows, notes = extract_script_rows_smartadv(game, name, ops)
        else:
            rows, notes = extract_script_rows(game, name, ops)
        cal = calendar_meta(name)
        for row in rows:
            row.update(cal)
        rows_out.extend(rows)
        file_stats[name] = {
            'rows': len(rows),
            'lines': sum(1 for r in rows if r['kind'] == 'line'),
            'choices': sum(1 for r in rows if r['kind'] == 'choice'),
            'voiced': sum(1 for r in rows if r['voice']),
            **cal,
            **notes,
        }
        for key in notes:
            total_notes[key] = total_notes.get(key, 0) + notes.get(key, 0)

    if parse_failures:
        raise SystemExit('%s: %d scripts failed to parse: %s'
                         % (game, len(parse_failures), parse_failures[:3]))
    if not rows_out:
        raise SystemExit('%s: no translatable rows found' % game)

    order = {name: idx for idx, name in enumerate(names)}
    rows_out.sort(key=lambda r: (order[r['script']], r['seq']))
    for idx, row in enumerate(rows_out):
        row['row'] = idx + 1

    write_jsonl(ws / 'source-ja.jsonl', rows_out)

    # batch composition: sequential row windows bounded by count+chars
    batches_dir = ws / 'batches'
    if batches_dir.is_dir():
        for stale in batches_dir.glob('batch-*.input.json'):
            stale.unlink()
    batch_index = 0
    current = []
    current_chars = 0
    written = []

    def flush():
        nonlocal batch_index, current, current_chars
        if not current:
            return
        batch_index += 1
        payload = {
            'game': game,
            'batch': batch_index,
            'created': utc_now(),
            'rows': [{'row': r['row'], 'id': r['id'], 'jp': r['jp'],
                      'speaker': r['speaker'], 'kind': r['kind']} for r in current],
        }
        path = batches_dir / ('batch-%03d.input.json' % batch_index)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=1) + '\n',
                        encoding='utf-8', newline='\n')
        written.append(path.name)
        current = []
        current_chars = 0

    for row in rows_out:
        row_chars = len(row['jp'])
        if current and (len(current) >= max_rows or current_chars + row_chars > max_chars):
            flush()
        current.append(row)
        current_chars += row_chars
    flush()

    # dedup analysis
    bytext = {}
    for row in rows_out:
        bytext.setdefault(row['jp'], []).append(row['id'])
    dup_groups = {t: ids for t, ids in bytext.items() if len(ids) > 1}
    distinct = len(bytext)
    dup_rows = sum(len(ids) - 1 for ids in dup_groups.values())
    distinct_chars = sum(len(t) for t in bytext)

    speakers = {}
    for row in rows_out:
        if row['speaker']:
            speakers[row['speaker']] = speakers.get(row['speaker'], 0) + 1

    pua_rows = sum(1 for r in rows_out if '\ue01e' in r['jp'])
    nl_rows = sum(1 for r in rows_out if '\n' in r['jp'])
    name_rows = sum(1 for r in rows_out if NAME_TOKEN in r['jp'])

    summary = {
        'game': game,
        'archive': spec['archive'],
        'profile': spec['profile'],
        'scripts': len(names),
        'rows': len(rows_out),
        'line_rows': sum(1 for r in rows_out if r['kind'] == 'line'),
        'choice_rows': sum(1 for r in rows_out if r['kind'] == 'choice'),
        'voiced_rows': sum(1 for r in rows_out if r['voice']),
        'characters': sum(len(r['jp']) for r in rows_out),
        'distinct_strings': distinct,
        'distinct_characters': distinct_chars,
        'duplicate_rows': dup_rows,
        'duplicate_groups': len(dup_groups),
        'name_token_rows': name_rows,
        'pua_glyph_rows': pua_rows,
        'newline_rows': nl_rows,
        'speakers': dict(sorted(speakers.items(), key=lambda kv: -kv[1])),
        'batches': len(written),
        'batch_caps': {'max_rows': max_rows, 'max_source_characters': max_chars},
        'files': file_stats,
        'extraction_notes': total_notes,
        'extracted': utc_now(),
    }
    (ws / 'extract-summary.json').write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')
    return summary


# ---------------------------------------------------------------------------
# validate — re-extraction determinism + corpus integrity
# ---------------------------------------------------------------------------

def validate_game(game: str, game_dir: Path, workspace: Path,
                  max_rows: int, max_chars: int) -> dict:
    ws = workspace / game
    problems = []
    rows = read_jsonl(ws / 'source-ja.jsonl')
    if not rows:
        problems.append('source-ja.jsonl is empty')
    ids = [r['id'] for r in rows]
    if len(set(ids)) != len(ids):
        problems.append('duplicate row ids in source-ja.jsonl')

    replacement = sum(1 for r in rows if '�' in r['jp'])
    if replacement:
        problems.append('%d rows contain U+FFFD replacement characters' % replacement)
    empties = sum(1 for r in rows if not r['jp'].strip())
    if empties:
        problems.append('%d rows are empty' % empties)
    # every newline must be a trailing hard break or interior break — no \r
    if any('\r' in r['jp'] for r in rows):
        problems.append('CR characters present in rows')

    batch_rows = 0
    covered = set()
    batches = sorted((ws / 'batches').glob('batch-*.input.json')) if (ws / 'batches').is_dir() else []
    if not batches:
        problems.append('no batch inputs')
    for path in batches:
        if not BATCH_FILE_RE.match(path.name):
            problems.append('unexpected batch file name %s' % path.name)
            continue
        payload = json.loads(path.read_text(encoding='utf-8'))
        batch_rows += len(payload['rows'])
        chars = sum(len(r['jp']) for r in payload['rows'])
        if len(payload['rows']) > max_rows:
            problems.append('%s exceeds row cap' % path.name)
        if chars > max_chars:
            problems.append('%s exceeds char cap (%d)' % (path.name, chars))
        for r in payload['rows']:
            if r['row'] in covered:
                problems.append('row %d covered twice' % r['row'])
            covered.add(r['row'])
    if batch_rows != len(rows):
        problems.append('batch coverage %d != source rows %d' % (batch_rows, len(rows)))

    # re-extraction determinism
    spec = GAMES[game]
    arc = MrgArchive(str(game_dir / spec['archive']))
    names = sorted(n for n in arc.names() if n.upper().endswith(('.MES', '.MEC')))
    fresh = []
    for name in names:
        data = arc.read(name)
        profile, ops = parse_script(data)
        if spec['profile'] == 'smartadv':
            script_rows, _notes = extract_script_rows_smartadv(game, name, ops)
        else:
            script_rows, _notes = extract_script_rows(game, name, ops)
        fresh.extend(script_rows)
    order = {name: idx for idx, name in enumerate(names)}
    fresh.sort(key=lambda r: (order[r['script']], r['seq']))
    if [r['id'] for r in fresh] != ids:
        problems.append('re-extraction id sequence mismatch (non-deterministic extraction)')
    if len(fresh) != len(rows):
        problems.append('re-extraction row count %d != stored %d' % (len(fresh), len(rows)))

    return {
        'game': game,
        'rows': len(rows),
        'batches': len(batches),
        'batch_rows': batch_rows,
        'problems': problems,
        'ok': not problems,
    }


# ---------------------------------------------------------------------------
# ingest — Gemini row/id/en batch output -> draft-en.jsonl + merged table
# ---------------------------------------------------------------------------
#
# English-output contract (mirrors the house families, adapted to the pia
# corpus facts):
#
# * ASCII-only text, straight quotes/apostrophes — the reinsertion runtime
#   has no glyph coverage beyond ASCII English.  Two deliberate exceptions:
#   ``{name}`` (the protagonist-name interpolation token) and the private-use
#   game-font glyphs U+E000–U+F8FF, both of which must survive verbatim when
#   the translation keeps the same rendering beat.
# * Japanese characters in ``en`` are always a hard rejection (leftover
#   untranslated text).
# * No carriage returns or NULs.  Embedded newlines are constrained by the
#   source row's hard-break count: target breaks must be <= source breaks,
#   never at either edge.
# * ``--strict-markup`` additionally requires the ``{name}`` multiset and
#   the PUA-glyph multiset of each row to match the source exactly.

def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def is_ascii(text: str) -> bool:
    try:
        text.encode('ascii')
        return True
    except UnicodeEncodeError:
        return False


def token_counts(text: str) -> dict:
    counts = {}
    for token in INLINE_TOKEN_RE.findall(text):
        counts[token] = counts.get(token, 0) + 1
    return counts


def counter_diff(source_counts: dict, target_counts: dict) -> tuple:
    missing = {}
    extra = {}
    for token, count in source_counts.items():
        delta = count - target_counts.get(token, 0)
        if delta > 0:
            missing[token] = delta
    for token, count in target_counts.items():
        delta = count - source_counts.get(token, 0)
        if delta > 0:
            extra[token] = delta
    return missing, extra


def format_counts(counts: dict) -> str:
    return ','.join('%sx%d' % (token, count) if count > 1 else token
                    for token, count in sorted(counts.items())) or 'none'


def validate_output_item(item, source_rows, strict_markup):
    """Validate one row/id/en output item against the canonical source rows.

    Returns (row_number, source_row, english).  Raises ValueError for hard
    rejections; markup/pacing findings that are warnings by default are
    collected into the item's side channel via the returned tuple's source
    row — callers use check_markup() separately.
    """
    if not isinstance(item, dict):
        raise ValueError('batch item is not an object')
    try:
        row_number = int(item.get('row'))
    except (TypeError, ValueError):
        raise ValueError('missing or invalid global row number')
    if not 1 <= row_number <= len(source_rows):
        raise ValueError('row %r outside source row range 1-%d' % (row_number, len(source_rows)))
    source = source_rows[row_number - 1]
    row_id = item.get('id')
    if row_id != source['id']:
        raise ValueError('row %d: id mismatch %r != %r' % (row_number, row_id, source['id']))
    english = item.get('en', item.get('target', ''))
    if not isinstance(english, str) or not english.strip():
        raise ValueError('row %d: missing nonempty en field' % row_number)
    # Check edge breaks before whitespace normalization: the newline budget is
    # a hard-break count contract, and a trailing/leading hard break is never
    # legal even though strip() would hide it.
    if english != english.strip() and english.strip() != english.strip(' \t'):
        raise ValueError('row %d: newline at an edge of en' % row_number)
    english = english.strip()
    if english.startswith('\n') or english.endswith('\n'):
        raise ValueError('row %d: newline at an edge of en' % row_number)
    if '\r' in english or '\x00' in english:
        raise ValueError('row %d: carriage-return/NUL in en' % row_number)
    if english.startswith('\n') or english.endswith('\n'):
        raise ValueError('row %d: newline at an edge of en' % row_number)
    if english.count('\n') > source['jp'].count('\n'):
        raise ValueError('row %d: more embedded newlines (%d) than the source row (%d)'
                         % (row_number, english.count('\n'), source['jp'].count('\n')))
    if JP_RE.search(english):
        raise ValueError('row %d: Japanese characters remain in en' % row_number)
    stripped = INLINE_TOKEN_RE.sub('', PUA_RE.sub('', english))
    if not is_ascii(stripped):
        raise ValueError('row %d: non-ASCII text outside {name}/PUA glyph exceptions' % row_number)
    # Optional validation context the batch inputs carry — if the producer
    # echoes them they must match, so cross-batch row shuffling is caught.
    for key in ('jp', 'speaker', 'kind'):
        if key in item and item.get(key) != source.get(key, ''):
            raise ValueError('row %d: %s mismatch' % (row_number, key))
    return row_number, source, english


def check_markup(source_jp: str, english: str) -> list:
    """Return markup/pacing warnings for one row (empty when clean).

    Checks the {name} token multiset, the PUA glyph multiset, and stray
    brace shapes in the target.
    """
    warnings = []
    missing, extra = counter_diff(token_counts(source_jp), token_counts(english))
    if missing or extra:
        warnings.append('name-token missing %s; extra %s'
                        % (format_counts(missing), format_counts(extra)))
    src_pua = {}
    for ch in source_jp:
        if PUA_RE.match(ch):
            src_pua[ch] = src_pua.get(ch, 0) + 1
    tgt_pua = {}
    for ch in english:
        if PUA_RE.match(ch):
            tgt_pua[ch] = tgt_pua.get(ch, 0) + 1
    pmissing, pextra = counter_diff(src_pua, tgt_pua)
    if pmissing or pextra:
        fmt = lambda d: ','.join('U+%04Xx%d' % (ord(c), n) for c, n in sorted(d.items())) or 'none'
        warnings.append('pua-glyph missing %s; extra %s' % (fmt(pmissing), fmt(pextra)))
    if english.count('{') != english.count('}'):
        warnings.append('unbalanced braces in en')
    return warnings


def source_metadata(source: dict) -> dict:
    record = {}
    for key in ('id', 'game', 'script', 'kind', 'byte_offset', 'seq', 'speaker',
                'speaker_label', 'voice', 'jp', 'month', 'day', 'slot',
                'event_index', 'day_index', 'section', 'variant', 'line_index'):
        if key in source and source[key] != '':
            record[key] = source[key]
    return record


def atomic_write_jsonl(path: Path, rows) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.tmp')
    write_jsonl(tmp, rows)
    os.replace(tmp, path)


def write_csv(work: Path, rows) -> None:
    import csv as csvmod
    fields = ['row', 'id', 'game', 'script', 'kind', 'speaker', 'jp', 'machine', 'target', 'autofill']
    with (work / 'translation.csv').open('w', encoding='utf-8-sig', newline='') as fp:
        writer = csvmod.DictWriter(fp, fieldnames=fields, extrasaction='ignore')
        writer.writeheader()
        for row in rows:
            out = dict(row)
            for key in fields:
                out.setdefault(key, '')
            writer.writerow(out)


def save_merged(work: Path, source_rows) -> list:
    """Merge draft rows onto the canonical source order.

    Draft keys win for translation text; every source row appears exactly
    once, untranslated rows carry empty machine/target fields.
    """
    draft_by_id = {}
    for row in read_jsonl(work / 'draft-en.jsonl'):
        draft_by_id[row['id']] = row
    merged = []
    for source in source_rows:
        record = dict(source)
        draft = draft_by_id.get(source['id'], {})
        record['machine'] = draft.get('machine', draft.get('target', ''))
        record['target'] = draft.get('target', '')
        if draft.get('autofill'):
            record['autofill'] = True
            record['autofill_donor_row'] = draft.get('autofill_donor_row', 0)
        merged.append(record)
    atomic_write_jsonl(work / 'merged-en.jsonl', merged)
    return merged


def ingest_game(game: str, workspace: Path, batch_path: Path,
                overwrite: bool = False, strict_markup: bool = False,
                autofill: bool = True) -> dict:
    """Ingest one Gemini batch output into ``draft-en.jsonl``.

    Input shape follows the house row/id/en contract: either the batch-input
    wrapper object (``{game, batch, rows: [...]}``) with ``en`` filled per
    row, or a bare JSON array of row objects.  Rows are validated against the
    canonical source order by global row number and stable id.  Exact-source
    duplicates are autofilled from the first explicit donor row by default,
    matching the established house workflow; divergent short-response
    duplicates still need collision review before release.
    """
    ws = workspace / game
    source_rows = read_jsonl(ws / 'source-ja.jsonl')
    if not source_rows:
        raise ValueError('no extracted source rows found at %s' % (ws / 'source-ja.jsonl'))
    payload = json.loads(batch_path.read_text(encoding='utf-8'))
    if isinstance(payload, dict) and isinstance(payload.get('rows'), list):
        payload = payload['rows']
    if not isinstance(payload, list):
        raise ValueError('batch output must be a JSON array of row objects')

    errors = []
    markup_warnings = []
    entries = []
    seen_rows = set()
    seen_ids = set()
    for index, item in enumerate(payload, 1):
        try:
            row_number, source, english = validate_output_item(item, source_rows, strict_markup)
            if row_number in seen_rows or source['id'] in seen_ids:
                raise ValueError('row %d: duplicate row/id in batch output' % row_number)
            seen_rows.add(row_number)
            seen_ids.add(source['id'])
            warnings = check_markup(source['jp'], english)
            for warning in warnings:
                markup_warnings.append('row %d: %s' % (row_number, warning))
            entries.append({'row': row_number, 'id': source['id'], 'en': english, 'source': source})
        except (TypeError, ValueError) as exc:
            errors.append('entry %d: %s' % (index, exc))
    if strict_markup and markup_warnings:
        errors.extend('strict markup: ' + warning for warning in markup_warnings)
    if errors:
        raise ValueError('batch output validation failed:\n' + '\n'.join(errors[:80]))

    draft_path = ws / 'draft-en.jsonl'
    existing_rows = read_jsonl(draft_path) if draft_path.exists() else []
    source_ids = {row['id'] for row in source_rows}
    unknown_existing = [row.get('id') for row in existing_rows if row.get('id') not in source_ids]
    if unknown_existing:
        raise ValueError('draft-en.jsonl contains %d rows with unknown source ids' % len(unknown_existing))
    draft_by_id = {row['id']: dict(row) for row in existing_rows}

    conflicts = []
    for entry in entries:
        existing = draft_by_id.get(entry['id'], {})
        existing_text = existing.get('machine') or existing.get('target') or ''
        if existing_text and existing_text != entry['en'] and not overwrite and not existing.get('autofill'):
            conflicts.append(entry['id'])
    if conflicts:
        raise ValueError('%d batch rows conflict with existing draft rows; pass --overwrite to replace them'
                         % len(conflicts))

    for entry in entries:
        record = dict(draft_by_id.get(entry['id'], {}))
        record.update(source_metadata(entry['source']))
        record['machine'] = entry['en']
        record['batch_row'] = entry['row']
        record.pop('autofill', None)
        record.pop('autofill_donor_row', None)
        draft_by_id[entry['id']] = record

    if autofill:
        def is_explicit(record):
            return bool((record.get('machine') or record.get('target')) and not record.get('autofill'))

        donors = {}
        explicit_ids = set()
        for row_index, source in enumerate(source_rows, 1):
            record = draft_by_id.get(source['id'])
            if record is None or not is_explicit(record):
                continue
            explicit_ids.add(source['id'])
            if source['jp'] not in donors:
                donors[source['jp']] = (row_index, record.get('machine') or record.get('target'))

        for row_index, source in enumerate(source_rows, 1):
            row_id = source['id']
            if row_id in explicit_ids:
                continue
            donor = donors.get(source['jp'])
            if donor is None:
                if draft_by_id.get(row_id, {}).get('autofill'):
                    draft_by_id.pop(row_id)
                continue
            donor_row, donor_text = donor
            record = dict(draft_by_id.get(row_id, {}))
            record.update(source_metadata(source))
            record['machine'] = donor_text
            record['autofill'] = True
            record['autofill_donor_row'] = donor_row
            record.pop('batch_row', None)
            draft_by_id[row_id] = record

    ordered_drafts = [draft_by_id[row['id']] for row in source_rows if row['id'] in draft_by_id]
    atomic_write_jsonl(draft_path, ordered_drafts)
    merged = save_merged(ws, source_rows)
    write_csv(ws, merged)

    output_dir = ws / 'batch-output'
    output_dir.mkdir(parents=True, exist_ok=True)
    output_copy = output_dir / batch_path.name
    import shutil as _shutil
    try:
        needs_copy = batch_path.resolve() != output_copy.resolve()
    except OSError:
        needs_copy = True
    if needs_copy:
        _shutil.copy2(batch_path, output_copy)

    explicit_count = sum(1 for row in ordered_drafts
                         if (row.get('machine') or row.get('target')) and not row.get('autofill'))
    autofill_count = sum(1 for row in ordered_drafts
                         if row.get('autofill') and (row.get('machine') or row.get('target')))
    translated = sum(1 for row in ordered_drafts if row.get('machine') or row.get('target'))

    summary_path = ws / 'production-summary.json'
    summary = {}
    if summary_path.exists():
        try:
            summary = json.loads(summary_path.read_text(encoding='utf-8'))
        except json.JSONDecodeError:
            summary = {}
    summary.update({
        'format': summary.get('format', 'pia-mes-production-summary-v1'),
        'game': game,
        'rows': len(source_rows),
        'machine_rows': translated,
        'explicit_machine_rows': explicit_count,
        'autofill_rows': autofill_count,
        'duplicate_autofill_enabled': autofill,
        'translation_status': 'machine-draft-complete' if translated == len(source_rows) else 'machine-draft-in-progress',
        'last_batch_output': 'batch-output/' + batch_path.name,
        'last_ingest_utc': utc_now(),
    })
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + '\n',
                            encoding='utf-8', newline='\n')

    return {
        'game': game,
        'ingested': len(entries),
        'machine_rows': translated,
        'explicit_machine_rows': explicit_count,
        'autofill_rows': autofill_count,
        'rows': len(source_rows),
        'merged_rows': len(merged),
        'output_copy': str(output_copy),
        'markup_warnings': markup_warnings,
    }


# ---------------------------------------------------------------------------
# pack — assemble a piaradish-pack-v1 overlay from merged-en.jsonl
# ---------------------------------------------------------------------------
#
# The pack build closes the production loop: extraction rows (byte-offset
# keyed) map onto the runtime emission-key algebra documented in
# piaradish/pack.py.  The critical mechanical step is the FRAGMENT
# lattice: the extraction merges multi-op display lines at their first
# op's byte offset, so the pack substitutes the whole English line at the
# line-start key and carries empty-string suppressions at every
# continuation op's key — without the suppressions, untranslated Japanese
# tail fragments would display after the substituted line-start override.
# The lattice is rebuilt from the parsed scripts at pack time (never
# trusted from translation metadata), so it is extraction-exact by
# construction.

def _op11_offsets(ops):
    """Byte offsets of all 0x11 text ops in a parsed script."""
    return [off for off, opcode, _operand in ops if opcode == 0x11]


def build_pack(game: str, game_dir: Path, workspace: Path, out_path: Path,
               version: str, merged_override: Path = None,
               player_name_token: bool = True) -> dict:
    """Assemble the translation overlay pack for one game.

    Input: ``merged-en.jsonl`` in the workspace (or merged_override),
    carrying every source row with machine/target text.  The pack keys
    use the target text (professional/machine merged table semantics:
    ``target`` wins, ``machine`` fallback — the same reading the house
    csv export uses)."""
    from piaradish.pack import (TranslationPack, mes_line_key, mes_choice_key,
                                hash_file, PACK_FORMAT)
    ws = workspace / game
    merged_path = merged_override or (ws / 'merged-en.jsonl')
    rows = read_jsonl(merged_path)
    if not rows:
        raise ValueError('no merged rows at %s — ingest production first' % merged_path)

    # re-parse the scripts for the fragment lattice — extraction-exact by
    # construction, and validates the row keys against the live archive.
    spec = GAMES[game]
    arc = MrgArchive(str(game_dir / spec['archive']))
    names = sorted(n for n in arc.names() if n.upper().endswith(('.MES', '.MEC')))
    script_offsets = {}
    for name in names:
        data = arc.read(name)
        _profile, ops = parse_script(data)
        script_offsets[name.lower()] = set(_op11_offsets(ops))

    pack = TranslationPack({
        'format': PACK_FORMAT,
        'game': game,
        'version': version,
        'built': utc_now(),
        'source_sha256': hash_file(merged_path),
        'player_name_token': '{name}' if player_name_token and game == 'pia2' else None,
        'pua_policy': 'keep',
    })

    stats = {'rows': len(rows), 'translated': 0, 'line_entries': 0,
             'frag_entries': 0, 'choice_entries': 0, 'untranslated_rows': 0,
             'key_mismatches': []}
    for row in rows:
        english = row.get('target') or row.get('machine') or ''
        script_l = row['script'].lower()
        off = int(row['byte_offset'], 16)
        if row['kind'] == 'choice':
            key = mes_choice_key(script_l, off)
            if not english:
                stats['untranslated_rows'] += 1
                continue
            pack.choices[key] = (int(row.get('menu_slot', 0)), english)
            pack.choice_ids[key] = row['id']
            stats['choice_entries'] += 1
            stats['translated'] += 1
            continue
        # display line
        key = mes_line_key(script_l, off)
        if not english:
            stats['untranslated_rows'] += 1
            continue
        pack.lines[key] = english
        pack.line_ids[key] = row['id']
        stats['line_entries'] += 1
        stats['translated'] += 1
        # fragment suppression: multi-op lines key at the start op; the
        # runtime assembles continuations into the line before emission,
        # so no per-op suppressions are strictly required — but for the
        # SMARTADV generation and for defensive coverage of any execution
        # path that emits per-op (the 0x7c inline path), suppress every
        # OTHER 0x11 offset the row spans.  The extraction lane records
        # multi-op rows with a 'parts' count; reconstruct continuation
        # offsets from the script's op stream in order.
        if row.get('parts', 1) > 1 and script_l in script_offsets:
            offsets = sorted(script_offsets[script_l])
            try:
                start = offsets.index(off)
            except ValueError:
                stats['key_mismatches'].append(row['id'])
                continue
            for cont in offsets[start + 1:start + row['parts']]:
                ck = mes_line_key(script_l, cont)
                if ck not in pack.lines:
                    pack.lines[ck] = ''
                    stats['frag_entries'] += 1

    pack.manifest.update({
        'source_rows': stats['rows'],
        'translated_rows': stats['translated'],
        'line_entries': stats['line_entries'],
        'frag_entries': stats['frag_entries'],
        'choice_entries': stats['choice_entries'],
    })
    pack.save(out_path)
    stats['pack'] = str(out_path)
    stats['pack_sha256'] = hash_file(out_path)
    return stats


def validate_pack(game: str, game_dir: Path, workspace: Path, pack_path: Path) -> dict:
    """Structural validation of a built pack against the workspace corpus.

    Checks: manifest shape, every line/choice key maps to a real source
    row id of the corpus, no translated row of merged-en.jsonl is missing
    from the pack, no pack entry is empty-unless-frag."""
    from piaradish.pack import TranslationPack
    problems = []
    pack = TranslationPack.load(pack_path)
    if pack.manifest.get('format') != 'piaradish-pack-v1':
        problems.append('bad or missing format tag')
    if pack.manifest.get('game') != game:
        problems.append('game mismatch %r' % pack.manifest.get('game'))
    ws = workspace / game
    rows = read_jsonl(ws / 'merged-en.jsonl') if (ws / 'merged-en.jsonl').exists() \
        else read_jsonl(ws / 'source-ja.jsonl')
    by_id = {r['id']: r for r in rows}
    covered = set()
    for key, row_id in pack.line_ids.items():
        src = by_id.get(row_id)
        if src is None:
            problems.append('line key %s: unknown row id %s' % (key, row_id))
            continue
        expected_off = int(src['byte_offset'], 16)
        if 'off%x-t' % expected_off not in key:
            problems.append('line key %s: offset mismatch with row %s' % (key, row_id))
        covered.add(row_id)
    for key, row_id in pack.choice_ids.items():
        src = by_id.get(row_id)
        if src is None:
            problems.append('choice key %s: unknown row id' % key)
            continue
        covered.add(row_id)
    missing = []
    for row in rows:
        english = row.get('target') or row.get('machine') or ''
        if english and row['id'] not in covered:
            missing.append(row['id'])
    if missing:
        problems.append('%d translated rows missing from the pack' % len(missing))
    bad_lines = [k for k, v in pack.lines.items() if not v and k in pack.line_ids]
    if bad_lines:
        problems.append('%d non-frag line entries are empty' % len(bad_lines))
    return {
        'game': game,
        'pack': str(pack_path),
        'line_entries': len(pack.lines),
        'choice_entries': len(pack.choices),
        'problems': problems,
        'ok': not problems,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)

    def add_common(subparser, game_dir_needed=True):
        subparser.add_argument('games', nargs='+', choices=sorted(GAMES))
        if game_dir_needed:
            subparser.add_argument('--game-sources', default='/mnt/d/Devin/game-sources/extracted',
                                   help='extracted game trees root')
        subparser.add_argument('--workspace', default='/mnt/d/Devin/game-sources/translation-workspaces/piaradish',
                               help='translation workspace root')
        subparser.add_argument('--max-rows', type=int, default=DEFAULT_MAX_ROWS)
        subparser.add_argument('--max-chars', type=int, default=DEFAULT_MAX_SOURCE_CHARACTERS)

    p_extract = sub.add_parser('extract', help='extract rows and write batch inputs')
    add_common(p_extract)
    p_validate = sub.add_parser('validate', help='validate extracted workspaces')
    add_common(p_validate)

    p_ingest = sub.add_parser('ingest', help='ingest one Gemini row/id/en batch output')
    p_ingest.add_argument('game', choices=sorted(GAMES))
    p_ingest.add_argument('batch_json', type=Path)
    p_ingest.add_argument('--workspace', default='/mnt/d/Devin/game-sources/translation-workspaces/piaradish',
                          help='translation workspace root')
    p_ingest.add_argument('--overwrite', action='store_true',
                          help='replace conflicting existing machine-draft rows')
    p_ingest.add_argument('--strict-markup', action='store_true',
                          help='reject output when {name}/PUA-glyph multisets differ')
    p_ingest.add_argument('--no-autofill', action='store_true',
                          help='do not propagate exact-source donor translations to duplicate rows')

    p_pack = sub.add_parser('pack', help='assemble the runtime translation overlay pack')
    p_pack.add_argument('game', choices=sorted(GAMES))
    p_pack.add_argument('--version', required=True, help='pack version string (e.g. 0.1.0)')
    p_pack.add_argument('--out', type=Path, default=None,
                        help='output .piapack path (default: workspace/<game>/<game>-VERSION.piapack)')
    p_pack.add_argument('--merged', type=Path, default=None,
                        help='merged-en.jsonl override (default: workspace table)')
    p_pack.add_argument('--game-sources', default='/mnt/d/Devin/game-sources/extracted',
                        help='extracted game trees root')
    p_pack.add_argument('--workspace', default='/mnt/d/Devin/game-sources/translation-workspaces/piaradish',
                        help='translation workspace root')

    p_packval = sub.add_parser('pack-validate', help='validate a built pack against the corpus')
    p_packval.add_argument('game', choices=sorted(GAMES))
    p_packval.add_argument('pack', type=Path)
    p_packval.add_argument('--game-sources', default='/mnt/d/Devin/game-sources/extracted',
                           help='extracted game trees root')
    p_packval.add_argument('--workspace', default='/mnt/d/Devin/game-sources/translation-workspaces/piaradish',
                           help='translation workspace root')

    args = parser.parse_args(argv)

    if args.command in ('pack', 'pack-validate'):
        workspace = Path(args.workspace)
        game_dir = Path(args.game_sources) / GAMES[args.game]['tree']
        if args.command == 'pack':
            out = args.out
            if out is None:
                out = workspace / args.game / ('%s-%s.piapack' % (args.game, args.version))
            try:
                stats = build_pack(args.game, game_dir, workspace, out, args.version,
                                   merged_override=args.merged)
            except (OSError, ValueError) as exc:
                print('pack build failed: %s' % exc, file=sys.stderr)
                return 1
            print('%s: pack %s — %d/%d rows translated, %d line entries (+%d frag suppressions), '
                  '%d choice entries, sha256 %s'
                  % (args.game, stats['pack'], stats['translated'], stats['rows'],
                     stats['line_entries'], stats['frag_entries'], stats['choice_entries'],
                     stats['pack_sha256'][:16]))
            if stats['untranslated_rows']:
                print('  note: %d rows untranslated (pass through at runtime)'
                      % stats['untranslated_rows'])
            if stats['key_mismatches']:
                print('  warning: %d row keys did not match the script op lattice'
                      % len(stats['key_mismatches']))
            return 0
        result = validate_pack(args.game, game_dir, workspace, args.pack)
        state = 'OK' if result['ok'] else 'PROBLEMS'
        print('%s: pack-validate %s — %d line entries, %d choice entries'
              % (args.game, state, result['line_entries'], result['choice_entries']))
        for problem in result['problems']:
            print('  -', problem)
        return 0 if result['ok'] else 1

    if args.command == 'ingest':
        workspace = Path(args.workspace)
        try:
            result = ingest_game(args.game, workspace, args.batch_json,
                                 args.overwrite, args.strict_markup, not args.no_autofill)
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            print('ingest failed: %s' % exc, file=sys.stderr)
            return 1
        print('%s: ingested=%d machine_rows=%d/%d explicit=%d autofill=%d copy=%s'
              % (result['game'], result['ingested'], result['machine_rows'], result['rows'],
                 result['explicit_machine_rows'], result['autofill_rows'], result['output_copy']))
        for warning in result['markup_warnings'][:20]:
            print('  markup warning:', warning)
        if len(result['markup_warnings']) > 20:
            print('  markup warnings: %d more' % (len(result['markup_warnings']) - 20))
        return 0

    game_sources = Path(args.game_sources)
    workspace = Path(args.workspace)
    status = 0
    for game in args.games:
        game_dir = game_sources / GAMES[game]['tree']
        if args.command == 'extract':
            summary = extract_game(game, game_dir, workspace, args.max_rows, args.max_chars)
            print('%s: %d rows (%d lines, %d choices, %d voiced), %d chars, '
                  '%d distinct strings (%d distinct chars), %d dup rows, %d batches'
                  % (game, summary['rows'], summary['line_rows'], summary['choice_rows'],
                     summary['voiced_rows'], summary['characters'], summary['distinct_strings'],
                     summary['distinct_characters'], summary['duplicate_rows'], summary['batches']))
        else:
            result = validate_game(game, game_dir, workspace, args.max_rows, args.max_chars)
            state = 'OK' if result['ok'] else 'PROBLEMS'
            print('%s: validate %s — %d rows, %d batches' % (game, state, result['rows'], result['batches']))
            for problem in result['problems']:
                print('  -', problem)
            if not result['ok']:
                status = 1
    return status


if __name__ == '__main__':
    raise SystemExit(main())

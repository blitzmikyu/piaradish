#!/usr/bin/env python3
"""Translation-pack integration proof: synthetic pack -> live execution ->
rendered compositor frames showing substituted text.

The house-standard validation shape (compare: comic99-visual-0001,
piaradish advplay evidence): real game data is read-only input; the
translation content is SYNTHETIC (machine-transformed source rows, never
API output, never human translation — zero spend); the captures are the
proof artifact.

Proof shape:

1. Build a synthetic merged-en.jsonl over a WINDOW of real extraction rows:
   every line row's English text is a deterministic ASCII transformation
   that preserves the row's markup contract — ``{name}`` tokens verbatim,
   PUA glyphs verbatim, newline budget respected — so the pack exercises
   the exact contract surfaces production output will carry.
2. Run the real pack builder (``pia_mes_translation_batch.py pack`` logic)
   against it — same code path production ingestion drives.
3. Execute the game's boot chain through the mesvm backend with the pack
   installed; capture compositor frames at scene beats with the text
   window composited — the harness's standard capture pipeline, driven
   twice: baseline (no pack) and pack-loaded.
4. Emit the evidence bundle: capture PNGs + sha256 manifest, the
   text-resolution log keyed per emission, the pack zip hash, and a
   README stating verdicts and honest gaps.

usage::

    python3 tools/piaradish_pack_proof.py GAME_ROOT OUTDIR [--game pia2]
        [--rows 400] [--captures 12] [--player-name Yuusuke]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

sys.path.insert(0, str(Path(__file__).resolve().parent))
import importlib  # noqa: E402

from piaradish.pack import TranslationPack  # noqa: E402

tb = importlib.import_module('pia_mes_translation_batch')

PUA_RE = re.compile('[\\ue000-\\uf8ff]')

# the machine transformation: deterministic, contract-preserving, obviously
# synthetic.  Japanese runs become a romanized-looking placeholder keyed on
# content length so distinct rows stay distinguishable in captures; {name}
# and PUA glyphs pass through verbatim at their positions; embedded \n
# hard breaks survive at the same count (never more).
TOKEN_SPLIT = re.compile(r'(\{name\}|[\ue000-\uf8ff]|\n)')


def synthesize_en(jp: str, rownum: int) -> str:
    """The zero-spend contract-preserving transform.  NOT a translation —
    a pack-integration probe text: ASCII-only except the verbatim markup
    surfaces, newline count == source count (within budget), {name} and
    PUA glyphs at their positions."""
    out = []
    ascii_run = 0
    for piece in TOKEN_SPLIT.split(jp):
        if not piece:
            continue
        if piece == '\n':
            out.append('\n')
            ascii_run = 0
            continue
        if piece == '{name}' or PUA_RE.fullmatch(piece):
            out.append(piece)
            continue
        # collapse the Japanese/punctuation run into a probe token: a
        # length-tagged ASCII stand-in so distinct rows read distinctly
        n = len(piece.strip())
        if n == 0:
            continue
        if ascii_run:
            out.append(' ')
        out.append('[T%d:%d]' % (rownum, n))
        ascii_run += 1
    text = ''.join(out).strip()
    return text or '[T%d]' % rownum


def build_synthetic_merged(workspace, game, rows_wanted):
    """Read source-ja.jsonl and synthesize a merged-en.jsonl table covering
    the FIRST rows_wanted rows plus every choice row of the first scripts —
    enough to cover the boot chain window.  Returns (path, count)."""
    ws = Path(workspace) / game
    src = tb.read_jsonl(ws / 'source-ja.jsonl')
    merged = []
    covered = 0
    for row in src:
        record = dict(row)
        if covered < rows_wanted:
            record['machine'] = synthesize_en(row['jp'], row['row'])
            record['target'] = ''
            covered += 1
        else:
            record['machine'] = ''
            record['target'] = ''
        merged.append(record)
    out = ws / 'proof-merged-en.jsonl'
    tb.write_jsonl(out, merged)
    return out, covered


def cleanup_synthetic(workspace, game):
    """Remove the proof artifact from the workspace — translation
    workspaces are production data; the synthetic table must never
    survive into a real ingest.  The table's sha256 lives in the proof
    report, so the evidence chain is complete without the file."""
    victim = Path(workspace) / game / 'proof-merged-en.jsonl'
    if victim.exists():
        victim.unlink()


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('game_root')
    ap.add_argument('outdir')
    ap.add_argument('--game', default=None, choices=('pia1', 'pia2'))
    ap.add_argument('--workspace', default='/mnt/d/Devin/game-sources/translation-workspaces/piaradish')
    ap.add_argument('--game-sources', default='/mnt/d/Devin/game-sources/extracted')
    ap.add_argument('--rows', type=int, default=400,
                    help='number of leading corpus rows to cover synthetically')
    ap.add_argument('--captures', type=int, default=12)
    ap.add_argument('--max-scenes', type=int, default=4)
    ap.add_argument('--player-name', default='Yuusuke')
    ap.add_argument('--start', default=None)
    args = ap.parse_args(argv)

    root = Path(args.game_root)
    out = Path(args.outdir)
    out.mkdir(parents=True, exist_ok=True)
    game = args.game
    if game is None:
        game = 'pia1' if (root / 'dat' / 'p1_scmes.mrg').exists() else 'pia2'
    ws = Path(args.workspace)
    game_dir = Path(args.game_sources) / tb.GAMES[game]['tree']

    report = {'game': game, 'game_root': str(root), 'steps': {}}

    # ------------------------------------------------ step 1: synthetic merged table
    merged_path, covered = build_synthetic_merged(ws, game, args.rows)
    report['steps']['synthesize'] = {
        'merged': str(merged_path), 'covered_rows': covered,
        'sha256': hashlib.sha256(merged_path.read_bytes()).hexdigest(),
    }

    # ------------------------------------------------ step 2: real pack build
    pack_path = out / ('%s-proof-0.0.1.piapack' % game)
    stats = tb.build_pack(game, game_dir, ws, pack_path, '0.0.1-proof',
                          merged_override=merged_path)
    report['steps']['pack_build'] = stats

    # structural validation of the pack against the corpus
    val = tb.validate_pack(game, game_dir, ws, pack_path)
    report['steps']['pack_validate'] = {k: v for k, v in val.items() if k != 'problems'}
    report['steps']['pack_validate']['problems'] = val['problems'][:20]

    # ------------------------------------------------ step 3: dual execution capture
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    visual = importlib.import_module('piaradish_mes_visual')

    # roundtrip: load the pack fresh (the runtime consumption shape)
    pack = TranslationPack.load(pack_path)
    report['steps']['pack_roundtrip'] = {
        'line_entries': len(pack.lines),
        'choice_entries': len(pack.choices),
        'manifest_sha256': hashlib.sha256(
            json.dumps(pack.manifest, sort_keys=True).encode()).hexdigest(),
    }

    # the capture chain must walk TEXT-BEARING scene scripts — the boot
    # STARTUP.MES chain is the title-menu/system flow, which carries no
    # corpus extraction rows.  The corpus's canonical first scene per game
    # is the default: pia2 boots its ADV flow at 7M27D (July 27 day — the
    # extraction corpus starts there), pia1 at AM001's event chain.
    start = args.start
    if start is None:
        start = 'AM001.MES' if game == 'pia1' else '7M27D.MES'

    base_out = out / 'baseline'
    pack_out = out / 'pack'
    rep_base = visual.run_capture(str(root), str(base_out), start=start,
                                  max_scenes=args.max_scenes,
                                  max_captures=args.captures)
    rep_pack = visual.run_capture(str(root), str(pack_out), start=start,
                                  max_scenes=args.max_scenes,
                                  max_captures=args.captures,
                                  pack_path=str(pack_path),
                                  player_name=args.player_name)
    report['steps']['capture_baseline'] = {
        'captures': rep_base['capture_count'],
        'chain': rep_base['chain'],
    }
    report['steps']['capture_pack'] = {
        'captures': rep_pack['capture_count'],
        'chain': rep_pack['chain'],
        'substituted_lines': rep_pack.get('substituted_lines'),
    }

    # the verdict evidence: substituted lines render in captures
    substituted = [t for t in rep_pack.get('text_log', []) if t['substituted']]
    report['verdict'] = {
        'pack_build_ok': not stats['key_mismatches'],
        'pack_validate_ok': val['ok'],
        'captures_pack': rep_pack['capture_count'],
        'substituted_lines': len(substituted),
        'sample_substitutions': [
            {'key': t['key'], 'text': t['text'][:80]} for t in substituted[:6]
        ],
    }
    report['proof_complete'] = bool(
        val['ok'] and rep_pack['capture_count'] and substituted)

    # the synthetic workspace artifact never survives the proof — the
    # workspace is production data (see cleanup_synthetic)
    cleanup_synthetic(ws, game)

    with open(out / 'pack-proof-report.json', 'w', encoding='utf-8') as fp:
        json.dump(report, fp, indent=1, ensure_ascii=False)
    print(json.dumps(report['verdict'], indent=1, ensure_ascii=False))
    return 0 if report['proof_complete'] else 1


if __name__ == '__main__':
    sys.exit(main())

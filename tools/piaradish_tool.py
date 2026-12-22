#!/usr/bin/env python3
"""pia-radish scene-compiler command line.

usage::

    python3 tools/piaradish_tool.py lift GAME_ROOT OUTDIR
    python3 tools/piaradish_tool.py validate GAME_ROOT OUTDIR [--limit N]
    python3 tools/piaradish_tool.py extract GAME_ROOT OUTDIR

GAME_ROOT is the owner's extracted Pia Carrot 3 directory (containing
scenario.dll and resident.dll).  Game data never enters the repository:
outputs are written to OUTDIR, which the workspace .gitignore keeps local.

* ``lift`` writes the lifted op lists for every scene export.
* ``validate`` runs the differential harness (lifted vs unicorn-emulated
  original) and writes per-scene fidelity evidence.
* ``extract`` writes the complete Japanese script with stable translation
  IDs (source-ja.jsonl + choices + scene-context metadata).
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from piaradish.lifter import ScenarioImage, lift_all  # noqa: E402


def cmd_lift(args):
    from piaradish.lifter import lift_all
    img = ScenarioImage(args.game_root)
    ops_all, per, total = lift_all(img)
    out = Path(args.outdir)
    out.mkdir(parents=True, exist_ok=True)
    serial = {n: {hex(k): v for k, v in sorted(o.items())} for n, o in ops_all.items()}
    (out / 'ops.json').write_text(json.dumps(serial, ensure_ascii=False), encoding='utf-8')
    (out / 'scenes.json').write_text(json.dumps(per, indent=1), encoding='utf-8')
    print('scenes', len(ops_all), 'totals', total.most_common(12))
    print('symarg calls', total.get('symarg', 0), 'of', total.get('call', 0))
    return 0


def cmd_validate(args):
    from piaradish.diffharness import validate_batch
    img = ScenarioImage(args.game_root)
    scenes = sorted(n for n in img.S.byname if not n.startswith('?'))
    if args.limit:
        scenes = scenes[:args.limit]
    t0 = time.time()

    def prog(i, n, sc):
        print('  ... %d/%d %s (%.0fs)' % (i, n, sc, time.time() - t0), flush=True)

    results, agg = validate_batch(img, scenes, max_ins=args.max_ins, progress=prog)
    out = Path(args.outdir)
    out.mkdir(parents=True, exist_ok=True)
    serial = {}
    for sc, r in results.items():
        row = {k: v for k, v in r.items() if k != 'failures'}
        row['nfail'] = len(r['failures'])
        row['fail_sample'] = [str(f)[:200] for f in r['failures'][:4]]
        serial[sc] = row
    payload = {
        'results': serial,
        'agg': dict(agg),
        'scenes_clean': sum(1 for r in results.values() if not r['badstops']),
        'scenes_perfect': sum(1 for r in results.values() if not r['badstops'] and not r['failures']),
        'scenes_total': len(results),
        'elapsed_s': round(time.time() - t0, 1),
    }
    (out / 'differential-validation.json').write_text(json.dumps(payload, indent=1), encoding='utf-8')
    print('VALIDATION', json.dumps({k: payload[k] for k in ('agg', 'scenes_clean', 'scenes_perfect', 'scenes_total')}))
    return 0


def cmd_extract(args):
    from piaradish.textexport import extract_all, choice_rows, system_rows, write_workspace
    img = ScenarioImage(args.game_root)
    rows, stats, per_scene, ops_all = extract_all(img)
    choices = choice_rows(img, ops_all)
    sysrows = system_rows(img, ops_all)
    ctx = {
        scene: {
            'rows': v['rows'],
            'hitret_ids': v['hitret_ids'],
            'unresolved': v['unresolved'],
        }
        for scene, v in per_scene.items() if v['rows']
    }
    stats['choice_rows'] = len(choices)
    stats['system_rows'] = len(sysrows)
    stats['system_rows_table_driven'] = sum(1 for r in sysrows if r['notes'] == 'table-driven')
    stats['system_rows_engine_internal'] = sum(1 for r in sysrows if r['notes'] == 'engine-internal')
    write_workspace(rows + choices + sysrows, {
        'extraction-stats.json': stats,
        'scene-context.json': ctx,
    }, args.outdir)
    print('EXTRACT', json.dumps(stats))
    print('total rows', len(rows) + len(choices) + len(sysrows))
    return 0


def main():
    ap = argparse.ArgumentParser(description='pia-radish scene compiler')
    sub = ap.add_subparsers(dest='cmd', required=True)
    for name, fn in (('lift', cmd_lift), ('validate', cmd_validate), ('extract', cmd_extract)):
        p = sub.add_parser(name)
        p.add_argument('game_root')
        p.add_argument('outdir')
        if name == 'validate':
            p.add_argument('--limit', type=int, default=0)
            p.add_argument('--max-ins', type=int, default=400000)
        p.set_defaults(fn=fn)
    args = ap.parse_args()
    return args.fn(args)


if __name__ == '__main__':
    sys.exit(main())

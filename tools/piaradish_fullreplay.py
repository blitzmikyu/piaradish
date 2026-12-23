#!/usr/bin/env python3
"""Full-batch replay validation driver: every scene, oracle vs executor.

usage: python3 tools/piaradish_fullreplay.py GAME_ROOT OUTDIR [--limit N] [--offset N]

Writes replay-validation.json with per-scene content/full similarity and the
aggregate rollup.  Game data never enters the repository — outputs land in
the gitignored workspace/evidence directories.
"""
import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from piaradish.lifter import ScenarioImage  # noqa: E402
from piaradish.replay import validate_replay  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('game_root')
    ap.add_argument('outdir')
    ap.add_argument('--limit', type=int, default=0)
    ap.add_argument('--offset', type=int, default=0)
    args = ap.parse_args()

    img = ScenarioImage(args.game_root)
    scenes = sorted(n for n in img.S.byname if not n.startswith('?'))
    if args.offset:
        scenes = scenes[args.offset:]
    if args.limit:
        scenes = scenes[:args.limit]
    t0 = time.time()

    def prog(i, n, sc):
        print('  ... %d/%d %s (%.0fs)' % (i, n, sc, time.time() - t0), flush=True)

    results, agg = validate_replay(img, scenes, progress=prog)
    out = Path(args.outdir)
    out.mkdir(parents=True, exist_ok=True)
    serial = {}
    for sc, r in results.items():
        row = dict(r)
        serial[sc] = row
    payload = {
        'results': serial,
        'agg': agg,
        'elapsed_s': round(time.time() - t0, 1),
    }
    (out / 'replay-validation.json').write_text(json.dumps(payload, indent=1), encoding='utf-8')
    print('REPLAY', json.dumps(agg))
    print('elapsed %.0fs' % (time.time() - t0))
    return 0


if __name__ == '__main__':
    sys.exit(main())

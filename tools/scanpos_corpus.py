#!/usr/bin/env python3
"""Corpus execution gate: every pia2 script executes under the mesvm
backend; report exit-reason census.  Compares scan_machine off/on.

usage: python3 tools/scanpos_corpus.py [--scan-machine]
"""
import sys
import time
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from piaradish.backends.mesvm import open_backend  # noqa: E402

GAME = '/mnt/d/Devin/game-sources/extracted/pia-carrot-2'

MODULES = {
    37: 'save.Mec', 12: 'PiaMusic.mec', 11: 'PiaMes.mec', 5: 'PiaBg.mec',
    8: 'PiaEvent.mec', 9: 'PiaBU.mec', 6: 'draw.mec', 7: 'hitret.mec',
    10: 'PiaSelec.mec', 13: 'PiaMenu.mec', 14: 'PiaParam.mec',
    60: 'chip.Mec', 39: 'worksub.Mec', 18: 'callfile.Mec',
    19: 'itemfile.Mec', 17: 'datafile.Mec',
}


def main():
    scan = '--scan-machine' in sys.argv
    units = None
    exits = Counter()
    failures = []
    t0 = time.time()
    backend = open_backend(GAME)
    names = backend.script_names()
    total = len(names)
    for i, unit in enumerate(names):
        backend = open_backend(GAME)
        backend.modules.update(MODULES)
        if scan:
            backend.scan_machine = True
        try:
            meta = backend.run_unit(unit, max_ops=200000)
        except Exception as e:
            exits['exception'] += 1
            failures.append((unit, 'exc: %s' % e))
            continue
        exits[meta['exit'].split('@')[0].split(':')[0]] += 1
        if meta['exit'] not in ('end-op', 'end-of-script'):
            failures.append((unit, meta['exit']))
    print('scan_machine=%s: %d units in %.0fs' % (scan, total, time.time() - t0))
    for k, v in sorted(exits.items(), key=lambda kv: -kv[1]):
        print('  %-24s %d' % (k, v))
    endops = exits.get('end-op', 0) + exits.get('end-of-script', 0)
    print('clean-end: %d/%d' % (endops, total))
    if failures and '-v' in sys.argv:
        for u, r in failures[:30]:
            print('  FAIL %s: %s' % (u, r))


if __name__ == '__main__':
    main()

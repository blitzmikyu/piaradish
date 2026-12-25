#!/usr/bin/env python3
"""Elsif-cascade discrimination probe: verify the multi-way ints[500]
equality dispatch chains (7M28D+0x114f shape) branch their bodies under
the scan machine — compare per-selection divergence depth."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from piaradish.backends.mesvm import open_backend  # noqa: E402
from piaradish.interaction import SteeringMenuDriver  # noqa: E402

GAME = '/mnt/d/Devin/game-sources/extracted/pia-carrot-2'
MODULES = {
    37: 'save.Mec', 12: 'PiaMusic.mec', 11: 'PiaMes.mec', 5: 'PiaBg.mec',
    8: 'PiaEvent.mec', 9: 'PiaBU.mec', 6: 'draw.mec', 7: 'hitret.mec',
    10: 'PiaSelec.mec', 13: 'PiaMenu.mec', 14: 'PiaParam.mec',
    60: 'chip.Mec', 39: 'worksub.Mec', 18: 'callfile.Mec',
    19: 'itemfile.Mec', 17: 'datafile.Mec',
}


def run(unit, script, scan=True):
    backend = open_backend(GAME)
    backend.modules.update(MODULES)
    if not scan:
        backend.scan_machine = False
        backend.menu_emulation = 'contract'
    driver = SteeringMenuDriver(backend.core, script=script)
    backend.core.menu_driver = driver
    meta = backend.run_unit(unit, max_ops=200000)
    msgs = [t['args'][0] for t in backend.core.trace if t['name'] == 'PiaSystem.message']
    return msgs, meta


def divergence(m1, m2):
    shared = 0
    for a, b in zip(m1, m2):
        if a == b:
            shared += 1
        else:
            break
    return shared


for unit in ('7M28D.MES', '7M27DN.MES'):
    for scan in (False, True):
        runs = {}
        for sel in (1, 2, 3):
            msgs, meta = run(unit, [sel], scan)
            runs[sel] = msgs
        d12 = divergence(runs[1], runs[2])
        d23 = divergence(runs[2], runs[3])
        d13 = divergence(runs[1], runs[3])
        print('%s scan_machine=%s: sel1/2 diverge@%d sel2/3 diverge@%d sel1/3 diverge@%d (lens %d/%d/%d)' % (
            unit, scan, d12, d23, d13, len(runs[1]), len(runs[2]), len(runs[3])))

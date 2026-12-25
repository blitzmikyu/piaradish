#!/usr/bin/env python3
"""A/B the scan-position semantic variants against the byte-exact gate.

usage: python3 tools/scanpos_ab.py FLAGNAME [off] [--click]
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import piaradish.backends.mesvm as M  # noqa: E402
from piaradish.interaction import SteeringMenuDriver  # noqa: E402
from scanpos_gate import SCENES, BASELINE, digest_events  # noqa: E402

GAME = '/mnt/d/Devin/game-sources/extracted/pia-carrot-2'
MODULES = {
    37: 'save.Mec', 12: 'PiaMusic.mec', 11: 'PiaMes.mec', 5: 'PiaBg.mec',
    8: 'PiaEvent.mec', 9: 'PiaBU.mec', 6: 'draw.mec', 7: 'hitret.mec',
    10: 'PiaSelec.mec', 13: 'PiaMenu.mec', 14: 'PiaParam.mec',
    60: 'chip.Mec', 39: 'worksub.Mec', 18: 'callfile.Mec',
    19: 'itemfile.Mec', 17: 'datafile.Mec',
}


def main():
    flag = sys.argv[1] if len(sys.argv) > 1 else None
    on = not (len(sys.argv) > 2 and sys.argv[2] == 'off')
    click = '--click' in sys.argv
    nok = 0
    for name, unit, script in SCENES:
        backend = M.open_backend(GAME)
        backend.modules.update(MODULES)
        driver = SteeringMenuDriver(backend.core, script=script)
        backend.core.menu_driver = driver
        if click:
            backend.menu_emulation = 'click'
        if flag and on:
            setattr(backend, flag, True)
        meta = backend.run_unit(unit, max_ops=200000)
        events = []
        for t in backend.core.trace:
            if t['name'] == 'PiaSystem.message':
                events.append(('msg', t['args'][0]))
            elif t['name'] == 'mesvm.menu-present':
                r = t.get('ret') or {}
                events.append(('menu', tuple(r.get('options') or []), r.get('selection')))
        d = digest_events(events)[:16]
        base = BASELINE[name]
        status = 'OK' if d == base else 'DIFF'
        if d == base:
            nok += 1
        extra = ''
        if click or flag:
            extra = ' ints500=%d ints800=%d' % (backend.vm.ints[500], backend.vm.ints[800])
        print('%-14s %s ins=%-7d msgs=%-4d exit=%-10s %s%s' % (
            name, d, meta['ins'], sum(1 for e in events if e[0] == 'msg'),
            meta['exit'], status, extra))
    print('byte-exact: %d/%d' % (nok, len(SCENES)))


if __name__ == '__main__':
    main()

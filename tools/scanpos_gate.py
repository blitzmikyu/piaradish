#!/usr/bin/env python3
"""Byte-exact regression gate + scan-machine experiment harness.

Runs the boot-chain scenes through the mesvm backend and digests the
message/menu transcript.  Modes:

  python3 tools/scanpos_gate.py            baseline (contract steering)
  python3 tools/scanpos_gate.py --click    experimental click emulation
"""
import hashlib
import json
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

SCENES = [
    ('7m27d-sel1', '7M27D.MES', [1]),
    ('7m27d-sel2', '7M27D.MES', [2]),
    ('7m27dn-sel1', '7M27DN.MES', [1]),
    ('7m27dn-sel2', '7M27DN.MES', [2]),
    ('7m27dn-sel3', '7M27DN.MES', [3]),
    ('7m28d-sel1', '7M28D.MES', [1]),
    ('7m28d-sel2', '7M28D.MES', [2]),
    ('7m28d-sel3', '7M28D.MES', [3]),
    ('mou25evt-sel1', 'MOU25EVT.MES', [1]),
    ('menu-sel1', 'MENU.MES', [1]),
]

# baseline digests measured at the scan-cascade lane head (56fb27a),
# first 16 hex chars of sha256 over the canonical event stream.
BASELINE = {
    '7m27d-sel1': '98e0b579bf743d40', '7m27d-sel2': 'ac8a8e53d8b98f62',
    '7m27dn-sel1': 'ba50aeada4404345', '7m27dn-sel2': '0214e706a4a009b7',
    '7m27dn-sel3': '8b18edafd34af31f', '7m28d-sel1': 'dec9f7ad37f1fc4b',
    '7m28d-sel2': 'b3fcf1469724447d', '7m28d-sel3': '8985cb2fd2820ecb',
    'mou25evt-sel1': '637a746757862234', 'menu-sel1': '4f53cda18c2baa0c',
}


def run_scene(unit, script, max_ops=200000, click=False, hook=None):
    backend = open_backend(GAME)
    backend.modules.update(MODULES)
    driver = SteeringMenuDriver(backend.core, script=script)
    backend.core.menu_driver = driver
    if click:
        backend.menu_emulation = 'click'
    if hook is not None:
        backend.exec_hook = hook
    meta = backend.run_unit(unit, max_ops=max_ops)
    events = []
    for t in backend.core.trace:
        if t['name'] == 'PiaSystem.message':
            events.append(('msg', t['args'][0]))
        elif t['name'] == 'mesvm.menu-present':
            r = t.get('ret') or {}
            events.append(('menu', tuple(r.get('options') or []), r.get('selection')))
    return backend, meta, events


def digest_events(events):
    canon = json.dumps(events, ensure_ascii=False, separators=(',', ':'))
    return hashlib.sha256(canon.encode('utf-8')).hexdigest()


def main():
    click = '--click' in sys.argv
    nok = 0
    rows = {}
    for name, unit, script in SCENES:
        backend, meta, events = run_scene(unit, script, click=click)
        d = digest_events(events)[:16]
        base = BASELINE[name]
        status = 'OK' if d == base else 'DIFF'
        if d == base:
            nok += 1
        rows[name] = (d, meta, events)
        print('%-14s %s ins=%-7d msgs=%-4d exit=%-10s %s' % (
            name, d, meta['ins'], sum(1 for e in events if e[0] == 'msg'),
            meta['exit'], status))
    print('byte-exact: %d/%d' % (nok, len(SCENES)))
    return rows


if __name__ == '__main__':
    main()

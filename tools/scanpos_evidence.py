#!/usr/bin/env python3
"""Produce the scan-position machine lane's evidence bundle: per-scene
transcript digests, instruction counts, click-writeback verification, and
the machine-readable report."""
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from piaradish.backends.mesvm import open_backend  # noqa: E402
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

OUT = Path(__file__).resolve().parents[1] / 'evidence' / 'scanpos-machine-0001'
OUT.mkdir(parents=True, exist_ok=True)

t0 = time.time()
report = {
    'lane': 'scanpos-machine',
    'date': '2026-12-25',
    'game_root': GAME,
    'scenes': {},
    'writeback_checks': {},
}

for name, unit, script in SCENES:
    row = {}
    for mode in ('click', 'contract', 'legacy'):
        backend = open_backend(GAME)
        backend.modules.update(MODULES)
        if mode == 'legacy':
            backend.scan_machine = False
            backend.menu_emulation = 'contract'
        elif mode == 'contract':
            backend.menu_emulation = 'contract'
        # click: scan_machine default + click default
        driver = SteeringMenuDriver(backend.core, script=script)
        backend.core.menu_driver = driver
        meta = backend.run_unit(unit, max_ops=200000)
        events = []
        for t in backend.core.trace:
            if t['name'] == 'PiaSystem.message':
                events.append(('msg', t['args'][0]))
            elif t['name'] == 'mesvm.menu-present':
                r = t.get('ret') or {}
                events.append(('menu', tuple(r.get('options') or []), r.get('selection')))
        row[mode] = {
            'digest': digest_events(events),
            'ins': meta['ins'],
            'msgs': sum(1 for e in events if e[0] == 'msg'),
            'exit': meta['exit'],
            'ints500': backend.vm.ints[500],
            'menus_presented': sum(1 for e in events if e[0] == 'menu'),
        }
    row['click_matches_legacy'] = row['click']['digest'] == row['legacy']['digest']
    row['baseline_match'] = row['click']['digest'][:16] == BASELINE[name]
    report['scenes'][name] = row

# writeback discrimination evidence: ints500 at module-writeback per selection
# captured through the exec hook at the writeback scan point.
wb = {}
for unit, script, pos, label in [
    ('7M27D.MES', [1], 0x7b1, 'piaselec-form0'),
    ('7M27D.MES', [2], 0x7b1, 'piaselec-form0'),
]:
    backend = open_backend(GAME)
    backend.modules.update(MODULES)
    driver = SteeringMenuDriver(backend.core, script=script)
    backend.core.menu_driver = driver
    captured = []
    def hook(u, off, op, _b=backend, _c=captured):
        if u == 'PIASELEC.MEC' and off == pos:
            _c.append((_b.vm.ints[800], _b.vm.flags[1355]))
    backend.exec_hook = hook
    backend.run_unit(unit, max_ops=200000)
    wb['%s-sel%d' % (label, script[0])] = {
        'writeback_reads': captured,
        'final_ints500': backend.vm.ints[500],
    }
report['writeback_checks'] = wb
report['elapsed_s'] = round(time.time() - t0, 1)

(OUT / 'scanpos-report.json').write_text(json.dumps(report, indent=1, ensure_ascii=False))
print('evidence written to', OUT)
n_match = sum(1 for s in report['scenes'].values() if s['baseline_match'])
n_clicklegacy = sum(1 for s in report['scenes'].values() if s['click_matches_legacy'])
print('click-mode baseline matches: %d/%d' % (n_match, len(SCENES)))
print('click==legacy transcript: %d/%d' % (n_clicklegacy, len(SCENES)))
for k, v in wb.items():
    print('writeback %s: reads=%s final500=%d' % (k, v['writeback_reads'], v['final_ints500']))

"""pia1 SmartAdv execution evidence harness.

Runs the mesvm backend across the owner's pia1 corpus and writes the
evidence bundle: per-script standalone coverage, the boot chain, the
ordered-subsequence validation against the extraction corpus.

usage::

    python3 tools/pia1_exec_evidence.py [game_root]

``game_root`` defaults to the extraction-lane tree layout
(``dat/p1_scmes.mrg`` beneath it).
"""
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from piaradish.mrg import MrgArchive
from piaradish.backends.mesvm import MesVmBackend
from piaradish.enginecore import EngineCore
from piaradish.host import ChainHost


def main(argv):
    game_root = argv[0] if argv else '/mnt/d/Devin/game-sources/extracted/pia-carrot-1'
    arc_path = str(Path(game_root) / 'dat' / 'p1_scmes.mrg')
    arc = MrgArchive(arc_path)
    names = sorted(n for n in arc.names() if n.upper().endswith(('.MES', '.MEC')))

    # ------------------------------- standalone corpus coverage sweep
    per_script = {}
    exits = Counter()
    stops = Counter()
    total_ins = 0
    for name in names:
        core = EngineCore()
        be = MesVmBackend(arc, core)
        try:
            meta = be.run_unit(name, max_ops=200000)
        except Exception as e:  # honest: evidence records the exception
            per_script[name] = {'exit': 'exception:' + type(e).__name__, 'err': str(e)[:120]}
            exits['exception'] += 1
            continue
        per_script[name] = {
            'exit': meta['exit'], 'ins': meta['ins'], 'text': meta['text_ops'],
        }
        exits[meta['exit'].split(':')[0].split('@')[0]] += 1
        if 'stop_opcode' in meta:
            stops[meta['stop_opcode']] += 1
        total_ins += meta['ins']
    clean = sum(1 for r in per_script.values() if r['exit'] == 'end-op')
    coverage = {
        'clean': clean,
        'partial': sum(1 for r in per_script.values() if r['exit'] != 'end-op'),
        'total_ins': total_ins,
        'exit_kinds': dict(exits.most_common()),
        'stop_ops': dict(stops.most_common()),
        'per_script': per_script,
    }

    # ----------------------------------------------- boot chain depth
    core = EngineCore()
    be = MesVmBackend(arc, core)
    host = ChainHost(be)
    host.max_scenes = 100
    chain = host.run('AM001.MES')
    msgs = [t['args'][0] for t in core.trace if t['name'] == 'PiaSystem.message']
    boot = {
        'chain_length': len(chain),
        'messages_emitted': len(msgs),
        'chain': [{'scene': m.get('scene'), 'ins': m.get('ins'),
                   'exit': m.get('exit'), 'text_ops': m.get('text_ops')}
                  for m in chain],
        'first_messages': msgs[:8],
        'modules_bound': {str(t['args'][0]): t['args'][1]
                          for t in core.trace if t['name'] == 'mesvm.module-bind'},
    }

    # --------------------------- ordered-subsequence validation sample
    extraction = Path('/mnt/d/Devin/game-sources/translation-workspaces/piaradish/pia1/source-ja.jsonl')
    subseq = {}
    if extraction.is_file():
        rows = []
        with extraction.open(encoding='utf-8') as fp:
            for line in fp:
                rows.append(json.loads(line))
        for boot_unit in ('AM001.MES', 'AM001B.MES', 'AM002.MES', 'EVENT00A.MES',
                          'EVENT02.MES', 'EVENT03.MES'):
            core2 = EngineCore()
            be2 = MesVmBackend(arc, core2)
            be2.run_unit(boot_unit, max_ops=200000)
            emsgs = [t['args'][0] for t in core2.trace if t['name'] == 'PiaSystem.message']
            expected = [r['jp'] for r in rows
                        if r['script'].upper() == boot_unit.upper() and r['kind'] == 'line']
            pos = 0
            hits = 0
            for exp in expected:
                found = False
                while pos < len(emsgs):
                    m = emsgs[pos]
                    pos += 1
                    if exp.replace('\n', '') in m.replace('\n', '') or m.replace('\n', '') in exp.replace('\n', ''):
                        found = True
                        break
                if found:
                    hits += 1
            subseq[boot_unit] = '%d/%d' % (hits, len(expected))
    boot['ordered_subsequence'] = subseq

    outdir = Path('/mnt/d/Devin/piaradish/evidence/pia1-smartadv-0001')
    outdir.mkdir(parents=True, exist_ok=True)
    (outdir / 'corpus-coverage.json').write_text(
        json.dumps(coverage, indent=1, ensure_ascii=False), encoding='utf-8', newline='\n')
    (outdir / 'execution-evidence.json').write_text(
        json.dumps(boot, indent=1, ensure_ascii=False), encoding='utf-8', newline='\n')
    print('coverage: %d/%d clean, %d total ins' % (clean, len(names), total_ins))
    print('boot chain: %d units, %d messages' % (len(chain), len(msgs)))
    print('subsequence:', subseq)
    return 0


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))

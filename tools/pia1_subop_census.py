"""Census the 0x7d sub-opcode family across the pia1 corpus.

For every 0x7d op in every script: sub-opcode (first u8 operand), operand
shape signature, and counts.  Writes JSON evidence.
"""
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from piaradish.mrg import MrgArchive
from piaradish.mesparse import parse_script

ARC = "/mnt/d/Devin/game-sources/extracted/pia-carrot-1/dat/p1_scmes.mrg"


def shape_of(paras):
    sig = []
    for tag, val in paras:
        if tag == 'str':
            sig.append('str')
        elif tag.startswith('var'):
            sig.append(tag)
        elif tag == 'bracket':
            sig.append('bracket')
        else:
            sig.append(tag)  # u8/u16/u32/imm
    return '/'.join(sig)


def main():
    arc = MrgArchive(ARC)
    names = sorted(n for n in arc.names() if n.upper().endswith(('.MES', '.MEC')))
    by_sub = defaultdict(Counter)   # sub -> shape -> count
    sub_total = Counter()
    ex_7c = defaultdict(Counter)
    samples = defaultdict(list)     # sub -> sample (script, off, shape, vals)
    for name in names:
        data = arc.read(name)
        profile, ops = parse_script(data)
        for off, opcode, operand in ops:
            if opcode == 0x7d and isinstance(operand, list) and operand:
                if operand[0][0] in ('u8', 'imm'):
                    sub = operand[0][1] if operand[0][0] == 'u8' else -operand[0][1]
                else:
                    sub = -99
                sub_total[sub] += 1
                shape = shape_of(operand)
                by_sub[sub][shape] += 1
                if len(samples[sub]) < 3:
                    samples[sub].append({
                        'script': name, 'off': hex(off), 'shape': shape,
                        'vals': [(t, v if not isinstance(v, bytes) else v.decode('cp932', 'replace')) for t, v in operand],
                    })
            elif opcode == 0x7d:
                sub_total['no-operand'] += 1
            elif opcode == 0x7c and isinstance(operand, list):
                ex_7c['count'][shape_of(operand)] += 1
    out = {
        'scripts': len(names),
        'sub_total': {'%x' % k if isinstance(k, int) else k: v for k, v in sorted(sub_total.items(), key=lambda kv: -kv[1])},
        'by_sub': {
            ('%x' % k if isinstance(k, int) else k): dict(v.most_common(8))
            for k, v in sorted(by_sub.items(), key=lambda kv: str(kv[0]))
        },
        'op7c_shapes': dict(ex_7c['count'].most_common(5)),
        'samples': {('%x' % k if isinstance(k, int) else k): v for k, v in sorted(samples.items(), key=lambda kv: str(kv[0]))},
    }
    path = Path('/mnt/d/Devin/piaradish/evidence/pia1-smartadv-0001')
    path.mkdir(parents=True, exist_ok=True)
    (path / 'subop-census.json').write_text(json.dumps(out, indent=1, ensure_ascii=False), encoding='utf-8')
    print(json.dumps(out['sub_total'], indent=1))
    print('shapes for top subs:')
    for k, v in sorted(by_sub.items(), key=lambda kv: -sum(kv[1].values()))[:12]:
        print('sub %s: total=%d shapes=%s' % (k if isinstance(k, str) else hex(k), sum(v.values()), dict(v.most_common(4))))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

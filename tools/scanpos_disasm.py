#!/usr/bin/env python3
"""Full disassembly dump of a mes script unit with jump arrows."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from piaradish.mesparse import parse_script, jump_target  # noqa: E402
from piaradish.mrg import MrgArchive  # noqa: E402

GAME = '/mnt/d/Devin/game-sources/extracted/pia-carrot-2'
arch = MrgArchive(str(Path(GAME) / 'MES.MRG'))


def fmt_operand(operand):
    if operand == 0 or operand is None:
        return ''
    if isinstance(operand, bytes):
        try:
            return repr(operand.decode('cp932'))
        except Exception:
            return repr(operand)
    if isinstance(operand, int):
        return hex(operand)
    if isinstance(operand, list):
        parts = []
        for tag, val in operand:
            if isinstance(val, bytes):
                try:
                    val = val.decode('cp932')
                except Exception:
                    pass
            parts.append('%s:%s' % (tag, val))
        return ' '.join(parts)
    return str(operand)


def dump(unit, lo=0, hi=1 << 30):
    key = unit.upper()
    data = arch.read(key)
    profile, ops = parse_script(data)
    by_off = {o[0]: i for i, o in enumerate(ops)}
    # inbound jump map
    inbound = {}
    for off, op, operand in ops:
        if op in (3, 4):
            t = jump_target(off, operand)
            inbound.setdefault(t, []).append(off)
        elif op == 0x28:
            if isinstance(operand, list) and operand:
                t = operand[0][1] + 0x20
                inbound.setdefault(t, []).append(off)
    for i, (off, op, operand) in enumerate(ops):
        if not (lo <= off < hi):
            continue
        mark = ''
        if off in inbound:
            mark = ' <-JUMP-IN from %s' % ','.join('%x' % x for x in inbound[off])
        extra = ''
        if op in (3, 4):
            t = jump_target(off, operand)
            direction = 'FWD' if t > off else 'BACK'
            extra = ' -> %x (%s)' % (t, direction)
        elif op == 0x28 and isinstance(operand, list) and operand:
            extra = ' -> %x (case)' % (operand[0][1] + 0x20)
        print('%05x: op%02x %s%s%s' % (off, op, fmt_operand(operand)[:90], extra, mark))


if __name__ == '__main__':
    unit = sys.argv[1] if len(sys.argv) > 1 else 'PIASELEC.MEC'
    lo = int(sys.argv[2], 16) if len(sys.argv) > 2 else 0
    hi = int(sys.argv[3], 16) if len(sys.argv) > 3 else 1 << 30
    dump(unit, lo, hi)

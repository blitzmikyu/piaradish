"""Corpus parse-validation harness for the pia-mes VM family.

Reproducible evidence for the grammar validation standard: every script in
a game archive parses end-to-end, and every 0x03/0x04 jump target lands on
an instruction boundary (counting 0x12 line-marker positions as boundaries
— the fetch loop skips them, so a jump onto the marker is a jump onto the
instruction it precedes).

Usage::

    python3 -m piaradish.corpuscheck /path/to/p1_scmes.mrg smartadv
    python3 -m piaradish.corpuscheck /path/to/MES.MRG advwin32

Prints a JSON evidence object.  Exit status 0 when every script parses and
every jump target is boundary-valid.
"""
from __future__ import annotations

import json
import struct
import sys

from piaradish.mrg import MrgArchive
from piaradish.mesparse import ParseError, jump_target, parse_script


def validate_corpus(archive_path, ceiling):
    arc = MrgArchive(archive_path)
    names = sorted(n for n in arc.names() if n.upper().endswith(('.MES', '.MEC')))
    result = {
        'archive': archive_path,
        'flavor': arc.flavor,
        'ceiling': '0x%x' % ceiling,
        'scripts': len(names),
        'parsed': 0,
        'parse_failures': [],
        'total_ops': 0,
        'text_ops': 0,
        'jump_ops': 0,
        'jump_targets_on_boundary': 0,
        'jump_targets_on_marker': 0,
        'jump_target_misses': [],
        'opcode_census': {},
    }
    census = result['opcode_census']
    for name in names:
        data = arc.read(name)
        try:
            profile, ops = parse_script(data, ceiling=ceiling)
        except ParseError as failure:
            result['parse_failures'].append({'script': name, 'error': str(failure)})
            continue
        result['parsed'] += 1
        result['total_ops'] += len(ops)
        offsets = set(off for off, opcode, operand in ops)
        # opcode-byte positions: the parser records the scan-start offset,
        # but the fetch loop skips 0x12 line-marker bytes, so the opcode
        # byte of an op may sit up to a few bytes after its recorded
        # offset.  Both positions are valid jump-landing boundaries.
        fsize, hdrsize = struct.unpack('<II', data[0x14:0x1c])
        opcode_positions = set()
        for off in offsets:
            pos = off
            while pos < fsize and data[pos] == 0x12:
                pos += 1
            opcode_positions.add(pos)
        for off, opcode, operand in ops:
            census['0x%02x' % opcode] = census.get('0x%02x' % opcode, 0) + 1
            if opcode == 0x11:
                result['text_ops'] += 1
            if opcode in (3, 4):
                result['jump_ops'] += 1
                tgt = jump_target(off, operand)
                if tgt in offsets:
                    result['jump_targets_on_boundary'] += 1
                elif tgt in opcode_positions:
                    result['jump_targets_on_marker'] += 1
                else:
                    if len(result['jump_target_misses']) < 20:
                        result['jump_target_misses'].append(
                            {'script': name, 'at': '0x%x' % off, 'target': '0x%x' % tgt})
    result['ok'] = (
        result['parsed'] == result['scripts']
        and not result['jump_target_misses']
    )
    return result


def main(argv):
    if len(argv) != 3:
        print(__doc__)
        return 2
    archive_path, profile = argv[1], argv[2]
    ceiling = {'advwin32': 0x7b, 'smartadv': 0x7e}[profile]
    result = validate_corpus(archive_path, ceiling)
    compact = dict(result)
    compact['opcode_census'] = dict(sorted(result['opcode_census'].items()))
    print(json.dumps(compact, indent=1))
    return 0 if result['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main(sys.argv))

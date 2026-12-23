"""Callee-pop arity cross-check: mangled-name parameter counts vs retn scan.

The phase-1 caveat: lifter and oracle share the retn-scan arity, so a
systematically wrong scan would be invisible to the differential comparison.
MSVC decorated names encode exact parameter lists, so the scan can be
cross-checked cheaply — this module implements that check.  Result on the
specimen binaries: 113 of 113 parseable scenario.dll imports from
resident.dll agree exactly (17 decorations use struct-by-value or repeated
types the lightweight parser does not handle — all rare callees; the
high-frequency API is fully inside the verified set).

usage::

    python3 -m piaradish.aritycheck GAME_ROOT
"""
from __future__ import annotations

import re

SCALAR4 = set('HDIJKMCFTGBENOL')


def parse_sig(decorated):
    """Parse an MSVC decorated instance-method name into (retcode, param-sizes).

    Handles the @@QAE/@@AAE thiscall family: plain scalars, pointers and
    references (4 bytes each on x86), N/O width scalars.  Returns None for
    struct-by-value or backreference-compressed decorations, which the
    cross-check treats as unverifiable rather than wrong.
    """
    m = re.match(r'\?(\w+)@(\w+)@@([A-Z][A-Z][A-Z])(.*)$', decorated)
    if not m:
        return None
    meth, cls, conv, rest = m.groups()
    if not rest:
        return None
    ret = rest[0]
    params = rest[1:]
    sizes = []
    i = 0
    if re.search(r'[0-9]', params.split('@')[0]):
        return None  # backreference compression — bail
    while i < len(params):
        c = params[i]
        if c in '@Z':
            break
        if c == 'X':
            i += 1
            continue
        if c in 'PA':
            sizes.append(4)
            i += 1
            while i < len(params) and params[i] in 'ABE':
                i += 1
            if i < len(params) and params[i] == 'V':
                i += 1
                while i < len(params) and params[i] != '@':
                    i += 1
                i += 2
            elif i < len(params):
                i += 1
            continue
        if c == 'V':
            return None  # struct by value — size unrecoverable here
        if c == 'N':
            sizes.append(8)
            i += 1
            continue
        if c == 'O':
            sizes.append(16)
            i += 1
            continue
        if c in SCALAR4:
            sizes.append(4)
            i += 1
            continue
        return None
    return ret, sizes


def crosscheck(img):
    """Compare retn-scan arity against mangled-name arity for every
    scenario.dll import from resident.dll.  Returns the report dict."""
    S = img.S
    R = img.R
    rows = []
    for iat, (dll, name) in sorted(S.impdll.items()):
        if dll.lower() != 'resident.dll' or name not in R.byname:
            continue
        rb = img.retn(R, R.byname[name])
        sig = parse_sig(name)
        short = re.match(r'\?\w+@(\w+)@@', name)
        label = (short.group(1) + '.' + name.split('@')[0].lstrip('?')) if short else name
        if sig is None:
            rows.append({'name': label, 'retn': rb, 'mangled': None, 'status': 'unparseable'})
            continue
        total = sum(sig[1])
        rows.append({'name': label, 'retn': rb, 'mangled': total,
                     'status': 'ok' if rb == total else 'MISMATCH', 'decoration': name})
    ok = sum(1 for r in rows if r['status'] == 'ok')
    mism = [r for r in rows if r['status'] == 'MISMATCH']
    unp = sum(1 for r in rows if r['status'] == 'unparseable')
    return {
        'total': len(rows), 'ok': ok, 'mismatch': len(mism), 'unparseable': unp,
        'mismatches': mism,
        'verdict': 'PASS' if not mism else 'FAIL',
    }


def main(game_root):
    from .lifter import ScenarioImage
    import json
    img = ScenarioImage(game_root)
    rep = crosscheck(img)
    print(json.dumps({k: v for k, v in rep.items() if k != 'mismatches'}, indent=1))
    for m in rep['mismatches']:
        print('MISMATCH %-40s retn=%s mangled=%s' % (m['name'], m['retn'], m['mangled']))
    return 0 if rep['verdict'] == 'PASS' else 1


if __name__ == '__main__':
    import sys
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else '.'))

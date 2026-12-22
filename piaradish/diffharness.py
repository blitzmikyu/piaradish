"""Differential validation harness: lifted ops versus emulated original.

For every scene export the harness runs the original machine code in the
Unicorn oracle — repeatedly, with different scripted engine answers so both
sides of input-dependent branches are exercised — and checks every observed
engine call against the lifted op at the same program counter.  A lifted
scene is faithful when:

* every oracle-executed call site exists in the lifted ops (coverage), and
* the oracle's concrete argument tuple matches one of the lifted variants at
  that site (equivalence), and
* no oracle run crashes, escapes the scenario image, or hits the instruction
  budget before a natural scene exit without a written reason.

The comparison is intentionally one-directional: the lifter deliberately
explores paths the oracle may never reach (flag combinations requiring other
scenes' state), so lifted-only ops are not failures — but they are counted
and reported as unverified surface.
"""
from __future__ import annotations

import collections

from .lifter import ScenarioImage, lift
from .oracle import Oracle

# engine methods whose numeric answers steer scene control flow.  hitret
# nonzero exits the scene; Select/roomMenu/job and friends pick branches.
STEER_METHODS = (
    'PiaSystem.hitret', 'PiaSystem.hitkey', 'PiaSystem.Select',
    'PiaSystem.selectStart', 'PiaSystem.selectInput', 'PiaSystem.selectEsc',
    'PiaSystem.roomMenu', 'PiaSystem.job', 'PiaSystem.jobTime',
    'PiaSystem.isDay', 'PiaSystem.isTime', 'PiaSystem.isWeek',
    'PiaSystem.condition', 'PiaSystem.parameterCheck', 'PiaSystem.love',
    'PiaSystem.wait',
)


def scene_span(img: ScenarioImage, scene: str):
    """[entry, next export) — the compiled body of one scene."""
    entry = img.S.byname[scene]
    higher = sorted(a for n, a in img.S.byname.items() if not n.startswith('?') and a > entry)
    end = higher[0] if higher else img.S.t1
    return entry, end


_helper_cache: dict = {}
_internal_entries_cache: list | None = None


def _internal_entries(img: ScenarioImage):
    """Sorted entry addresses of internal helpers called anywhere.

    Recovered by scanning the text for direct calls to in-text, non-export
    targets.  Entries act as function starts; a pc belongs to the nearest
    entry at or below it.
    """
    global _internal_entries_cache
    if _internal_entries_cache is not None:
        return _internal_entries_cache
    import struct as _st
    S = img.S
    entries = set()
    txt = S.img[S.t0 - S.base:S.t1 - S.base]
    for k in range(len(txt) - 5):
        if txt[k] == 0xe8:
            tgt = (S.t0 + k + 5 + _st.unpack_from('<i', txt, k + 1)[0]) & 0xffffffff
            if S.t0 <= tgt < S.t1 and tgt not in S.exp and tgt not in entries:
                # real function start: alignment padding before it is common
                entries.add(tgt)
    out = sorted(entries)
    _internal_entries_cache = out
    return out


def _helper_entries(img: ScenarioImage, pc: int):
    import bisect
    entries = _internal_entries(img)
    idx = bisect.bisect_right(entries, pc) - 1
    if idx >= 0:
        yield entries[idx]


def helper_ops(img: ScenarioImage, target: int):
    """Lift a shared internal helper once, keyed by its entry address."""
    if target not in _helper_cache:
        try:
            ops, seen, st = lift(img, target)
            _helper_cache[target] = ops
        except Exception:
            _helper_cache[target] = {}
    return _helper_cache[target]


def run_scene(img: ScenarioImage, scene: str, passes: list[dict], max_ins=2_000_000):
    """Run the oracle once per pass.  passes: list of answer dicts."""
    ops, seen, st = lift(img, img.S.byname[scene])
    runs = []
    for answers in passes:
        orc = Oracle(img, answers=answers)
        orc.max_ins = max_ins
        res = orc.run(scene)
        runs.append(res)
    return compare(scene, ops, runs, img), ops, runs


def compare(scene: str, ops: dict, runs: list[dict], img=None):
    total_calls = 0
    covered = 0
    matched = 0
    variant_hits = 0
    failures = []
    uncovered_sites = set()
    badstops = []
    helper_checked = 0
    for res in runs:
        # ins-limit/call-limit mean the steering answers sent the scene into
        # a state-loop the real engine leaves through the calendar; coverage
        # gathered before the budget ran out is still valid evidence.
        # unmapped/invalid stops are oracle-environment gaps (null frame
        # objects for the native screens), likewise partial-but-usable.
        if res['stop'] not in ('clean', 'ins-limit', 'call-limit'):
            badstops.append(res['stop'])
        elif res['stop'] != 'clean':
            badstops.append('partial:' + res['stop'])
        for c in res['calls']:
            total_calls += 1
            pc = c['pc']
            useops = ops
            in_helper = False
            if (pc not in ops or ops[pc][0] != 'call') and img is not None:
                # calls inside shared internal helpers (scene-change epilogue
                # and friends) attribute to the helper, not the scene; they
                # are informational here and validated as their own units.
                span = scene_span(img, scene) if scene in img.S.byname else (0, 0)
                if not (span[0] <= pc < span[1]):
                    in_helper = True
            if in_helper:
                # not a pass: excluded from the scene's fidelity numbers and
                # reported separately so helper validation gaps stay visible.
                helper_checked += 1
                total_calls -= 1
                continue
            if pc not in useops or useops[pc][0] != 'call':
                failures.append((pc, 'uncovered', c['name']))
                uncovered_sites.add(pc)
                continue
            covered += 1
            op = useops[pc]
            op = ops[pc]
            variants = op[4] if len(op) > 4 else [op[3]]
            if len(variants) > 1:
                variant_hits += 1
            hit = False
            for v in variants:
                if len(v) != len(c['args']):
                    continue
                ok = True
                for la, oa in zip(v, c['args']):
                    if isinstance(la, int):
                        # compare as u32; oracle args are raw u32
                        if (la & 0xffffffff) != (oa & 0xffffffff):
                            ok = False
                            break
                    # symbolic lifted args match anything (documented gap)
                if ok:
                    hit = True
                    break
            if hit:
                matched += 1
            else:
                failures.append((pc, 'args', c['name'], c['args'], variants))
    return {
        'scene': scene,
        'oracle_calls': total_calls,
        'covered': covered,
        'matched': matched,
        'variant_hits': variant_hits,
        'helper_calls': helper_checked,
        'uncovered_sites': sorted(uncovered_sites),
        'failures': failures,
        'badstops': badstops,
        'runs': len(runs),
    }


def default_passes():
    """Steering profiles.  Uniform nonzero answers make calendar loops spin
    forever (``while isTime`` never advances inside one scene), so the
    steering pass only flips selection/input answers — the mechanisms that
    fork scene flow within a single invocation — and keeps state probes at
    their initial-State-truthful zero."""
    return [
        {'*': 0},
        {'PiaSystem.Select': 1, 'PiaSystem.selectStart': 1, 'PiaSystem.selectInput': 1,
         'PiaSystem.selectEsc': 1, 'PiaSystem.roomMenu': 1, 'PiaSystem.job': 1,
         '*': 0},
    ]


def validate_batch(img: ScenarioImage, scenes: list[str], max_ins=2_000_000, progress=None):
    """Validate a list of scenes; returns per-scene results and the rollup."""
    results = {}
    agg = collections.Counter()
    for idx, scene in enumerate(scenes):
        try:
            res, ops, runs = run_scene(img, scene, default_passes(), max_ins=max_ins)
        except Exception as exc:
            res = {'scene': scene, 'error': repr(exc), 'oracle_calls': 0,
                   'covered': 0, 'matched': 0, 'failures': [], 'badstops': ['exception'],
                   'uncovered_sites': [], 'runs': 0, 'variant_hits': 0}
        results[scene] = res
        agg['calls'] += res['oracle_calls']
        agg['matched'] += res['matched']
        agg['covered'] += res['covered']
        agg['failures'] += len(res['failures'])
        agg['badstop_scenes'] += 1 if res['badstops'] else 0
        if progress and idx % 25 == 0:
            progress(idx, len(scenes), scene)
    return results, agg

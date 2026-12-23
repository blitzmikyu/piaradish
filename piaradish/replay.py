"""Differential replay validation: executor vs oracle, batch harness.

The phase-2 correctness reference is the phase-1 differential evidence: the
oracle is the behaviourally-probed original.  For every scene, this harness
runs both the oracle (original machine code, stubbed engine) and the headless
executor (lifted semantics, implemented engine core) under the same steering
answers, then compares the emitted engine-call sequences.

Comparison levels, matching how the evidence is consumed:

* ``content`` — the player-visible stream: message/name/hitret/choice calls
  in order with arguments.  This is what the headless runtime exists to
  reproduce; a mismatch here is a fidelity defect.
* ``full`` — every engine call except the housekeeping trio
  (ctx.update/strs.at/str.assign) and CRT noise, class prefixes squashed
  (PiaSystem.X vs FCProjectAdvSystem.X is the same semantic call reached
  through different plumbing — the oracle intercepts the import, the
  executor the vtable).

A scene validates when its content similarity is 1.0.  Full-sequence
similarity below 1.0 with content at 1.0 is presentation-plumbing noise
and reported, not failed.
"""
from __future__ import annotations

import difflib

from .enginecore import EngineCore
from .backends.scenedll import ScenedllBackend
from .oracle import Oracle

DROP = {'ctx.update', 'strs.at', 'str.assign', 'ints.at'}
CONTENT = frozenset({
    'PiaSystem.message', 'PiaSystem.hitret', 'PiaSystem.name',
    'PiaSystem.addSelectMess', 'PiaSystem.selectStart', 'PiaSystem.selectStartWho',
    'message', 'hitret', 'name', 'addSelectMess', 'selectStart', 'selectStartWho',
})


def _oracle_seq(img, scene, answers):
    orc = Oracle(img, answers=answers)
    # semantic query answers agree with scripted-zero at zero state but are
    # the truthful oracle behaviour for state probes generally — enabled
    # unconditionally so the comparison never rewards a wrong-zero oracle.
    orc.semantic_queries = True
    res = orc.run(scene)
    seq = []
    for c in res['calls']:
        nm = c['name']
        if nm in DROP or nm.startswith('crt:'):
            continue
        args = tuple(str(x) for x in (c['text'] or c['args']))
        seq.append((nm, args))
    return seq, res['stop']


def _exec_seq(img, scene, answers):
    core = EngineCore()
    core.answers.update(answers)
    # executor driven through the backend interface: the abstraction is the
    # validated path, not a bypass (see docs/pia-carrot-engine-plan.md the
    # unified-architecture reframe — the abstraction must not be pia3-shaped
    # in disguise, and the proof starts with pia3 itself running through it)
    backend = ScenedllBackend(img, core)
    meta = backend.run_unit(scene)
    seq = []
    for t in core.trace:
        nm = t['name']
        if nm in DROP or nm.startswith('native:'):
            continue
        args = tuple(str(x) for x in t['args'])
        seq.append((nm, args))
    return seq, meta


def squash(seq):
    return [nm.split('.')[-1] + str(args) for nm, args in seq]


def compare_scene(img, scene, answers=None):
    """One scene, both sides.  Returns the comparison record."""
    answers = answers or {'*': 0}
    oseq, ostop = _oracle_seq(img, scene, answers)
    eseq, meta = _exec_seq(img, scene, answers)

    oc = [x for x in oseq if x[0] in CONTENT or x[0].split('.')[-1] in CONTENT]
    ec = [x for x in eseq if x[0] in CONTENT or x[0].split('.')[-1] in CONTENT]

    content_sim = difflib.SequenceMatcher(
        a=[str(x) for x in oc], b=[str(x) for x in ec], autojunk=False).ratio() if (oc or ec) else 1.0
    full_sim = difflib.SequenceMatcher(
        a=squash(oseq), b=squash(eseq), autojunk=False).ratio() if (oseq or eseq) else 1.0

    # first divergence detail for debugging
    divergence = None
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(
            a=[str(x) for x in oc], b=[str(x) for x in ec], autojunk=False).get_opcodes():
        if tag != 'equal':
            divergence = {
                'tag': tag,
                'oracle': [str(x)[:140] for x in oc[i1:i1 + 2]],
                'exec': [str(x)[:140] for x in ec[j1:j1 + 2]],
                'at': (i1, j1),
            }
            break

    # oracle-death classification: when the oracle dies inside a native
    # screen (unmapped vtable fetch — the documented oracle-environment
    # gap), the executor's continuation past the stop is NOT a fidelity
    # failure.  The meaningful comparison is whether the oracle's lived
    # prefix matches the executor's corresponding prefix exactly, plus
    # whether the divergence point is the screen entry itself.
    oracle_died_in_screen = isinstance(ostop, str) and ostop.startswith('unmapped')
    prefix_exact = False
    if oracle_died_in_screen and not content_sim == 1.0:
        # does the oracle content sequence form an exact prefix of the exec's?
        if len(oc) <= len(ec):
            prefix_exact = all(str(a) == str(b) for a, b in zip(oc, ec))
    faithful = (content_sim == 1.0 and len(oc) == len(ec)) or prefix_exact

    return {
        'scene': scene,
        'oracle_calls': len(oseq),
        'exec_calls': len(eseq),
        'oracle_stop': ostop,
        'exec_exit': meta['exit'],
        'exec_ins': meta['ins'],
        'content_rows_oracle': len(oc),
        'content_rows_exec': len(ec),
        'content_similarity': round(content_sim, 5),
        'full_similarity': round(full_sim, 5),
        'content_exact': content_sim == 1.0 and len(oc) == len(ec),
        'oracle_screen_death': bool(oracle_died_in_screen),
        'prefix_exact': prefix_exact,
        'faithful': faithful,
        'divergence': divergence,
    }


def validate_replay(img, scenes, answers=None, progress=None):
    """Batch driver.  Returns (per_scene, aggregate)."""
    results = {}
    agg = {
        'scenes': 0, 'content_exact': 0, 'content_ge99': 0, 'faithful': 0,
        'oracle_screen_deaths': 0,
        'sum_content_sim': 0.0, 'sum_full_sim': 0.0,
        'oracle_total_calls': 0, 'exec_total_calls': 0,
    }
    for i, scene in enumerate(scenes):
        try:
            rec = compare_scene(img, scene, answers)
        except Exception as exc:
            rec = {'scene': scene, 'error': repr(exc), 'content_similarity': 0.0,
                   'full_similarity': 0.0, 'content_exact': False, 'faithful': False}
        results[scene] = rec
        agg['scenes'] += 1
        agg['content_exact'] += 1 if rec.get('content_exact') else 0
        agg['faithful'] += 1 if rec.get('faithful') else 0
        agg['oracle_screen_deaths'] += 1 if rec.get('oracle_screen_death') else 0
        agg['content_ge99'] += 1 if rec.get('content_similarity', 0) >= 0.99 else 0
        agg['sum_content_sim'] += rec.get('content_similarity', 0)
        agg['sum_full_sim'] += rec.get('full_similarity', 0)
        agg['oracle_total_calls'] += rec.get('oracle_calls', 0)
        agg['exec_total_calls'] += rec.get('exec_calls', 0)
        if progress and i % 25 == 0:
            progress(i, len(scenes), scene)
    if agg['scenes']:
        agg['mean_content_sim'] = round(agg['sum_content_sim'] / agg['scenes'], 5)
        agg['mean_full_sim'] = round(agg['sum_full_sim'] / agg['scenes'], 5)
    return results, agg

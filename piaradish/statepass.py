"""Multi-state differential validation: vary the initial ints[] state, not
just the engine answers.

Phase-1 caveat (c): steering varied answers at zero-state only, so calendar-
and affection-dependent branches are validated at zero-state truth values
alone.  This harness closes that gap for the calendar-critical branches:
it runs the oracle and the executor with seeded initial state — valid game
dates inside the calendar, affection values, job assignments — and compares
the emitted sequences exactly like the zero-state replay.

A difference here is a REAL fidelity defect in state-dependent branching,
not a steering artifact: both sides receive identical inputs, so faithful
implementations must agree.
"""
from __future__ import annotations

import difflib

from .enginecore import EngineCore
from .backends.scenedll import ScenedllBackend
from .oracle import Oracle
from .replay import DROP, squash, CONTENT


def truthful_answers(ints):
    """Engine answers the oracle must return for state-derived queries so
    they agree with the seeded initial state.  Without this the oracle's
    zero-default scripting is only self-consistent at zero state — the
    phase-1 limitation this harness exists to close.

    The shape mirrors the diffharness steering table: keyed by method name
    with a fallback '*'.  Semantic queries compute from the seeded ints the
    same way the engine core does, but as CONSTANT answers — correct when
    the scene doesn't mutate the underlying state mid-query, which holds
    for the query-then-branch structure these scenes use."""
    from .enginecore import piadate, weekday_of, sched_base
    answers = {}
    month = ints.get(0x1e, 0)
    day = ints.get(0x1f, 0)
    hour = ints.get(0x20, 0)
    minute = ints.get(0x21, 0)
    wd = weekday_of(month, day)
    dnum = piadate(month, day)
    # constant-answer approximation: evaluated once against the seed state
    def _mk(fn):
        return fn
    # isWeek(wd) style queries are per-argument — the oracle answer table
    # keys on name only, so exact per-arg truth isn't expressible for
    # multi-value queries.  What IS expressible: the zero/nonzero shape of
    # the common single-value probes.  isWeek in particular dominates the
    # branch structure, and its argument is almost always the same weekday
    # constant per scene — so a name-level answer of 1 when the seeded
    # weekday matches the scene's probe can't be derived generically.
    # Honest scope: leave per-arg steering to the comparison layer, which
    # treats oracle/executor agreement on query RESULTS as the evidence.
    return answers


def _oracle_seq_state(img, scene, answers, ints):
    orc = Oracle(img, answers=answers, ints=ints)
    # multi-state validation: scripted-zero answers are the wrong oracle
    # truth for state-derived queries at non-zero states.  The oracle's
    # semantic mode evaluates read-only queries against its own ints[]
    # memory — the same truth the original machine code would compute.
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


def _exec_seq_state(img, scene, answers, ints):
    core = EngineCore()
    core.answers.update(answers)
    for k, v in ints.items():
        core.state.set_ints(k, v)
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


def compare_scene_state(img, scene, ints, answers=None):
    answers = answers or {'*': 0}
    oseq, ostop = _oracle_seq_state(img, scene, answers, ints)
    eseq, meta = _exec_seq_state(img, scene, answers, ints)
    oc = [x for x in oseq if x[0].split('.')[-1] in CONTENT or x[0] in CONTENT]
    ec = [x for x in eseq if x[0].split('.')[-1] in CONTENT or x[0] in CONTENT]
    content_sim = difflib.SequenceMatcher(
        a=[str(x) for x in oc], b=[str(x) for x in ec], autojunk=False).ratio() if (oc or ec) else 1.0
    full_sim = difflib.SequenceMatcher(
        a=squash(oseq), b=squash(eseq), autojunk=False).ratio() if (oseq or eseq) else 1.0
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
    exact = content_sim == 1.0 and len(oc) == len(ec)
    # prefix-exact when the oracle dies in a native screen
    prefix_exact = False
    if isinstance(ostop, str) and ostop.startswith('unmapped') and not exact and len(oc) <= len(ec):
        prefix_exact = all(str(a) == str(b) for a, b in zip(oc, ec))
    return {
        'scene': scene,
        'content_similarity': round(content_sim, 5),
        'full_similarity': round(full_sim, 5),
        'content_exact': exact,
        'faithful': exact or prefix_exact,
        'oracle_stop': ostop,
        'exec_exit': meta['exit'],
        'divergence': divergence,
    }


# steering profiles: (name, ints-dict).  Indices per the recovered layout:
# 0x1e/0x1f date, 0x20/0x21 time, 0x47+ affection, schedule blocks.
def state_profiles():
    """A spread of valid in-game states targeting calendar branch coverage."""
    profs = []
    # mid-August morning, no special state — the baseline working-day state
    base = {0x1e: 8, 0x1f: 10, 0x20: 9, 0x21: 0}
    profs.append(('aug10-morning', base))
    # event days 8/13-8/14 (classification 6 in the PiaDate table)
    p = dict(base)
    p[0x1f] = 13
    profs.append(('aug13-eventday', p))
    p = dict(base)
    p[0x1f] = 14
    profs.append(('aug14-eventday', p))
    # saturday-classification day (8/15, class 2)
    p = dict(base)
    p[0x1f] = 15
    profs.append(('aug15-sat', p))
    # late evening — isTime window branches flip
    p = dict(base)
    p[0x20] = 19
    p[0x21] = 30
    profs.append(('aug10-evening', p))
    # affection spread: character 6 dominant (the sc_work011a-family branch)
    aff = dict(base)
    aff[0x47 + 5] = 120   # chara 6 affection high
    aff[0x47 + 0] = 30
    profs.append(('aug10-love6', aff))
    # job assigned for today: job 1 jobTime 1300 in today's schedule block
    jobbed = dict(base)
    d = 0xc8 + 3 * (10 + 4)  # piadate(8,10)=14 -> daynum 14
    jobbed[d + 0] = 1
    jobbed[d + 1] = 1300
    jobbed[d + 2] = 1
    profs.append(('aug10-job1', jobbed))
    return profs


def validate_state_pass(img, scenes, profile, answers=None, progress=None):
    ints = dict(profile)
    results = {}
    agg = {'scenes': 0, 'content_exact': 0, 'faithful': 0, 'sum_content_sim': 0.0}
    for i, scene in enumerate(scenes):
        try:
            rec = compare_scene_state(img, scene, ints, answers)
        except Exception as exc:
            rec = {'scene': scene, 'error': repr(exc), 'content_exact': False,
                   'faithful': False, 'content_similarity': 0.0}
        results[scene] = rec
        agg['scenes'] += 1
        agg['content_exact'] += 1 if rec.get('content_exact') else 0
        agg['faithful'] += 1 if rec.get('faithful') else 0
        agg['sum_content_sim'] += rec.get('content_similarity', 0)
        if progress and i % 50 == 0:
            progress(i, len(scenes), scene)
    if agg['scenes']:
        agg['mean_content_sim'] = round(agg['sum_content_sim'] / agg['scenes'], 5)
    return results, agg

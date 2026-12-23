"""Headless gameplay driver: the phase-2 deliverable's user-facing piece.

Runs the game from a scene entry point through the scene chain, emitting
the player-visible message stream as a transcript.  This is what 'headless
execution' means concretely: the story a player would read, in order, with
the calendar advancing exactly as the original engine drives it.

usage::

    python3 -m piaradish.headless GAME_ROOT [--start sc_open01] [--max-scenes 200]
        [--room-action N] [--transcript OUT.jsonl]

The native-screen policy is documented in runtime/piaradish/README.md:
interactive screens are answer-driven, with the default policy picking the
day-progression action (rest) so an unattended run crosses in-game days.
"""
from __future__ import annotations

import json
import sys

from .enginecore import EngineCore
from .interp import Executor, HostDriver
from .lifter import ScenarioImage


def run_headless(img, start='sc_open01', max_scenes=200, answers=None):
    core = EngineCore()
    if answers:
        core.answers.update(answers)
    driver = HostDriver(img, core)
    driver.max_scenes = max_scenes
    chain = driver.run(start)
    return core, chain


def transcript_rows(core):
    """The player-visible stream as structured rows: speaker, text, voice,
    choice captions, day/time context at emission."""
    rows = []
    speaker = ''
    voice = ''
    day = time = None
    st = core.state
    # replay the trace: messages/names/choices in order.  The trace records
    # execution order, so this is exactly the player's reading order.
    pending = []
    for t in core.trace:
        nm = t['name']
        if nm == 'PiaSystem.name':
            speaker = t['args'][0] if t['args'] and isinstance(t['args'][0], str) else speaker
            voice = t['args'][1] if len(t['args']) > 1 and isinstance(t['args'][1], str) else ''
        elif nm == 'PiaSystem.message':
            text = t['args'][0]
            pending.append(text)
        elif nm == 'PiaSystem.hitret':
            if pending:
                rows.append({
                    'kind': 'page',
                    'speaker': speaker,
                    'voice': voice,
                    'lines': list(pending),
                    'hitret': t['args'][0] if t['args'] else 0,
                })
                pending = []
        elif nm == 'PiaSystem.addSelectMess':
            rows.append({'kind': 'choice-option', 'text': t['args'][0]})
        elif nm in ('PiaSystem.selectStart', 'PiaSystem.selectStartWho'):
            rows.append({'kind': 'choice', 'selected': t.get('ret')})
        elif nm == 'scene-change':
            rows.append({'kind': 'scene-change', 'scene': t['args'][0]})
    return rows


def main(argv):
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument('game_root')
    ap.add_argument('--start', default='sc_open01')
    ap.add_argument('--max-scenes', type=int, default=200)
    ap.add_argument('--room-action', type=int, default=None)
    ap.add_argument('--transcript', default=None)
    args = ap.parse_args(argv)

    img = ScenarioImage(args.game_root)
    answers = {}
    if args.room_action is not None:
        answers['roomAction'] = args.room_action
    core, chain = run_headless(img, args.start, args.max_scenes, answers)
    rows = transcript_rows(core)
    summary = {
        'scenes_executed': len(chain),
        'chain': [{'scene': c.get('scene'), 'exit': c.get('exit'),
                   'day': c.get('day'), 'time': c.get('time')} for c in chain],
        'final_date': [core.state.ints[0x1e], core.state.ints[0x1f]],
        'final_time': [core.state.ints[0x20], core.state.ints[0x21]],
        'money': core.state.ints[0x28],
        'transcript_rows': len(rows),
        'pages': sum(1 for r in rows if r['kind'] == 'page'),
        'engine_calls': len(core.trace),
    }
    if args.transcript:
        with open(args.transcript, 'w', encoding='utf-8', newline='\n') as fp:
            for r in rows:
                fp.write(json.dumps(r, ensure_ascii=False) + '\n')
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))

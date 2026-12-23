"""ADV scene playback validation harness - the phase-3 evidence producer.

Drives a scene chain through the backend-agnostic ChainHost, feeds the core's
emission surface into the Presenter, and renders frames at semantic beats:
every hitret page, layer change and transition.  Output is a directory of
numbered PNG captures plus a playback manifest - the visual validation
evidence for the phase.

usage::

    python3 -m piaradish.advplay GAME_ROOT --start sc_open01 --max-scenes 6 \
        --out OUTDIR [--pages 40]

The harness is deterministic (steering answers fixed at zero, matching the
headless validation baseline) and the rendered frame sequence is keyed to
the exact hitret ordering the phase-2 transcript validation proved - the
transcript is the ordering reference, this harness makes it visible.
"""
from __future__ import annotations

import json
import os
import sys

from .enginecore import EngineCore
from .host import ChainHost
from .backends.scenedll import ScenedllBackend
from .lifter import ScenarioImage
from .mcg import AssetResolver
from .presenter import Presenter


class CaptureSink:
    """Receives presenter frames and writes numbered PNGs + manifest rows."""

    def __init__(self, outdir):
        self.outdir = outdir
        os.makedirs(outdir, exist_ok=True)
        self.rows = []
        self.n = 0

    def capture(self, frame, label, meta):
        fn = 'cap%03d.png' % self.n
        frame.save_png(os.path.join(self.outdir, fn))
        self.rows.append({'n': self.n, 'file': fn, 'label': label, **meta})
        self.n += 1

    def finish(self):
        with open(os.path.join(self.outdir, 'manifest.json'), 'w') as fp:
            json.dump(self.rows, fp, ensure_ascii=False, indent=1)


def run_capture(img, game_root, start='sc_open01', max_scenes=6, max_pages=40,
                outdir='adv-captures', answers=None):
    core = EngineCore()
    if answers:
        core.answers.update(answers)
    ar = AssetResolver(game_root)
    pres = Presenter(ar, game_root)
    sink = CaptureSink(outdir)

    backend = ScenedllBackend(img, core)

    # drive the chain manually so we can interleave rendering with execution:
    # the backend/core emits the full trace per unit; the presenter consumes
    # events as they are appended.  simplest correct shape: feed events after
    # each unit completes, keyed on trace length.
    fed = [0]

    def feed_new():
        new = core.trace[fed[0]:]
        fed[0] = len(core.trace)
        for t in new:
            pres.feed(t['name'], t['args'])
            nm = t['name'].split('.')[-1]
            if nm in ('graphicDraw', 'graphicDrawEffect', 'maskDrawCG'):
                frames = pres.render_transition_frames(5)
                for i, (tt, fr) in enumerate(frames):
                    if i in (0, len(frames) // 2, len(frames) - 1):
                        sink.capture(fr, 'transition', {
                            'effect': pres_audio_safe(t['args'][0]),
                            't': round(tt, 2)})
            elif nm == 'hitret':
                # hitret fires AFTER the page's messages; the feed has just
                # moved them to the backlog, so the page to render is the
                # backlog's newest entry.
                if pres.backlog:
                    page = pres.backlog[-1]
                    # render with the page's lines visible: temporarily set text
                    keep = pres.text
                    pres.text = page['lines']
                    sp = page['speaker']
                    keepsp = pres.speaker
                    pres.speaker = sp
                    fr = pres.render_current()
                    sink.capture(fr, 'page', {
                        'speaker': sp,
                        'lines': list(page['lines']),
                        'voice': page.get('voice') or pres.voice})
                    pres.text = keep
                    pres.speaker = keepsp
            elif nm in ('Background', 'Event'):
                fr = pres.render_current()
                sink.capture(fr, 'layer-' + nm.lower(), {'asset': t['args'][0] if t['args'] else None})
            if sink.n >= max_pages:
                return False
        return True

    def pres_audio_safe(x):
        return x

    unit = start
    count = 0
    while unit and count < max_scenes and sink.n < max_pages:
        core.state.next_scene = None
        try:
            backend.run_unit(unit)
        except Exception as e:
            sink.rows.append({'error': repr(e), 'unit': unit})
            break
        count += 1
        if not feed_new():
            break
        # frame boundary, mirroring ChainHost: apply deferred time, follow the
        # scene-change mailbox.
        if core.state.pending_time:
            core.state.ints[0x20], core.state.ints[0x21] = core.state.pending_time
            core.state.pending_time = None
        nxt = core.state.next_scene
        if not nxt or nxt == unit:
            break
        unit = nxt

    feed_new()
    # final state capture
    fr = pres.render_current()
    sink.capture(fr, 'final', {'scenes': count})
    sink.finish()

    summary = {
        'scenes_executed': count,
        'captures': sink.n,
        'audio_events': len(pres.audio_log),
        'backlog_pages': len(pres.backlog),
        'music_ops': [a for a in pres.audio_log if a['op'] == 'playMusic'][:6],
    }
    with open(os.path.join(outdir, 'summary.json'), 'w') as fp:
        json.dump(summary, fp, ensure_ascii=False, indent=1)
    return summary


def main(argv):
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument('game_root')
    ap.add_argument('--start', default='sc_open01')
    ap.add_argument('--max-scenes', type=int, default=6)
    ap.add_argument('--pages', type=int, default=40)
    ap.add_argument('--out', default='adv-captures')
    args = ap.parse_args(argv)
    img = ScenarioImage(args.game_root)
    summary = run_capture(img, args.game_root, args.start, args.max_scenes,
                          args.pages, args.out)
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))

#!/usr/bin/env python3
"""The mesvm visual slice harness: headless execution rendering real scene
frames — the pia1/pia2 C5-equivalent evidence producer.

usage::

    python3 tools/piaradish_mes_visual.py capture GAME_ROOT OUTDIR [--start UNIT]
        [--max-scenes N] [--captures N]

Executes the boot chain under the mesvm backend with menu steering, feeds
the recorded presentation event stream through the generation's visual
interpreter (piaradish/mesvisual.py) with live VM-state resolution, and
renders PNG captures at semantic beats: background changes, sprite-layer
changes, transition ops, unit boundaries.  Writes a structured report
(JSON) plus sha256 hashes of every capture — the evidence bundle shape of
the comic99-visual-0001 lane.

Text geometry: the harness composites a structural text window (same
scaffolding as the pia3 lane — documented deviation from the original
decorated frame art) so captures show scene + text layout honestly.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from piaradish.backends.mesvm import open_backend  # noqa: E402
from piaradish.host import ChainHost  # noqa: E402
from piaradish.mrgassets import MrgAssetResolver  # noqa: E402
from piaradish.mesvisual import (MesCompositor, Pia1VisualInterpreter,  # noqa: E402
                                 Pia2VisualInterpreter)
from piaradish.render import TextWindow  # noqa: E402


def run_capture(game_root, outdir, start=None, max_scenes=4, max_captures=24,
                pack_path=None, player_name='Player'):
    root = Path(game_root)
    out = Path(outdir)
    out.mkdir(parents=True, exist_ok=True)
    t0 = time.time()

    # the translation-pack seam: a loaded pack rides the backend (display
    # line emission keys + choice substitution) and the text pipeline
    # below (resolver render policy).  None = the untranslated baseline.
    pack = None
    if pack_path:
        from piaradish.pack import TranslationPack
        pack = TranslationPack.load(pack_path)
    backend = open_backend(str(root))
    if pack is not None:
        backend.pack = pack
    profile = backend.profile or ('smartadv' if (root / 'dat' / 'p1_scmes.mrg').exists() else 'advwin32')
    resolver = MrgAssetResolver.for_game(str(root), 'smartadv' if profile == 'smartadv' else 'advwin32')
    comp = MesCompositor(resolver, key_mode='index0' if profile == 'smartadv' else 'green')

    vm = backend.vm

    def resolve(kind, idx):
        if kind == 'str':
            return vm.strs[idx] if 0 <= idx < len(vm.strs) else ''
        if kind == 'int':
            if 0 <= idx < len(vm.ints):
                return vm.ints[idx]
            if 0 <= idx < len(vm.flags):
                return vm.flags[idx]
            return 0
        return 0

    if profile == 'smartadv':
        interp = Pia1VisualInterpreter(comp, resolve)
    else:
        interp = Pia2VisualInterpreter(comp, resolve)

    # the startup module bindings: scene scripts invoke the presentation
    # modules through bare-u8 verb ids bound in STARTUP.MES.  The visual
    # harness seeds those bindings directly — the title-menu flow that
    # binds them at runtime is a system-menu lane concern, not the scene
    # rendering path (documented in the evidence README).
    if profile != 'smartadv':
        backend.modules.update({
            37: 'save.Mec', 12: 'PiaMusic.mec', 11: 'PiaMes.mec', 5: 'PiaBg.mec',
            8: 'PiaEvent.mec', 9: 'PiaBU.mec', 6: 'draw.mec', 7: 'hitret.mec',
            10: 'PiaSelec.mec', 13: 'PiaMenu.mec', 14: 'PiaParam.mec',
            60: 'chip.Mec', 39: 'worksub.Mec', 18: 'callfile.Mec',
            19: 'itemfile.Mec', 17: 'datafile.Mec',
        })

    host = ChainHost(backend)
    host.max_scenes = max_scenes
    start_unit = start or backend.entry_unit()

    # drive the chain scene-by-scene so the interpreter can consume each
    # unit's events incrementally with correct live state
    chain = []
    captures = []
    cap_index = 0
    scene_sig = [None, None]  # (background, sprite-signature) change detection
    textwin = TextWindow()
    speaker = ''
    lines = []

    def scene_signature():
        sp = tuple(sorted((s.slot, s.name) for s in interp.scene.sprites.values()))
        return (interp.scene.background, sp)

    def capture(reason):
        nonlocal cap_index
        if cap_index >= max_captures:
            return
        fr = interp.render()
        textwin.render_into(fr, speaker, lines[-3:] if lines else [])
        name = 'capture-%02d-%s.png' % (cap_index, reason)
        path = out / name
        fr.save_png(str(path))
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        captures.append({'file': name, 'reason': reason,
                         'background': interp.scene.background,
                         'sprites': sorted(s.name for s in interp.scene.sprites.values()),
                         'sha256': digest})
        cap_index += 1

    # the text-resolution pipeline: pack substitution already happened at
    # emission time inside the backend (the emission IS the pack text when
    # keyed) — the resolver here applies the DISPLAY policy ({name}
    # interpolation, PUA glyph rendering).  The resolver is the
    # presentation-owned seam; the harness never peeks at backend internals.
    resolver = None
    if pack is not None:
        resolver = pack.resolver(player_name=player_name)
    textlog = []
    voicelog = []

    def display_text(text):
        return resolver.render_text(text) if resolver is not None else text

    trace_cursor = 0
    current_unit = start_unit
    units_run = 0
    visual_events = 0
    while current_unit and units_run < max_scenes:
        backend.core.state.next_scene = None
        meta = backend.run_unit(current_unit)
        meta['day'] = (backend.core.state.ints[0x1e], backend.core.state.ints[0x1f])
        chain.append({'scene': current_unit, 'exit': meta['exit'], 'ins': meta['ins']})
        units_run += 1
        # consume the events this unit appended
        new_events = backend.core.trace[trace_cursor:]
        trace_cursor = len(backend.core.trace)
        for rec in new_events:
            n = rec['name']
            if n == 'PiaSystem.name':
                if rec['args'] and isinstance(rec['args'][0], str):
                    speaker = display_text(rec['args'][0])
                continue
            if n == 'PiaSystem.message':
                if rec['args'] and isinstance(rec['args'][0], str):
                    shown = display_text(rec['args'][0])
                    lines.append(shown)
                    # the pack voice-overlay seam: a voice-carrying pack
                    # binds clip playback to the line emission key.  The
                    # harness records the directive as evidence (the visual
                    # lane is headless — no audio device); interactive
                    # playback belongs to the player's PackVoiceSink.
                    voice_clip = None
                    if pack is not None:
                        vent = pack.voice_entry((rec.get('ret') or {}).get('key'))
                        if vent is not None:
                            voice_clip = vent.get('clip')
                            voicelog.append({'key': (rec.get('ret') or {}).get('key'),
                                             'clip': voice_clip,
                                             'vidx': vent.get('vidx'),
                                             'dur': vent.get('dur')})
                    textlog.append({'key': (rec.get('ret') or {}).get('key'),
                                    'text': shown,
                                    'voice': voice_clip,
                                    'substituted': bool(pack is not None and
                                                        (rec.get('ret') or {}).get('key') in (pack.lines if pack else {}))})
                    if len(lines) > 3:
                        lines = lines[-3:]
                continue
            before = scene_signature()
            interp.feed(n, rec['args'], ret=rec.get('ret'))
            after = scene_signature()
            if n.startswith('mesvm.'):
                visual_events += 1
            if before != after and (before[0] != after[0] or before[1] != after[1]):
                if after[0] is not None or after[1]:
                    capture('scene')
        # unit boundary capture when the scene drew anything
        if interp.scene.background or interp.scene.sprites:
            capture('unit')
        current_unit = backend.core.state.next_scene
        if current_unit and not backend.has_unit(current_unit.upper()):
            chain.append({'scene': current_unit, 'error': 'missing-unit'})
            break

    # final frame capture
    if cap_index == 0:
        capture('final')

    report = {
        'game_root': str(root),
        'profile': profile,
        'start': start_unit,
        'pack': str(pack_path) if pack_path else None,
        'player_name': player_name,
        'chain': chain,
        'visual_events': visual_events,
        'captures': captures,
        'capture_count': len(captures),
        'transitions': interp.transition_log[:20],
        'text_log': textlog,
        'voice_log': voicelog,
        'voiced_lines': len(voicelog),
        'substituted_lines': sum(1 for t in textlog if t['substituted']),
        'elapsed_sec': round(time.time() - t0, 2),
    }
    with open(out / 'mes-visual-report.json', 'w', encoding='utf-8') as f:
        json.dump(report, f, indent=1, ensure_ascii=False)
    print(json.dumps({'chain': [c.get('scene') for c in chain],
                      'captures': len(captures),
                      'visual_events': visual_events}, indent=1))
    return report


def run_protocol_proof(game_root, outdir):
    """The mechanism proof captures: drive the generation's documented
    display protocol directly through the interpreter — the same op
    sequences the boot scenes emit — and render the composited frames.
    These are the pipeline-validation captures: real game assets composed
    exactly as the script protocol specifies, proving the decode +
    interpret + composite chain end-to-end independent of execution-depth
    coverage (the zero-state branching caveat documented in the README).
    """
    root = Path(game_root)
    out = Path(outdir)
    out.mkdir(parents=True, exist_ok=True)
    profile = 'smartadv' if (root / 'dat' / 'p1_scmes.mrg').exists() else 'advwin32'
    resolver = MrgAssetResolver.for_game(str(root), profile)
    comp = MesCompositor(resolver, key_mode='index0' if profile == 'smartadv' else 'green')
    import hashlib
    import json as _json
    captures = []

    def save(fr, name, meta):
        path = out / name
        fr.save_png(str(path))
        captures.append({'file': name, 'sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
                         **meta})

    if profile == 'smartadv':
        interp = Pia1VisualInterpreter(comp, resolve=lambda kind, idx: 'Back06.MCG' if (kind == 'str' and idx == 9) else 0)
        # the AM001 boot protocol: strs[9]='Back06'+'.MCG'; op2f 24 — the
        # background display sequence, then the Chr22x plate bind
        interp.feed('mesvm.scriptswap', [('u8', 24)], ret='Back06.MCG')
        save(interp.render(), 'protocol-pia1-background.png',
             {'scene': 'Back06.MCG', 'sprites': []})
        interp.feed('mesvm.system-misc', [('u8', 255), ('str', 'Gpc\\Chr22x.Gpc')])
        save(interp.render(), 'protocol-pia1-character.png',
             {'scene': interp.scene.background,
              'sprites': sorted(s.name for s in interp.scene.sprites.values())})
    else:
        interp = Pia2VisualInterpreter(comp)
        # the PiaBg+PiaBU protocol as evidenced in the module disassembly:
        # surface select + load for the scene plate, then the bust plate
        interp.feed('mesvm.presentation-4f', [('u8', 67)])
        interp.feed('mesvm.presentation-46', [('str', 'P2BK00.mcg'), ('u8', 0), ('u8', 67)])
        save(interp.render(), 'protocol-pia2-background.png',
             {'scene': interp.scene.background, 'sprites': []})
        interp.feed('mesvm.presentation-46', [('str', 'P2C021A.mcg'), ('u8', 0), ('u8', 1)])
        save(interp.render(), 'protocol-pia2-character.png',
             {'scene': interp.scene.background,
              'sprites': sorted(s.name for s in interp.scene.sprites.values())})
        # event CG family — the full-screen event plate
        interp.feed('mesvm.presentation-46', [('str', 'P2EV40.mcg'), ('u8', 0), ('u8', 67)])
        save(interp.render(), 'protocol-pia2-eventcg.png',
             {'scene': interp.scene.background, 'sprites': []})

    with open(out / 'protocol-proof.json', 'w', encoding='utf-8') as f:
        _json.dump({'profile': profile, 'captures': captures}, f, indent=1)
    print('protocol proofs:', [c['file'] for c in captures])


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('capture')
    p.add_argument('game_root')
    p.add_argument('outdir')
    p.add_argument('--start', default=None)
    p.add_argument('--max-scenes', type=int, default=4)
    p.add_argument('--captures', type=int, default=24)
    p.add_argument('--pack', default=None,
                   help='translation overlay pack (.piapack) — substituted text renders in captures')
    p.add_argument('--player-name', default='Yuusuke',
                   help='protagonist display name for {name} interpolation')
    p = sub.add_parser('protocol-proof')
    p.add_argument('game_root')
    p.add_argument('outdir')
    args = ap.parse_args()
    if args.cmd == 'capture':
        run_capture(args.game_root, args.outdir, start=args.start,
                    max_scenes=args.max_scenes, max_captures=args.captures,
                    pack_path=args.pack, player_name=args.player_name)
        return 0
    if args.cmd == 'protocol-proof':
        run_protocol_proof(args.game_root, args.outdir)
        return 0
    return 1


if __name__ == '__main__':
    sys.exit(main())

"""Interactive ADV player - the pygame front end for the pia-radish presenter.

Validation-scaffolding status (documented in the plan): this is a Python/SDL
presentation harness proving the visual semantics end-to-end.  The final
host decision (Rust+Godot per leaflegacy precedent vs other) is deliberately
deferred - what phase 3 must prove is the visual SEMANTICS, and those live
in the backend-agnostic presenter/compositor, not in the display toolkit.

Input is VK-native per the feature-parity directive: pygame keys are mapped
to Windows VK codes at the toolkit boundary, and everything downstream of
that seam consumes VKs - the future gamepad layer (pad buttons -> VKs, the
nyanroid finding) plugs into the same seam with zero engine changes.
Pointer input is abstract position+button; touch maps trivially.

usage::

    python3 -m piaradish.player GAME_ROOT [--start sc_open01]
"""
from __future__ import annotations

import sys

import numpy as np

from .enginecore import EngineCore
from .backends.scenedll import ScenedllBackend
from .lifter import ScenarioImage
from .mcg import AssetResolver
from .presenter import Presenter
from .presentation import InputEvent, DEFAULT_KEYMAP, ACT_ADVANCE, ACT_SKIP_HOLD
from .render import W, H

# pygame key -> Windows VK (the seam: only this table is pygame-specific)
import pygame

PG2VK = {
    pygame.K_RETURN: 0x0D,
    pygame.K_SPACE: 0x20,
    pygame.K_LCTRL: 0x11,
    pygame.K_RCTRL: 0x11,
    pygame.K_ESCAPE: 0x1B,
    pygame.K_UP: 0x26,
    pygame.K_DOWN: 0x28,
    pygame.K_LEFT: 0x25,
    pygame.K_RIGHT: 0x27,
    pygame.K_F1: 0x70,
    pygame.K_F5: 0x74,
}


class InteractivePlayer:
    """Drives execution + presentation live.  The execution model: the
    backend executes a scene unit; the presenter consumes the emitted
    events; the display shows the visual state; hitret/input points pause
    execution until the player advances.  Since the executor executes whole
    units atomically, the interactive shape is: run unit, then replay its
    emitted events beat-by-beat under player control (the deferred
    interaction model - documented scaffolding simplification: hitret
    answers are always 'advance', choices auto-pick the first option in
    this validation build).
    """

    def __init__(self, img, game_root, start='sc_open01'):
        self.core = EngineCore()
        self.backend = ScenedllBackend(img, self.core)
        self.ar = AssetResolver(game_root)
        self.pres = Presenter(self.ar, game_root)
        self.unit = start
        self.events = []
        self.pos = 0
        self.transition_queue = []
        self.need_input = False
        self.done = False
        self.skip = False

    def start_unit(self):
        self.core.state.next_scene = None
        try:
            self.backend.run_unit(self.unit)
        except Exception as e:
            print('unit error', self.unit, repr(e))
            self.done = True
            return
        base = len(self.events) and self._fed or 0
        self.events = self.core.trace[self._fed:] if hasattr(self, '_fed') else self.core.trace
        self._fed = len(self.core.trace)
        self.pos = 0

    def step_event(self):
        if self.pos >= len(self.events):
            # frame boundary: chain to next unit
            if self.core.state.pending_time:
                self.core.state.ints[0x20], self.core.state.ints[0x21] = self.core.state.pending_time
                self.core.state.pending_time = None
            nxt = self.core.state.next_scene
            if not nxt or nxt == self.unit:
                self.done = True
                return False
            self.unit = nxt
            if not hasattr(self, '_fed'):
                self._fed = 0
            before = len(self.core.trace)
            self.core.state.next_scene = None
            try:
                self.backend.run_unit(self.unit)
            except Exception as e:
                print('unit error', self.unit, repr(e))
                self.done = True
                return False
            self.events = self.core.trace[before:]
            self.pos = 0
            if not self.events:
                self.done = True
                return False
        t = self.events[self.pos]
        self.pos += 1
        nm = t['name'].split('.')[-1]
        self.pres.feed(t['name'], t['args'])
        if nm in ('graphicDraw', 'graphicDrawEffect', 'maskDrawCG'):
            self.transition_queue = self.pres.render_transition_frames(10)
        elif nm == 'hitret':
            return 'pause'
        return True

    def frame_surface(self):
        """Current frame as a pygame surface."""
        fr = self.pres.render_current()
        arr = fr.px[:, :, :3]
        return pygame.surfarray.make_surface(np.ascontiguousarray(arr.transpose(1, 0, 2)))

    def run(self):
        pygame.init()
        pygame.mixer.init()
        screen = pygame.display.set_mode((W, H))
        pygame.display.set_caption('pia-radish validation player')
        clock = pygame.time.Clock()

        before = len(self.core.trace)
        self.core.state.next_scene = None
        try:
            self.backend.run_unit(self.unit)
        except Exception as e:
            print('boot unit error', repr(e))
            return
        self.events = self.core.trace[before:]
        self.pos = 0

        waiting = False
        trans = None
        running = True
        while running and not self.done:
            advance_clicked = False
            for ev in pygame.event.get():
                if ev.type == pygame.QUIT:
                    running = False
                elif ev.type == pygame.KEYDOWN:
                    vk = PG2VK.get(ev.key)
                    if vk is not None:
                        iev = InputEvent('key', vk=vk, down=True)
                        act = iev.action()
                        if act == ACT_ADVANCE:
                            advance_clicked = True
                elif ev.type == pygame.MOUSEBUTTONDOWN and ev.button == 1:
                    # pointer input: abstract position+button, left = advance
                    advance_clicked = True

            keys = pygame.key.get_pressed()
            self.skip = keys[pygame.K_LCTRL] or keys[pygame.K_RCTRL]

            if trans is not None:
                # playing a transition: step frames on a timer
                if len(trans) == 0:
                    trans = None
                else:
                    tt, fr = trans.pop(0)
                    arr = fr.px[:, :, :3]
                    surf = pygame.surfarray.make_surface(np.ascontiguousarray(arr.transpose(1, 0, 2)))
                    screen.blit(surf, (0, 0))
                    pygame.display.flip()
                    clock.tick(20 if not self.skip else 60)
                    continue

            if waiting:
                if advance_clicked or self.skip:
                    waiting = False
                else:
                    clock.tick(30)
                    continue

            res = self.step_event()
            if res == 'pause':
                waiting = True
                surf = self.frame_surface()
                screen.blit(surf, (0, 0))
                pygame.display.flip()
            elif self.pres.pending_transition is None and self.transition_queue:
                trans = self.transition_queue
                self.transition_queue = []
            surf = self.frame_surface()
            screen.blit(surf, (0, 0))
            pygame.display.flip()
            if self.skip:
                clock.tick(120)
            else:
                clock.tick(60)
        pygame.quit()


def main(argv):
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument('game_root')
    ap.add_argument('--start', default='sc_open01')
    args = ap.parse_args(argv)
    img = ScenarioImage(args.game_root)
    InteractivePlayer(img, args.game_root, args.start).run()
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))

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
from .screens import ScreenHost, ScreenAssets
from .simui import scan_screen_entries, answers_for_screen_result, ModalScreenDriver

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

    def __init__(self, img, game_root, start='sc_open01', screens=True):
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
        # phase-4: interactive sim screens.  The host owns screen creation;
        # pending_screens is the queue of screens the current unit entered,
        # driven modally before the unit's events replay continues.
        self.screens_enabled = screens
        self.screen_host = ScreenHost(self.core, ScreenAssets(self.ar))
        self.modal = None            # ModalScreenDriver while a screen is up
        self.pending_screens = []    # entries discovered in the current unit
        self._unit_base = 0          # trace index where current unit started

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

    # -- phase-4: unit execution with interactive screens -------------------
    def _snapshot_state(self):
        s = self.core.state
        return {
            'ints': list(s.ints), 'strs': list(s.strs),
            'rng': {'seed': s.rng['seed'], 'box': list(s.rng['box'])},
            'next_scene': s.next_scene, 'next_dll': s.next_dll,
            'speaker': s.speaker, 'voice': s.voice,
            'choice_captions': list(s.choice_captions),
            'pending_time': s.pending_time,
            'tracelen': len(self.core.trace),
        }

    def _restore_state(self, snap):
        s = self.core.state
        s.ints[:] = snap['ints']
        s.strs[:] = snap['strs']
        s.rng['seed'] = snap['rng']['seed']
        s.rng['box'][:] = snap['rng']['box']
        s.next_scene = snap['next_scene']
        s.next_dll = snap['next_dll']
        s.speaker = snap['speaker']
        s.voice = snap['voice']
        s.choice_captions[:] = snap['choice_captions']
        s.pending_time = snap['pending_time']
        del self.core.trace[snap['tracelen']:]

    def _execute_unit(self, unit):
        """Run one unit.  If it enters native screens, queue them for modal
        presentation BEFORE event replay; after the player finishes them the
        unit is re-executed with the player's answers when they differ from
        the auto steering (trap-and-replay, documented in simui.py)."""
        self._pre_unit_snap = self._snapshot_state()
        self.core.state.next_scene = None
        self.backend.run_unit(unit)
        base = self._pre_unit_snap['tracelen']
        entries = scan_screen_entries(self.core.trace, base) if self.screens_enabled else []
        self.pending_screens = entries
        self._unit_base = base
        if not entries:
            self.events = self.core.trace[base:]
            self.pos = 0
        else:
            # events will be published after screens resolve (possibly after
            # re-execution) — hold replay in modal mode
            self.events = []
            self.pos = 0
            self._present_next_screen()

    def _present_next_screen(self):
        """Create the screen object for the next queued entry and enter
        modal mode.  Screen state effects must NOT double-apply on
        re-execution, so interactive screens run against a scratch state
        copy; their contract result feeds the answer table, and the actual
        state mutation happens in the re-executed unit."""
        if not self.pending_screens:
            self._finish_screens()
            return
        ent = self.pending_screens[0]
        kind = ent['kind']
        if kind == 'room':
            scr = self.screen_host.enter_room_menu()
        elif kind == 'schedule':
            # the scene passes explicit (month, day) args — use them (they
            # are the week being edited, usually the current Saturday)
            a = ent['args']
            month = a[0] if len(a) > 0 and isinstance(a[0], int) and a[0] in (7, 8) \
                else self.core.state.ints[0x1e]
            day = a[1] if len(a) > 1 and isinstance(a[1], int) and 1 <= a[1] <= 31 \
                else self.core.state.ints[0x1f]
            scr = self.screen_host.enter_schedule(month, day)
        elif kind == 'scheduleLook':
            a = ent['args']
            month = a[0] if len(a) > 0 and isinstance(a[0], int) and a[0] in (7, 8) \
                else self.core.state.ints[0x1e]
            day = a[1] if len(a) > 1 and isinstance(a[1], int) and 1 <= a[1] <= 31 \
                else self.core.state.ints[0x1f]
            scr = self.screen_host.enter_schedule_look(month, day)
        else:
            self.pending_screens.pop(0)
            self._present_next_screen()
            return
        bg = self.pres.render_current()
        self.modal = ModalScreenDriver(scr, bg)

    def _finish_screens(self):
        """All queued screens resolved.  Re-execute the unit if any answer
        differs from the auto steering, then publish events for replay."""
        snap = self._pre_unit_snap
        need_rerun = False
        for ent in getattr(self, '_screen_results', []):
            pass  # results folded into answers below
        # collect answers from finished screens
        answers = getattr(self, '_screen_answers', {})
        if answers:
            need_rerun = True
        if need_rerun:
            self._restore_state(snap)
            saved = dict(self.core.answers)
            # side-channel: schedule block writes replayed after rerun (they
            # are screen state effects, not steering answers)
            post_writes = answers.pop('_schedule_writes', None)
            self.core.answers.update(answers)
            try:
                self.backend.run_unit(self.unit)
            finally:
                self.core.answers = saved
            if post_writes:
                for idx, val in post_writes:
                    self.core.state.set_ints(idx, val)
            base = snap['tracelen']
        else:
            base = self._unit_base
        self.events = self.core.trace[base:]
        self.pos = 0
        self._screen_answers = {}
        self._screen_results = []

    def pump_modal_input(self, kind, vk=None, x=None, y=None, button=None):
        """Route one input event into the active modal screen; on completion
        fold its contract result into the answer table and advance the
        queue."""
        if self.modal is None:
            return
        self.modal.handle_event(kind, vk=vk, x=x, y=y, button=button)
        if self.modal.done:
            scr = self.modal.screen
            ent = self.pending_screens.pop(0)
            ans = answers_for_screen_result(self.core, ent['kind'], scr)
            if not hasattr(self, '_screen_answers'):
                self._screen_answers = {}
            for k, v in ans.items():
                if v is not None:
                    self._screen_answers[k] = v
            self.modal = None
            if self.pending_screens:
                self._present_next_screen()
            else:
                self._finish_screens()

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
            try:
                self._execute_unit(self.unit)
            except Exception as e:
                print('unit error', self.unit, repr(e))
                self.done = True
                return False
            if self.modal is not None or not self.events:
                # screen pending or empty unit; signal the loop accordingly
                return True if self.modal is not None else False
        t = self.events[self.pos]
        self.pos += 1
        nm = t['name'].split('.')[-1]
        self.pres.feed(t['name'], t['args'])
        if nm in ('graphicDraw', 'graphicDrawEffect', 'maskDrawCG'):
            self.transition_queue = self.pres.render_transition_frames(10)
        elif nm == 'hitret':
            return 'pause'
        return True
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

        try:
            self._execute_unit(self.unit)
        except Exception as e:
            print('boot unit error', repr(e))
            return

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
                        if self.modal is not None:
                            self.pump_modal_input('key', vk=vk)
                        else:
                            iev = InputEvent('key', vk=vk, down=True)
                            act = iev.action()
                            if act == ACT_ADVANCE:
                                advance_clicked = True
                elif ev.type == pygame.MOUSEBUTTONDOWN and ev.button == 1:
                    if self.modal is not None:
                        self.pump_modal_input('pointer', x=ev.pos[0], y=ev.pos[1], button=1)
                    else:
                        # pointer input: abstract position+button, left = advance
                        advance_clicked = True

            # modal screen mode: render the screen overlay and nothing else
            if self.modal is not None:
                fr = self.modal.render()
                arr = fr.px[:, :, :3]
                surf = pygame.surfarray.make_surface(np.ascontiguousarray(arr.transpose(1, 0, 2)))
                screen.blit(surf, (0, 0))
                pygame.display.flip()
                clock.tick(30)
                continue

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

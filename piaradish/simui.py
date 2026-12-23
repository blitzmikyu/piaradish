"""Interactive sim-screen integration — the phase-4 gameplay glue.

Bridges the screen layer (screens.py) to live execution.  The execution
model problem: the scenedll executor runs scene units atomically, but the
native screens are interactive surfaces scenes enter mid-execution.  The
solution here is trap-and-replay:

1. The core is executed with auto (steering) answers, recording every
   screen-entry call (roomMenu/schedule/scheduleLook) with a snapshot of
   the state slots the contract covers.
2. The interactive driver then presents the screen to the player, in the
   recorded state context.
3. If the player's interaction produces a different answer than the auto
   steering, the unit is re-executed with the player's answer scripted —
   scene execution is deterministic given (state, answers), so the replay
   is exact.  This is the same determinism the phase-2 replay validation
   relies on.

For the pygame player this module provides the modal screen pump: it owns
input routing while a screen is active and renders the screen over the
frozen ADV frame underneath (the original keeps the scene visible behind
the menu — evidenced in reference captures).
"""
from __future__ import annotations

import numpy as np

from .render import Frame, W, H
from .screens import ScreenHost, ROOMCHAIN_TOPMENU, ROOMCHAIN_END


# screen-entry trace names -> factory on ScreenHost
SCREEN_ENTRIES = {
    'PiaSystem.roomMenu': 'room',
    'PiaSystem.schedule': 'schedule',
    'PiaSystem.scheduleLook': 'scheduleLook',
}


def scan_screen_entries(trace, start=0):
    """Find screen-entry calls in a unit's emitted trace slice.

    Returns a list of dicts: {'kind', 'index', 'args'} in execution order.
    """
    out = []
    for i in range(start, len(trace)):
        t = trace[i]
        nm = t['name']
        if nm in SCREEN_ENTRIES:
            out.append({'kind': SCREEN_ENTRIES[nm], 'index': i, 'args': list(t['args'])})
    return out


def answers_for_screen_result(core, kind, screen):
    """Map a finished screen's contract result back into steering answers
    for the re-execution pass.  Exactly the slots the headless policy
    scripts: roomAction writes ints[0x6e] through the roomMenu stub,
    PiaSystem.* keys override the eax path."""
    ans = {}
    if kind == 'room':
        if screen.result == 0:
            ans['roomAction'] = core.state.ints[0x6e]
            ans['PiaSystem.roomMenu'] = None  # fall through to action path
        elif isinstance(screen.result, int) and screen.result >= 0x10000:
            ans['PiaSystem.roomMenu'] = screen.result
    elif kind == 'schedule':
        # the schedule screen writes the blocks itself in interactive mode;
        # on re-execution the screen is stubbed and nothing writes them, so
        # the interactive writes must be replayed onto the post-rerun state.
        # The writes are returned in the side-channel key '_schedule_writes'
        # (consumed by the player glue, not by the steering table).
        ans['PiaSystem.schedule'] = 0 if screen.result == 'confirm' else 1
        if screen.result == 'confirm':
            from .enginecore import sched_base
            writes = []
            for i in range(screen.DAYS):
                dn = screen.daynum0 + i
                if screen.locked[i]:
                    continue
                b = sched_base(dn)
                writes.append((b + 1, screen.jobtime[i]))
                writes.append((b + 2, screen.job[i]))
            ans['_schedule_writes'] = writes
    elif kind == 'scheduleLook':
        ans['PiaSystem.scheduleLook'] = 0
    return ans


class ModalScreenDriver:
    """Drives one active screen inside the pygame loop: routes input,
    renders the overlay.  The host player owns the event pump; this class
    is the policy-free mechanism."""

    def __init__(self, screen, background_frame=None):
        self.screen = screen
        self.background = background_frame  # Frame or None

    def handle_event(self, kind, vk=None, x=None, y=None, button=None, down=True):
        if kind == 'key' and down:
            self.screen.handle_key(vk)
        elif kind == 'pointer' and down:
            self.screen.handle_pointer(x, y, button or 1, down)

    def render(self):
        if self.background is not None:
            fr = Frame()
            fr.px = self.background.px.copy()
        else:
            fr = Frame()
        self.screen.render(fr)
        return fr

    @property
    def done(self):
        return self.screen.done

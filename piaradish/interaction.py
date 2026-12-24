"""Menu interaction surface for the piaradish engine family.

The record-vs-implement pattern applied to INPUT: the backend executes the
game's menu scripts exactly as written; this module is the host-side seam
that turns the engine's menu/input state into presented choices and feeds
the player's selection back into the game's own dispatch mechanism.  It
never reimplements menu logic — the game's PiaSelec.mec / PiaMenu.mec /
the SmartAdv hotspot cascade execute unmodified; what the host owns is
only the input answer and the evidence record of what was presented.

Recovered interaction model (evidence: docs/pia12-menu-interaction.md):

pia2 (ADVWin32) — module-mediated hotspots:

* Scene scripts write choice captions into the vare8 string store at
  strs[10]/strs[11]/strs[12] (slot 10 + index), then set ints[1000]
  (the menu form: 0 = two-choice vertical, 1/2 = three-choice variants)
  and ints[1001]/ints[1002] (the caption-count offset parameters), then
  invoke the bound module verb 10 (PiaSelec.mec).
* PiaSelec draws the caption strip (text surface 5 + plate surface 37 +
  frame surface 8), loads the click-map (op31 — 2seln/3seln.clm etc.),
  and enters the input loop: op3b registers the hotspot set, bare op24
  is the wait-for-input beat.  The engine writes the 1-based clicked
  hotspot ordinal into ints[800]; hover state mirrors in ints[801] and
  the mouse position in flags[1356]/[1357].
* The writeback bracket at PiaSelec+0x1324 computes
  ``ints[500] = ints[10] + ints[800] - 1 + 1`` where
  ``ints[10] = ints[1001] + ints[1000]`` — for the common form
  (ints[1000]=0, ints[1001]=-1) this reduces to ``ints[500] = ints[800]``
  with selection index 1-based.  An earlier writeback at +0x07b1
  (``ints[500] = ints[800] - 1``) serves the ints[1000]==0 menu form's
  alternate path.
* The caller resumes, tests ints[500] (op22 -> op03/op04 threading), and
  branches: each caption ordinal produces a distinct execution path —
  the divergence surface this lane validates.

pia1 (SmartAdv) — the direct hotspot cascade:

* Menus are in-script hotspot tables: op7d sub-0xff ``C 1 ...`` strings
  register clickable regions; bare op24 is the same wait-for-input beat;
  the input selection steers the op28 case-table cascade (the documented
  five-op28 chain shape — AM002 evidence).
* The same ints[800]-class mailbox exists in this generation through the
  input-loop steering answer; the case dispatch consumes it directly.

Steering contract
-----------------

The host side supplies selections through ``core.answers['menu-select']``
(scalar) or a callable ``core.menu_driver`` — the interaction layer's
seam.  When the backend reaches an input point it assembles a
:class:`MenuContext` — the presented options recovered from live VM state
— and either:

* records it onto the trace (``mesvm.menu-present``) with the options,
  then consumes the steering answer exactly as before (headless/
  validation shape); or
* with an interactive driver registered, blocks execution-shaped input
  on the driver's choice (the interactive-player shape).

The scalar-answer path stays bit-compatible with the pre-lane steering:
``menu-select: 1`` is still the first menu item.  What the lane adds is
the PRESENTED-OPTIONS record (validation evidence), the per-menu option
count enforcement, and the interactive driver seam.
"""
from __future__ import annotations


class MenuContext:
    """One presented menu: the options the game's own menu logic is
    displaying at the input point, recovered from live VM state.

    ``options`` is the ordered caption list (1-based selection ordinals
    match the game's hotspot ordinality).  ``kind`` distinguishes the
    menu families: 'choice' (in-scene PiaSelec), 'title' (MENU.MES),
    'system' (PiaMenu in-game system menu), 'hotspot' (pia1 case-table
    cascade).  ``unit``/``offset`` locate the input point for evidence
    correlation."""

    def __init__(self, kind, options, unit=None, offset=None, extra=None):
        self.kind = kind
        self.options = list(options)
        self.unit = unit
        self.offset = offset
        self.extra = dict(extra or {})
        self.selection = None

    def clamp(self, sel):
        """Clamp a steering answer to the presented option range.
        0/None = no selection (the proceed/cancel shape); out-of-range
        positive ordinals clamp to the last option — the lenient headless
        policy, honest-recorded through the returned effective value."""
        if not sel:
            return 0
        n = len(self.options)
        if n and sel > n:
            return n
        return sel

    def to_record(self):
        return {
            'kind': self.kind,
            'options': list(self.options),
            'unit': self.unit,
            'offset': self.offset,
            'selection': self.selection,
            **self.extra,
        }


def captions_from_vm(vm, base_slot=10, count=3):
    """Recover the presented choice captions from the vare8 string store:
    the contiguous non-empty caption slots starting at ``base_slot``.
    The game's protocol writes strs[base+i] per caption ordinal and
    clears them after the menu; a trailing empty slot ends the list.
    Slots beyond ``count`` are never captions in the corpus protocol."""
    options = []
    for i in range(count):
        s = vm.strs[base_slot + i] if base_slot + i < len(vm.strs) else ''
        if not s:
            break
        options.append(s)
    return options


class MenuDriver:
    """Interactive-seam interface: the host player registers an instance
    to drive menu selection live.  ``present`` receives the MenuContext
    and returns the 1-based selection ordinal (0 = cancel/no-selection).
    The default headless driver answers from the steering table exactly
    like the pre-lane model — the lane's interactive shape is opt-in."""

    def present(self, context, default):
        return default


class SteeringMenuDriver(MenuDriver):
    """The headless/validation driver: answers from core.answers with
    optional per-menu scripting.  ``script`` is an optional list of
    ordinals consumed in menu order — the validation harness's shape for
    driving divergent paths through one execution."""

    def __init__(self, core, script=None):
        self.core = core
        self.script = list(script) if script else []
        self.history = []

    def present(self, context, default):
        if self.script:
            sel = self.script.pop(0)
        else:
            sel = self.core.answers.get('menu-select', default)
        effective = context.clamp(sel)
        context.selection = effective
        self.history.append(context.to_record())
        return effective

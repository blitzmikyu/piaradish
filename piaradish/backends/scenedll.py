"""The ``scenedll`` execution backend: Pia Carrot 3 compiled scenes.

This is the reference backend — the phase-2 validated executor behind the
:class:`~piaradish.backend.ExecutionBackend` interface.  Units are scene
exports of the game's scenario.dll; execution re-walks the original x86
machine code concretely against the live core (see interp.py).  All
semantics live in the shared EngineCore; what this backend owns is exactly
the execution mechanism: instruction coverage, branch evaluation, the
inline-subroutine recursion guard, and the scene-change epilogue.
"""
from __future__ import annotations

from ..backend import ExecutionBackend
from ..enginecore import EngineCore
from ..interp import Executor


class ScenedllBackend(ExecutionBackend):
    backend_id = 'scenedll'
    generation = 'Pia Carrot 3 (2001 OASYS generation): scenes compiled to x86 in scenario.dll'

    def __init__(self, img, core: EngineCore | None = None):
        super().__init__(core or EngineCore())
        self.img = img

    @classmethod
    def for_game(cls, game_root, core: EngineCore | None = None):
        """Build a backend bound to the owner's extracted pia3 tree."""
        from ..lifter import ScenarioImage
        return cls(ScenarioImage(game_root), core)

    def load_unit(self, unit):
        if unit in self.img.S.byname and not unit.startswith('?'):
            return self.img.S.byname[unit]
        raise KeyError(unit)

    def run_unit(self, unit):
        self.load_unit(unit)
        ex = Executor(self.img, self.core)
        return ex.run_scene(unit)

    def chain_error(self, next_unit, next_module):
        if next_module and next_module != 'scenario.dll':
            return 'foreign-dll:' + str(next_module)
        return None

    def entry_unit(self):
        # pia3.ini names sc_start as the boot export (plan section 3)
        return 'sc_start'

    def describe(self):
        d = super().describe()
        d['scenes'] = sum(1 for n in self.img.S.byname if not n.startswith('?'))
        return d

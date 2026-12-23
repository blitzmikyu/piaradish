"""Backend abstraction for the unified pia-radish series engine.

Architecture (docs/pia-carrot-engine-plan.md, the unified multi-backend
reframe): ONE engine family serves all Pia Carrot titles.  The host,
presentation, audio, input, save and pack layers are backend-agnostic; the
*execution layer* is pluggable.  Each title generation implements the
:class:`ExecutionBackend` interface:

* ``scenedll`` — Pia Carrot 3's compiled-scene executor (x86 machine code
  lifted/interpreted against the shared core).  Delivered and validated in
  phases 1-2; this interface is extracted from that proven surface.
* ``mesvm`` — the shared SmartAdv/ADVWin32 bytecode VM family for Pia
  Carrot 1 (SmartAdv profile) and Pia Carrot 2 (ADVWin32 profile).

The interface contract
----------------------

A backend executes *one unit of script* (a scene, a MES script, a block)
against a semantic core and yields execution until the unit ends.  The core
is owned by the engine, not the backend: backends never mutate game state
except by calling the core's semantic methods.  That separation is what
makes differential validation, save/load, and presentation uniform across
generations.

The semantic core is layered:

* :class:`~piaradish.enginecore.EngineCore` — the **series shared core**:
  calendar/time model, the seven raising-sim parameters, affection, money,
  jobs/schedule blocks, choices, the hitret/click advance, the read-flag
  bit array, message emission, and the frame-boundary deferred-update
  mechanism.  Every layer is the same series design (verified continuous
  across all three generations in the generation analysis); the
  *representation* differs per backend.
* backend-local state adapters — how this generation physically stores
  state (pia3: the shared ints[1024]/strs[64] memory arrays; pia1/2:
  script variables/registers behind IScriptRegister).  The backend owns
  the physical store; the core's methods implement the semantics.

The interface methods below are the *small* surface: unit enumeration and
execution plus lifecycle.  Everything a script can *do* is on the core.
"""
from __future__ import annotations

from .enginecore import EngineCore


class ExecutionBackend:
    """Interface every script-execution backend implements.

    Concrete backends: ``scenedll.ScenedllBackend`` (pia3, delivered),
    ``mesvm.MesVmBackend`` (pia1/2, parse-level skeleton delivered with the
    unified architecture; semantics lane pending).
    """

    #: stable backend identifier ('scenedll', 'mesvm')
    backend_id = 'abstract'
    #: human-facing generation description
    generation = ''

    def __init__(self, core: EngineCore):
        #: the shared semantic core this backend drives.  The core instance
        #: is created by the host through :meth:`create_core` before
        #: construction; backends may attach backend-local state in their
        #: own constructor.
        self.core = core

    # ------------------------------------------------------------ lifecycle
    @classmethod
    def create_core(cls, game_root=None):
        """Create the semantic core for this backend, with the backend's
        physical state representation installed.  The default builds the
        plain shared core (ints/strs arrays); backends whose generation
        uses a different physical store subclass-hook this."""
        return EngineCore()

    def load_unit(self, unit):
        """Resolve a unit name (scene name, script member name) to whatever
        executable form the backend needs.  Raises KeyError when the unit
        does not exist — the host treats that as a missing-export error."""
        raise NotImplementedError

    def has_unit(self, unit):
        try:
            self.load_unit(unit)
            return True
        except KeyError:
            return False

    # ------------------------------------------------------------ execution
    def run_unit(self, unit):
        """Execute one unit against the core and return metadata::

            {'scene': unit, 'ins': <units of work>, 'exit': <reason>}

        The contract mirrors the delivered scenedll executor: ``exit`` is
        ``'ret'`` for normal completion.  Side effects all flow through the
        core: messages, choices, state mutation, and the *chain mailbox* —
        the backend signals the next unit by writing
        ``core.state.next_scene`` (and ``next_dll`` where the generation
        has multiple script modules).  A backend that cannot express chain
        semantics leaves the mailbox untouched and reports structure in
        metadata instead.
        """
        raise NotImplementedError

    # ------------------------------------------------------------ chaining
    def chain_error(self, next_unit, next_module):
        """Backend-specific constraint on following the chain mailbox.

        Returns an error string when the chain must stop, or None when the
        host may proceed.  scenedll overrides this: pia3 scenes can chain
        into foreign DLLs the backend cannot execute.  The default imposes
        no module constraint (mesvm scripts live in one archive family and
        chain by script-internal jumps, not by module names)."""
        return None

    # ------------------------------------------------------------ inspection
    def entry_unit(self):
        """The backend's boot unit name, when the generation has one
        (pia3: read from pia3.ini -> sc_start; mesvm: startup.mes).
        Returns None when host configuration must supply it."""
        return None

    def describe(self):
        """Backend identification block for evidence/logs."""
        return {
            'backend_id': self.backend_id,
            'generation': self.generation,
        }

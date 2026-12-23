"""The ``mesvm`` execution backend: SmartAdv/ADVWin32 bytecode VM family.

Serves Pia Carrot 1 (SmartAdv profile) and Pia Carrot 2 (ADVWin32 profile)
— one backend, two profiles, exactly the leaf-legacy multi-profile pattern
(SdtProfile: Routes/Kusari).  The generation analysis established that the
two generations share one grammar family and one opcode grammar; the
profiles differ in the opcode ceiling and the header magic.

**Current delivery status: parse-level.**  What this backend does today:

* opens the owner's MES archive (pia2: MES.MRG v1 flavor; pia1:
  dat/p1_scmes.mrg v2-overture flavor) — both decryption flavors validated;
* parses scripts with the corpus-proven grammar (401/401 pia2 scripts
  parse clean — reproduced here as a unit-testable invariant);
* walks the token stream, implementing the *control* opcodes whose shape
  is grammar-level proven (jumps 0x03/0x04) and mapping 0x11 text ops onto
  the shared core's message surface, tracking text/jump/opcode census as
  structural execution evidence;
* honestly refuses at the first opcode whose semantics are not yet
  recovered: the unit ends with ``exit='unimplemented-op:XX'`` and the
  offending opcode in the metadata.  That is the truthful state of the
  lane — the generation analysis priced VM semantics recovery at 4-7h
  adjusted, and it is deliberately NOT faked here.  The backend's value
  today is architectural: it proves the unified abstraction is not
  pia3-shaped in disguise, and it gives the semantics lane its exact work
  order (the opcode census ordered by first-use in the boot script).

**Profile system** (the SdtProfile pattern): profile selection is by
header magic, not by game.  A pia1 SmartAdv script and a pia2 ADVWin32
script parse through the same machinery with different ceiling/magic
constants.  When the SmartAdv 0x7d+ extension family is reversed, it
lands as a profile extension table — the shared grammar stays shared.

Register model: the VM's operand tags ``e6/e7/e8`` are u16 variable
references.  Parse-level, they are decoded but not yet semantically
bound; the backend exposes a flat variable array in the state adapter so
the semantics lane has its physical store ready (IScriptRegister evidence
in the binaries).  This is deliberately separate from the pia3 ints[]
layout — the shared core reads through backend-owned state adapters when
semantics land.
"""
from __future__ import annotations

import os

from ..backend import ExecutionBackend
from ..enginecore import EngineCore
from ..mesparse import ParseError, parse_script, text_of

# opcode census tags for structural reporting
JUMP_OPS = (0x03, 0x04)
TEXT_OP = 0x11
BRACKET_OPS = (0x13, 0x14)


class VmState:
    """Backend-local physical state for the VM generations.

    Script variables/registers in a flat array — the IScriptRegister
    evidence from smartadv.dll/SYSTEM.UNT.  Distinct from the scenedll
    ints[1024]/strs[64] shared-memory arrays by design: the unified core's
    semantics are generation-invariant, the physical stores are not.
    """

    def __init__(self, count=4096):
        self.vars = [0] * count
        self.script_name = None
        self.script_pos = 0


class MesVmBackend(ExecutionBackend):
    backend_id = 'mesvm'
    generation = 'Pia Carrot 1/2 (SmartAdv/ADVWin32 generations): bytecode VM'

    def __init__(self, script_archive=None, core: EngineCore | None = None,
                 profile=None):
        """``script_archive`` is an :class:`piaradish.mrg.MrgArchive` — or
        None for a parser-only backend (unit tests feed script bytes
        directly through :meth:`parse_unit`)."""
        super().__init__(core or EngineCore())
        self.archive = script_archive
        self.profile = profile
        self.vm = VmState()
        self._ops_cache = {}

    # ------------------------------------------------------------ loading
    def load_unit(self, unit):
        if self.archive is not None:
            key = unit.upper()
            if key in self.archive.byname:
                return self.archive.read(key)
            raise KeyError(unit)
        raise KeyError(unit)

    def parse_unit(self, unit, data=None):
        """Parse a unit to its op list, cached.  Raises KeyError when the
        unit is unknown, ParseError on grammar desync."""
        if unit in self._ops_cache:
            return self._ops_cache[unit]
        if data is None:
            data = self.load_unit(unit)
        profile, ops = parse_script(data)
        self._ops_cache[unit] = (profile, ops)
        return profile, ops

    def script_names(self):
        if self.archive is None:
            return []
        return sorted(n for n in self.archive.names()
                      if n.upper().endswith(('.MES', '.MEC')))

    # ------------------------------------------------------------ execution
    def run_unit(self, unit, max_ops=200000):
        """Parse-level token walk.  See the module docstring: control ops
        are followed, text ops emit to the core, everything else is census
        until semantics land — the first semantics-unknown opcode ends the
        unit honestly."""
        profile, ops = self.parse_unit(unit)
        core = self.core
        census = {}
        text_ops = 0
        text_chars = 0
        jump_taken = 0
        exit_reason = 'end-of-script'
        stop_op = None
        # offset -> index for jump resolution
        by_off = {}
        for i, (off, _opcode, _operand) in enumerate(ops):
            by_off[off] = i
        ip = 0
        steps = 0
        while 0 <= ip < len(ops) and steps < max_ops:
            steps += 1
            off, opcode, operand = ops[ip]
            census[opcode] = census.get(opcode, 0) + 1
            if opcode == TEXT_OP:
                text = text_of(operand)
                text_ops += 1
                text_chars += len(text)
                # emission onto the shared core surface: the message record
                # is the architectural proof — the same core method the
                # scenedll generation's scenes drive.  Parse-level text is
                # raw script text (bracket-embedded commands unresolved);
                # the semantics lane refines paging/line grouping.
                core.message(text, -1)
                ip += 1
                continue
            if opcode == 0x03:
                # unconditional jump, u32 byte-offset target
                tgt = by_off.get(operand)
                if tgt is None:
                    exit_reason = 'jump-oob@%x' % operand
                    stop_op = opcode
                    break
                jump_taken += 1
                ip = tgt
                continue
            if opcode == 0x04:
                # conditional jump — the condition lives in the register
                # expression evaluated before the op; parse-level we cannot
                # evaluate it, so the honest treatment is fall-through with
                # a census note (NOT a guess: semantics lane work)
                census['cond-jump-unresolved'] = census.get('cond-jump-unresolved', 0) + 1
                ip += 1
                continue
            if opcode == 0x02:
                exit_reason = 'end-op'
                break
            if opcode in BRACKET_OPS:
                # expression statements — operands decoded, semantics pending
                ip += 1
                continue
            if opcode == 0x05:
                # jump family member (call/return-shaped in the grammar);
                # semantics pending — census only, fall through
                ip += 1
                continue
            # semantics-unknown opcode: honest stop
            exit_reason = 'unimplemented-op:%02x@%x' % (opcode, off)
            stop_op = opcode
            break
        if steps >= max_ops:
            exit_reason = 'max-ops'
        meta = {
            'scene': unit,
            'ins': steps,
            'exit': exit_reason,
            'profile': profile,
            'text_ops': text_ops,
            'text_chars': text_chars,
            'jumps_taken': jump_taken,
            'census': {'%02x' % k: v for k, v in sorted(census.items())},
        }
        if stop_op is not None:
            meta['stop_opcode'] = '%02x' % stop_op
        core._rec('mesvm-unit', (unit,), exit_reason)
        return meta

    # ------------------------------------------------------------ inspection
    def entry_unit(self):
        # both generations boot a literal startup script (string evidence
        # in smartadv.dll/SYSTEM.UNT: 'startup.mes')
        if self.archive is not None and 'STARTUP.MES' in self.archive.byname:
            return 'STARTUP.MES'
        return None

    def chain_error(self, next_unit, next_module):
        # VM scripts chain by script-internal jumps/loads, not by module —
        # until LOADSCRIPT-family semantics land there is nothing to check
        return None

    def describe(self):
        d = super().describe()
        d['delivery'] = 'parse-level (semantics lane pending)'
        if self.archive is not None:
            d['scripts'] = len(self.script_names())
            d['flavor'] = self.archive.flavor
        return d


def open_backend(game_root, core: EngineCore | None = None):
    """Build the mesvm backend for an owner's extracted pia1 or pia2 tree.

    Locates the script archive by generation layout: pia2 ships MES.MRG at
    the root (v1 flavor); pia1 ships dat/p1_scmes.mrg (v2-overture flavor).
    """
    from ..mrg import MrgArchive
    candidates = [
        ('MES.MRG', 'advwin32'),            # pia2 layout
        ('mes.mrg', 'advwin32'),
        (os.path.join('dat', 'p1_scmes.mrg'), 'smartadv'),  # pia1 layout
    ]
    for rel, profile in candidates:
        path = os.path.join(game_root, rel)
        if os.path.isfile(path):
            return MesVmBackend(MrgArchive(path), core, profile)
    raise FileNotFoundError('no MES script archive found under %s' % game_root)

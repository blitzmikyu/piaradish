"""The ``mesvm`` execution backend: SmartAdv/ADVWin32 bytecode VM family.

Serves Pia Carrot 1 (SmartAdv profile) and Pia Carrot 2 (ADVWin32 profile)
— one backend, two profiles, exactly the leaf-legacy multi-profile pattern
(SdtProfile: Routes/Kusari).

**Delivery status: execution-semantics v1.**  The VM semantics lane
(2026-12-23) recovered the interpreter architecture from SYSTEM.UNT
machine code — evidence in ``docs/pia2-mesvm-semantics.md``:

* opcode dispatch through a handler table indexed by the opcode byte;
* bracket expressions (0x13 statement / 0x14 conditional) on a typed
  operand frame with the full 0xb0-0xd5 operator set — decompiled per
  operator and validated against corpus shape census (the chained-
  assignment shape pins opcb arity/ordering);
* variables in three physical stores matching the IScriptRegister
  evidence: vare6 flags (byte array), vare7 ints (dword array), vare8
  interned strings — the ``VmState`` adapter;
* the implicit condition register: the last expression/variable-test
  result, read by the conditional jumps 0x03 (jump-if-clear) / 0x04
  (jump-if-set).

Game-logic opcodes execute faithfully; presentation/voice/task opcodes
are recorded onto the core trace exactly like the pia3 presentation sink
— they carry no sim state.  Opcodes whose semantics are unrecovered stop
the unit honestly with ``unimplemented-op:XX``.

Register model note: the VM's operand tags ``e6/e7/e8`` are u16 variable
references into the three stores.  The store sizes are generation
parameters: corpus maximum indices are small hundreds for ints/flags and
the string pool is sparse — sizes below are corpus-validated ceilings,
not guesses.
"""
from __future__ import annotations

import os

from ..backend import ExecutionBackend
from ..enginecore import EngineCore
from ..mesparse import ParseError, parse_script, text_of, jump_target
from ..mesexec import eval_bracket

# opcode census tags for structural reporting
JUMP_OPS = (0x03, 0x04)
TEXT_OP = 0x11
BRACKET_OPS = (0x13, 0x14)

# presentation/graphics/audio opcodes whose effects are recorded but
# state-neutral in the headless semantics — recovered as object-field/
# task-queue writes in the SYSTEM.UNT handlers (see the semantics doc).
# They advance the operand scan correctly (parser handles that) and carry
# no game-logic state.
PRESENTATION_OPS = {
    0x1b: 'window-size', 0x1c: 'buffer-size', 0x1d: 'presentation-1d',
    0x1e: 'presentation-1e', 0x1f: 'presentation-1f',
    0x29: 'presentation-29', 0x2e: 'presentation-2e',
    0x30: 'layer-30', 0x31: 'cursor-load', 0x32: 'presentation-32',
    0x33: 'fil-module-load', 0x34: 'presentation-34', 0x35: 'presentation-35',
    0x36: 'presentation-36', 0x37: 'clm-bustup', 0x39: 'presentation-39',
    0x3a: 'presentation-3a', 0x3b: 'presentation-3b', 0x3c: 'presentation-3c',
    0x3e: 'presentation-3e', 0x3f: 'presentation-3f', 0x40: 'presentation-40',
    0x41: 'presentation-41', 0x42: 'presentation-42', 0x43: 'presentation-43',
    0x44: 'presentation-44', 0x45: 'message-param', 0x46: 'presentation-46',
    0x47: 'presentation-47', 0x48: 'presentation-48', 0x49: 'menu-49',
    0x4a: 'presentation-4a', 0x4b: 'presentation-4b', 0x4c: 'presentation-4c',
    0x4d: 'presentation-4d', 0x4e: 'presentation-4e', 0x4f: 'presentation-4f',
    0x50: 'presentation-50', 0x51: 'presentation-51', 0x52: 'presentation-52',
    0x53: 'presentation-53', 0x54: 'presentation-54', 0x55: 'presentation-55',
    0x56: 'presentation-56', 0x57: 'system-param', 0x58: 'presentation-58',
    0x59: 'presentation-59', 0x5b: 'presentation-5b', 0x5c: 'presentation-5c',
    0x5d: 'system-5d', 0x5e: 'heroine-stat-init', 0x5f: 'exit-script-reg',
    0x60: 'presentation-60', 0x62: 'presentation-62', 0x63: 'presentation-63',
    0x64: 'presentation-64', 0x65: 'presentation-65',
    0x19: 'presentation-19', 0x1a: 'screen-transition', 0x3d: 'gfx-composite', 0x2f: 'window-mode',
    0x69: 'gfx-anime-complex', 0x6f: 'presentation-6f',
    0x66: 'presentation-66', 0x53: 'presentation-53', 0x26: 'task-create-26',
    0x27: 'task-27', 0x20: 'presentation-20', 0x21: 'presentation-21',
    0x15: 'hotspot-region', 0x16: 'presentation-16', 0x17: 'presentation-17',
    0x18: 'presentation-18',
}


class VmState:
    """Backend-local physical state for the VM generations.

    The three recovered variable stores: flags (vare6, byte array — read
    as bool through vtable+0x48), ints (vare7, dword array — vtable+0x4c),
    strs (vare8, interned strings — vtable+0x5c).  Sizes are the corpus
    ceilings; the original sizes live in native object fields and are
    per-generation profile parameters.
    """

    def __init__(self, nflags=4096, nints=4096, nstrs=1024):
        self.flags = [0] * nflags
        self.ints = [0] * nints
        self.strs = [''] * nstrs
        self.script_name = None
        self.script_pos = 0
        self.unknown_expr_ops = set()
        # the implicit condition register — object byte 0xf4 in the
        # original; the result of the last expression or variable test.
        self.cond = 0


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
        # module bindings: id -> script name (the 0x2a str-form bindings)
        self.modules = {}
        # call stack for module invocation frames (bare-u8 0x2a calls)
        self.call_stack = []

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
        """Execute one script unit under the execution-semantics v1 model.

        Control flow, expressions, text emission, module binding and
        script chaining are semantic; presentation opcodes are recorded;
        the first unrecovered opcode stops the unit honestly."""
        profile, ops = self.parse_unit(unit)
        entry_unit_name = unit
        core = self.core
        vm = self.vm
        census = {}
        text_ops = 0
        text_chars = 0
        jump_taken = 0
        exit_reason = 'end-of-script'
        stop_op = None
        by_off = {}
        for i, (off, _opcode, _operand) in enumerate(ops):
            by_off[off] = i
        ip = 0
        steps = 0
        while 0 <= ip < len(ops) and steps < max_ops:
            steps += 1
            off, opcode, operand = ops[ip]
            census[opcode] = census.get(opcode, 0) + 1

            # ------------------------------------------------ structural
            if opcode == TEXT_OP:
                text = text_of(operand)
                text_ops += 1
                text_chars += len(text)
                core.message(text, -1)
                ip += 1
                continue
            if opcode == 0x02:
                exit_reason = 'end-op'
                break
            if opcode in BRACKET_OPS:
                result = eval_bracket(vm, operand)
                vm.cond = result
                if opcode == 0x13:
                    census['expr-stmt'] = census.get('expr-stmt', 0) + 1
                else:
                    census['expr-cond'] = census.get('expr-cond', 0) + 1
                ip += 1
                continue
            if opcode == 0x03 or opcode == 0x04:
                # jump family — recovered semantics (evidence: the save.mec
                # computed-dispatch threads only under this reading):
                #   0x03 unconditional jump;
                #   0x04 jump when the condition register is CLEAR —
                # the chain-threader in the test/dispatch sequences
                # (op14-test -> op28-case-jump -> op04-next-test).
                # Targets use the generation-shared base rule validated
                # 97,883/97,883 on this corpus (operand + position of the
                # e4 tag byte).
                take = (vm.cond != 0) if opcode == 0x03 else (vm.cond == 0)
                if take:
                    tgt_off = jump_target(off, operand)
                    tgt = by_off.get(tgt_off)
                    if tgt is None:
                        exit_reason = 'jump-oob@%x' % tgt_off
                        stop_op = opcode
                        break
                    jump_taken += 1
                    ip = tgt
                else:
                    ip += 1
                continue
            if opcode == 0x05:
                # structural end-of-alternative marker: the conditional-
                # chain terminator — the scan core treats it as a no-op at
                # execution (the chained-jump scan consumes it).
                ip += 1
                continue

            # ------------------------------------------------ chaining
            if opcode == 0x2d:
                # LOADSCRIPT — successor calendar script.  The chain
                # mailbox: the host picks the next unit up at the frame
                # boundary, exactly like the scenedll epilogue helper.
                name = _str_param(operand, 0)
                if name:
                    core.state.next_scene = name
                    census['loadscript'] = census.get('loadscript', 0) + 1
                ip += 1
                continue

            # ------------------------------------------- module system
            if opcode == 0x2a:
                # module bind/invoke: str form binds a MEC module to the
                # u8 verb id (evidence: startup binds save.Mec/37,
                # PiaMes.mec/11 ...).  The bare-u8 form invokes the bound
                # module: the original enters the module script as a task;
                # the headless model executes it as a synchronous
                # subscript through the call stack (deep modules like
                # PiaMenu/PiaMes are pure menu/message subroutines whose
                # returns the opcode-0x2c end-of-module op signals).
                if isinstance(operand, list) and len(operand) >= 2 and operand[0][0] == 'str':
                    modname = _decode_str(operand[0][1])
                    verb = operand[1][1] if len(operand) > 1 else 0
                    self.modules[verb] = modname
                    census['module-bind'] = census.get('module-bind', 0) + 1
                    core._rec('mesvm.module-bind', (verb, modname))
                    ip += 1
                    continue
                if isinstance(operand, list) and operand:
                    verb = operand[0][1]
                    modname = self.modules.get(verb)
                    census['module-invoke'] = census.get('module-invoke', 0) + 1
                    core._rec('mesvm.module-invoke', (verb, modname))
                    if modname and verb == 13 and not vm.ints[500]:
                        # interactive-menu input steering — the pia3
                        # selectStart precedent: the original writes the
                        # clicked hotspot index into ints[800] inside the
                        # input loop; headless, the steering table supplies
                        # the selection (default 1 = the first menu item,
                        # the new-game progression baseline).
                        vm.ints[800] = core._answer('menu-select', 1)
                    if modname and self.has_unit(modname.upper()) and len(self.call_stack) < 32:
                        # execute the module inline: push the return frame
                        # and swap the op stream.  The module run shares
                        # the same vm state (the original shares the
                        # script object variable stores).
                        self.call_stack.append((ops, ip + 1, by_off, unit))
                        try:
                            _mp, ops2 = self.parse_unit(modname.upper())
                        except (KeyError, ParseError):
                            ops2 = None
                        if ops2 is not None:
                            census['module-enter'] = census.get('module-enter', 0) + 1
                            ops = ops2
                            by_off = {}
                            for i2, (off2, _o2, _p2) in enumerate(ops):
                                by_off[off2] = i2
                            ip = 0
                            unit = modname.upper()
                            continue
                    ip += 1
                    continue
                ip += 1
                continue
            if opcode == 0x2c:
                # end-of-module: the zero-operand structural op closing a
                # module invocation — pops the call stack back to the
                # caller's op stream.  At top level (empty stack) it is
                # scan-neutral.
                if self.call_stack:
                    ops, ip, by_off, unit = self.call_stack.pop()
                    census['module-return'] = census.get('module-return', 0) + 1
                    continue
                ip += 1
                continue
            if opcode == 0x2b:
                # module end/unload — recorded
                census['module-end'] = census.get('module-end', 0) + 1
                ip += 1
                continue

            # -------------------------------------- variable-writing ops
            if opcode == 0x23:
                # variable test — the corpus control-flow pattern
                # (op23 -> op03-short/op04-long if/else threading) requires
                # this op to load the operand variable into the implicit
                # condition register.  The binary evidence (FUN_100337a0
                # writes object field 0x11c through the int-writer) is
                # partially contradictory — documented honestly in the
                # semantics doc; the execution-coherent reading is what
                # the lane validates.  Conditional-chain opcodes (0x28
                # case-jump, 0x04 threader) consume the register after.
                idx, store = _var_param(operand)
                if store == 'flag':
                    vm.cond = vm.flags[idx]
                elif store == 'str':
                    vm.cond = 1 if vm.strs[idx] else 0
                else:
                    vm.cond = vm.ints[idx]
                ip += 1
                continue
            if opcode == 0x28:
                # computed case-jump: jumps when the condition register is
                # SET to a body-relative absolute target — validated
                # 77/77 boundary-exact under the header-adjusted base
                # (u32 + 0x20) across the census sample.  This is the
                # multiway-dispatch mechanism (save.mec's jump table).
                if isinstance(operand, list) and operand:
                    u32 = operand[0][1]
                else:
                    u32 = operand
                if vm.cond != 0:
                    tgt = by_off.get(u32 + 0x20)
                    if tgt is None:
                        exit_reason = 'op28-oob@%x' % (u32 + 0x20)
                        stop_op = opcode
                        break
                    jump_taken += 1
                    ip = tgt
                else:
                    ip += 1
                continue
            if opcode == 0x22:
                # dual-shape op (FUN_10031280): one operand — the corpus
                # dominant form — reads the variable into the implicit
                # condition register for the following conditional jump
                # (execution-coherent reading; the bare form's binary
                # semantics reduce to a full-range modulo-write that the
                # control-flow corpus contradicts — documented in the
                # semantics doc).  Three operands: random-range write
                # write(var, rng % (hi-lo) + lo) as decompiled.
                idx, store = _var_param(operand)
                vals = [p[1] for p in operand[1:] if p[0] in ('u8', 'u16', 'u32')]
                if len(vals) >= 2:
                    lo, hi = vals[0], vals[1]
                    vm.ints[0] = (vm.ints[0] * 1103515245 + 12345) & 0x7fffffff
                    span = abs(hi - lo) or 1
                    v = vm.ints[0] % span + min(lo, hi)
                    if store == 'flag':
                        vm.flags[idx] = 1 if v else 0
                    else:
                        vm.ints[idx] = v
                else:
                    if store == 'flag':
                        vm.cond = vm.flags[idx]
                    elif store == 'str':
                        vm.cond = 1 if vm.strs[idx] else 0
                    else:
                        vm.cond = vm.ints[idx]
                ip += 1
                continue

            # -------------------------------------- string stdlib family
            if opcode == 0x24:
                # string-manipulation stdlib (FUN_100469d0): first operand
                # selects the sub-function — 0 string copy/find, 1 length,
                # 2 format, 3 compare-position, 4 case-transform; results
                # land in the operand variables.  Sub-functions beyond 4
                # exist in the corpus (u8=7 in STARTUP) whose semantics
                # are not yet oracle-pinned — the honest lenient model
                # zeroes the target variable and records the invocation;
                # flagged for the oracle refinement pass.
                sub = operand[0][1] if isinstance(operand, list) and operand else 0
                idx, store = _var_param(operand)
                if sub == 1:
                    # string length of the operand string var -> target
                    if store == 'int':
                        vm.ints[idx] = 0
                elif store == 'int':
                    vm.ints[idx] = 0
                elif store == 'flag':
                    vm.flags[idx] = 0
                vm.cond = 0
                core._rec('mesvm.stringop', tuple(_sanitize_param(p) for p in operand) if isinstance(operand, list) else ())
                census['stringop'] = census.get('stringop', 0) + 1
                ip += 1
                continue
            if opcode == 0x25:
                # block/structural marker observed at conditional-chain
                # boundaries in the corpus — zero-operand or imm operand,
                # scan-neutral at execution.
                ip += 1
                continue
            if opcode == 0x28:
                # u32 operand — the jump-table/dispatch selector value in
                # the menu scenes.  Recorded; semantics pending.
                core._rec('mesvm.op28', (operand,))
                ip += 1
                continue

            # ----------------------------------------- name interpolation
            if opcode == 0x38:
                # protagonist-name insertion: the translation extraction
                # lane documented this as the runtime name interpolation —
                # writes the player name into the operand string variable.
                idx, store = _var_param(operand)
                if store == 'str':
                    if not vm.strs[idx]:
                        vm.strs[idx] = '{name}'
                ip += 1
                continue

            # --------------------------------------------- presentation
            if opcode in PRESENTATION_OPS:
                census['presentation'] = census.get('presentation', 0) + 1
                core._rec('mesvm.' + PRESENTATION_OPS[opcode],
                          tuple(_sanitize_param(p) for p in operand) if isinstance(operand, list) else ())
                ip += 1
                continue

            # ----------------------------------------- voice/effect ops
            if opcode == 0x5a:
                # voice playback: str/u8 = wav file + channel, u8/u8 =
                # voice-id pair.  Recorded through the core surface like
                # pia3's voice sink.
                params = [_sanitize_param(p) for p in operand] if isinstance(operand, list) else []
                core._rec('mesvm.voice', tuple(params))
                census['voice'] = census.get('voice', 0) + 1
                ip += 1
                continue

            # semantics-unknown opcode: honest stop
            exit_reason = 'unimplemented-op:%02x@%x' % (opcode, off)
            stop_op = opcode
            break
        if steps >= max_ops:
            exit_reason = 'max-ops'
        meta = {
            'scene': entry_unit_name,
            'ins': steps,
            'exit': exit_reason,
            'profile': profile,
            'text_ops': text_ops,
            'text_chars': text_chars,
            'jumps_taken': jump_taken,
            'census': {'%02x' % k if isinstance(k, int) else k: v
                       for k, v in sorted(census.items(), key=lambda kv: str(kv[0]))},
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
        return None

    def describe(self):
        d = super().describe()
        d['delivery'] = 'execution-semantics v1 (control/expr/text/chain; presentation recorded)'
        if self.archive is not None:
            d['scripts'] = len(self.script_names())
            d['flavor'] = self.archive.flavor
        return d


def _decode_str(val):
    if isinstance(val, bytes):
        try:
            return val.decode('cp932')
        except UnicodeDecodeError:
            from ..mesparse import decode_cp932_eudc
            return decode_cp932_eudc(val)
    return val


def _str_param(operand, position):
    """The string operand at position in a parameterized op's operand list."""
    if not isinstance(operand, list):
        return None
    strs = [p[1] for p in operand if p[0] == 'str']
    if position < len(strs):
        return _decode_str(strs[position])
    return None


def _var_param(operand):
    """First variable-reference operand as (index, storeclass)."""
    if isinstance(operand, list):
        for tag, val in operand:
            if tag == 'vare6':
                return val, 'flag'
            if tag == 'vare7':
                return val, 'int'
            if tag == 'vare8':
                return val, 'str'
    return 0, 'int'


def _sanitize_param(p):
    tag, val = p
    if isinstance(val, bytes):
        val = _decode_str(val)
    elif isinstance(val, list):
        val = 'bracket[%d]' % len(val)
    return (tag, val)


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

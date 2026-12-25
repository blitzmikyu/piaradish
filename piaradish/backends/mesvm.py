"""The ``mesvm`` execution backend: SmartAdv/ADVWin32 bytecode VM family.

Serves Pia Carrot 1 (SmartAdv profile) and Pia Carrot 2 (ADVWin32 profile)
— one backend, two profiles, exactly the leaf-legacy multi-profile pattern
(SdtProfile: Routes/Kusari).

**Delivery status: execution-semantics v2 — the scan-position machine.**
The scanpos-machine lane (2026-12-25) reconstructed the scan-position
execution model the scan-cascade lane bounded: canonical condition-register
states at cascade/module entry, the threader-aware cascade skip, the op29
case-exit discipline, and scan-level input-loop re-iteration — validated
byte-exact on the full boot-chain gate through the game's own input loops
(the in-loop click path completes).  Evidence in
``docs/pia12-scanpos-machine.md``.  The model is the advwin32 default;
``backend.scan_machine = False`` selects the legacy direct-execution model.
The VM semantics lane (2026-12-23) recovered the interpreter architecture
from SYSTEM.UNT machine code — evidence in ``docs/pia2-mesvm-semantics.md``:

* opcode dispatch through a handler table indexed by the opcode byte;
* bracket expressions (0x13 statement / 0x14 conditional) on a typed
  operand frame with the full 0xb0-0xd5 operator set — decompiled per
  operator and validated against corpus shape census (the chained-
  assignment shape pins opcb arity/ordering);
* variables in three physical stores matching the IScriptRegister
  evidence: vare6 flags (byte array), vare7 ints (dword array), vare8
  interned strings — the ``VmState`` adapter;
* the implicit condition register: the last expression/variable-test
  result, read by the conditional jumps 0x03 (jump-if-set) / 0x04
  (jump-if-clear) — the polarity the boot-day subsequence validation
  pinned (the header's polarity was documented backwards before the
  scanpos lane; the implementation has always been the validated one).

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
from ..pack import mes_line_key, mes_choice_key
from ..interaction import MenuContext, captions_from_vm

# opcode census tags for structural reporting
JUMP_OPS = (0x03, 0x04)
TEXT_OP = 0x11
BRACKET_OPS = (0x13, 0x14)

# The SmartAdv (pia1) 0x7d sub-opcode family — census across the full pia1
# corpus (evidence: pia1-smartadv-0001/subop-census.json).  Recovery status
# per sub-op, highest-confidence first.  smartadv.dll binary evidence: the
# 0x7d dispatcher (FUN_1000e600) packages operands into the generic frame
# and re-dispatches through vtable+0x40; the per-sub-op behaviours are
# engine-internal presentation/system primitives in the same class as the
# advwin32 PRESENTATION_OPS — they carry no script-variable game logic
# (game logic in this generation lives in the bracket expressions and the
# variable-test control flow, exactly like pia2).  Classification:
#
#   sub 0x00 (13,502): display sync/commit — fires exactly once per display
#       line immediately AFTER the line's text op(s), paired with 0x7c which
#       fires before (13,502 ≈ 13,508 op7c count, 6-off by script tails).
#       u8/u8 shape.  Modelled as the pia1 line-flush boundary: the headless
#       core uses it to delimit logical lines for the ordering validation.
#   sub 0xff (6,283): extension misc family — shapes u8/str (4,593 — string
#       parameter: font/SE/system labels), u8/u8/u8 (843), u8/u8 (629),
#       u8/u8/u8/u8/u16 (104 — coordinates).  Presentation/system-class,
#       recorded.
#   sub 0x02 (2,863): music/sound control — the AM001 pattern pairs
#       `vare8:0x6 str:Carrot12` + `0x7d 02 00` (stop) / `.mp2` + `0x7d 02 01`
#       (play): strs[6] is the music-name channel.  Modelled: record the
#       music transition with the strs[6] operand, state-neutral.
#   sub 0x0e (1,903): no-operand display beat — appears right after the
#       background-load sequence (Back##.MCG + op2f).  Recorded.
#   sub 0x0b (1,796): no-operand beat inside dialogue flow.  Recorded.
#   sub 0x09 (1,405): no-operand beat at scene-position changes.  Recorded.
#   sub 0x10 (1,390): u8/u8 (968) or bare (405) — layer/effect select.
#       Recorded.
#   sub 0x15 (1,385): u8/u8/u8/u8 (1,237) — four-parameter rectangle/effect
#       (wipe region).  Recorded.
#   sub 0x13 (747): u8/u8 — character/sprite placement select.  Recorded.
#   sub 0x1b (718): no-operand scene-boundary beat — appears at script heads
#       right before op2d chain and after the startup module bind.  Recorded.
#   sub 0x0f (677): u8/u8 — effect-parameter write.  Recorded.
#   sub 0x14 (608): u8/u8 — timing/transition parameter.  Recorded.
#   tail (subs 1,3,4,5,6,7,8,0xa,0xc,0x11,0x12,0x16-0x1f): ≤448 uses each,
#       same presentation/system class — recorded, undocumented per-sub-op.
#
# Honest-coverage note: none of the 33 sub-ops writes script variables or
# reads the condition register in the corpus control-flow shape — jumps in
# this generation are driven by op23/op22/bracket results, never by a 0x7d
# side effect (validated: no op03/op04 depends on a 0x7d-adjacent cond in
# the boot-chain threading).  Recording is therefore execution-coherent,
# not just lenient.
SMARTADV_SUBOPS = {
    0x00: 'display-line-flush',
    0x02: 'music-control',
    0x09: 'scene-position-beat',
    0x0b: 'dialogue-beat',
    0x0e: 'background-commit',
    0x0f: 'effect-param',
    0x10: 'layer-select',
    0x13: 'sprite-placement',
    0x14: 'transition-param',
    0x15: 'wipe-region',
    0x1b: 'scene-boundary-beat',
    0xff: 'system-misc',
}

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
                 profile=None, pack=None):
        """``script_archive`` is an :class:`piaradish.mrg.MrgArchive` — or
        None for a parser-only backend (unit tests feed script bytes
        directly through :meth:`parse_unit`).  ``pack`` is a loaded
        :class:`piaradish.pack.TranslationPack` — the runtime side of the
        translation-pack lane: display-line emissions are tagged with
        their emission keys and choice captions are substituted in the
        string store at caption-write time.  The pack never decides the
        presentation; it supplies text."""
        super().__init__(core or EngineCore())
        self.archive = script_archive
        self.profile = profile
        self.pack = pack
        self.vm = VmState()
        self._ops_cache = {}
        # module bindings: id -> script name (the 0x2a str-form bindings)
        self.modules = {}
        # call stack for module invocation frames (bare-u8 0x2a calls,
        # advwin32 generation); the smartadv generation carries the
        # unified gosub frame stack — persisted across chained units
        # because op2f scriptswaps can cross script boundaries with
        # frames open in the original (the frame stack is per-OBJECT,
        # not per-script — binary: object+0x9008 survives script loads).
        self.call_stack = []
        self._smartadv_frames = []
        # op28 case-block visit counters — the input-loop re-dispatch
        # guard (see the op28 handler): keyed by (unit, target-index).
        self._case_visits = {}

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

    # --------------------------------------------------- display emission
    def _emit_display_line(self, core, dl, census):
        """Emit one assembled display line through the core surface.

        The line merge mirrors the translation extraction lane exactly:
        fragments join with ``{name}`` tokens at the 0x38 insertion gaps.
        The emission carries the pack key of the line-START text op; with
        a pack loaded the override replaces the whole line (so Japanese
        continuation fragments never display).  Speaker-label lines
        (【name】 plates) keep the extraction lane's label semantics: they
        are their own emission, no content merge.  Returns nothing — the
        accumulation state resets in place.
        """
        texts = dl['texts']
        gaps = dl['gap_insert']
        pieces = []
        for idx, t in enumerate(texts):
            if idx > 0 and gaps[idx]:
                pieces.append('{name}')
            pieces.append(t)
        merged = ''.join(pieces)
        key = mes_line_key(dl['unit'], dl['start_off'])
        text = merged
        if self.pack is not None:
            override = self.pack.line_override(key)
            if override is not None:
                text = override
        core.message(text, -1, key=key)
        census['display-line'] = census.get('display-line', 0) + 1
        dl['texts'] = []
        dl['gap_insert'] = []
        dl['pending_insert'] = False
        dl['start_off'] = None

    # ------------------------------------------------------------ execution
    def run_unit(self, unit, max_ops=200000):
        """Execute one script unit under the execution-semantics model.

        Two generations share the driver: ADVWin32 (pia2) executes the
        flat scan model validated in the pia2 lane; SmartAdv (pia1)
        executes the structured control-flow model recovered from
        smartadv.dll (gosub frames, conditional threads, case tables —
        see ``docs/pia1-smartadv-semantics.md``).  Control flow,
        expressions, text emission, module binding and script chaining
        are semantic; presentation opcodes are recorded; the first
        unrecovered opcode stops the unit honestly."""
        profile, ops = self.parse_unit(unit)
        if profile == 'smartadv':
            return self._run_structured(unit, profile, ops, max_ops)
        return self._run_flat(unit, profile, ops, max_ops)

    # ------------------------------------------------ structured (pia1)
    def _run_structured(self, entry_unit_name, profile, ops, max_ops):
        """The SmartAdv execution model, recovered from smartadv.dll.

        Generation verdict (2026-12-23, binary + corpus evidence): pia1
        executes under the SAME flat-scan direct-execution model as pia2 —
        the frame machinery visible in the binary handlers (FUN_10009050
        frame pushes / the END-op frame pops) serves the operand-scan
        protocol, not game-logic control flow.  The decisive corpus
        evidence: op23/0x22 conditional tests chain their bodies through
        the ordinary 0x03/0x04 jump ops, and the if/else cascade threads
        correctly ONLY when execution follows the jumps directly — the
        AM001B boot trace (20 display lines in extraction order) emits in
        exact extraction order under flat execution.  Model per op:

        * op 0x22/0x23 — variable test: the operand value loads into the
          condition register (the binary's FUN_1000e5a0 typed resolution:
          vare6 flag byte / vare7 int / bracket result); the following
          0x03/0x04 jumps thread the if/else structure.  0x22 reads its
          vare7 operand (corpus: 700/700 bare-vare7), 0x23 its vare6
          (14,766/14,788) or leading bracket (22 uses, evaluated).
        * op 0x25 — scan-neutral cascade alternator (21,634 uses; the
          ``op25 → op03-short → op14`` shape dominates 17,595).  The
          binary's frame pops serve the scan protocol; direct execution
          passes through.
        * op 0x28 — case dispatch: u32 operand + 0x20 header adjust is
          the case-table base, boundary-validated 1368/1435.  The case
          index arrives through the expression/variable state; the
          zero-state baseline dispatches case 0 when the condition
          register is set (the pia2 polarity), else falls through.
        * op 0x29/0x26 — case-table terminators: scan-neutral.
        * op 0x24 — bare form is the input loop (327 uses): scan-neutral
          in the headless model, the menu steering injects the selection
          through the same ``menu-select`` answer as pia2; operand forms
          are one-shot tests, recorded.
        * op 0x2a — module bind/invoke: vare8/u8 binds the strs[N] script
          name to the u8 slot and enters it as a subscript; bare-u8
          re-invokes.  op 0x2b/0x2c end-module pops the call stack.
        * op 0x2d — LOADSCRIPT successor through strs[4]; the chain
          mailbox, generation-shared.
        * op 0x2f — scriptswap bind (u8 script-buffer id): presentation-
          class in the headless model — the buffer reload re-enters the
          same script's display state in the original; game-logic
          chaining runs through op2d.  Recorded.
        * op 0x7c — display/speaker context: the binary INLINES the
          following 0x11 text op(s) through the speaker channel
          (strs[1]); the headless model emits the text with the speaker
          surface and consumes the inlined text ops.
        * op 0x7d — the 33-sub-op presentation/system extension family
          (census: pia1-smartadv-0001/subop-census.json); none writes
          script variables or feeds control flow — recorded per sub-op,
          sub 0x00 the display-line flush boundary.
        """
        core = self.core
        vm = self.vm
        census = {}
        text_ops = 0
        text_chars = 0
        jump_taken = 0
        exit_reason = 'end-of-script'
        stop_op = None
        unit = entry_unit_name
        by_off = {o[0]: i for i, o in enumerate(ops)}
        ip = 0
        steps = 0
        while 0 <= ip < len(ops) and steps < max_ops:
            steps += 1
            off, opcode, operand = ops[ip]
            census[opcode] = census.get(opcode, 0) + 1

            # ------------------------------------------------ structural
            if opcode == TEXT_OP:
                # stray text outside a 0x7c display unit: merge the run of
                # consecutive text ops into one display line keyed at its
                # first op — the extraction lane's row shape exactly (row
                # texts concatenate the consecutive op texts).
                frag_texts = [text_of(operand)]
                frag_start = off
                text_ops += 1
                text_chars += len(frag_texts[0])
                k = ip + 1
                while k < len(ops) and ops[k][1] == TEXT_OP:
                    t2 = text_of(ops[k][2])
                    frag_texts.append(t2)
                    text_ops += 1
                    text_chars += len(t2)
                    k += 1
                merged = ''.join(frag_texts)
                tkey = mes_line_key(unit, frag_start)
                text = merged
                if self.pack is not None:
                    override = self.pack.line_override(tkey)
                    if override is not None:
                        text = override
                core.message(text, -1, key=tkey)
                ip = k
                continue
            if opcode == 0x02:
                exit_reason = 'end-op'
                break
            if opcode in BRACKET_OPS:
                if opcode == 0x13 and self.pack is not None:
                    # pia1 menu captions are vare8 string writes in nonzero
                    # slots (slot 0 is the speaker channel) — the pack keys
                    # the bracket op exactly like the advwin32 path.
                    ckey = mes_choice_key(unit, off)
                    override = self.pack.choice_override(ckey)
                    if override is not None and isinstance(operand, list):
                        _slot, english = override
                        operand = [(tag, english) if tag == 'str' else (tag, val)
                                   for tag, val in operand]
                result = eval_bracket(vm, operand)
                if opcode == 0x14:
                    # conditional expression (FUN_10044af0 skip-on-zero in
                    # the pia2 evidence; the SmartAdv cascade validation
                    # pins it end-to-end): a FALSE result scan-skips the
                    # following case body — the chain-jump chain to the
                    # closing 0x05 — leaving cond FALSE for the cascade's
                    # threader jumps; TRUE falls into the body with cond
                    # preserved.  AM001B evidence: the zero-state cascade
                    # emits all 20 display lines in extraction order only
                    # under this reading.
                    census['expr-cond'] = census.get('expr-cond', 0) + 1
                    vm.cond = result
                    if not result:
                        ip = self._scan_skip_thread(ops, ip + 1, by_off)
                        continue
                    ip += 1
                    continue
                vm.cond = result
                census['expr-stmt'] = census.get('expr-stmt', 0) + 1
                ip += 1
                continue
            if opcode in (0x03, 0x04):
                take = (vm.cond != 0) if opcode == 0x03 else (vm.cond == 0)
                if take:
                    tgt_off = jump_target(off, operand)
                    tgt = by_off.get(tgt_off)
                    if tgt is None:
                        # the fetch loop skips 0x12 line markers: a target
                        # one byte before an instruction boundary is the
                        # documented marker-target shape (the parse lane's
                        # 4/87,756 corpus cases — the jump lands on the
                        # marker byte itself, the fetch consumes it and
                        # the real instruction follows).
                        tgt = by_off.get(tgt_off + 1)
                        if tgt is None:
                            exit_reason = 'jump-oob@%x' % tgt_off
                            stop_op = opcode
                            break
                    jump_taken += 1
                    ip = tgt
                else:
                    ip += 1
                continue
            if opcode in (0x05, 0x25, 0x26, 0x29):
                # scan-neutral structural markers: end-of-alternative,
                # cascade alternator, case-table terminators — the scan
                # protocol consumes them in the original; direct
                # execution passes through.
                ip += 1
                continue

            # ------------------------------------------ variable tests
            if opcode in (0x22, 0x23):
                # variable/operand test — loads the tested value into the
                # implicit condition register; the following conditional
                # jumps thread control.  The typed resolution mirrors the
                # binary's FUN_1000e5a0 switch.
                vm.cond = self._thread_test_value(vm, operand)
                census['var-test'] = census.get('var-test', 0) + 1
                ip += 1
                continue

            # ---------------------------------------------- case tables
            if opcode == 0x28:
                # case dispatch: operand u32 is the jump-table base —
                # target = u32 + 0x20, boundary-validated 1368/1435
                # (the pia2 base rule exactly).  Taken when the condition
                # register is set (the dispatch-test polarity, same as
                # pia2's save.mec threading); the case index is the
                # zero-state baseline 0.
                u32 = operand[0][1] if isinstance(operand, list) and operand else 0
                census['case-dispatch'] = census.get('case-dispatch', 0) + 1
                # the input-dispatch jump table.  Structural evidence
                # (AM001's menu construct): the operand is the table
                # base — target = u32 + 0x20 + case_index, a byte-
                # indexed table of jump-op positions whose entries are
                # the case bodies (the menu cascade chains five op28s
                # against consecutive entries of one table: 1159/1242/
                # 1391/3251/3484 hit the table's entry positions, and
                # entry 5218 lands inside the dialogue-cascade case
                # block).  The case index is the input selection —
                # steered by 'menu-select'/'case-index' answers in the
                # headless model (default 1 = the first menu item, the
                # new-game progression baseline).  The EVENT00A boot
                # head dispatches case 0 — the scene prologue — under
                # the same reading with no selection pending.
                # Fallback: when the indexed target is not an op
                # boundary (the table-slot geometry is the unpinned
                # part), the base-target jump of the scan-less form —
                # validated against the boot-day ordered subsequence.
                u32 = operand[0][1] if isinstance(operand, list) and operand else 0
                census['case-dispatch'] = census.get('case-dispatch', 0) + 1
                # the input-dispatch op.  Corpus-shape evidence: the
                # operand names a hotspot/case TABLE — a block of op7d
                # sub-0xff ``C 1 …`` hotspot registrations closed by
                # op29 (EVENT00A's boot head, whose table is exactly
                # seven menu hotspots).  Execution-wise the op is the
                # original's wait-for-input beat: the click dispatches
                # through the table; with no interactive selection
                # pending the engine proceeds INTO THE FALL-THROUGH —
                # validated end-to-end by EVENT00A, where all 246 text
                # ops of the scene live in the fall-through path after
                # the script's single op28 and the boot-day chain emits
                # in extraction order under proceed semantics.  The
                # menu-construct dispatches (AM001's five-op28 cascade)
                # re-enter the table entries per selection — headless,
                # the cascade's own op22/op04 tests thread the entries
                # when the body flow reaches them.  Modelled as:
                #   menu table present + steering answer → case-indexed
                #   entry jump (the interactive shape);
                #   otherwise → fall-through (the proceed shape).
                # The 'menu-select' steering answer selects the case
                # ordinal; default is proceed, matching the zero-state
                # validation baseline.
                sel = core._answer('menu-select', 0)
                tgt = None
                if sel:
                    tgt = by_off.get(u32 + 0x20 + (sel - 1)) or by_off.get(u32 + 0x20)
                if tgt is not None:
                    jump_taken += 1
                    ip = tgt
                    continue
                ip += 1
                continue

            # ---------------------------------------------- input loop
            if opcode == 0x24:
                if isinstance(operand, list) and operand:
                    # one-shot forms (u8/u16 + optional vare7) — counter/
                    # timer tests, recorded leniently.
                    core._rec('mesvm.op24-test', tuple(_sanitize_param(p) for p in operand))
                    census['op24-test'] = census.get('op24-test', 0) + 1
                    ip += 1
                    continue
                # bare form: the input loop — the wait-for-input beat.
                # The interaction seam: the SmartAdv menu construct is the
                # hotspot-table cascade documented in the visual lane —
                # captions are not vare8-staged in this generation (the
                # menu art is pre-rendered plates), so the context is the
                # input point itself; the selection steers the op28
                # cascade's dispatch through the same menu-select answer.
                ctx = MenuContext('hotspot', [], unit=unit, offset=off)
                sel = self._present_menu(core, ctx, default=1)
                vm.ints[800] = sel
                census['input-loop'] = census.get('input-loop', 0) + 1
                ip += 1
                continue

            # ------------------------------------------- module system
            if opcode == 0x2a:
                if isinstance(operand, list) and len(operand) >= 2 and operand[0][0] in ('vare8', 'bracket'):
                    slot = operand[1][1] if operand[1][0] in ('u8', 'u16') else 0
                    modname = vm.strs[operand[0][1]] if operand[0][0] == 'vare8' else ''
                    if modname:
                        self.modules[slot] = modname
                        census['module-bind'] = census.get('module-bind', 0) + 1
                        core._rec('mesvm.module-bind', (slot, modname))
                        entered = self._enter_module(modname, census)
                        if entered is not None and len(self.call_stack) < 32:
                            self.call_stack.append((ops, ip + 1, by_off, unit))
                            ops, by_off, ip, unit = entered
                            continue
                    ip += 1
                    continue
                if isinstance(operand, list) and operand:
                    slot = operand[0][1]
                    modname = self.modules.get(slot)
                    census['module-invoke'] = census.get('module-invoke', 0) + 1
                    core._rec('mesvm.module-invoke', (slot, modname))
                    if modname:
                        entered = self._enter_module(modname, census)
                        if entered is not None and len(self.call_stack) < 32:
                            self.call_stack.append((ops, ip + 1, by_off, unit))
                            ops, by_off, ip, unit = entered
                            continue
                ip += 1
                continue
            if opcode in (0x2b, 0x2c):
                # module-end / end-of-module: pops the innermost module
                # invocation back to the caller stream.
                census['module-return' if opcode == 0x2c else 'module-end'] = \
                    census.get('module-return' if opcode == 0x2c else 'module-end', 0) + 1
                if self.call_stack:
                    ops, ip, by_off, unit = self.call_stack.pop()
                    continue
                ip += 1
                continue
            if opcode == 0x2d:
                # LOADSCRIPT successor: operand vare8 (corpus: strs[4])
                # names the script the engine returns to — the chain
                # mailbox, generation-shared.
                idx, store = _var_param(operand)
                name = vm.strs[idx] if store == 'str' else _str_param(operand, 0)
                if name:
                    core.state.next_scene = name
                    census['loadscript'] = census.get('loadscript', 0) + 1
                ip += 1
                continue
            if opcode == 0x2e:
                core._rec('mesvm.op2e', tuple(_sanitize_param(p) for p in operand) if isinstance(operand, list) else ())
                census['op2e'] = census.get('op2e', 0) + 1
                ip += 1
                continue
            if opcode == 0x2f:
                # scriptswap bind — presentation-class in the headless
                # model (buffer reload); recorded.  The record carries the
                # live strs[9] staging-channel value as resolution context —
                # the corpus display protocol stages the image name in
                # strs[9] immediately before the op (evidence: AM001's
                # ``strs[9]='Back06'+'.MCG'; op2f 24``), and posthoc trace
                # consumers cannot reconstruct the live value otherwise.
                params = [_sanitize_param(p) for p in operand] if isinstance(operand, list) else []
                core._rec('mesvm.scriptswap', tuple(params),
                          {9: vm.strs[9], 10: vm.strs[10]})
                census['scriptswap'] = census.get('scriptswap', 0) + 1
                ip += 1
                continue

            # --------------------------------------- smartadv extensions
            if opcode == 0x7c:
                # display/speaker context: the binary inlines the
                # following 0x11 text op(s) through the speaker channel
                # strs[1] and sets the seen bit indexed by (u32 +
                # position)/8.  The headless model emits the text with
                # the speaker surface and consumes the inlined text ops —
                # exactly the binary's consumption shape.
                line_index = 0
                if isinstance(operand, list):
                    for tag, val in operand:
                        if tag == 'u32':
                            line_index = val
                speaker = vm.strs[1] if isinstance(operand, list) else ''
                census['display-context'] = census.get('display-context', 0) + 1
                core._rec('mesvm.speaker', (speaker, line_index))
                j = ip + 1
                # the inline loop consumes text ops optionally preceded
                # by a 0x03 short-hop (the corpus shape: 0x7c → op03 →
                # op11 — the jump routes INTO the text in the scan
                # protocol; direct execution consumes the text either way).
                # Display-line assembly mirrors the extraction lane: the
                # run of consecutive 0x11 ops inside the unit merges into
                # ONE display line keyed at its first op — exactly the
                # shape the translation rows carry (row texts concatenate
                # the op texts; 3,195 corpus rows are multi-op).
                frag_texts = []
                frag_start = None
                while j < len(ops):
                    if ops[j][1] == TEXT_OP:
                        text = text_of(ops[j][2])
                        text_ops += 1
                        text_chars += len(text)
                        if frag_start is None:
                            frag_start = ops[j][0]
                        frag_texts.append(text)
                        j += 1
                        continue
                    if ops[j][1] == 0x03 and j + 1 < len(ops) and ops[j + 1][1] in (TEXT_OP, 0x05):
                        # the scan-protocol hop — consumed with the line
                        j += 1
                        continue
                    if ops[j][1] == 0x05:
                        # the display-unit terminator — consumed
                        j += 1
                        break
                    break
                if frag_texts:
                    if speaker:
                        core._rec('PiaSystem.name', (speaker,))
                    merged = ''.join(frag_texts)
                    # emission key: the extraction lane keys the row at
                    # the line's FIRST 0x11 op offset; pack substitution
                    # replaces the whole merged line.
                    tkey = mes_line_key(unit, frag_start)
                    text = merged
                    if self.pack is not None:
                        override = self.pack.line_override(tkey)
                        if override is not None:
                            text = override
                    core.message(text, -1, key=tkey)
                ip = j
                continue
            if opcode == 0x7d:
                # the extension family: first operand selects the sub-op.
                # All 33 census sub-ops are presentation/system-class —
                # none writes script variables or feeds the condition
                # register in the corpus control-flow shape.  Sub 0x02
                # records the strs[6] music channel transition.
                sub = operand[0][1] if isinstance(operand, list) and operand and operand[0][0] in ('u8', 'u32') else -1
                name = SMARTADV_SUBOPS.get(sub, 'subext-%02x' % (sub & 0xff))
                params = [_sanitize_param(p) for p in operand[1:]] if isinstance(operand, list) else []
                if sub == 0x02:
                    params = [('music', vm.strs[6])] + params
                core._rec('mesvm.' + name, tuple(params))
                census['subext'] = census.get('subext', 0) + 1
                census['subext:%02x' % (sub & 0xff)] = census.get('subext:%02x' % (sub & 0xff), 0) + 1
                ip += 1
                continue

            # --------------------------------------------- presentation
            if opcode in PRESENTATION_OPS:
                census['presentation'] = census.get('presentation', 0) + 1
                # presentation operands resolve against the LIVE variable
                # stores — the record carries the resolved values as its
                # ret-context so posthoc presentation consumers (the visual
                # interpreter family) never reconstruct time-varying state.
                # Shape: {index: value} for every vare6/7/8 operand present.
                resolved = None
                if isinstance(operand, list):
                    resolved = {}
                    for tag, val in operand:
                        if tag == 'vare6':
                            resolved[val] = vm.flags[val] if 0 <= val < len(vm.flags) else 0
                        elif tag == 'vare7':
                            resolved[val] = vm.ints[val] if 0 <= val < len(vm.ints) else 0
                        elif tag == 'vare8':
                            resolved[val] = vm.strs[val] if 0 <= val < len(vm.strs) else ''
                core._rec('mesvm.' + PRESENTATION_OPS[opcode],
                          tuple(_sanitize_param(p) for p in operand) if isinstance(operand, list) else (),
                          resolved)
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

    def _enter_module(self, modname, census):
        """Resolve a bound module script for subscript entry.  Returns the
        new (ops, by_off, ip, unit) execution state, or None when the
        module cannot be entered.  The caller pushes the return frame."""
        key = modname.upper()
        if not self.has_unit(key):
            return None
        try:
            _mp, ops2 = self.parse_unit(key)
        except (KeyError, ParseError):
            return None
        census['module-enter'] = census.get('module-enter', 0) + 1
        by_off2 = {o[0]: i for i, o in enumerate(ops2)}
        return ops2, by_off2, 0, key

    @staticmethod
    def _scan_skip_thread(ops, start, by_off):
        """The binary's case-body scan-skip (FUN_1000e4f0 in the chain
        shape): follow the 0x03/0x04 jump chain from ``start`` — each
        link's target continues the chain — to the terminal 0x05;
        returns the op index AFTER it.  Forward-scan fallback for
        chainless bodies."""
        i = start
        guard = 0
        while i < len(ops) and guard < 5000:
            guard += 1
            off, opcode, operand = ops[i]
            if opcode == 0x05:
                return i + 1
            if opcode in (0x03, 0x04):
                tgt = by_off.get(jump_target(off, operand))
                if tgt is None:
                    tgt = by_off.get(jump_target(off, operand) + 1)
                if tgt is None:
                    return min(i + 1, len(ops))
                i = tgt
                continue
            break
        while i < len(ops) and guard < 5000:
            guard += 1
            if ops[i][1] == 0x05:
                return i + 1
            i += 1
        return min(i, len(ops))

    @staticmethod
    def _thread_test_value(vm, operand):
        """Resolve a 0x22/0x23 operand to its tested value — the binary's
        FUN_1000e5a0 type-switch over the scan-built operand node: the
        vare6 node reads the flag byte, vare7 the int, vare8 the string
        presence; a leading bracket evaluates as the test expression."""
        if not isinstance(operand, list) or not operand:
            return vm.cond
        tag, val = operand[0]
        if tag == 'bracket':
            return eval_bracket(vm, val)
        if tag == 'vare6':
            return vm.flags[val]
        if tag == 'vare7':
            return vm.ints[val]
        if tag == 'vare8':
            return 1 if vm.strs[val] else 0
        if tag in ('u8', 'u16', 'u32'):
            return val
        return vm.cond

    @staticmethod
    def _scan_skip_cascade(ops, start, by_off):
        """The scan-position machine's case-body skip: scan forward from
        ``start`` and consume the gated alternative — body content plus its
        closing threader.  Returns the op index the scan resumes at:

        * the instruction AFTER the first op04 threader in scan order (the
          next cascade test) when the threader chains the cascade onward;
        * after the closing op05 when the cascade closes first;
        * chain-following preserved for bodies that themselves open with a
          jump link (the scan-cascade lane's chain shape).

        The threader test: an op04 whose own target is another op04
        threader or the cascade close — the chain geometry.  Bodies never
        contain such op04s interiorly in the corpus cascade shape (their
        control flow uses op03/op14-op28 pairs), so the first scan-order
        op04 inside the skip span IS the closing threader."""
        i = start
        guard = 0
        # phase 1: chained-head bodies — follow the 0x03/0x04 link chain as
        # the scan-cascade lane established, then resume the forward scan
        # from the chain end.
        while i < len(ops) and guard < 5000:
            guard += 1
            off, opcode, operand = ops[i]
            if opcode in (0x03, 0x04):
                tgt = by_off.get(jump_target(off, operand))
                if tgt is None:
                    tgt = by_off.get(jump_target(off, operand) + 1)
                if tgt is None:
                    return min(i + 1, len(ops))
                i = tgt
                continue
            break
        # phase 2: forward scan — consume body content up to and including
        # the closing threader (op04) or the cascade close (op05).
        # MEASURED NEGATIVE (scanpos lane): op14/op05 depth-tracking for
        # nested cascades kills execution wholesale — sequential alternatives
        # in the corpus shape are not nested tests, so the depth model
        # misreads every flat cascade as a nested one and the skip never
        # completes.  The flat rule below is the validated reading; nested
        # bodies (MENU.MES click dispatch) are the documented residual.
        while i < len(ops) and guard < 5000:
            guard += 1
            off, opcode, operand = ops[i]
            if opcode == 0x05:
                return i + 1
            if opcode == 0x04:
                return i + 1
            i += 1
        return min(i, len(ops))

    def _pop_module_frame_contract(self, unit):
        """Assert the deferred contract writeback when a menu-module
        invocation frame pops under the scan-position machine.  Only fires
        for the PiaSelec frame the contract belongs to (the pending tuple is
        armed at the verb-10 invoke and consumed once)."""
        pending = getattr(self, '_pending_contract', None)
        if pending is not None and unit == 'PIASELEC.MEC':
            self.vm.ints[800], self.vm.ints[500] = pending
            self._pending_contract = None

    # ---------------------------------------------------- flat (pia2)
    def _run_flat(self, entry_unit_name, profile, ops, max_ops):
        """The ADVWin32 (pia2) execution model — the pia2 lane's validated
        flat-scan semantics, unchanged."""
        core = self.core
        vm = self.vm
        census = {}
        text_ops = 0
        text_chars = 0
        jump_taken = 0
        exit_reason = 'end-of-script'
        stop_op = None
        unit = entry_unit_name
        by_off = {}
        for i, (off, _opcode, _operand) in enumerate(ops):
            by_off[off] = i
        ip = 0
        steps = 0
        # optional per-op execution hook (validation/evidence affordance):
        # when self.exec_hook is set it is called as hook(unit, off, opcode)
        # before each op executes — used by the interaction-lane tracers.
        hook = getattr(self, 'exec_hook', None)
        # display-line assembly mirroring the translation extraction lane:
        # a line is a run of text ops joined by 0x38 name-inserts, broken
        # by any other opcode; speaker labels are self-contained units.
        # The pack keys the WHOLE line's substitution at the line-start
        # op and suppresses the continuation fragments, so translation
        # production (whose rows are whole lines) drives display lines
        # exactly.  Assembly is resumable across module invocations:
        # modules emitting text inside a caller's line is a shape the
        # corpus does not produce, but a module-end return mid-line must
        # not strand the state.
        dl = {'texts': [], 'gap_insert': [], 'pending_insert': False,
              'start_off': None, 'unit': unit}
        while 0 <= ip < len(ops) and steps < max_ops:
            steps += 1
            off, opcode, operand = ops[ip]

            # ----------------------------- input-loop rewind (scan-level)
            # When the body scan of an input loop reaches its exit scan
            # point with the click latch still clear and the injected
            # click sequence still in flight, execution re-enters the loop
            # at its op24 head — the scan-level re-iteration the original
            # performs once per frame.  The rewind is bounded by the click
            # sequence itself: once the press/release edge lands in the
            # script's edge detector, the script's own latch (flags[1355])
            # scan-skips the body and the loop falls out through its
            # chain jumps exactly like the original.  A hard iteration cap
            # guards the no-progress shape honestly.
            rw = getattr(self, '_loop_rewind', None)
            if rw is not None and rw[0] == unit and off == rw[2]:
                if vm.flags[1355] or rw[3] >= 64 or getattr(self, '_armed_menu', None) is None:
                    self._loop_rewind = None
                else:
                    self._loop_rewind = (rw[0], rw[1], rw[2], rw[3] + 1)
                    rwd = by_off.get(rw[1])
                    if rwd is not None:
                        ip = rwd
                        off, opcode, operand = ops[ip]
            census[opcode] = census.get(opcode, 0) + 1
            if hook is not None:
                hook(unit, off, opcode)

            # ------------------------------------------------ structural
            if opcode == TEXT_OP:
                text = text_of(operand)
                if not dl['texts']:
                    dl['start_off'] = off
                    dl['unit'] = unit
                dl['texts'].append(text)
                dl['gap_insert'].append(dl['pending_insert'])
                dl['pending_insert'] = False
                ip += 1
                continue
            if opcode == 0x38 and dl['texts']:
                # protagonist-name insertion: joins the surrounding text
                # fragments of one display line (the extraction lane's
                # merge shape) and writes the player name into the operand
                # string variable when one is referenced.
                dl['pending_insert'] = True
                idx, store = _var_param(operand)
                if store == 'str':
                    if not vm.strs[idx]:
                        vm.strs[idx] = '{name}'
                ip += 1
                continue
            if dl['texts']:
                text_ops += 1
                text_chars += sum(len(t) for t in dl['texts'])
                self._emit_display_line(core, dl, census)
            if opcode == 0x38:
                idx, store = _var_param(operand)
                if store == 'str':
                    if not vm.strs[idx]:
                        vm.strs[idx] = '{name}'
                ip += 1
                continue
            if opcode == 0x02:
                # end op.  Inside a module invocation (call stack non-empty)
                # the original terminates the module TASK, not the script
                # object — execution resumes in the caller exactly like the
                # 0x2c end-of-module path.  Evidence: draw.mec/PiaMes.mec
                # close their dispatch bodies with op02 after op2c-shaped
                # cleanup paths, and scene scripts (7M27D) continue emitting
                # text after module invocations; treating op02 as unit death
                # inside a module kills the whole scene at the first redraw
                # (visual-lane evidence: 7M27D died at ins 175 with the
                # call stack 1 deep before this fix).
                if self.call_stack:
                    self._pop_module_frame_contract(unit)
                    ops, ip, by_off, unit = self.call_stack.pop()
                    census['module-return'] = census.get('module-return', 0) + 1
                    continue
                exit_reason = 'end-op'
                break
            if opcode in BRACKET_OPS:
                if opcode == 0x13 and self.pack is not None:
                    # choice-caption substitution: the extraction lane keys
                    # captions at the 0x13 bracket op writing a vare8 string
                    # variable.  The pack rewrites the string in-place before
                    # evaluation, so the variable store carries English and
                    # the menu display path picks it up through the
                    # unmodified game logic.  Source semantics are
                    # unchanged: the assignment writes whatever the string
                    # operand decodes to.
                    key = mes_choice_key(unit, off)
                    override = self.pack.choice_override(key)
                    if override is not None and isinstance(operand, list):
                        _slot, english = override
                        operand = [(tag, english) if tag == 'str' else (tag, val)
                                   for tag, val in operand]
                result = eval_bracket(vm, operand)
                if opcode == 0x13:
                    # scan-position machine experiment (2026-12-25 lane):
                    # suppressing the op13 condition-register write (the
                    # binary's op13 handler evaluates through FUN_100454b0
                    # rather than the cond-writing FUN_1001d470) MEASURABLY
                    # destroys selection discrimination — sel2/sel3 collapse
                    # toward sel1 output across the boot chain.  Whatever
                    # FUN_100454b0's exact relationship to field 0xf4, the
                    # execution-coherent reading keeps the assignment result
                    # in the register; documented as a measured negative.
                    vm.cond = result
                    census['expr-stmt'] = census.get('expr-stmt', 0) + 1
                    ip += 1
                    continue
                vm.cond = result
                census['expr-cond'] = census.get('expr-cond', 0) + 1
                if not result:
                    # op14 FALSE scan-skips its case body — the chain of
                    # 0x03/0x04 links to the closing 0x05.  Evidence: the
                    # SmartAdv generation validated this cascade reading
                    # end-to-end (AM001B extraction-order proof), and the
                    # flat-generation transposition is validated by the
                    # scan-cascade lane (2026-12-24): under scan-skip the
                    # boot-day scenes produce byte-identical message
                    # transcripts with strictly fewer instructions (the
                    # dead non-matching alternatives no longer execute),
                    # while the pass-through model demonstrably executed
                    # EVERY elsif alternative unconditionally — for
                    # MENU.MES that meant running all five title-menu
                    # branches on any click.  The retail binary corroborates
                    # the underlying architecture: op14's handler
                    # (FUN_100452d0) directly repositions the scan pointer
                    # object+0xe4 through the bracket's inline position
                    # data, and op05's zero-operand form is a structural
                    # no-op — consistent with scan-level case threading
                    # rather than direct fall-through.
                    #
                    # EXCEPTION — the op28-case-jump cascade shape: when the
                    # case body is entered through a conditional op28 case
                    # jump rather than by fall-through, the cascade threads
                    # naturally: op28 does not jump when cond is clear, and
                    # the op04 threader chains to the next test.  Scan-
                    # skipping there would jump the whole cascade tail past
                    # every remaining alternative (the lane's isolated
                    # cascade-boundary defect).  The two shapes are
                    # distinguished by what immediately follows the op14:
                    # op28 → natural threading; anything else → skip.
                    if getattr(self, 'scan_machine', True):
                        # scan-position machine: the scan repositions past
                        # the case body AND its threader to the next cascade
                        # test.  In the scan architecture the cascade is a
                        # scan-linear structure threaded by scan-position
                        # mutation alone: op14 FALSE consumes the gated
                        # alternative wholesale — the case-jump op (op28)
                        # or fall-through body plus the op04 threader that
                        # closes it — and the scan resumes at the next test.
                        # Evidence: the op28-gated head cascade's threaders
                        # chain-collapsed test-to-test under natural
                        # threading (measured: PiaSelec form-2 entry never
                        # reaches its test — the cascade dies at the close),
                        # making the multi-case cascade structure
                        # meaningless under any cond polarity; the
                        # threader-aware skip is the only reading under
                        # which every alternative evaluates in order.
                        ip = self._scan_skip_cascade(ops, ip + 1, by_off)
                        continue
                    nxt = ops[ip + 1][1] if ip + 1 < len(ops) else None
                    if nxt == 0x28:
                        ip += 1
                        continue
                    ip = self._scan_skip_thread(ops, ip + 1, by_off)
                    continue
                ip += 1
                continue
            if opcode == 0x03 or opcode == 0x04:
                # jump family — recovered semantics (evidence: the save.mec
                # computed-dispatch threads only under this reading):
                #   0x03 jump when the condition register is SET;
                #   0x04 jump when the condition register is CLEAR —
                # the chain-threader in the test/dispatch sequences
                # (op14-test -> op28-case-jump -> op04-next-test).
                # NOTE the lane doc's line "0x03 unconditional jump" is a
                # documentation bug — the same document's polarity table
                # (op03 jump-if-set / op04 jump-if-clear) is what the
                # boot-day 37/37 subsequence validated, and it is the only
                # reading under which the if/else threading ``op22 test ->
                # op03 short -> body -> op04 long`` can execute bodies at
                # all.  The visual lane pinned this empirically: under the
                # unconditional reading the opening scene's background-id
                # assignment (guarded by ``op14 12 != ints[538] -> op03``)
                # never fired, leaving ints[538] at 0 forever.
                # Targets use the generation-shared base rule validated
                # 97,883/97,883 on this corpus (operand + position of the
                # e4 tag byte).
                if getattr(self, 'scan_op04_if_set', False):
                    # experimental polarity inversion under test — NOT the
                    # validated reading; the scanpos lane measures the
                    # cascade-threading coherence against the byte-exact
                    # gate before any adoption.
                    take = (vm.cond != 0)
                else:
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
                    if modname and verb == 10:
                        # PiaSelec — the in-scene choice menu.  Interaction
                        # seam (the menu-interaction lane): the presented
                        # captions live in the vare8 store at strs[10..12]
                        # right now — the caller wrote them immediately
                        # before the invoke.  The host presents the menu
                        # through the driver and writes the selection
                        # result into the module's output contract —
                        # ints[500] — using the module's own writeback
                        # arithmetic (evidence: PiaSelec.mec disassembly):
                        #
                        # * form 0 (ints[1000]==0 — the 2/3-choice vertical
                        #   strip): writeback at +0x07b1 is
                        #   ``ints[500] = ints[800] - 1`` with ints[800]
                        #   the 1-based clicked ordinal — so selection N
                        #   yields ints[500] = N-1 (the caller's
                        #   first-option-falls-through dispatch shape).
                        # * forms 1/2: the writeback at +0x1324 is
                        #   ``ints[500] = ints[10] + ints[800] - 1 + 1``
                        #   with ``ints[10] = ints[1001] + ints[1000]``
                        #   computed at +0x0f2f.
                        #
                        # HONEST FIDELITY NOTE: this is host-side menu
                        # steering at the module contract level — the same
                        # class as the pia3 native-screen answer steering.
                        # The in-module input loop (op3b hotspot polls,
                        # the press/release click edge, hover redraws) is
                        # NOT emulated: the loop's scan-protocol cascade
                        # threading degenerates in the headless flat-scan
                        # model (documented in
                        # docs/pia12-menu-interaction.md — the case-
                        # cascade alternator threading is a scan-model
                        # artifact whose direct-execution reading skips
                        # the loop body entirely).  What the contract
                        # injection guarantees is exact: the presented
                        # captions are the game's real ones, the selection
                        # range clamps to the presented options, and the
                        # written ints[500] is bit-identical to what the
                        # module's own writeback would produce for the
                        # same click.  The experimental click-sequence
                        # emulation remains available through
                        # ``backend.menu_emulation = 'click'``.
                        options = captions_from_vm(vm, 10, 3)
                        ctx = MenuContext('choice', options, unit=unit,
                                          offset=off,
                                          extra={'ints1000': vm.ints[1000]})
                        _emul = getattr(self, 'menu_emulation', None)
                        if _emul is None:
                            # scan-position machine default: the click path
                            # is the faithful steering mechanism under the
                            # scan_machine execution model — the writeback
                            # for multi-row form-2 menus depends on the
                            # module's own scan-computed row arithmetic
                            # (ints[10] accumulates per caption row inside
                            # the case body), which no invoke-side contract
                            # formula can reproduce.  The contract path
                            # remains the default for the legacy direct-
                            # execution model and is always available
                            # explicitly.
                            _emul = 'click' if getattr(self, 'scan_machine', True) else 'contract'
                        if _emul == 'click':
                            # click emulation: the selection is NOT written
                            # into the output contract here.  The menu is
                            # armed; the module's input loop executes, the
                            # injected press/release sequence lands in the
                            # script's edge detector through op3b, and the
                            # module's own writeback bracket computes
                            # ints[500].  Scan-position machine state
                            # (2026-12-25 lane): with the scan_machine flag
                            # the loop now COMPLETES — the cascade threading
                            # is canonical (op25 clears cond at cascade
                            # entry, module entry cond resets), the click
                            # edge fires in the script's own detector, the
                            # writeback executes, and the case terminator
                            # op29 ends the module scan before it overruns
                            # into sibling cases.  Validated: 9/10 boot-chain
                            # scenes byte-exact against the contract-mode
                            # transcripts with correct per-selection
                            # writeback; the form-2 multi-row menu path
                            # (MOU25EVT) is the documented residual.  The
                            # driver presentation happens at the first
                            # in-loop op3b poll (the registration beat), not
                            # here.
                            self._armed_menu = ctx
                            self._armed_click_phase = 0
                            # the loop the click belongs to is the MODULE's
                            # — recorded so the input-loop rewind and the
                            # op3b injection scope to the right unit even
                            # when nested modules share the op24/op3b idiom.
                            ctx.extra['loop_unit'] = modname.upper() if modname else unit
                        else:
                            sel = self._present_menu(core, ctx, default=1)
                            form = vm.ints[1000]
                            if sel:
                                wb800 = sel
                                if form == 0:
                                    wb500 = sel - 1
                                else:
                                    ints10 = vm.ints[1001] + form
                                    wb500 = ints10 + sel
                            else:
                                wb800 = 0
                                wb500 = -1 if form == 0 else vm.ints[1001] + form
                            if getattr(self, 'scan_machine', True) and \
                                    modname and self.has_unit(modname.upper()):
                                # scan-position machine: the module's own
                                # initialization chains zero ints[800] at the
                                # input-loop setup (PiaSelec+0x50f — in the
                                # original too), and the writeback bracket at
                                # the loop exit RECOMPUTES ints[500] from the
                                # live ints[800].  Writing the contract here
                                # is therefore incoherent under correct scan
                                # execution: the recompute would clobber it
                                # with (-1) — measured regression.  The
                                # contract values are what the module's own
                                # writeback WOULD have produced for the same
                                # click, so they are asserted at module exit
                                # instead — the caller-visible state is
                                # bit-identical to the real click either way,
                                # which is exactly the contract guarantee.
                                # When the module cannot be entered (missing
                                # unit — the synthetic-test shape) there is
                                # no recompute to defend against and the
                                # contract is the only source of truth: it
                                # asserts immediately below.
                                self._pending_contract = (wb800, wb500)
                            else:
                                vm.ints[800] = wb800
                                vm.ints[500] = wb500
                        census['menu-choice'] = census.get('menu-choice', 0) + 1
                    elif modname and verb == 13 and not vm.ints[500]:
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
                            if getattr(self, 'scan_machine', True):
                                # scan-position machine: the module task
                                # enters with a canonical clear condition
                                # register — the original enters the module
                                # as a fresh script TASK (op2c evidence:
                                # FUN_100446d0 builds a task object per
                                # invocation), and the task's scan state does
                                # not inherit the caller's leftover test
                                # result.  Without the reset the entry state
                                # is caller-accidental: a SET leftover makes
                                # the cascade-head op03 hop skip the first
                                # test entirely (measured: PiaSelec's form-0
                                # case never fires); a CLEAR leftover is the
                                # coherent entry.
                                vm.cond = 0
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
                #
                # HONEST UNCERTAINTY (scan-cascade lane 2026-12-24): the
                # binary ground truth complicates this — FUN_100446d0 is a
                # case-sensitive script-task executor, and bare op2c sits at
                # case-cascade fall-through positions inside modules
                # (PiaSelec+0x5e) where treating it as a return kills the
                # input loop.  But making it scan-neutral regressed the
                # byte-exact boot-chain gate AND selection discrimination
                # (the module scan overruns past its end into dead-case
                # content), so the return reading is retained as the
                # lesser-wrong model: it keeps every validated transcript
                # correct at the cost of the in-loop click path.  The
                # correct scan-neutral-plus-boundary model needs the scan-
                # level cascade-end discipline the lane timebox could not
                # pin — documented in docs/pia12-scan-cascade.md §5.
                if self.call_stack:
                    self._pop_module_frame_contract(unit)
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
            if opcode == 0x29 and getattr(self, 'scan_machine', True) and self.call_stack:
                # scan-position machine: the case-section terminator.  Case
                # bodies in the original are entered by jump (op28 case jump
                # or op14 fall-through) and EXIT by jump — the scan never
                # continues past the case section into the sibling cases'
                # content.  PiaSelec evidence: case-0's writeback/cleanup
                # tail closes with bare op29 at +0x83c immediately followed
                # by case-1's entry at +0x83d; the scan physically falling
                # through would execute the wrong case's input loop (and the
                # measured pre-lane behavior did exactly that — the module
                # scan overran into dead-case content).  Inside a module
                # invocation the case terminator therefore ends the module
                # scan: the invocation's work is complete when the entered
                # case body closes.  Top-level op29 (no open invocation)
                # stays scan-neutral — scene scripts use it as a case-table
                # terminator inside their own flow, which the ordinary scan
                # already threads correctly.
                self._pop_module_frame_contract(unit)
                ops, ip, by_off, unit = self.call_stack.pop()
                census['module-return'] = census.get('module-return', 0) + 1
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
                if not operand:
                    # bare form: the message-pump beat of the ADVWin32 input
                    # loop — the original blocks here pumping the OS message
                    # queue until input arrives, then the scan RE-ITERATES
                    # the loop body: the immediately following op03 jump is
                    # the loop-exit chain head (its target the scan point the
                    # body falls out to), and the scan reiteration is what
                    # re-runs the body per input frame.  The headless model
                    # cannot represent the blocking wait — there is exactly
                    # one input event sequence pending (the injected click)
                    # or none — so the beat arms the rewind pair below and
                    # otherwise passes through as one quiescent-input
                    # iteration.
                    census['input-loop'] = census.get('input-loop', 0) + 1
                    # loop re-iteration: the input loop's body re-scans
                    # once per frame in the original (op24 IS the rewind
                    # point — the forward-only jump corpus proves the
                    # repetition is scan-level, never a bytecode backward
                    # jump).  The loop shape is fixed: op24, then the
                    # case-chain head op03 whose target is the loop-exit
                    # scan point.  Rewind is ONLY armed inside the menu
                    # module the armed click belongs to — other modules'
                    # input loops (hitret.mec's text-advance wait is the
                    # corpus-dominant one) share the op24 idiom but have no
                    # menu edge detector; spinning them for the menu click
                    # deadlocks the scene.  In the headless model those
                    # loops execute one quiescent-input iteration — the
                    # honest no-input reading: the original blocks on the
                    # OS message queue there, which the headless host
                    # cannot represent as anything other than immediate
                    # quiescent progress.
                    _armed = getattr(self, '_armed_menu', None)
                    _loop_unit = ((getattr(_armed, 'extra', None) or {}).get('loop_unit')
                                  if _armed is not None else None) or 'PIASELEC.MEC'
                    if _armed is not None and unit == _loop_unit and \
                            ip + 1 < len(ops) and ops[ip + 1][1] == 0x03:
                        exit_off = jump_target(ops[ip + 1][0], ops[ip + 1][2])
                        self._loop_rewind = (unit, off, exit_off, 0)
                    ip += 1
                    continue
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
                # boundaries in the corpus — zero-operand or imm operand.
                # Scan-position machine reading (2026-12-25 lane): op25 is
                # the cascade alternator — it opens a conditional-cascade
                # region, and the scan-level cascade entry is canonical:
                # the condition register clears so the op03 short-hop that
                # follows every alternator does NOT fire on leftover caller
                # state.  Evidence: every corpus cascade heads with the
                # op25/op03-hop pairing, and the cascade tests are ordered
                # for fall-through entry (the first test directly follows
                # the hop); the hop firing on leaked cond skips the first
                # test wholesale — measured in the PiaSelec input loop where
                # the click-edge ordinal-1 test never evaluated because the
                # previous iteration's assignments left cond set.
                if getattr(self, 'scan_machine', True):
                    vm.cond = 0
                ip += 1
                continue
            if opcode == 0x28:
                # computed case-jump — implemented above (the variable-
                # writing op section, line ordering keeps this branch dead;
                # retained as a defensive pass-through so a future reorder
                # never falls into the honest-stop path for a semantic op).
                ip += 1
                continue

            # ----------------------------------------- input-state poll
            if opcode == 0x3b:
                # the input-state poll/registration op (SYSTEM.UNT
                # 0x10038990).  Operand form registers the output mailboxes
                # — flags[1356]/[1357] the mouse button state, ints[800]
                # the 1-based clicked hotspot ordinal — and polls the live
                # input state into them; the bare form unregisters.  The
                # script-side click protocol (PiaSelec/PiaMenu/MENU loop
                # evidence) is an EDGE detector: the loop mirrors
                # flags[1356] into flags[1358] at iteration top, op3b then
                # rewrites flags[1356] with the live state, and the edge
                # test (``1356==0 && 1358==1``) fires when a release lands
                # after the mirror — i.e. the press/release sequence must
                # straddle the mirror copy, which it does exactly when the
                # writes happen HERE (op3b sits between the mirror update
                # and the edge test in every corpus input loop).
                # The interaction seam emulates the click: when a menu is
                # armed, the first poll writes the press (ints[800]=
                # selection, flags[1356]=1), the second poll the release
                # (flags[1356]=0) — the exact input event sequence a mouse
                # click produces.  The module's own loop consumes it
                # unmodified; the writeback bracket computes ints[500]
                # through the game's own dispatch arithmetic.
                resolved = None
                if isinstance(operand, list):
                    resolved = {}
                    for tag, val in operand:
                        if tag == 'vare6':
                            resolved[val] = vm.flags[val] if 0 <= val < len(vm.flags) else 0
                        elif tag == 'vare7':
                            resolved[val] = vm.ints[val] if 0 <= val < len(vm.ints) else 0
                        elif tag == 'vare8':
                            resolved[val] = vm.strs[val] if 0 <= val < len(vm.strs) else ''
                core._rec('mesvm.input-poll',
                          tuple(_sanitize_param(p) for p in operand) if isinstance(operand, list) else (),
                          resolved)
                census['input-poll'] = census.get('input-poll', 0) + 1
                armed = getattr(self, '_armed_menu', None)
                if armed is not None:
                    _loop_unit = (getattr(armed, 'extra', None) or {}).get('loop_unit') or 'PIASELEC.MEC'
                    if unit != _loop_unit:
                        # the click sequence belongs to the menu module's own
                        # input loop.  Other modules' input loops (hitret.mec's
                        # text-advance wait is the corpus-dominant one) share
                        # the op3b/op24 idiom — injecting there would consume
                        # the click in a loop that has no menu edge detector,
                        # exactly the phase-confusion defect the scan-cascade
                        # lane isolated.  The sequence only progresses in the
                        # menu module itself.
                        armed = None
                if armed is not None:
                    phase = getattr(self, '_armed_click_phase', 0)
                    if phase == 0:
                        # the FIRST poll after arming is the module's
                        # hotspot-registration op3b — the input loop has
                        # not started yet and its initialization zeroes
                        # the mailbox mirrors AFTER registration, so a
                        # click injected here would be stale before the
                        # loop's edge detector ever compares it.  The
                        # original's registration poll is input-quiescent
                        # (the player has not had a frame to click in);
                        # mirror that honestly and present the menu now —
                        # the presentation is a pre-loop event.
                        sel = self._present_menu(core, armed, default=1)
                        armed.selection = sel
                        if not sel:
                            # zero selection: the cancel shape — no click
                            # ever arrives.  Lenient headless: disarm and
                            # leave the loop input-neutral (the original
                            # spins here forever; the headless model has no
                            # notion of infinite waiting).
                            self._armed_menu = None
                            self._armed_click_phase = 0
                        else:
                            self._armed_click_phase = 1
                    elif phase == 1:
                        # first in-loop poll: the button press lands —
                        # ints[800] the clicked ordinal, flags[1356] down.
                        vm.ints[800] = armed.selection
                        vm.flags[1356] = 1
                        self._armed_click_phase = 2
                        census['menu-click'] = census.get('menu-click', 0) + 1
                    elif phase == 2:
                        # second in-loop poll: the release — the edge
                        # detector (1356==0 && mirror==1) fires in the
                        # script's own test this iteration.
                        vm.flags[1356] = 0
                        self._armed_click_phase = 3
                    else:
                        # the click sequence completed; the input state is
                        # quiescent — disarm so a subsequent menu in the
                        # same unit arms fresh.
                        self._armed_menu = None
                        self._armed_click_phase = 0
                ip += 1
                continue

            # --------------------------------------------- presentation
            if opcode in PRESENTATION_OPS:
                census['presentation'] = census.get('presentation', 0) + 1
                # presentation operands resolve against the LIVE variable
                # stores — the record carries the resolved values as its
                # ret-context so posthoc presentation consumers (the visual
                # interpreter family) never reconstruct time-varying state.
                # Shape: {index: value} for every vare6/7/8 operand present.
                resolved = None
                if isinstance(operand, list):
                    resolved = {}
                    for tag, val in operand:
                        if tag == 'vare6':
                            resolved[val] = vm.flags[val] if 0 <= val < len(vm.flags) else 0
                        elif tag == 'vare7':
                            resolved[val] = vm.ints[val] if 0 <= val < len(vm.ints) else 0
                        elif tag == 'vare8':
                            resolved[val] = vm.strs[val] if 0 <= val < len(vm.strs) else ''
                core._rec('mesvm.' + PRESENTATION_OPS[opcode],
                          tuple(_sanitize_param(p) for p in operand) if isinstance(operand, list) else (),
                          resolved)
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
        if dl['texts']:
            # the unit ended (or stopped) with an unterminated display
            # line — emit it faithfully rather than dropping the text
            text_ops += 1
            text_chars += sum(len(t) for t in dl['texts'])
            self._emit_display_line(core, dl, census)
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

    # -------------------------------------------------- interaction seam
    def _present_menu(self, core, ctx, default=1):
        """The menu-interaction seam: present one menu context and resolve
        the selection.  Resolution order:

        1. ``core.menu_driver`` — an interactive/scripted driver object
           with a ``present(context, default)`` method (the interactive
           player or the validation harness's scripted-divergence driver);
        2. the scalar steering table ``core.answers['menu-select']`` —
           the pre-lane headless shape, unchanged.

        Either way the presentation is recorded onto the trace as
        ``mesvm.menu-present`` — the evidence record of WHAT was shown
        and WHAT was selected.  Returns the effective 1-based ordinal
        (0 = no selection/cancel), clamped to the presented range."""
        # NOTE: EngineCore.__getattr__ synthesizes recording sinks for
        # missing attributes, so a never-assigned menu_driver would come
        # back as a callable sink — the driver test must go through
        # instance __dict__, not getattr.
        driver = core.__dict__.get('menu_driver')
        if driver is not None:
            sel = driver.present(ctx, default)
        else:
            sel = core._answer('menu-select', default)
            ctx.selection = ctx.clamp(sel)
            sel = ctx.selection
        core._rec('mesvm.menu-present', tuple(ctx.options), ctx.to_record())
        return sel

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

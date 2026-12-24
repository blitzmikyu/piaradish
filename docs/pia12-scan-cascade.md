# pia1/pia2 scan-cascade execution semantics — the conditional-threading recovery

Date: 2026-12-24. Lane: scan-cascade execution semantics (the menu interaction
lane's documented highest-value runtime correctness gap). Companion evidence:
`evidence/scan-cascade-0001/`. Implementation: `piaradish/backends/mesvm.py`
(op14 scan-skip + op28-cascade exception + input-loop rewind scaffold),
`piaradish/mesexec.py` (signed dword comparisons).

## 0. What this lane is

The menu-interaction lane (2026-12-24) isolated the mesvm generation's core
runtime correctness gap: **the op25/op03/op04 alternator threading mis-executes
under direct flat-scan execution**, blocking both in-loop click emulation and
the elsif-chain discrimination cascades (ints500==1/==2 comparisons) from
branching their bodies. This lane reverse-engineers the correct scan semantics
from the retail SYSTEM.UNT binary, implements them in mesvm, and validates
against the byte-exact boot-chain regression gate.

The lane's verdict is a **partial pass with the core win validated**: the op14
conditional scan-skip is correct and byte-exact-gated; the signedness defect is
fixed; the cascade threading mechanism is fully mapped. The in-loop click
emulation advances (the menu-form cascade now threads correctly test-to-test,
the injection scaffolding is in place) but does not complete — writeback reads
(0,0) for all selections because the op2c scan-model boundary kills the loop
before the click edge lands. That residual is isolated precisely and documented
for the follow-up.

## 1. The scan architecture — what the retail binary actually does

Reversed from SYSTEM.UNT (Ghidra, pia2 ADVWin32 generation). The interpreter is
NOT a direct-execution VM — it is a **scan-position machine**:

* **FUN_1001de60** is the per-frame interpreter step. Each frame: the operand
  pre-scan (FUN_1001d9d0) builds a linked list of typed operand nodes from the
  e2/e3/e4/e5/e6/e7/e8 tags at the current scan position, then dispatches the
  opcode through the handler table (`param_1[0xb] + opcode*4` — table at
  0x1005050c indexed by opcode byte, contiguous entries 0x00-0x7b).
* **The scan position is object field 0xe4** (dword index 0x39); the script
  buffer base is 0xe0/0x38. op14's handler (**FUN_100452d0**) directly
  repositions the scan pointer through the bracket's inline position data —
  control flow is scan-position mutation, not a program-counter branch in the
  direct-execution sense.
* **op05's zero-operand form is a structural no-op** (FUN_100337f0's loop never
  executes with no operand nodes) — consistent with scan-level case threading
  where op05 is the cascade-close marker the scan consumes, not an executable
  control op.
* **op25** (FUN_1002cc20) is the scan-text-injection / cascade alternator: it
  formats numeric/string operand values into the scan stream and re-invokes
  the scan — the dynamic-content insertion mechanism, confirming the
  re-scannable-stream architecture. The forward-only jump corpus
  (**97,883/97,883 op03/op04 jumps are forward, zero backward jumps exist in
  the entire corpus**) proves repetition is scan-level, never a bytecode
  backward jump — the input loops re-scan rather than branch back.
* **op03/op04 write object fields 0x9f/0xa0** (scan-model jump/layout state),
  not a simple condition-register jump — the menu lane's binary evidence
  confirmed. These dual-use fields serve text layout in the render path and
  scan state in the control path; the direct-execution model's simplified
  jump-if-set/jump-if-clear reading is what the boot-chain validation actually
  proved behaviorally, and the lane retains it (see §4 honest residuals).

## 2. The cascade threading mechanism — fully mapped

The elsif-chain cascade structure (PiaSelec.mec menu-form dispatch, MOU25EVT.MES
head, MENU.MES title dispatch — all the same shape):

```
op25                    ; cascade alternator
op03 -> short           ; scan hop onto the first op04 threader
op14 test-A             ; conditional expression: ints[500]==1 etc
op28 case-target-A      ; conditional case jump (jumps when cond SET)
op04 -> next-threader   ; chains when cond CLEAR
op14 test-B
op28 case-target-B
op04 -> next-threader
...
op05                    ; cascade close
```

The threading semantics:

* **op14 TRUE**: the case body executes. For op28-gated bodies, op28 jumps
  (cond set) to the case target — execution enters the body there. For
  fall-through bodies (the dominant shape: 65% of op14s are followed by op13
  side-effect brackets), execution continues into the body directly.
* **op14 FALSE**: the case body must NOT execute. For op28-gated bodies the
  conditional op28 simply doesn't jump and the op04 threader chains to the
  next test — **natural threading, no skip needed**. For fall-through bodies
  the scan must skip the body — **the scan-skip**.
* **The op04 threaders chain** through one another (each op04 lands on the
  next) to the cascade close, taken when cond is clear.

### 2.1 The scan-skip rule implemented

```
op14 FALSE:
  if the immediately-following op is op28:  # case-jump-gated body
      fall through — op28/op04 thread the cascade naturally
  else:                                      # fall-through body
      scan-skip through the 0x03/0x04 chain to past the closing 0x05
```

The exception is the lane's correction of the naive scan-skip's cascade-
boundary defect: scan-skipping an op28-gated cascade jumped the whole cascade
tail past every remaining alternative. Evidence: PiaSelec's head cascade
threads test-to-test correctly only under the exception (isolated in
scan-cascade-0001).

## 3. Validation — the byte-exact gate

The gate shape: full message+menu-present transcripts per boot-chain scene
per selection, sha256-digested, compared pre-lane vs post-lane. **Byte-exact
transcripts with 30-35% fewer instructions is the strongest possible evidence
the scan-skip is correct**: identical output means no observable behavior
changed; fewer instructions means the eliminated execution was provably dead
(non-matching alternatives).

| scene | byte-exact | ins reduction |
|---|---|---|
| 7M27D sel1/sel2 | ✓ | 34%/32% |
| 7M27DN sel1/2/3 | ✓ | 35% |
| 7M28D sel1/2/3 | ✓ | 34% |
| MOU25EVT sel1 | ✓ | 35% |

**The MENU.MES branch-garbage proof** is the decisive correctness evidence:
pre-lane, the title menu emitted five incoherent messages (`上書きしますか？`
twice, `0円` — save-system text) because flat fall-through ran ALL FIVE
branches on one click. Post-lane: zero spurious messages — only the matching
branch executes. The pre-lane transcript was wrong-but-verbose; the post-lane
transcript is honest-and-empty (the in-script input loop awaits input the
contract seam does not inject — title-menu steering is follow-up work).

**Corpus gate**: 401/401 pia2 scripts execute to end-op with zero
failure-class stops under scan-skip. Tests: 292/292 green throughout.

### 3.1 Signedness correctness

`mesexec` dword comparisons now read signed: scripts encode negative literals
as u32 two's-complement (`u32:4294967295` = -1, the caption-count offset every
PiaSelec call site writes). The equality/ordering operators compare in the
signed reading, so the menu-form dispatch `ints[1001] == -1` in PiaSelec's
head evaluates correctly — pre-lane it compared unsigned and never matched.

## 4. The click-emulation advance — what works now

With the scan-skip + op28-cascade threading correct:

* The PiaSelec menu loop **executes further** (the op28-cascade threading
  corrects the head dispatch — the cascade threads test-to-test instead of
  skipping wholesale).
* The press/release click injection fires inside the module; the input-loop
  rewind scaffold (op24 scan-level re-iteration) is in place, scoped to the
  menu module so hitret.mec's text-advance loop no longer deadlocks.

**Residual — honest**: the click sequence does not complete for ANY selection
(writeback at module exit reads (0,0) across sel1/2/3 — verified). The
bare-op2c-as-module-return reading kills the loop at the case-cascade
fall-through position (PiaSelec+0x5e) before the release edge lands in the
script's edge detector. The click path is therefore experimental scaffolding,
not a working alternative to contract injection — the contract path remains
the correct steering mechanism, and the loop-execution advance is the lane's
progress toward the scan-model completion, honestly short of the full
in-loop click goal.

## 5. Honest residuals — the op2c scan-model boundary

The lane's hardest negative result, isolated precisely:

* **Binary ground truth** (FUN_100446d0): op2c is a case-sensitive script-task
  executor dispatching on operand mode; the bare corpus form sits at case-
  cascade fall-through positions inside modules. It is NOT a module return in
  the original scan model.
* **But** making it scan-neutral overruns the module scan past its end into
  dead-case content: measured regression — 7M27D sel1/sel2 collapse to
  identical 274-message output (no discrimination), breaking the byte-exact
  gate. The module scan in the original terminates through the case-cascade's
  own exit jumps, never by scanning through — the scan-level cascade-end
  discipline (case bodies entered by jump EXIT by jump) is what the direct-
  execution model cannot represent without a fuller scan-position machine.
* **Resolution retained**: the module-return reading stays as the lesser-wrong
  model — it keeps every validated transcript correct at the cost of the
  in-loop click path for selection 2+. The correct fix requires the
  scan-position machine reconstruction (op03/op04 as scan-position writes,
  field 0x9f/0xa0 threading) — a larger interpreter-reconstruction lane.

Other residuals:

* **op03/op04 polarity**: the direct conditional reading (jump-if-set/clear)
  is retained as behaviorally validated even though the binary shows the
  handlers write scan-state fields — the boot-chain evidence is consistent
  under it, and the deeper scan-position reading is the same reconstruction
  lane as op2c.
* **Title-menu steering**: MENU.MES/PiaMenu.mec use in-script input loops
  rather than the verb-10 contract; wiring them needs the same scan-model
  completion plus the ordinal-hotspot writeback shape (ints[500]=ints[800]
  direct). Documented follow-up.
* **pia1 SmartAdv scan-skip**: already validated in the smartadv lane; this
  lane's work is the flat-generation (pia2) transposition.

## 6. Cost actuals

Lane ran ~5 agent-hours. Cost shape: ~2h binary reversing (SYSTEM.UNT scan
architecture: FUN_1001de60/1001d9d0/1001d470/100452d0/100446d0/1002cc20
decompilation, handler-table mapping, vtable recovery), ~1h the empirical
scan-skip validation (baseline digest harness, byte-exact gate, the MENU.MES
branch-garbage proof), ~1.5h the click-emulation iteration (input-loop rewind,
click-scoping, the op28-cascade exception, the op2c isolation including the
measured scan-neutral regression), ~0.5h signedness fix + corpus/test gates +
evidence + this document.

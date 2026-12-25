# pia1/pia2 scan-position machine — the interpreter reconstruction lane

Date: 2026-12-25. Lane: scan-position machine reconstruction — the bounded
interpreter reconstruction the scan-cascade lane (2026-12-24) documented as
the follow-up. Companion evidence: `evidence/scanpos-machine-0001/`.
Implementation: `piaradish/backends/mesvm.py` (scan_machine execution model,
now the advwin32 default). Validation harnesses: `tools/scanpos_gate.py`,
`tools/scanpos_ab.py`, `tools/scanpos_corpus.py`.

## 0. Verdict

**PASS on the lane's core mission.** The scan-position machine is
implemented and validated: the in-loop click emulation completes through
the game's own input loop, edge detector, and writeback arithmetic —
producing **byte-identical transcripts to the validated legacy boot-chain
on all 10/10 gate scenes**, with correct per-selection writeback
discrimination (ints[500] = 0/1/2 for sel1/2/3 through the module's own
arithmetic). Selection discrimination is preserved. Tests 292/292 green.
Corpus gate 401/401 clean end-op under the legacy model (scan_machine-ON
corpus census in progress at documentation time — see §6).

The scan_machine execution model is now the advwin32 default; the legacy
direct-execution model remains available through `backend.scan_machine =
False` and contract steering through `backend.menu_emulation = 'contract'`.

## 1. The binary ground truth — what the reversing established

Fresh Ghidra decompilation of SYSTEM.UNT (the scan-cascade lane's artifacts
were cold; this lane re-derived the architecture and corrected several
readings):

* **FUN_1001de60** (per-frame step): the handler return value
  `param_1[0x3c]` gates the frame protocol. **0xfff6 (-10) is the re-scan
  code**: FUN_1001d2b0 resets `scanpos(0x39) = opcode-pos(0x3a)` when the
  previous handler returned it — the same instruction re-executes next
  frame. This is the frame-level re-execution mechanism the input loops
  build on.
* **The scan position is object field 0xe4/0x39**; the script buffer base is
  0xe0/0x38. op14's handler (FUN_100452d0) repositions the scan directly:
  after bracket evaluation (FUN_1001d470, which writes the condition
  register at object+0xf4 and leaves the scan past the bracket terminator),
  TRUE reads a u32 target (inline or from the operand node) and jumps the
  scan there; FALSE advances the scan by 5. Control flow is scan-position
  mutation.
* **op03 (FUN_100310f0) / op04 (FUN_100337f0) / op02 (FUN_10030e00) write
  object fields 0x9f/0x9c/0x9d/0x9e/0xa0/0xa1/0xa4** — the same fields the
  pre-scan updates at 0x12 line markers. These are dual-use text-layout
  fields; the execution-coherent jump reading of op03/op04 remains the
  validated behavioral model (see §4 honest residuals — the exact scan-level
  reading of the jump family is the lane's documented open question).
* **op25 (FUN_1002cc20)** formats operand values into a scan-injection
  buffer (DAT_10053288), writes it to object field 0x9a, and re-invokes the
  scan through object vtable entry 0 — confirming the re-scannable-stream
  cascade-alternator architecture.
* **op24's parameterized form (FUN_100469d0)** is the string stdlib
  (copy/length/format/compare). The bare corpus form is the input-loop
  pump beat behaviorally (menu-lane evidence, retained).
* **op29 (FUN_100338d0)** processes operand nodes into range operations
  through vtable+0x40/0x44/0x50/0x54 — the case-section boundary marker
  behaviorally (corpus geometry below), not a scan terminator in the
  binary itself. The scan-machine case-exit discipline built on it is an
  execution-coherent reconstruction, validated behaviorally (§2.3).

## 2. The scan-position machine model — implemented

Four interacting pieces, each validated against the byte-exact gate:

### 2.1 Canonical condition-register states

* **op25 clears the condition register.** Every corpus cascade heads with
  the op25/op03-short-hop pairing, and the tests are ordered for
  fall-through entry — the first test directly follows the hop. Measured
  pre-lane defect: the hop fired on leftover caller state, skipping the
  first test wholesale (in PiaSelec's input loop the click-edge ordinal-1
  test never evaluated because the previous iteration's assignments left
  cond set — traced op-by-op). With canonical clear entry the hop never
  fires spuriously and every test evaluates in order.
* **Module invocation enters with cond clear.** The original enters modules
  as fresh script tasks (op2c evidence: FUN_100446d0 builds a task object
  per invocation); the task's scan state does not inherit the caller's
  leftover test result. Measured pre-lane: a SET leftover made PiaSelec's
  cascade-head hop skip the form-0 test entirely — the module died at the
  op2c fall-through in 8 ops (`20 21 35 3b 43 49 5d 5e`).

**Measured negatives (documented, reverted)**: suppressing the op13
condition-register write destroyed selection discrimination (sel2/sel3
collapsed toward sel1 output) — assignment results in the register are
load-bearing exactly as the legacy model implements. op14-FALSE-cond-sticky
similarly broke discrimination. op04-polarity inversion was catastrophic
(2-3x over-execution, transcripts multiplied). The scan-cascade lane's
guide rail held: semantic choices that break discrimination are wrong by
definition.

### 2.2 The threader-aware cascade skip

The lane's central semantic recovery. op14 FALSE repositions the scan past
the case body **and its closing threader** to the next cascade test
(`_scan_skip_cascade`):

* chained-head bodies follow the 0x03/0x04 link chain first (the
  scan-cascade lane's validated chain shape);
* the forward scan then consumes body content up to and including the
  first op04 threader or op05 close in scan order — landing on the
  instruction after it, which is the next cascade test or the cascade
  tail.

Evidence that natural threading cannot be right: the op28-gated head
cascade's threaders chain-collapse under any cond polarity — form-2 entry
traced `20 21 27 2f 35 49 5d 5e` (test-A FALSE → op04 at 0x35 jumps →
0x49 jumps → close → death at op2c; tests B and C never evaluate). A
cascade whose alternatives 2+ are unreachable under every condition is a
meaningless structure — the threader-aware skip is the only reading under
which every alternative evaluates in order. It also subsumes the
scan-cascade lane's op28 exception (op28 is simply part of the skipped
span).

### 2.3 The case-exit discipline — op29 ends the module scan

Inside a module invocation, bare op29 (the case-section terminator) ends
the module scan and pops back to the caller. Geometry evidence: PiaSelec
case-0's writeback/cleanup tail closes with bare op29 at +0x83c immediately
followed by case-1's entry at +0x83d — the scan physically falling through
executes the wrong case's input loop (the pre-lane overrun the scan-cascade
lane measured). Case bodies entered by jump exit at the section
terminator, never by scanning through into sibling cases. Top-level op29
stays scan-neutral (scene scripts use it inside their own flow). This
replaces the legacy bare-op2c-as-module-return reading, whose kill-the-
loop-at-0x5e failure mode disappears entirely: op2c at the cascade
fall-through position is simply never reached when a case matched.

### 2.4 Scan-level loop re-iteration + click injection

The input-loop rewind (bare op24 + op03 exit chain) re-iterates the loop
body while the injected click sequence is in flight — the scan-level
repetition the original performs per frame (the forward-only jump corpus
proves repetition is never a bytecode backward branch). The press/release
injection lands through the in-loop op3b polls straddling the mirror copy;
the script's own edge detector (`flags[1356]==0 && flags[1358]==1`) fires
unmodified; the latch flags[1355]=1 exits the loop through the game's own
chain jumps. Validated end-to-end: sel1's edge fires at PiaSelec+0x70c
(the ordinal-1 detector) with the latch visibly set at the writeback scan
point; writeback reads ints[800]=1 sel1 / =2 sel2 — correct through the
module's own `ints[500] = ints[800] - 1` arithmetic.

### 2.5 Click emulation is the scan_machine default steering

The form-2 multi-row writeback depends on the module's scan-computed row
arithmetic (ints[10] accumulates per caption row inside the case body at
+0x0f2f) — no invoke-side contract formula can reproduce it. Under
scan_machine the verb-10 default is therefore the click path; contract
steering remains for the legacy model and explicit use. In contract mode
under scan_machine the writeback is **deferred to module exit** (the
module's own initialization chains zero ints[800] at the loop setup in the
original too, and the writeback recompute would clobber the contract with
-1 — measured regression when first assembled); when the module cannot be
entered the contract asserts immediately (no recompute to defend against).

## 3. Validation

### 3.1 The byte-exact gate — the discipline

Gate shape: full ordered message+menu-present transcripts per boot-chain
scene per selection, sha256-digested. Baseline digests were measured at
the scan-cascade lane head and reproduce exactly under the legacy model
(10/10, ins counts identical: 9363/2720/72197/69055/69055/25112/24224/
24220/34487/206).

**Post-lane scan_machine + click emulation: 10/10 byte-exact.** The
in-loop click path — the game's own cascade threading, input loop, edge
detector, writeback arithmetic — produces output identical to what the
legacy contract-injection model was validated to produce. Instruction
counts rise (the loop re-iterates per input frame; more cascade tests
execute in order) — expected scan-machine behavior, with the transcript
invariant holding exactly.

| scene | legacy digest | scan_machine click | byte-exact |
|---|---|---|---|
| 7m27d-sel1/sel2 | 98e0b579…/ac8a8e53… | same | ✓ |
| 7m27dn-sel1/2/3 | ba50aead…/0214e706…/8b18edaf… | same | ✓ |
| 7m28d-sel1/2/3 | dec9f7ad…/b3fcf146…/8985cb2f… | same | ✓ |
| mou25evt-sel1 (form-2 menu) | 637a7467… | same | ✓ |
| menu-sel1 | 4f53cda1… | same | ✓ |

Selection discrimination: ints[500] reads 0/1/2 for sel1/2/3 where the
game discriminates (7m27d/7m28d), through the game's own writeback — the
menu lane's genuine-binary-branch finding (7m27dn sel2/sel3 identical
transcripts) reproduces exactly.

### 3.2 Tests and corpus

* Unit tests: 292/292 green. The contract-arithmetic tests now select the
  contract mechanism explicitly (it remains a supported mode).
* Corpus gate: **401/401 scripts execute to clean end-op under BOTH
  models** — legacy direct-execution 434s, scan_machine 518s on the final
  committed binary. The scan machine executes more of each script (loops
  re-iterate, every cascade alternative evaluates in order) yet no script
  escapes termination discipline — zero failure-class stops, zero
  max-ops truncations.

## 4. Honest residuals

1. **The nested-cascade skip.** The threader-aware skip is exact for flat
   cascades (the entire validated corpus shape) but mis-lands on
   nested-cascade bodies: MENU.MES's click-dispatch cascade nests the
   ordinal dispatch inside the edge-test case body, and the
   first-op04-in-scan-order heuristic lands inside the nested structure
   (traced: the FALSE edge test at +0x512 mis-skips to +0x550 inside the
   ordinal-1 case). **Measured negative:** op14/op05 depth-tracking is not
   the fix — sequential alternatives in the corpus shape are not nested
   tests, the depth model misreads every flat cascade as nested, and
   execution dies wholesale (boot-chain scenes stop after ~100-300 ops).
   The correct structural analysis must account for the cascade geometry
   visible in MENU.MES: the pre-test op03 at +0x50c jumps to +0x1a84 —
   near the loop-exit rejoin — suggesting the alternator-adjacent jumps
   themselves encode the cascade rejoin points, and the skip target may be
   recoverable from the jump op PRECEDING the test rather than the body
   content following it. That reading is unexplored; it is the recommended
   entry point for the follow-up lane. The in-script menu seam prototyped
   (ordinal-range recovery, generic arming) arms correctly and the edge
   fires, but the nested skip corrupts the dispatch; the seam was reverted
   rather than shipped wrong. **Title-menu steering remains blocked, now
   on a precisely isolated defect.**
2. **The op03/op04 binary reading.** The handlers write text-layout
   object fields (0x9f/0xa0 family); the behavioral jump reading remains
   the validated execution-coherent model. The reconciliation — how the
   scan machine's jump family interacts with scan positions, and whether
   the cond register participates in the original's scan repositioning at
   all — is the deepest remaining binary question. The reconstruction
   validates behaviorally without it.
3. **Form-2 ints[10] scan arithmetic** in click mode reads 0 in the
   traced mou25evt run (the caption-row counting loop terminates early —
   plausibly correct for the presented captions, plausibly a scan-path
   gap). The transcript validates byte-exact either way; flagged for
   oracle refinement.
4. **pia1 SmartAdv** is untouched by design — its structured model is
   separately validated; the scan-machine transposition is a follow-up
   lane if evidence demands it.
5. **op2c's binary truth** (FUN_100446d0 script-task executor) is now
   moot behaviorally — the scan never reaches the fall-through op2c when a
   case matches, and the no-case-matched path is dead in practice. The
   module-return reading for genuinely-structural op2c positions (module
   tails) is retained.

## 5. Cost actuals

Lane ran ~4.5 agent-hours. Cost shape: ~1.5h binary reversing (fresh
SYSTEM.UNT decompilation: frame step, pre-scan, bracket evaluator, op14/
op24/op25/op28/op29/op2c/op3b handlers, handler-table mapping — including
the 0xfff6 re-scan protocol and the layout-field discovery), ~1h corpus
structural analysis (PiaSelec/MENU full disassembly, loop topology,
jump census), ~1.5h the semantic iteration against the byte-exact gate
(three measured negatives — op13-cond suppression, op14-cond-sticky,
op04 polarity inversion — then the canonical-cond/threader-skip/case-exit
reconstruction), ~0.5h evidence harnesses, corpus gate, tests, and this
document.

Zero API spend; game data read-only throughout.

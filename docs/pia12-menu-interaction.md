# pia1/pia2 menu interaction — the input seam of the mesvm generations

Date: 2026-12-24. Lane: menu interaction (choice selection, case dispatch,
system surfaces survey). Companion evidence: `evidence/menu-interaction-0001/`
(gitignored, local-only). Implementation: `piaradish/interaction.py` (the
interaction surface), the verb-10 contract injection in
`piaradish/backends/mesvm.py`, `tools/piaradish_menu_proof.py` (the evidence
harness), `tests/test_piaradish_interaction.py` (17 game-data-free tests).

## 0. What this lane is

Execution executed deep; visuals rendered; packs substituted text — but
menu INTERACTION was unexplored: what happens when the game presents
choices and waits for a click. This lane answers the survey questions and
implements choice selection end-to-end: the execution now pauses-shaped
at menus, presents the real captions, accepts a selection (steering table,
scripted driver, or interactive seam), and writes the result back through
the game's own dispatch contract. The validation proof — same scene, two
different choices, demonstrably different execution paths — passes on the
real boot-day scenes.

## 1. The interaction architecture per generation

### 1.1 pia2 (ADVWin32) — recovered end-to-end

The in-scene choice menu is module-mediated (PiaSelec.mec, verb 10),
reverse-engineered from the module disassembly cross-referenced with 85
corpus invocation sites:

**Caller protocol** (every choice site, e.g. 7M27D+0x053a):

1. Captions are written into the vare8 string store at `strs[10]`,
   `strs[11]`, `strs[12]` (contiguous, empty-terminated) through ordinary
   op13 bracket assignments — these are the extraction lane's `choice`
   rows, and the pack lane rewrites them in place for translation.
2. `ints[1000]` selects the menu form (0 = the vertical 2/3-choice strip;
   1/2 = alternate layouts), `ints[1001]`/`ints[1002]` are the
   caption-count offset parameters (typically -1).
3. `op2a u8:10` invokes the bound module.

**Module internals** (PiaSelec.mec, 604 ops):

1. The head dispatches on `ints[1000]` through the op28 case-cascade;
   case 0 handles both 2- and 3-caption strips (flags[2000..2002] select
   the `2seln/2sell/3seln/3sell.clm` click-maps).
2. Captions render as text sprites: op15 region + op18 + op38 per caption,
   composited on surfaces 5 (text) / 37 (highlight plate) / 8 (frame).
3. The input loop: `op3b` with operands registers the input mailboxes —
   **flags[1356]/[1357] the mouse-button state, ints[800] the 1-based
   clicked hotspot ordinal** — then `op24` bare pumps the message loop.
   Each iteration mirrors the previous button state into flags[1358],
   re-polls through op3b, and runs the click-edge detector
   `flags[1356]==0 && flags[1358]==1` — a button RELEASE after press,
   the atomic click. Hover state mirrors in ints[801] and drives the
   caption-highlight redraw cascade.
4. On click, the loop latches flags[1355]=1 and exits; the writeback
   bracket computes the result:
   * form 0 (+0x07b1): **`ints[500] = ints[800] - 1`** — selection N
     yields N-1, so the first option produces 0.
   * forms 1/2 (+0x1324): `ints[500] = ints[10] + ints[800] - 1 + 1`
     with `ints[10] = ints[1001] + ints[1000]` computed at +0x0f2f.
5. Cleanup unregisters the input mailboxes, clears the caption strings
   and the click flags.

**Caller dispatch**: the scene tests `ints[500]` immediately after the
invoke (`op22 vare7[500]` + op03/op04 threading). Corpus-wide survey:
74 of 85 sites test nonzero-vs-zero — **most menus branch binary
(first-option vs rest)** even when three captions present; genuine
multi-way equality dispatch exists but is rare (7M28D, MOU25EVT, MENU —
3 of 95 scenes compare ints[500] against constants). Branch side effects
(affection/flag writes) live inside the divergent bodies.

### 1.2 The title menu and system screens (pia2)

MENU.MES is the same input-loop architecture in-script (op3b registration
at +0x02f6, loop at +0x0311) with five hotspots; per-option dispatch
writes `ints[500] = ints[800]` directly at +0x0537+ and chains into
game-start/load/config flows through op2a verb 14 (PiaParam) and
save.Mec (verb 37). The original's save/load/config are native engine
surfaces mediated by these script modules — the schedule/room-menu
family of pia3 has its pia2 analog in PiaMenu.mec (verb 13, the in-game
system menu) — script-driven in this generation, not native-DLL screens.

### 1.3 pia1 (SmartAdv) — survey, partially implemented

The SmartAdv menu construct is the in-script hotspot cascade documented
in the visual lane: op7d sub-0xff `C 1 …` strings register clickable
regions, bare op24 is the wait-for-input beat, and the five-op28 cascade
(AM002 evidence) dispatches per-click. **The dispatch key is mouse
coordinates, not ordinals**: ints[324]/ints[325] receive click x/y
through a bit-arithmetic decode (ints[360] the engine mouse state),
and case bodies hit-test coordinate ranges. Implementing pia1 menu
interaction therefore requires reversing per-menu hotspot rectangles —
a coordinate-steering lane, honestly out of scope here. The input-loop
beat is wired to the interaction seam (menu-present records fire) but
selections do not yet steer the cascade.

### 1.4 pia3 (scenedll) — pre-existing

The pia3 lane already solved its interaction surface through the native
engine-call contract: `selectStart`/`addSelectMess` write the 1-based
selection into ints[0x190] (the documented mailbox), and the sim screens
(room menu, schedule editor) are phase-4 host-side implementations in
`screens.py`/`simui.py`. This lane changes nothing there; the mesvm
interaction seam mirrors the same steering-answer idiom.

## 2. The interaction seam — what's implemented

`piaradish/interaction.py`:

* **MenuContext** — one presented menu: kind (choice/title/system/
  hotspot), the recovered caption list, unit/offset locator, selection,
  clamping, evidence record shape.
* **captions_from_vm** — recovers the presented captions from the live
  vare8 store (contiguous non-empty slots at strs[10..12]) — the game's
  REAL captions at the moment of presentation, pack-substituted text
  included when a pack is loaded (the bracket rewrite happens before
  the invoke, so the presented menu is the translated one for free).
* **MenuDriver / SteeringMenuDriver** — the seam interface: the
  interactive player registers a live driver; validation drives scripted
  divergence through per-menu ordinal scripts; the scalar steering table
  (`answers['menu-select']`) remains the zero-config headless default,
  bit-compatible with the pre-lane shape.

Backend integration (`mesvm.py`): at the verb-10 invoke the backend
assembles the context, presents it through `_present_menu` (recording
`mesvm.menu-present` with options + selection onto the trace), and
writes the selection result into the module contract — `ints[800]` the
1-based ordinal and `ints[500]` through the module's own writeback
arithmetic (form 0: `sel - 1`; forms 1/2: `ints[1001] + form + sel`).

### 2.1 Honest fidelity note — contract injection vs click emulation

This is host-side menu steering at the **module contract level** — the
same honesty class as the pia3 native-screen answer steering. The
in-module input loop (op3b hotspot polls, the press/release click edge,
hover redraws) is NOT what executes the selection: the loop's
scan-protocol cascade threading degenerates in the headless flat-scan
model. Evidence: the PiaSelec case-cascade head skips the loop body
entirely under direct execution — the alternator op25/op03/op04 shapes
are scan-model artifacts whose direct-execution reading mis-threads
(leftover condition-register state skips case tests). Untangling that
is execution-semantics-lane work (it affects far more than menus), not
menu-interaction work.

What the contract injection guarantees exactly:

* the presented captions are the game's real ones (pack-substituted
  when a pack is installed);
* the selection clamps to the presented option range;
* the written ints[500]/ints[800] are bit-identical to what the module's
  own writeback brackets would produce for the same click — verified
  against the disassembled arithmetic;
* the press/release click-edge emulation exists as an experimental path
  (`backend.menu_emulation = 'click'`) for the future execution-
  semantics refinement, but is off by default.

### 2.2 Input-state ops recovered in passing

op3b (SYSTEM.UNT 0x10038990) is no longer lumped into presentation ops:
it is the input-mailbox registration/poll op, recorded as
`mesvm.input-poll`; bare op24 in the flat generation is the message-pump
beat (previously misrouted into the string-stdlib lenient path, which
zeroed ints[0] — a small execution-semantics correction).

## 3. Validation evidence

`evidence/menu-interaction-0001/` — the driven-session proof:

* **7M27D.MES, 2-choice menu** ('これからのことを考えておく' /
  'いや、そんな必要はないな'): selection 1 executes 14,278 instructions
  and 20 messages (the thoughtful planning path); selection 2 executes
  4,005 instructions and 5 messages ending 「面倒だからやめとこ」 — the
  dismissive path. Shared prefix 4 messages, then demonstrably divergent
  text. ints[500] writeback verified: 0 for sel1 (fallthrough dispatch),
  1 for sel2 (jump taken).
* **7M27DN.MES, 3-choice menu**: sel1 vs sel2 diverge at message 97
  (234 vs 225 total messages, 110,713 vs 105,871 instructions). sel2 vs
  sel3 do not diverge — **genuine game behavior, not a steering
  defect**: ints[500] arrives correctly distinct at the caller's op22
  test (verified 1 vs 2 through the exec hook), and the scene only
  branches nonzero-vs-zero at this menu (the corpus survey confirms
  74/85 menus are binary-branched by the game itself).
* Frame captures at the menu presentation beat: the caption strip with
  selection marker composited over the scene state — the structural
  record of what the menu presents (pixel-fidelity of the original's
  text-sprite rendering is the visual lane's documented follow-up).
* `transcripts.json` — per-selection full message streams;
  `menu-proof-report.json` — the machine-readable bundle with sha256
  capture hashes.

17 game-data-free unit tests in `tests/test_piaradish_interaction.py`
pin the context model, caption recovery, driver scripting, and the
writeback arithmetic. Suite: 292/292 green (275 baseline + 17).

## 4. Remaining gaps — honest inventory

1. **pia1 menu interaction**: the coordinate-steering lane — hotspot
   rectangles per menu are engine/script data not yet reversed; the
   input-loop beat is wired but selections don't steer. PC-98 pia1's
   system surfaces (save/load) were not surveyed deeply; the Windows
   smartadv.dll generation shares the module idiom.
2. **Title menu / system menus (pia2)**: MENU.MES and PiaMenu.mec use
   the same input loop in-script rather than through the verb-10
   contract — wiring them is mechanical now that the mechanism is
   understood, but the scan-cascade degeneration (§2.1) blocks the
   in-loop path; a contract-level injection for the title menu needs
   its own writeback-shape analysis (ints[500] = ints[800] direct).
3. **The scan-protocol cascade degeneration**: the op25/op03/op04
   alternator threading mis-executes under direct flat-scan execution —
   the reason the in-module loops don't run and, more importantly, the
   reason elsif-chain discrimination cascades (ints500==1/==2 compare
   chains like 7M28D+0x114f) don't branch their bodies. This is THE
   execution-semantics follow-up that unlocks full multi-way branching;
   it is deliberately out of this lane's scope but is now the
   highest-value runtime correctness gap.
4. **Save/load**: script-mediated in these generations (save.Mec verb
   37); implementing it host-side is the same class as the pia3 phase-4
   screens — assessed, not implemented in the timebox.
5. **Backlog**: the presenter already accumulates `pres.backlog` for
   pia3; the mesvm capture path assembles display lines the same way,
   so a host-side scrollback is a presentation-layer feature with no
   backend work — not implemented in the timebox, trivially scoped.

## 5. Cost actuals

Lane ran ~4.5 agent-hours. Cost shape: ~1.5h reversing the menu
mechanism (PiaSelec/MENU/PIAMENU disassembly reading, SYSTEM.UNT op3b/
op24/op03/op04 handler decompilation, 85-site corpus census), ~1.5h the
click-edge emulation attempt and the cascade-degeneration diagnosis
(the lane's hardest negative result — the press/release emulation was
correct but the loop never executes it), ~1h the contract-injection
implementation + driver seam + tests, ~0.5h evidence harness, captures,
and this document.

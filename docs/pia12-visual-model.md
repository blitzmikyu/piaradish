# pia1/pia2 visual composition model — the mesvm visual slice

Date: 2026-12-24. Lane: pia1/pia2 visual slice (the mesvm-generation C5
equivalent). Companion evidence: `evidence/pia12-visual-0001/` (gitignored,
local-only). Implementation: `piaradish/mesvisual.py` (interpreters +
compositor), `piaradish/mrgassets.py` (archive-backed image source),
`tools/piaradish_mes_visual.py` (capture harness).

## 0. What this lane is

Execution was already proven for both generations (401/401 pia2 scripts,
341/341 pia1 scripts). Assets already decoded — except they did not: this
lane discovered the pia1 image key was never actually solved (the pia2 key-1
pipeline failed 286/312 pia1 MCGs) and solved it: **the Overture generation
key is 63, validated 312/312 MCG + 50/50 MCA by the exact-consumption
oracle** (the same oracle that pinned pia2's key 1 — correct key ⇔ input-bound
LZSS exhausts exactly as output completes; key 63 is unanimous across the
corpus scan, 41/41 exact hits in the sampled census, zero dissenting files).

What was missing entirely was the compositor: turning the recorded
presentation-event stream into composited scene frames. This lane delivers
it — the record-vs-implement pattern (docs/shared-module-architecture.md
D7) applied to the mesvm generations: the backend records `mesvm.*` events,
the visual interpreter consumes them into a scene model, the compositor
renders frames.

## 1. Backend recording contract extension

Two recording gaps made posthoc visual consumption impossible and were
fixed as part of this lane — both are execution-semantics corrections in
`piaradish/backends/mesvm.py`:

1. **op02 inside a module invocation ends the module, not the unit.** The
   original's op02 terminates the module *task*; scene scripts continue
   after module returns. Evidence: draw.mec/PiaMes.mec close dispatch
   bodies with op02 after their cleanup paths, and 7M27D emits 36 texts
   *after* module invocations — the pre-fix model died at instruction 175
   of the boot scene with the call stack 1 deep. Post-fix: 7M27D runs
   14,442 instructions, 7M27DN 110,712 instructions (vs 3,529 pre-fix).
2. **Presentation-op records now carry live variable resolutions.** The
   operand scan is typed (vare6/7/8 references); posthoc consumers cannot
   reconstruct time-varying state. Every `mesvm.presentation-*` record now
   carries `{store-index: value}` for its variable operands as the event's
   ret-context; `mesvm.scriptswap` (pia1 op2f) carries the live strs[9]
   staging-channel value. The record surface extension is additive — pure
   consumers that ignore `ret` are unaffected (239/239 tests green).
3. **Documentation bug corrected**: the pia2 semantics doc's jump-family
   line said "0x03 unconditional jump" — contradicted by the same document's
   polarity table (op03 jump-if-set / op04 jump-if-clear) and by the
   empirical evidence of this lane: under the unconditional reading the
   opening scene's background-id assignment never fires. The conditional
   reading is what the boot-day 37/37 validation actually proved; the doc
   line was wrong, not the implementation.

## 2. ADVWin32 (pia2) composition model

Recovered from SYSTEM.UNT opcode-handler decompilation (Ghidra, handler
table at 0x1005050c) cross-referenced with the game's own module scripts
(PiaBg.mec/PiaBU.mec/draw.mec/PiaMes.mec protocol reading).

### 2.1 The surface-number compositor

The engine is a numbered-surface compositor:

| op | handler | semantics |
|---|---|---|
| op4f | 0x10039590 | surface select + child-position write — operand pairs (surface, value); also the active-surface selector in the single-operand form |
| op46 | 0x1003f0d0 | image load — the string operand names the image; trailing numeric operands carry the target surface number |
| op4e | 0x1003d590 | surface sizing/placement (sub-command structured: case 0 rectangle family) |
| op53 | 0x1003afd0 | surface commit — the redraw. case 0/1 iterate the surface list |
| op52 | 0x1002c5c0 | palette keying range toggle (see §4) AND surface hide family |
| op47 | 0x10031410 | surface scroll/animation (sub-command switch on first operand) |
| op50 | 0x100393d0 | surface blit — operand pairs (surface, value) write child-surface position fields |
| op37 | 0x1003ada0 | child-surface placement — creates/reconfigures a numbered child surface at (x,y) with size/flags through the window-message mechanism (vt+0x90 evidence) |
| op40 | 0x100388a0 | MCA animation-cel registration |
| op15/op1a | 0x10045380/0x1003f640 | transition region + transition execute |

The script-visible conventional surface numbers (boot bindings in
STARTUP.MES + the module protocol):

* **67/68/69** — the scene canvas family. PiaBg loads background plates
  (`P2BK<nn>.mcg`, 640x400, top-anchored; `N`-suffix night variants) here.
* **1-5** — the bust-plate slots. PiaBU loads `P2C<nnn><variant>.mcg`
  (362x400-class full-body busts) here, positioned by the slot table
  x = {0:0, 1:8, 2:88, 3:168, 4:248, 5:328} (the vare7:22 dispatch in
  PiaBU.mec).
* **99** — the face-overlay surface: `P2C<nnn><variant>F.mcg` (500x120
  face strips) composite over the bust heads for expression changes.
* **98** — the text-window strip (the bottom 80px).
* **6, 12, 20-22** — message decoration and menu planes.

### 2.2 The character display protocol (PiaBU.mec)

* `ints[540/550/560]` hold the per-slot character codes; `ints[5/6/7/8]`
  the pose/variant/expression/position inputs. The character code encodes
  the variant dispatch through the op28 case tables — `P2C011.mcg` for
  code 11, `P2C012A/B/C` for the variants of code 12, etc.
* Face overlays follow the bust load: `strs[400] = 'P2C011F'` staged and
  loaded onto surface 99 with a transition pair `op15` + `op1a`.
* MCA eye/mouth cels (`011F.mca`, `012A.mca`…) register through op40 —
  the asset lane's evidence showed these are the animation fragments the
  engine composites for eye-blink/lip-sync at their container offsets
  (e.g. 011F frame x/y = 136,50).

### 2.3 Transitions

op15 defines the region, op1a executes a timed sweep. Operand 0 of op1a
is the effect family selector; u16 65280 (-256 signed) appears as a
speed/direction parameter. The boot-menu uses effect 0 dominantly (the
dissolve/wipe class). Frame-exact transition choreography is NOT
oracle-validated (no retail capture harness exists for these
DirectDraw-era binaries on this host) — the interpreter logs transitions
structurally rather than animating them, honestly labeled.

## 3. SmartAdv (pia1) composition model

Recovered from corpus protocol analysis (the SmartAdv extension family is
engine-internal in smartadv.dll; the script-visible protocol is fully
corpus-evidenced).

* **Backgrounds**: `strs[9] = 'Back<nn>' + '.MCG'` staged, then `op2f 24`
  displays. Back## plates are 504x315, centered on the 640x480 canvas —
  the PC-98-era framed-presentation idiom (the ADVMAIN frame plates bound
  the active area). Slot census: op2f 24 ×1903 (backgrounds), 22 ×718,
  23 ×677, 16 ×667, 20 ×224.
* **Characters**: `op7d 0xff 'Gpc\Chr<nn>x.Gpc'` binds the character plate
  family. The CHR##X plates are 96px-wide vertical strips of expression
  variants (chr22x = 96x288 = three 96x96 face-portrait cels); the
  `F n,G n …` strings in the same sub-op family carry the frame/variant
  select ('F 5,G 5 7 38 54 204' — the numeric tail is placement geometry,
  not fully pinned). Face-portrait idiom: the displayed cel is small —
  matches the PC-98-era layout where dialogue text fills most of the
  screen and character portraits are inset. CHR##_F MCA containers carry
  the 120x88 face-animation fragments.
* **Choreography**: op7d sub-ops — 0x09 scene-position beat, 0x0e
  background commit, 0x13 sprite placement, 0x15 wipe region (4-param
  rectangle), 0x00 line flush. The wipe family implements transitions
  per-scene rather than through a numbered-effect table.

## 4. Transparency keying — generation-split semantics

* **pia2 (ADVWin32): color-keyed chroma green.** SYSTEM.UNT op52 toggles
  bit 0x80 of the engine's live palette entries per range — transparency
  is runtime-keyed, not palette-static. The sprite family's chroma color
  is the saturated green (index 16 in P2C busts measures (1,254,3) as the
  dominant background; MCA cels sit on exact green). The compositor keys
  pixels where g ≥ 240 with r/b ≤ 40. Backgrounds never contain the color.
* **pia1 (SmartAdv): palette index 0.** The bust cels measure black
  index-0 backgrounds; opaque art never uses index 0. Keying is by source
  index, not color (the compositor reads the decoder's index rows).

## 5. Honest residuals

1. **Execution depth, not visual fidelity, is the binding constraint on
   live-boot captures.** The zero-state execution model (documented since
   the mesvm lane) means later-branch content — including most background
   reloads and character entrances past the opening — depends on menu
   choices and flags the headless baseline doesn't produce. The boot
   chains execute deep (7M27DN: 110k instructions, 380 messages) but the
   visual events they emit in the opening are sparse: the opening scene
   genuinely starts text-only in both games. Evidence captures therefore
   split into two classes:
   * **protocol proofs** — the documented display protocol driven through
     the interpreter with real game assets: the pipeline validation
     (decode → interpret → composite) end-to-end;
   * **boot-chain captures** — what the zero-state execution actually
     emits, honestly thin.
2. **op37 child-surface semantics partially pinned.** The engine-internal
   blit geometry of overlapping child surfaces (vt+0x90 window-message
   mechanism) is understood at the marshalling level, not frame-validated.
3. **pia1 F-select frame geometry** — the numeric tails of the `F n,G n …`
   strings carry placement/variant fields whose exact mapping is corpus-
   inventoried but not retail-validated; the compositor shows the first
   strip variant (neutral baseline) as the documented heuristic.
4. **No retail-oracle exists for either generation** (DirectDraw-era
   Windows binaries; no capture harness on this host, unlike the pia3
   reference-boot lane). Validation is structural + host visual review.
5. Transition choreography is logged structurally, not animated.

## 6. Cost actuals

Lane ran ~6 agent-hours. Cost shape: ~1.5h visual opcode census +
protocol reading (PiaBU/PiaBg/draw/PiaMes module disassembly reading),
~1h SYSTEM.UNT/smartadv.dll decompilation passes, ~1h the execution-
semantics repairs (op02 module-return + jump-polarity documentation fix +
live-resolution recording), ~0.5h the pia1 key-63 solution (the lane's
cleanest single result — unanimous exact-consumption across the corpus),
~1.5h compositor/interpreter implementation + keying semantics, ~0.5h
harness + tests + evidence.

# piaradish

A from-scratch, multi-backend engine for the Pia Carrot series
(Pia Carrot e Youkoso!! 1, 2, and 3 — Cocktail Soft / F&C), built with
oracle-validated behavioral fidelity.

piaradish is a unified engine family for all three Pia Carrot titles: one
shared host/presentation/audio/input/save core with pluggable execution
backends per generation of the original technology.

## Architecture

* `piaradish/backend.py` — the `ExecutionBackend` interface: unit loading,
  `run_unit` execution against the shared core, chain signalling,
  per-backend chain constraints. Everything a script can *do* lives on
  the core; backends own only the execution mechanism.
* `piaradish/host.py` — `ChainHost`, the backend-agnostic host loop:
  unit chaining, the frame boundary (deferred engine requests applied
  between units), termination rules.
* `piaradish/enginecore.py` — the series-shared semantic core:
  calendar/time, the raising-sim parameters, affection, money,
  jobs/schedule, choices, hitret, read flags, message emission.
* `piaradish/backends/scenedll.py` — the Pia Carrot 3 backend
  (compiled-scene executor).
* `piaradish/backends/mesvm.py` — the Pia Carrot 1/2 bytecode-VM backend
  (SmartAdv/ADVWin32 profiles).
* `piaradish/mesparse.py` / `piaradish/mrg.py` — the MES script parser and
  MRG archive reader shared by the pia1/pia2 lane.
* `piaradish/lifter.py` / `piaradish/peimage.py` / `piaradish/oracle.py` —
  the pia3 scene-compiler pipeline: static lifting of the original x86
  scene procedures, plus a unicorn-emulated oracle used for differential
  validation.
* `piaradish/presentation.py` / `piaradish/render.py` /
  `piaradish/presenter.py` / `piaradish/advplay.py` — the ADV presentation
  layer (compositor, text resolution, input).
* `piaradish/screens.py` / `piaradish/simui.py` — the raising-sim screens:
  player's room menu, weekly schedule editor, status/data views, uniform
  select, save/load, config. Backend-agnostic interactive surfaces driven
  by the host with VK-native input; integrated into the player with
  trap-and-replay execution (deterministic re-execution with player
  answers). No game data required for the screen logic itself.
* `piaradish/assets.py` / `piaradish/mcg.py` — asset decoders (MCG sprite
  formats, voice `.v` production decoder, bustup/event-CG layout
  resolution).

## Validation methodology

The engine is developed against a strict oracle-validation methodology:
behavioral fidelity is proven by differential comparison against the
*original* engine artifacts, not by eyeballing.

* Every lifted pia3 scene op-list is validated byte-identical against a
  unicorn-CPU emulation of the original `scenario.dll` code.
* The headless runtime is validated by full playthrough replay with
  semantic state-effect checking (engine-core getter traces).
* The pia2 mesvm backend is validated at corpus level: 401/401 scripts
  execute with correct control-flow and expression semantics.
* Sprite decoding is validated pixel-correct against the original
  renderer's output, including data-driven unrotation of the
  row-rotation layout used by bustups and event CGs.

No game data ever enters this repository. Game data is owned by the
user locally; the engine reads it at runtime from outside the repo.

## Current state

* **Pia Carrot 3**: phases 1–4 complete — validated scene lifter,
  x86 oracle, differential harness, keyed Japanese script extraction,
  headless runtime with validated playthrough, ADV presentation vertical
  slice, voice `.v` decoder, pixel-correct sprite decode, and the
  raising-sim screens (room menu / schedule editor / status / save-load /
  config) with validated interactive playthrough across in-game days.
  Remaining for a complete playthrough: extras (minigames, mga scenes,
  effects) and frame-exact reference-capture validation of the screens.
* **Pia Carrot 2**: mesvm execution semantics delivered — expression
  evaluator, control flow, modules; 401/401 corpus execution. Visual slice
  delivered (2026-12-24): the surface-number compositor interpretation of
  the recorded presentation ops — backgrounds/busts/event CGs composite
  with correct chroma-key transparency; see docs/pia12-visual-model.md.
* **Pia Carrot 1**: extraction complete — smartadv grammar extension,
  341/341 scripts parse (14,523 translation rows / 59 batches). Visual
  slice delivered (2026-12-24): image key 63 solved (312/312 MCG + 50/50
  MCA corpus-validated), the SmartAdv staging/slot display protocol
  compositing backgrounds + character portraits with index-0 keying.
* Translation extraction tooling for all three titles
  (`tools/pia_mes_translation_batch.py`, `piaradish/textexport.py`).
* **Translation overlay packs** (2026-12-24): the piaradish-pack-v1
  runtime substitution lane — pack build/validate commands in the
  extraction tool, emission-key resolution wired through the mesvm
  backends, `{name}`/PUA rendering policy in the presentation seam,
  choice-caption substitution through the vare8 string store.  Proven
  end-to-end on both mesvm generations with synthetic packs over real
  extraction rows (evidence/pack-integration-0001/0002).  Contract and
  production-ingestion notes: docs/translation-packs.md.

## Evidence convention

Validation evidence lives in `evidence/` at the repository root
(gitignored, local-only — hashes, logs, captures, structured JSON, never
game data).  Each lane writes `evidence/<lane>-NNNN/` with a README
stating the verdict, the methodology, and the honest gaps.  This
supersedes the historical kotohako `runtime/piaradish/evidence/` location
for new work; pre-extraction evidence remains there as lane history.

## Tools

* `tools/piaradish_tool.py` — scene-compiler CLI (lift / validate /
  extract pia3 scenarios).
* `tools/piaradish_fullreplay.py` — full-playthrough replay validation.
* `tools/pia_mes_translation_batch.py` — MES translation extraction
  workspace tooling for pia1/pia2.

## Tests

```
python3 -m unittest discover -s tests
```

The test suite is self-contained and does not require game data.

## Relationship to Kotohako

piaradish originated as an engine lane of the
Kotohako visual-novel porting
suite and was extracted into this standalone repository in December 2026.
The translation pack contracts and runtime integration points shared with
the suite remain documented there.

## License

GPL-3.0-or-later. Copyright the Kotohako contributors.
See `LICENSE`.

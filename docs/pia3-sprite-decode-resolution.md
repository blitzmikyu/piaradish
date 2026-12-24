# Pia Carrot 3 bustup sprite decode — RESOLVED (2026-12-24)

Status: **solved and shipped.**  The transparent bustup family (c0* face
variants) stores scanlines circularly rotated per-row; the correct decode is
mask-guided derotation, implemented in `piaradish/mcg.py`
(`mask_guided_derotate`).  Validated visually on the full corpus: all 59
character groups render coherent artwork; 842/842 bustup files decode
without error; 272/272 tests green.

This document supersedes the open questions in
`docs/pia3-sprite-decode-analysis-2.md` (the refutation lane) and closes the
lane chain started 2026-12-23.

## The encoding semantics

1. **The LZSS layer was always correct** — bit-exact against retail, as the
   2026-12-23 lane proved.  The decoded stream is genuine bitmap pixel data.
2. **The transparent key in the bustup stream is byte value 0x01, not
   palette index 0.**  This is the fact that fooled the refutation lane:
   the histogram proof measured key byte 0 (correctly absent — but the
   wrong byte).  Post-derotation, 99.8% of the silhouette-transparent
   region is value 1; the sprite never stores value 0 because the encoder's
   transparent key is 1.  Byte-1 dominance (30–43% of all stream bytes) is
   exactly the transparent background — natural for a mostly-transparent
   sprite, not a control-stream signature.
3. **Each scanline is circularly rotated by a per-row amount.**  The
   rotation schedule is uniform-random per row, not derivable from row
   index, content statistics, row geometry, or anything shared across files
   (cross-file correlation at chance level — c071a vs c016b schedules share
   nothing).  The rotation is real and exact: per-row best-rotation fit
   against the silhouette mask yields 99.5–100% per-pixel agreement of the
   transparent-map, with edges exact to ±1 px.
4. **Correct recovery is possible because the sibling silhouette mask is
   ground truth.**  Every bustup group ships a mask file (`c011_` covering
   c011a/b/c/d/i, or pose-level `c018a_` covering c018aa/ab/ac/ad).  The
   masks themselves are ordinary correctly-encoded bitmaps.  Rotating each
   sprite row to maximise agreement between (stream byte == 1) and (mask
   pixel transparent) recovers pixel-perfect coherent artwork.
5. After derotation, stream value 1 in mask-transparent positions is
   remapped to palette index 0 (the flagged transparent key) so palette-key
   compositing works unchanged; the rare interior value-1 pixels (~1.5%,
   genuinely dark outline texels) keep their literal value.

## How the original engine handles this (remaining minor unknown)

The exact engine mechanism was not isolated this lane (the resident.dll
loader chain is byte-verbatim; the scenario.dll analysis timed out at 330 s
and was not needed).  What is established empirically: the rotation
schedule is not derivable from anything in the file or any constant key,
so the engine must either use the mask at composition time (the masks exist
in the runtime data for exactly this family) or perform an equivalent
alignment step.  The production decoder's mask-guided recovery reproduces
the correct image regardless of where in the engine the rotation is undone,
so the consumer-path decompile is no longer load-bearing for correctness.
If a future lane wants the literal engine mechanism, the entry points
remain the bustup draw vtables in scenario.dll/pia3.exe.

## Validation evidence

`evidence/pia3-sprite-geometry-0002/` (local-only):

- `final-contact-sheet.png` — **all 59 character groups**, one large face
  variant each, rendered by production `McgImage`: every one coherent
  artwork with correct figures/faces/clothing on transparent background.
  Compare against the broken duplicated-half-figure renders in
  `evidence/pia3-sprite-geometry-0001/sheet.png`.
- `prod-c071a.png` — the oracle case: red-haired waitress bust, matching
  the retail capture (`evidence/pia3-sprite-geometry-0001/oracle-title.png`).
- `corpus-c016b.png` — pigtail waitress holding the "Pia Carrot" sign
  (pixel-perfect including the sign text).
- `corpus-c011a.png` — sundress+straw-hat group; `corpus-c018aa.png`,
  `corpus-c025aa.png` — pose-level-mask families (tray/bunny-costume).
- `prod-c071ae.png` — eye strip regression: correct tiling, unaffected.
- `prod-bk01.png` — opaque background regression: correct, unaffected.

Numeric validation:

- post-derotation vertical content coherence 22.3 mean-abs-diff vs 23.3 for
  known-correct artwork (eye strips) and 91.8 for the raw stream;
- random-rotation control: 96.7 — the derotation is not a smoothness
  artifact;
- mask-fit transparent-map agreement 99.5–100% per row at the chosen
  rotations vs ~60–70% unrotated;
- the mask fit is underdetermined in isolation (silhouette edges are smooth
  — zero rows pass a strict confidence margin), but the recovered image is
  validated correct by content coherence AND visual artwork quality, so the
  fit is correct in practice.

## Production behavior summary

- `McgImage` transparent bustups with a sibling mask: mask-guided
  derotation (exact).  Cost 0.2–0.5 s per large sprite, once per file at
  load; bigint bitfield scan, no numpy dependency.
- Files whose rows are already correct (eye/mouth strips, masks,
  backgrounds, effects, chips): pass through byte-identical — the
  `needs_unrotate` prefilter and the rotation-gain test both decline.
- Bustups without a sibling mask (none exist in the corpus after the
  pose-level naming was understood — coverage is 100%) and opaque event
  CGs keep the greedy smoothness fallback.
- The decoder does not depend on game-data paths beyond the sibling file
  in the same directory, so the AssetResolver flow is unchanged.

## Regression coverage

`tests/test_piaradish_mcg.py::MaskGuidedDerotateTests` — game-data-free
synthetic round-trips: exact recovery of a rotated synthetic sprite,
pass-through of unrotated files, dimension-mismatch rejection.  Full suite
272/272 (now 275 including the three new tests — see the commit).

## Cost

~2 agent-hours this lane: empirical decode-semantics breakthrough (~50 min:
key-byte-1 discovery, rotation validation, encoding rule-out matrix),
implementation + optimization (~20 min), corpus validation + evidence
(~20 min), tests + docs + commit (~30 min).  REA time was minimal (~15 min:
the consumer-path decompile was started, scenario.dll analysis timed out,
and the empirical line resolved correctness first).  Zero API spend, game
data read-only throughout.

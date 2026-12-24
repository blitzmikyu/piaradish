# Pia Carrot 3 bustup sprite decode — continuation lane analysis (2026-12-24)

Status: **shipped per-row rotation theory (commit 5539241) is DEFINITIVELY REFUTED.
The correct model is not yet found.  Decode chain re-examination against the
bustup-specific load/draw path is the required next step.**

This document supersedes the layout conclusions implied by `mcg.py`'s module
comment and the 2026-12-23 resolution-lane TODO entry.  The 2026-12-23
isolation analysis (`docs/pia3-sprite-decode-analysis.md` in the kotohako
repo) remains correct as far as it went; this lane continued it.

## The decisive new fact (read first)

The transparent-key test.  Bustup sprites are transparent-keyed: palette slot
0 carries the key flag, and the oracle (retail capture) shows the correct
image is a single figure surrounded by transparent background.  The correct
bitmap must therefore contain the key index 0 across large regions — for
c016b/c071a well over half the pixels.

Measured on the raw decoded streams (full-input-exact LZSS decode):

| file | stride·h | key-byte count in stream |
|---|---|---|
| c016b | 128100 | **0** |
| c071a | 81536 | **416 — all of them the single stride-padding byte** (w=195 → byte 195 of each row) |
| c011a | 172592 | 1407 — consistent with padding+incidental |
| c011ae (correct eye strip) | 10560 | 132 genuine |
| bk01 (correct opaque background) | 307200 | 822 |

For c071a the "zero bytes" sit at in-row position 195 in **every one of the
416 rows** — i.e. they are exactly the 4-alignment padding and nothing else.
c016b has no padding (width already stride-aligned) and **literally zero**
key bytes.

**This is arrangement-independent.**  Rotation, permutation, tiling, reslicing,
transpose — every rearrangement of a byte stream preserves its byte-value
histogram.  A stream with zero key bytes cannot render to an image whose
correct form is mostly transparent.  Therefore:

1. the per-row circular rotation model shipped in `mcg.py` (5539241) is
   refuted — the greedy solver's smooth output is a smoothness-optimization
   artifact, not recovered artwork (the duplicated half-figures in the
   contact sheet are the tell), and
2. the decoded stream is **not bitmap pixel data at all** in any arrangement.
   It must be a different encoding — the strong candidate being color-keyed
   RLE/overlay runs (skip/run segments encoding only opaque content), which
   naturally contains no key bytes because transparent pixels are never
   stored.  Supporting structural tell: byte value **1 is the most common
   byte in the stream (24161/81536 = 30% for c071a)** — consistent with a
   control-byte-heavy run format, not natural artwork (natural scanlines do
   not have a dominant byte value at 30%).

## Why the earlier "proof" chain does not contradict this

The 2026-12-23 lane proved the LZSS decoder is bit-exact against
`FUN_101045c0` and that the load chain copies bytes verbatim into a DIB —
**for the path it decompiled**.  The resolution lane's draw-path survey
(putCopy/putDraw, FUN_100d3fb0) concluded "plain bottom-up rows, no tiling"
but that survey was of the generic bitmap blit family.  What was never
decompiled is the possibility of a **bustup-specific decode/draw path**: the
ADV object's bustup loader may not route through the generic MCG loader at
all, or may post-process the decoded stream through an RLE expansion stage
the earlier chain analysis didn't cover.  The eye strips (e/m suffixes) and
backgrounds decode correct as bitmaps, so the split is exactly along
file-family lines — consistent with two different consumer paths, not with a
decoder defect.

Alternative hypothesis that also fits every fact: the bustup stream **is**
the bitmap of the *opaque content only*, packed row-major without key bytes
because the sprite rows were stored pre-clipped to content bounding boxes —
i.e. variable row widths.  The constant total (exactly stride4·h) argues
against simple clipping, but a hybrid (fixed-size content window per row
with RLE skips inside) remains open.  The RLE-parse validation against the
mask silhouette (`c071_` nonzero region = body silhouette, decodes cleanly)
is the cheapest decisive test and was scripted but not yet conclusive at
timebox.

## Oracle validation result (mission step 3 — completed, negative)

The original game runs natively on this host; harness in `D:\tmp\piaprobe`
(launch.ps1/capture.ps1/click.ps1/keys.ps1/totitle.ps1 — all still working,
zero modification needed).  Captured the retail title screen
(`oracle-title.png` in evidence): a large bustup of the red-haired waitress
(tan vest, red skirt).  Identified the exact sprite: **`dat/bustup/c071a.mcg`**
(matched by hair/vest/skirt against all 71 `c*a` variants rendered to the
evidence contact sheet `oracle-compare/sheet.png`).

Comparison against the production decoder output:

- **Retail**: one complete figure, vertically centered, full height,
  coherent face/hair/cloth.
- **piaradish `McgImage` (current main, unrotation active)**: two vertically
  stacked partial figures — a face fragment on the left and a second face
  fragment on the right, dress regions duplicated.  See
  `oracle-compare/c071a.png`.  The coordinate-descent refinement experiment
  converges to the same duplicated structure — it is a stable optimum of the
  smoothness objective, i.e. the objective itself rewards the wrong geometry.
- Raw unrotated decode: horizontal scanline noise (as documented 2026-12-23).

Verdict: the shipped fix improves visual plausibility on some files (cg/001,
cg/002 renders look superficially coherent) but is **demonstrably wrong** on
the oracle-validated case and cannot be correct in principle (the histogram
proof above).  The cg/001/002 "success" cases are event CGs that are opaque
full-frame images — for those, no key bytes are *expected*, the rotation
model is not refuted by the histogram argument, and the greedy output may be
close to correct.  The refutation is specific to the transparent bustup
family — but that family is the one the mission is about.

## Tests eliminated this lane (in addition to prior lanes' matrix)

| hypothesis | result |
|---|---|
| eye/mouth strip content embedded in face file (exact match) | not found |
| eye/mouth strip embedded rotation-tolerantly | **row 74 of c071a contains eye-strip row-18 content contiguously** — but the eye strip is a re-encode at different width, so this proves shared artwork, not embedding; inconclusive for layout |
| stream is column-major | coherence flat, no |
| stream is vertical-strip tiles (widths 8–98 divisors) | coherence flat, no |
| stream re-sliced at any width 80–420 | no width beats stride meaningfully (vcoh ~0.19 everywhere incl. stride) |
| continuous 1D pixel flow at lag wt (scan all lags 100–900) | weak peaks z≈3 at lag 794 (c071a) / 539 (c016b) — non-integral rows-per-lag, not decisive; no strong peak exists |
| rows are only rotated, vertical order correct | mask-alignment derotation renders noise; rotation amounts uniform-random with zero arithmetic structure (a,b fit 6/426); **and the whole model is refuted by the key-byte histogram regardless** |
| rows are correct scanlines at all (adjacent-row rotation scan) | best-rotation agreement for adjacent pairs only 0.39–0.81 — far below what vertically adjacent natural scanlines give; many rows cannot be natural neighbors in stream order |
| joint coordinate-descent rotation optimization over whole image | converges to coherent-looking but structurally duplicated (wrong) figures; objective under-constrained |

## What the next lane must do

1. **Decompile the bustup load/draw path specifically** — not the generic
   bitmap blits.  Entry points: xrefs of the loader thunk `FUN_101043a0`
   (noted unfollowed at `0x100f9db4` and `0x1012861c` in the 2026-12-23 doc),
   and the ADV object construction that associates the c0*/e0* filename
   family with its renderer.  Look specifically for an RLE expansion stage
   (skip/run loop) or a second decode pass applied to the bytes after the
   generic MCG load — or a completely separate reader for bustup files.
   REA evidence bundle for resident.dll is already open
   (`ev_644f007a02a7c75b0d3fb98edf06aef074d656697d5d994bd13b89d4eca26fc9`).
2. Cheapest empirical oracle in parallel: parse the stream as candidate RLE
   schemes and validate opaque-placement against the `_` mask silhouette
   (c071_ decodes cleanly and is pixel-perfect).  Scheme space: byte-pair
   (skip,run)+literals, control-bit bytes, per-row vs continuous.  The mask
   is ground truth — a correct parse will place opaque pixels exactly inside
   the silhouette.  `D:\tmp\spritefix2\rle_test.py` is the scaffold.
3. Byte-value-1 dominance measured precisely this lane: **38% (c016b), 30%
   (c071a), 43% (c011a)** of all stream bytes are value 1 — and it is uniform
   across both parities, killing the naive (count,value) pair-RLE theory
   (even/odd histograms identical, pair-expansion ratio an impossible 42–50×).
   Candidate explanations remaining: a non-pair RLE control scheme (escape-
   coded or bit-packed runs), or a byte-wise delta/predictor post-transform
   applied after LZSS (delta-1 dominance would still be odd for natural art
   but a predictor indexed by small positive deltas is conceivable), or a
   second decompression stage.  All of these imply a **bustup-specific post-
   processing stage the generic-chain decompile did not cover** — reinforcing
   that the next lane must find the bustup consumer in the binary.
4. Structural anomalies banked for the next lane: exactly-one-zero-per-row
   at the stride padding position for c071a (the padding byte exists but no
   content zeros); eye-strip row-18 content verifiably embedded contiguously
   inside c071a stream row 74 (rotation-tolerant search hit) — proof rows do
   carry real artwork fragments contiguously; adjacent-row rotation-scan
   agreement 0.39–0.81 inconsistent with natural scanline adjacency in
   stream order.

## Production-code disposition

`mcg.py`'s unrotation path is left in place in this lane with a corrected
honesty comment: it is a *visual smoothing approximation* whose output is
demonstrably incorrect for the transparent bustup family, not recovered
artwork.  Ripping it out was considered; retained because (a) opaque event
CGs are not refuted and benefit, (b) the failure is silent either way, and
(c) the correct fix is upstream of this code once the true encoding is
recovered.  The module comment now states the refutation plainly so no
future lane treats the output as ground truth.  A game-data-free regression
test pins the current behavior so the eventual correct implementation has a
differential target.

## Evidence layout

`evidence/pia3-sprite-geometry-0001/` (this repo, local-only):
- `oracle-title.png` — retail capture, c071a on screen
- `sheet.png` — contact sheet of all 71 c*a variants as decoded by current main
- `c071a.png`, `c016b.png` — current-decoder renders (wrong)
- `c071a-cd.png` — coordinate-descent experiment render (wrong, duplicated)
- `c071a-mask.png` — the underscore mask silhouette (correct decode)
- `keybyte-census.json` — the key-byte histogram table (the refutation)
- `README.md` — this summary

Scratch/regenerable analysis scripts: `D:\tmp\spritefix2\*.py`
(probe_family, probe_rot, perm_test, transposed_test, chain_test, flow_test,
reslice_test, rle_test, anchor_test, oracle_derot, final_evidence,
header_breakthrough, crosscheck).

## Cost

~1.5 agent-hours: oracle capture + sprite identification (~25 min), geometry
hypothesis matrix (~30 min), key-byte histogram discovery + verification
(~15 min), documentation (~20 min).  Zero API spend.  Game data read-only.
The 30–90 minute estimate from the prior doc was honest for the draw-path
decompile scope; this lane instead falsified the standing model, which is
the more valuable outcome: the previous lane's "resolution" was a false
summit, and continuing to build on it would have cost more than re-opening
the question.

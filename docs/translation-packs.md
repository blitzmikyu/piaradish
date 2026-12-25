# Translation overlay packs — the piaradish-pack-v1 contract

The pack lane closes the production loop: batch translation output
ingests into workspace tables (`merged-en.jsonl`), the pack build
assembles a runtime overlay, and the engine substitutes English at
emission time.  Nothing in this lane touches game data — the overlay is
pure runtime text replacement in the host engine.

## Architecture (three owned layers)

```
production workspace                    engine runtime
--------------------                    --------------
merged-en.jsonl   --pack build-->  <game>-<ver>.piapack
(row/id/en tables                      zip: manifest.json
 keyed by stable                       lines.jsonl
 extraction ids)                       choices.jsonl
                                            |
                                            v
                            mesvm backend (emission side)
                            - assembles display lines exactly
                              like the extraction lane
                            - tags every message emission with
                              its emission key
                            - rewrites choice-caption brackets
                              in place (vare8 string store)
                                            |
                                            v
                            TextResolver (presentation side)
                            - pack override -> original fallback
                            - {name} interpolation at display time
                            - PUA glyph policy (keep / map)
```

The seam direction matters: the **backend** computes emission keys and
supplies pack text into the emission surface; the **presentation layer**
owns the resolution decision and the rendering policy.  Neither reaches
into the other — the emission key is the whole contract.

## Pack format

A `.piapack` zip, three members.  `manifest.json`:

```json
{"format": "piaradish-pack-v1", "game": "pia2", "version": "0.1.0",
 "built": "...", "source_rows": 16142, "translated_rows": 16142,
 "line_entries": 14976, "frag_entries": 3000, "choice_entries": 500,
 "source_sha256": "<sha256 of the merged-en.jsonl input>",
 "player_name_token": "{name}", "pua_policy": "keep",
 "pua_map": {}, "speakers": {}}
```

`lines.jsonl` — one entry per line:

```json
{"key":"mes:7m28d.mes:off115-t","id":"pia2:7m28d.mes:off115-t:abcdef0123","en":"English line","frag":0}
{"key":"mes:am001.mes:off1401-t","en":"","frag":1}
```

`frag:1` entries are continuation-fragment suppressions: the SmartAdv
(pia1) generation merges consecutive 0x11 text ops into one display
line, so the pack substitutes the whole line at the line-start key and
suppresses the continuation ops' keys (defensive coverage for any
per-op emission path — without them, Japanese tail fragments would
display after the substituted line start).

`choices.jsonl`:

```json
{"key":"mes:7m28d.mes:c1ab-c","id":"...","slot":3,"en":"English caption"}
```

## Emission keys

Keys are locators the runtime computes at emission time:

| family | key shape | keyed at |
|---|---|---|
| mesvm display line | `mes:<script-lower>:off<hex>-t` | the line's FIRST 0x11 text op byte offset |
| mesvm choice caption | `mes:<script-lower>:c<hex>-c` | the 0x13 bracket op writing the caption |
| scenedll message (future) | `pia3:<scene>:p<hexpc>` | the message call's program counter |

Extraction rows carry the same byte offsets, so the pack build maps rows
onto keys exactly — validated structurally by `pack-validate` against
the canonical corpus.

## Display-line assembly (the load-bearing invariant)

The runtime merges display lines exactly like the extraction lane:

* **ADVWin32 (pia2)**: a line is a run of 0x11 text ops joined by 0x38
  name-insert ops, broken by any other opcode.  Fragments join with
  `{name}` at the insertion gaps.  One emission per line, keyed at the
  line-start op.  (The pre-pack per-op fanout is gone — merged emission
  is a strict improvement for presentation and the only shape the pack
  can key against.)
* **SmartAdv (pia1)**: inside the 0x7c display unit the inline-consumed
  text-op run merges into one line keyed at its first op; stray text
  outside 0x7c (modules, boot scripts) merges consecutive runs the same
  way.  Speaker labels are separate emissions, mirroring extraction.

## Resolution semantics

* Pack key present → substituted text; absent → original Japanese passes
  through.  **A partial pack is a valid pack** — production can ship
  incrementally.
* `{name}` (pia2) interpolates the configured player name at display
  time — the token stays verbatim in pack text, per the translator
  briefs.  Untranslated pass-through rows get the same treatment.
* PUA glyphs (U+E000–F8FF): default policy `keep` (verbatim — they are
  game-font ornaments); `map` substitutes per the manifest's `pua_map`.
* Choice captions are NOT display-line emissions: the mesvm writes them
  into vare8 string variables through bracket expressions.  The backend
  rewrites the bracket's string operand in place at the keyed op, so
  the variable store carries English and the game's own menu logic
  displays it unmodified.

## The menu/system-text question

Choice captions (pia2 `0x13` vare8/str brackets; pia1 vare8 nonzero-slot
writes) **are covered by the same resolution path** — they are extraction
rows (`kind: "choice"`), they ingest into the same merged table, and the
pack substitutes them through the bracket rewrite.  What this lane does
NOT cover:

* **System screens** (save/load/config/status) are native engine surfaces
  in the originals, reimplemented host-side in `screens.py`/`simui.py` —
  their strings are host-side English already or host-side literals, not
  corpus rows.
* **Speaker name plates** are metadata, not rows.  The resolver applies
  `{name}` interpolation to plates and a pack may carry a `speakers`
  display-name table, but heroine names are romanization decisions for
  the style guide, not translation rows.  (The extraction lane never
  emits them as rows — correct per the briefs.)
* pia3 system/table-driven strings (the `_system` rows in
  `piaradish/textexport.py`) have no pack lane yet — pia3 is not in the
  current production wave.

## Production ingestion — what the wave needs to know

1. Produce batches per the runbook; ingest with
   `python3 tools/pia_mes_translation_batch.py ingest pia2 FILE` as
   documented.  Nothing about ingestion changes.
2. When the corpus is machine-draft-complete (or at any partial point):
   ```sh
   python3 tools/pia_mes_translation_batch.py pack pia2 --version 0.1.0
   python3 tools/pia_mes_translation_batch.py pack-validate pia2 \
       /mnt/d/Devin/game-sources/translation-workspaces/piaradish/pia2/pia2-0.1.0.piapack
   ```
   The pack defaults to the workspace; copy it anywhere — it is
   self-contained.  `target` text wins over `machine` when both exist
   (professional override semantics), untranslated rows pass through.
3. Row texts must respect the contracts already enforced at ingest
   (newline budget, `{name}` verbatim, PUA verbatim) — the pack layer
   adds NO further constraints: any text passing ingest renders.
4. Rebuilding after a QA pass is just re-running `pack` with a bumped
   version — the pack is a pure function of `merged-en.jsonl`.
5. Player runtime usage: install the pack into the backend
   (`MesVmBackend(archive, core, pack=pack)` or `backend.pack = pack`)
   and build the presentation resolver with `pack.resolver(player_name=...)`.
   The capture harness demonstrates both (`piaradish_mes_visual.py
   capture --pack PATH --player-name NAME`).

## Evidence

`evidence/pack-integration-0001/` (pia2) and `evidence/pack-integration-0002/`
(pia1): synthetic-probe packs over real extraction rows, live execution
of the boot chains, compositor captures with substituted text, per-key
substitution logs.  22 unit tests in `tests/test_piaradish_pack.py` pin
the mechanism game-data-free.

## Voice overlay extension (piaradish-pack-v1 voice members)

2026-12-25 — the pia1 PC-FX voice pack lane.  Voice is a second payload
class beyond text: the same zip carries two additional members.

`voice.jsonl` — one entry per voiced display line, keyed on the SAME
emission keys as text:

    {"key":"mes:call03.mec:off38b-t","clip":"v026_c96308","vidx":26,"lba":96308,"byte_len":21162,"dur":5.287}

`voice/<clip>.opus` — the audio payload, opus/48kHz mono (libopus 24k
VBR), zip-STORED (already compressed).  Clip member names carry their
disc provenance: `v<vidx>_c<scsi_lba>`.

Semantics:

* The binding is **pack-keyed, not script-keyed**: the pia1 PC scripts
  are unvoiced, so the mesvm never carries voice ids for them — the pack
  binds audio to the line emission itself.  The presenter resolves the
  binding at `message` emission time (ret-context key lookup), records a
  directive in `voice_log`, and forwards it to the interactive
  `voice_sink` hook (`piaradish/voiceplay.py:PackVoiceSink` — ffmpeg
  transcode to wav cache + pygame playback, interrupt-on-new-line policy
  matching the original channel replacement).
* `vidx`/`lba`/`byte_len`/`dur` are provenance/audit metadata; the
  runtime only needs `clip`.
* Multi-take rows carry `alts`: alternative PC-FX table positions for
  the same line (the PC-FX port re-recorded some lines across
  scenario-variant script blocks).  The primary clip is the first
  positioned alternative; runtime plays primary only.  Whether
  alternatives differ audibly is unvalidated — they are preserved for
  the QA lane, not shipped as selective content.
* Voice entries exist only for rows whose PC-FX table position is known:
  256/308 keymap rows in the 0.1.0 pack.  The 32 rows in the vidx 127-164
  hole (phone-conversation continuous takes) have no per-line positions —
  see the phone-semantics note below — and the 20 unmatched rows are
  PC-text variants of the same material.
* A voice-carrying pack is still a valid text pack: the members are
  additive, text-only consumers ignore them, and a pack may carry voice
  with zero translated lines (the 0.1.0 PC-FX pack is exactly that —
  Japanese text passes through, voice overlays).

Consumption:

    pack = TranslationPack.load('pia1-pcfx-voice-0.1.0.piapack')
    backend.pack = pack                     # mesvm emission keys ride the backend
    pres = Presenter(resolver, game_root, text_resolver=pack.resolver())
    pres.voice_sink = PackVoiceSink(pack)   # interactive audio (ffmpeg+pygame)
    # headless validation needs no sink: pres.voice_log is the directive evidence

Evidence: `evidence/pia1-voice-pack-0001/` — the decode root-cause, the
e2e directive capture over the phone-call units, the payload decode
census, and the pack build report.

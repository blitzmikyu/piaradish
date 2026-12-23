# pia2 (ADVWin32 generation) asset formats

Date: 2026-12-23. Lane: pia2 asset formats. Status vocabulary: **solved** =
implemented and corpus-validated; **parsed** = container/structure validated
but pixel/event payload not fully decoded; **documented-blocker** = analysis
depth recorded, implementation blocked on further reversing.

Companion evidence: `piaradish-pia2assets-0001/` (inventory JSON/JSONL,
rendered probe PNGs). Corpus: read-only `D:\Devin\game-sources\extracted\pia-carrot-2`.

## 1. MRG container methods — SOLVED

`piaradish/mrg.py`. v1-original index flavor, all five archives decode.
Method census across the corpus:

| archive | entries | methods | notes |
|---|---|---|---|
| CG.MRG | 1,225 | m0 ×897, m1 ×265, m2 ×63 | MCG ×970, MCA ×255 |
| DAT.MRG | 73 | m0 ×45, m1 ×28 | CLM ×70, CUR ×2, MCG ×1 |
| SOUND.MRG | 168 | m0 ×2, m1 ×166 | MSD ×100, WAV ×68 |
| MES.MRG | 401 | m0 ×2, m1 ×399 | scripts (already proven in mesvm lane) |
| VOICE.MRG | 7,232 | plain PCM WAV | solved per generation analysis — zero work |

- **Method 1** — LZSS ring-buffer (frame 0x1000, init pos 0xfee, count = hi
  nibble + 3, input-bound). Validated: byte-exact decompression confirmed at
  the binary level (SYSTEM.UNT 0x10005dd0 / GRAPHIC.UNT 0x10005700
  disassembly matches the transcription exactly).
- **Method 2** — arithmetic coder, transcribed from GARbro's MrgDecoder
  (MIT). Stream layout: u32 XOR-masked output size, 256-byte cumulative
  frequency table, XOR key at +0x104, big-endian bitstream. Method 2 chains
  LZSS over the arithmetic output. **Validated 63/63 method-2 MCA members:
  every decode yields a structurally valid MCA container whose unpacked size
  matches the index exactly** (`MCA \0\0 01 00` magic, sane frame tables).
- **Method 3** — arithmetic alone (no LZSS chain); not present in the pia2
  corpus but implemented for completeness.

## 2. CLM images — SOLVED

`piaradish/pia2img.py: ClmImage`. 70/70 DAT.MRG members decode with exact
unpacked sizes (all 640×480 8-bit, ~307,200 bytes each) and render as
structurally coherent images.

Format: `CLM 1.00` 0x40-byte header (data_offset @0x10, width @0x1C,
height @0x20, bpp @0x24, unpacked @0x28), inline 1024-byte BGRA palette at
data_offset, LZSS pixel body. The plates are UI compositing layers:
selection-bar strips (`2SELL*`), a color-grid test plate (`CDATA` — renders
as a perfect palette test pattern, the strongest possible correctness
proof), menu/config overlays. The dominant saturated green in the plates is
the chroma-key background, consistent with palette byte-4 key flags.
Visual proofs in `piaradish-pia2assets-0001/clm-*.png`.

## 3. MCA multi-frame images — SOLVED (2026-12-23, key mechanism reversed)

`piaradish/pia2img.py: McaImage`. Container fully decoded: 0x30-byte header,
inline palette (bpp 8), frame-offset table, per-frame 0x20-byte headers
(method@0, x@4, y@8, width@0xC, height@0x10, packed@0x14, unpacked@0x18).
**255/255 MCA members parse; 2,661 frames total**; every frame decrypts and
LZSS-decompresses to exactly its header-declared unpacked size.

**The pixel payload mechanism — solved.** The pre-key analysis (below, kept
for the record) reached the correct mechanism family but missed three
details that the 2026-12-23 follow-up pinned down:

1. **The cipher applies to the COMPRESSED bytes, before LZSS — not after.**
   The GRAPHIC.UNT unpacker prologue at 0x10005706-0x10005726 decrypts the
   compressed input in place (`rol al,1 / xor al,bl / add bl,cl` — key
   accumulates the remaining-count low byte), then runs the standard LZSS
   over the plaintext. Encoding order at pack time was compress-then-encrypt.
   Every pre-solution brute force decrypt-then-inspect round missed because
   the exact-consumption oracle was never applied to the right byte layer —
   piaradish's output-capped LZSS hid input-consumption desync.
2. **The key is the constant 1 for the entire pia2 corpus.** Brute force
   with the exact-consumption oracle (correct key ⇔ LZSS input exhausts
   exactly as the output completes): key 1 is unique for every member —
   next-best keys leave ~84,000 input bytes unconsumed versus exactly 0-1
   for key 1. The engine sources it from image-object field +0x150 populated
   through the SYSTEM.UNT image-load chain; whatever that chain computes for
   pia2, the effective value is 1 for all 970 MCGs and all 2,661 MCA frames.
3. **Cipher coverage differs per container.** MCA frames: the full compressed
   length — input-bound LZSS then reproduces the header-declared unpacked
   size exactly. MCG single images: coverage is len-1 (the final byte is
   untouched — either a pad byte or an off-by-one in the engine's body-length
   computation; GARbro transcribes the same len-1 coverage in
   `McgDecoder.UnpackV101`).

Validation evidence: 970/970 MCG and 255/255 MCA containers (2,661 frames)
decode with zero failures in the inventory run; visual proofs render coherent
artwork — full event CGs (p2ev40: water-play scene with correct color/anatomy),
character animation strips (kouji19: five-pose protagonist row), MCA eye/mouth
cels on chroma-key green (alv01, 011F — exactly the overlay fragments the
engine composites onto bust-ups), and the album thumbnail sheets. Coherence
metric on flat artwork: horizontal-neighbor equality 0.82 (noise baseline
0.057, random 0.004). Proofs in `piaradish-pia2assets-0002/`.

Residual curiosities (non-blocking, documented for completeness):

* The GRAPHIC.UNT frame-decode dispatch at 0x10004c78-0x10004c80 pushes a
  literal 0 as the key argument for method-1 frames — yet corpus evidence
  proves frames ARE key-1 encrypted. Either that dispatch is a legacy/unused
  path for MCA content, or frame decryption happens upstream in SYSTEM.UNT's
  load chain. The MCA path has no direct callers in GRAPHIC.UNT (it is
  reached through the unit callback table), consistent with the legacy-path
  reading. Empirical decode is unambiguous either way.
* MCG 2.00 arithmetic-channel images do not exist in the pia2 corpus and
  remain unimplemented (GARbro documents the format: per-channel arithmetic
  planes + Paeth-like reconstruction filter).
* Frame x/y composition offsets (header +4/+8) are now parsed and exposed —
  the engine copies them into image-object fields 0x88/0x8c at decode time.

### Pre-solution analysis (kept for the record)

<details>
The 2026-12-23 morning lane left this item as the documented blocker with
these partially-correct observations: the three-way decode dispatch in
GRAPHIC.UNT (arith/LZSS/third), the key flow from image-object +0x150, the
failed fixed-key brute force (wrong byte layer — output-side instead of
compressed-input-side), and the plaintext palette. The elimination matrix in
that analysis remains valid for the interpretation-level hypotheses it
covered (row-rotation, deltas, transpose, tiling, nibble/bit tricks); none of
those were ever the issue — the payload was simply still encrypted.
</details>

## 4. MCG 1.01 images — SOLVED (same key mechanism as MCA §3)

`piaradish/pia2img.py: McgV1`. Full pipeline: header parse, palette, key-1
cipher over the compressed body (len-1 coverage), LZSS. 970/970 corpus
members decode; visual proofs coherent — see §3.

## 5. WMSD music — SOLVED at structure level, transcode prototype

`piaradish/wmsd.py`. **Original reverse engineering** — undocumented in
GARbro and all public sources. Key findings:

- **WMSD is a timestamped-MIDI container, not sampled audio.** MMEDIA.UNT
  uses the midiStream API family (midiStreamOpen/Out/Property); the engine
  plays these as MIDI streams. The 1997 original was CD-DA+MIDI; the 2001
  re-release moved BGM into this container.
- Fixed 12-byte event records: u32 delta-time, u32 extra (almost always
  zero; nonzero only in trailing loop/fade records), u32 MIDI event packed
  LE (status @+8, data1 @+9, data2 @+10).
- Header: offsets @4/8/0xC, division hint @0x10 (values 3-19 across corpus —
  the per-song PPQ or tempo scaling), setup region 0x40..events_offset
  carrying the GM/GS initialization sequence (controller/program-change
  records, `ff 58` time-signature metas).
- **Corpus validation: 100/100 files parse clean**; sample file PC2_01A:
  42,482 records, 6,994 note-ons/7,014 note-offs, ~271k ticks of valid-MIDI
  timeline (≈3.7min at 60ppq/120bpm — plausible BGM loop length). Corpus-wide
  2.9M records, 957k valid-MIDI events.
- `to_smf()` transcodes to standard type-0 MIDI.

**Open questions** (documented, non-blocking for structure-level use):
- Records with status byte 0 but nonzero extra/delta (~60% of records) —
  their semantics are not yet pinned. Hypotheses: running-status data or
  per-track voice-management records. They do not affect the structural
  parse but their exclusion means the SMF output is rhythmically
  approximate; exact playback fidelity needs one more reversing pass.
- The trailing loop/fade record family (pitch-bend-shaped bytes at shifted
  offsets) — the loop-point encoding.
- Exact PPQ division and tempo source (no ff51 tempo metas in-stream).
- Playback path alternative: since the engine uses midiStreamOut, a runtime
  could feed the event stream to a software synth directly; the SMF
  transcode is the extraction path.

## 6. Voice — SOLVED (zero work, per generation analysis)

7,232 PCM WAV (RIFF fmt 1, 22,050Hz 8-bit mono) in VOICE.MRG. The 68 SOUND.MRG
WAV effects are likewise plain RIFF. Extraction is the generic MRG path.

## What blocks pia2 full presentation

1. ~~MCG/MCA pixel decoding~~ — SOLVED 2026-12-23 (§3/§4).
2. WMSD playback fidelity — the open questions in §5 (structure solved;
   music playback possible but approximate until the record semantics are
   finalized).
3. CLM compositing semantics — how plates layer onto scenes (engine
   concern, not a format concern).

## Cost actuals

Lane ran ~3h of the 2-4h estimate: method-2 arithmetic validated on first
implementation (63/63); CLM solved clean; WMSD reversed from zero to
structural solution in ~40 minutes of analysis; the MCG/MCA pixel-key hunt
consumed the majority of the lane (~1.5h) across black-box brute force,
GARbro transcription analysis, and native disassembly — ending at a precise
blocker statement with two concrete follow-up paths rather than a solution.

Follow-up lane (2026-12-23 afternoon, ~1h): the static-disassembly path
solved it without needing the dynamic oracle. Reading the GRAPHIC.UNT
unpacker prologue byte-for-byte established the compress-then-encrypt
operation order; the MCG-native decode path at 0x100048c0-0x1000496b (passing
the live key, unlike the frame path) confirmed the mechanism; the
exact-consumption brute-force oracle then pinned key = 1 uniquely. Corpus
validation and visual proofs green on first implementation; piaradish test
suite 204/204.

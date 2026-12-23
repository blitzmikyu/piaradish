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

## 3. MCA multi-frame images — PARSED (container solved, pixels blocked)

`piaradish/pia2img.py: McaImage`. Container fully decoded: 0x30-byte header,
inline palette (bpp 8), frame-offset table, per-frame 0x20-byte headers
(method/width/height/packed/unpacked). **255/255 MCA members parse; 2,661
frames total**; every frame LZSS-decompresses to exactly its header-declared
unpacked size. Frame geometry is sane (e.g. 013F.MCA: 25 frames of 94×75 —
mouth/eye animation strips for character bust-ups).

**Blocker — pixel payload encoding.** LZSS output is structurally exact but
renders as sparse noise in every tested interpretation (raw rows, transposed,
h/v delta, row-unrotation, grayscale). Analysis depth reached:

1. The MCG/MCA pixel bytes are the same family of encoding (both noise).
2. Disassembly of the GRAPHIC.UNT decode dispatch (0x10004be0-0x10004c95)
   proves three decode paths selected by image-header type: type-0 =
   arithmetic decoder at 0x10005010 with encrypted frequency table (key
   schedule `k += 0x100-i` over the first 256 bytes only), type-1 = LZSS,
   type-2+ = third decoder at 0x1000cae0. Version `2.00` heads take the
   arithmetic path; `1.01` takes LZSS.
3. Both paths receive a **decryption key** from image-object field +0x150,
   which is populated by the caller (SYSTEM.UNT 0x100032a5/0x100034e8/0x10003909
   store `[ebp+0x24]` into it) — the key is a per-call parameter originating
   in the script engine's image-load opcode path, not a fixed constant in
   either binary's immediate data. Recovering it requires tracing the
   SYSTEM.UNT call sites' callers (the script VM's bitmap-load opcode
   handler) — the next concrete reversing step.
4. Brute force of all 256 keys under the MRG-index byte cipher (rol1/xor/
   k+=remaining) does NOT yield exact-size decodes for any MCG tested, so
   either the key cipher for image data differs from the archive-index
   cipher variant tried, or the pixel data additionally needs the type-0/2
   post-transform. The arithmetic hypothesis was definitively excluded for
   MCG 1.01 bodies (no key produces a valid frequency table decode).
5. Palette structure IS plaintext: BGRA quads at header+0x40 with leading
   transparent-black entries (`00 00 00 01` repeating), real colors from
   entry ~22 (`3f 4d 8c` muted tones) — no decryption needed there.

This is the single remaining hard blocker for pia2 image presentation.
Estimated follow-up: 1-2h of focused reversing on the SYSTEM.UNT image-load
call chain, or a dynamic oracle run (fan-rebuilt ADVWIN32 is runnable; a
debugger session breaking on the 0x10005700 unpacker entry would observe
the key argument directly — probably the cheapest path).

## 4. MCG 1.01 images — PARSED (same pixel blocker)

`piaradish/pia2img.py: McgV1`. Header parse, palette extraction, and the
LZSS decompression chain implemented per GARbro's format documentation.
Same pixel-payload blocker as MCA §3 — the container work is done, the
pixel decoding awaits the key question.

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

1. **MCG/MCA pixel decoding** (§3) — the one hard reversing item: the
   image-data decryption key/algorithm. Everything else visual is solved.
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

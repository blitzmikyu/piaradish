"""pia3 voice `.v` decoder — production extraction/runtime tooling.

Format documentation: docs/pia3-asset-formats.md.  Validation anchors:
workspace/piaradish-extract/voice-inventory.jsonl carries per-file FNV-1a
hashes of this decoder's output across the full 16,437-file corpus.

MCG image decoding lives in tools/piaradish/mcg.py (presentation lane);
both modules share the codec documentation in docs/pia3-asset-formats.md.
"""
import struct

# --- .v voice codec -------------------------------------------------------
# Headerless 4-bit ADPCM mono.  High nibble first.  IMA index/step tables,
# custom delta ((nibble & 7) * step) >> 2 computed with the PRE-update step,
# index updated first, predictor clamped to s16 range.

VOICE_ADJ = [-1, -1, -1, -1, 2, 4, 6, 8, -1, -1, -1, -1, 2, 4, 6, 8]
VOICE_STEP = [
    7, 8, 9, 10, 11, 12, 13, 14, 16, 17, 19, 21, 23, 25, 28, 31, 34, 37, 41,
    45, 50, 55, 60, 66, 73, 80, 88, 97, 107, 118, 130, 143, 157, 173, 190,
    209, 230, 253, 279, 307, 337, 371, 408, 449, 494, 544, 598, 658, 724,
    796, 876, 963, 1060, 1166, 1282, 1411, 1552, 1707, 1878, 2066, 2272,
    2499, 2749, 3024, 3327, 3660, 4026, 4428, 4871, 5358, 5894, 6484, 7132,
    7845, 8630, 9493, 10442, 11487, 12635, 13899, 15289, 16818, 18500, 20350,
    22385, 24623, 27086, 29794, 32767]

VOICE_RATE = 22050  # inferred: engine upsamples 2x to stereo at 44100 output


def decode_voice(data):
    """Decode .v bytes to a list of s16 PCM samples (mono, VOICE_RATE Hz)."""
    p = 0
    idx = 0
    step = VOICE_STEP[0]
    out = []
    append = out.append
    adj = VOICE_ADJ
    steps = VOICE_STEP
    for x in data:
        for nib in (x >> 4, x & 15):
            idx += adj[nib]
            if idx < 0:
                idx = 0
            elif idx > 88:
                idx = 88
            d = ((nib & 7) * step) >> 2
            q = p - d if nib & 8 else p + d
            if q < -32768:
                q = -32768
            elif q > 32767:
                q = 32767
            p = q
            step = steps[idx]
            append(q)
    return out


def decode_voice_bytes(data):
    """Decode .v bytes to s16le PCM bytes."""
    return struct.pack('<%dh' % (len(data) * 2), *decode_voice(data))


def pcm_fnv64(samples):
    """FNV-1a 64 over s16le PCM bytes — the voice-inventory hash function.
    Any reimplementation can validate against the corpus inventory."""
    h = 1469598103934665603
    for q in samples:
        v = q & 0xffff
        h ^= (v & 0xff)
        h = (h * 1099511628211) & 0xffffffffffffffff
        h ^= (v >> 8)
        h = (h * 1099511628211) & 0xffffffffffffffff
    return format(h, 'x')

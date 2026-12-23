"""pia2-generation image decoders: CLM, MCA, MCG 1.00/1.01.

These are the ADVWin32-generation (pia2) asset formats, distinct from the
pia3 loose-file MCG family handled in mcg.py.  All three formats transcribe
GARbro's (MIT) ArcFormats/FC01 decoders, validated against the real corpus
in D:\\Devin\\game-sources\\extracted\\pia-carrot-2 (read-only):

* **MCG 1.00/1.01** — single image: 8-bit indexed + 1024-byte palette,
  16/24-bit direct colour, optionally obfuscated with the MRG v1 byte
  rotation cipher, body LZSS-compressed (the same ring-buffer LZSS as MRG
  method 1).  pia2 uses 8-bit almost exclusively.
* **MCA** — multi-frame image container used for event-CG variants and
  animation strips: frame-offset table, each frame independently
  method-0/1 packed, encrypted with the same byte cipher under a per-game
  key (pia2: zero — plain LZSS).
* **CLM** — single image, structurally an uncompressed cousin of MCG:
  same 0x40-byte header shape, palette inline, LZSS body.  In DAT.MRG the
  70 CLMs are 640x480 8-bit full-screen UI/character-layer plates
  (~307200 unpacked bytes each).

Decoders take bytes (already extracted from the MRG container) and return
RGBA — the same output shape as mcg.McgImage so presentation code can treat
the generations uniformly.
"""
from __future__ import annotations

import struct

from piaradish.mrg import lzss_unpack, decrypt_index_v1, MrgError


class ImageError(Exception):
    pass


def _rgba_from_indexed(indices, stride, width, height, palette):
    """palette: list of (r,g,b,flag) — flag nonzero = transparent key."""
    out = bytearray(width * height * 4)
    j = 0
    for y in range(height):
        row = indices[y * stride:y * stride + width]
        for idx in row:
            r, g, b, a = palette[idx]
            out[j] = r
            out[j + 1] = g
            out[j + 2] = b
            out[j + 3] = 0 if a else 255
            j += 4
    return bytes(out)


def parse_palette(buf, offset=0):
    """256 BGRA quads -> list of (r,g,b,flag)."""
    pal = []
    for i in range(256):
        bl, g, rd, a = buf[offset + i * 4:offset + i * 4 + 4]
        pal.append((rd, g, bl, a))
    return pal


# pia2 image-data key, recovered 2026-12-23 by corpus brute force against the
# exact-consumption oracle documented in docs/pia2-asset-formats.md §3: the
# GRAPHIC.UNT unpacker cipher prologue (rol1/xor/key += remaining) covers the
# compressed input; the correct key is the unique value whose decrypted stream
# LZSS-decompresses with the input exhausted exactly as the output completes.
# Key 1 satisfies this for 970/970 MCG members and 2,661/2,661 MCA frames of
# the pia2 corpus — no other key comes close (next-best leftover ~84,000 bytes
# versus exactly 0-1).  The key itself originates in the engine as the
# image-object field +0x150 populated through the SYSTEM.UNT image-load call
# chain; for pia2 it is the constant 1.
PIA2_IMAGE_KEY = 1


class McgV1:
    """MCG 1.00/1.01 image decoded from memory (the pia1/pia2 generation).

    The compressed body is byte-cipher encrypted under the game key (pia2: 1).
    Cipher coverage is the compressed body MINUS its final byte — validated
    empirically: full-length coverage corrupts the decode while len-1 coverage
    yields exact input consumption on 970/970 corpus members.  (GARbro
    transcribes the same len-1 coverage in McgDecoder.UnpackV101; the engine
    apparently sizes the body one byte larger than the true compressed stream,
    or the final byte is a pad.)  Decryption precedes LZSS decompression, not
    the reverse — this ordering, recovered from the GRAPHIC.UNT unpacker
    disassembly, is why pre-2026-12-23 pixel decode attempts produced noise.
    """

    def __init__(self, data, key=PIA2_IMAGE_KEY):
        if len(data) < 0x40 or data[:4] != b'MCG ':
            raise ImageError('not MCG')
        self.magic = data[:8].rstrip(b'\0').decode('ascii', 'replace')
        if data[5:6] != b'.':
            raise ImageError('bad MCG version shape: %r' % data[:8])
        version = data[4] * 100 + data[6] * 10 + data[7] - 0x14D0
        if version not in (100, 101, 200):
            raise ImageError('unsupported MCG version %d' % version)
        self.version = version
        hs, self.offx, self.offy = struct.unpack_from('<III', data, 0x10)
        self.width, self.height, self.bpp = struct.unpack_from('<III', data, 0x1C)
        self.channels = struct.unpack_from('<I', data, 0x34)[0]
        packed = struct.unpack_from('<I', data, 0x38)[0]
        if hs < 0x40:
            raise ImageError('bad MCG header size')
        if version == 200:
            raise ImageError('MCG 2.00 arithmetic-channel format not needed for pia2; not implemented')
        stride = self.width * self.bpp // 8
        if version <= 101:
            stride = (stride + 3) & -4
        self.stride = stride
        pos = hs
        self.palette = None
        if self.bpp == 8:
            self.palette = parse_palette(data, pos)
            pos += 0x400
        elif self.bpp in (16, 24):
            if self.channels > 0:
                pos += self.channels * 4
        else:
            raise ImageError('unsupported bpp %d' % self.bpp)
        body = data[pos:]
        if key:
            # len-1 coverage: validated against the full pia2 corpus
            body = decrypt_index_v1(body, key, length=max(0, len(body) - 1))
        need = stride * self.height
        pixels = lzss_unpack(body, need)
        if len(pixels) < need:
            raise ImageError('MCG short decode: %d of %d' % (len(pixels), need))
        self.indices = pixels[:need]

    def to_rgba(self):
        if self.bpp == 8:
            return _rgba_from_indexed(self.indices, self.stride, self.width, self.height, self.palette)
        if self.bpp == 24:
            out = bytearray(self.width * self.height * 4)
            j = 0
            w3 = self.width * 3
            for y in range(self.height):
                row = self.indices[y * self.stride:y * self.stride + w3]
                for x in range(0, w3, 3):
                    out[j] = row[x + 2]
                    out[j + 1] = row[x + 1]
                    out[j + 2] = row[x]
                    out[j + 3] = 255
                    j += 4
            return bytes(out)
        if self.bpp == 16:
            out = bytearray(self.width * self.height * 4)
            j = 0
            w2 = self.width * 2
            for y in range(self.height):
                row = self.indices[y * self.stride:y * self.stride + w2]
                for x in range(0, w2, 2):
                    v = row[x] | (row[x + 1] << 8)
                    # Bgr555 default (no channel-mask evidence needed in pia2: 8bpp corpus)
                    r = (v >> 10) & 0x1F
                    g = (v >> 5) & 0x1F
                    b = v & 0x1F
                    out[j] = (r << 3) | (r >> 2)
                    out[j + 1] = (g << 3) | (g >> 2)
                    out[j + 2] = (b << 3) | (b >> 2)
                    out[j + 3] = 255
                    j += 4
            return bytes(out)
        raise ImageError('unsupported bpp')

    def has_transparency(self):
        return bool(self.palette) and any(p[3] for p in self.palette)


class McaFrame:
    def __init__(self, width, height, pixels, bpp, x=0, y=0):
        self.width = width
        self.height = height
        self.pixels = pixels  # raw index/byte rows, stride = width*bpp/8 dword-aligned for bpp 8
        self.bpp = bpp
        self.x = x  # frame header +4/+8: composition offsets (engine copies
        self.y = y  # them into image-object fields 0x88/0x8c at decode time)


class McaImage:
    """MCA multi-frame image.  Container header 0x30 bytes:

    magic 'MCA ' + u32 version(=1) ... u32 index_offset @0x10, u32 bpp @0x14,
    u32 frame_count @0x20.  At index_offset: palette (0x400 bytes when bpp 8)
    followed by count u32 frame offsets.  Each frame: 0x20-byte header
    (u32 method, u32 width @0xC, height @0x10, packed @0x14, unpacked @0x18)
    then body — byte-cipher encrypted under the game key (pia2: 1) over the
    FULL compressed length (unlike MCG's len-1 coverage) and LZSS'd when
    method != 0.  Validated: key-1 full-length decryption + input-bound LZSS
    reproduces the header-declared unpacked size exactly on corpus frames;
    key 0 produces garbage sizes.  (The GRAPHIC.UNT frame-decode dispatch at
    0x10004c78-0x10004c80 appears to push a literal 0 key argument for
    method-1 frames — either that path is legacy/unused for MCA content or
    decryption happens upstream in the SYSTEM.UNT load chain; the empirical
    corpus evidence is unambiguous either way.)
    """

    def __init__(self, data, key=PIA2_IMAGE_KEY):
        if len(data) < 0x30 or data[:4] != b'MCA ':
            raise ImageError('not MCA')
        self.data = data
        index_offset = struct.unpack_from('<I', data, 0x10)[0]
        self.bpp = struct.unpack_from('<I', data, 0x14)[0]
        count = struct.unpack_from('<I', data, 0x20)[0]
        self.palette = None
        if self.bpp == 8:
            self.palette = parse_palette(data, index_offset)
            index_offset += 0x400
        self.frame_offsets = []
        pos = index_offset
        for i in range(count):
            self.frame_offsets.append(struct.unpack_from('<I', data, pos)[0])
            pos += 4
        self.key = key
        self._count = count

    def frame_count(self):
        return self._count

    def frame(self, index):
        data = self.data
        off = self.frame_offsets[index]
        method = struct.unpack_from('<i', data, off)[0]
        if method < 0 or method > 1:
            raise ImageError('MCA frame bad method %d' % method)
        x, y, w, h, packed, unpacked = struct.unpack_from('<IIIIII', data, off + 4)
        body = bytearray(data[off + 0x20:off + 0x20 + packed])
        if self.key:
            # full-length coverage — validated against the pia2 corpus:
            # input-bound LZSS then reproduces the header-declared unpacked
            # size exactly (see class docstring).
            body = bytearray(decrypt_index_v1(bytes(body), self.key))
        if method:
            body = lzss_unpack(bytes(body), unpacked)
        else:
            body = bytes(body)
        return McaFrame(w, h, body, self.bpp, x, y)

    def frame_rgba(self, index):
        f = self.frame(index)
        if self.bpp == 8:
            stride = (f.width + 3) & -4
            return _rgba_from_indexed(f.pixels, stride, f.width, f.height, self.palette), f.width, f.height
        if self.bpp == 24:
            stride = (f.width * 3 + 3) & -4
            out = bytearray(f.width * f.height * 4)
            j = 0
            w3 = f.width * 3
            for y in range(f.height):
                row = f.pixels[y * stride:y * stride + w3]
                for x in range(0, w3, 3):
                    out[j] = row[x + 2]
                    out[j + 1] = row[x + 1]
                    out[j + 2] = row[x]
                    out[j + 3] = 255
                    j += 4
            return bytes(out), f.width, f.height
        raise ImageError('unsupported MCA bpp %d' % self.bpp)


class ClmImage:
    """CLM 1.00 single image (pia2 character-layer/UI plates).

    Header 0x40 bytes: 'CLM ' magic, version ascii at +4, u32 data_offset
    @0x10, width @0x1C, height @0x20, bpp @0x24, unpacked_size @0x28.
    At data_offset: palette (bpp 8) then LZSS body.
    """

    def __init__(self, data):
        if len(data) < 0x40 or data[:3] != b'CLM':
            raise ImageError('not CLM')
        self.magic = data[:8].rstrip(b'\0').decode('ascii', 'replace')
        data_offset = struct.unpack_from('<I', data, 0x10)[0]
        self.width, self.height, self.bpp = struct.unpack_from('<III', data, 0x1C)
        unpacked = struct.unpack_from('<I', data, 0x28)[0]
        self.palette = None
        pos = data_offset
        if self.bpp == 8:
            self.palette = parse_palette(data, pos)
            pos += 0x400
        elif self.bpp not in (24, 32):
            raise ImageError('unsupported CLM bpp %d' % self.bpp)
        body = data[pos:]
        pixels = lzss_unpack(body, unpacked)
        if len(pixels) < unpacked:
            raise ImageError('CLM short decode: %d of %d' % (len(pixels), unpacked))
        self.stride = (self.width * self.bpp // 8 + 3) & -4
        self.indices = pixels[:unpacked]

    def to_rgba(self):
        if self.bpp == 8:
            return _rgba_from_indexed(self.indices, self.stride, self.width, self.height, self.palette)
        step = self.bpp // 8
        out = bytearray(self.width * self.height * 4)
        j = 0
        wr = self.width * step
        for y in range(self.height):
            row = self.indices[y * self.stride:y * self.stride + wr]
            for x in range(0, wr, step):
                out[j] = row[x + 2]
                out[j + 1] = row[x + 1]
                out[j + 2] = row[x]
                out[j + 3] = row[x + 3] if step == 4 else 255
                j += 4
        return bytes(out)

    def has_transparency(self):
        return bool(self.palette) and any(p[3] for p in self.palette)


def decode_image(data, key=0):
    """Dispatch by magic: returns an object with width/height and to_rgba()."""
    if data[:4] == b'MCG ':
        return McgV1(data, key=key)
    if data[:4] == b'CLM':
        return ClmImage(data)
    if data[:4] == b'MCA ':
        raise ImageError('MCA is multi-frame: use McaImage directly')
    raise ImageError('unknown image magic %r' % data[:8])

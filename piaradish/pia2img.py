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


class McgV1:
    """MCG 1.00/1.01 image decoded from memory (the pia1/pia2 generation).

    GARbro documents key-obfuscation for these versions; pia2's corpus is
    unencrypted (key 0) — every one of the 970 MCGs in CG.MRG decodes with
    exact LZSS consumption.  If a key is supplied it is applied before
    decompression.
    """

    def __init__(self, data, key=0):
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
            body = decrypt_index_v1(body, key)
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
    def __init__(self, width, height, pixels, bpp):
        self.width = width
        self.height = height
        self.pixels = pixels  # raw index/byte rows, stride = width*bpp/8 dword-aligned for bpp 8
        self.bpp = bpp


class McaImage:
    """MCA multi-frame image.  Container header 0x30 bytes:

    magic 'MCA ' + u32 version(=1) ... u32 index_offset @0x10, u32 bpp @0x14,
    u32 frame_count @0x20.  At index_offset: palette (0x400 bytes when bpp 8)
    followed by count u32 frame offsets.  Each frame: 0x20-byte header
    (u32 method, u32 width @0xC, height @0x10, packed @0x14, unpacked @0x18)
    then body — byte-cipher encrypted under the game key (pia2: 0) and
    LZSS'd when method != 0.
    """

    def __init__(self, data, key=0):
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
        w, h, packed, unpacked = struct.unpack_from('<IIII', data, off + 0xC)
        body = bytearray(data[off + 0x20:off + 0x20 + packed])
        if self.key:
            body = bytearray(decrypt_index_v1(bytes(body), self.key))
        if method:
            body = lzss_unpack(bytes(body), unpacked)
        else:
            body = bytes(body)
        return McaFrame(w, h, body, self.bpp)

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

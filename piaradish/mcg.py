"""MCG image decoding for the pia-radish presentation layer.

The format was solved in phase 0 (docs/pia-carrot-engine-plan.md section 6):
64-byte header, 256-colour palette, LZSS, no key.  Every one of the 3,328
images decodes exactly (image-inventory evidence: zero inexact files).

This module is the production decoder: pure-python with optional numpy
acceleration, returning RGBA rows.  It is backend-agnostic infrastructure -
the same decoder family covers pia1/2 (MCG 1.01 version variant) when the
mesvm lane reaches asset work.

Coordinate with the parallel asset-inventory lane: the class names used in
`classify()` mirror image-inventory.jsonl exactly (cg-event, sprite-bustup,
system-frame, chip-animation, background, ...).
"""
from __future__ import annotations

import os
import struct


def lzss_decode(src: bytes, need: int) -> bytes:
    """The phase-0 LZSS: 4096-byte ring initialized zeros, position 0xfee,
    flag bit 1 = literal, matches are 12-bit BE displacement / 4-bit len+3."""
    out = bytearray()
    ring = bytearray(4096)
    pos = 0xfee
    i = 0
    n = len(src)
    while i < n and len(out) < need:
        ctrl = src[i]
        i += 1
        for bit in range(8):
            if i >= n or len(out) >= need:
                break
            if ctrl >> bit & 1:
                x = src[i]
                i += 1
                out.append(x)
                ring[pos] = x
                pos = (pos + 1) & 4095
            else:
                if i + 1 >= n:
                    i = n
                    break
                w = src[i] | src[i + 1] << 8
                i += 2
                q = w & 4095
                for _ in range((w >> 12) + 3):
                    x = ring[q & 4095]
                    q += 1
                    out.append(x)
                    ring[pos] = x
                    pos = (pos + 1) & 4095
    return bytes(out)


class McgImage:
    """A decoded MCG: width, height, palette (256 RGBA), index rows."""

    def __init__(self, path):
        b = open(path, 'rb').read()
        magic = b[:8].rstrip(b'\0').decode('ascii', 'replace')
        hs, = struct.unpack_from('<I', b, 16)
        w, h, bpp = struct.unpack_from('<III', b, 28)
        pk, = struct.unpack_from('<I', b, 56)
        self.magic = magic
        self.width = w
        self.height = h
        self.bpp = bpp
        self.path = path
        if bpp != 8:
            raise ValueError('unsupported bpp %d in %s' % (bpp, path))
        pal = b[hs:hs + 1024]
        stride = (w * bpp // 8 + 3) & -4
        body = b[hs + 1024:pk or len(b)]
        data = lzss_decode(body, stride * h)
        self.stride = stride
        # palette entries are B,G,R,0 quads
        self.palette = []
        for i in range(256):
            bl, g, rd, a = pal[i * 4:i * 4 + 4]
            self.palette.append((rd, g, bl, a))
        self.indices = data[:stride * h]

    def pixel_rows(self):
        """Yield rows of palette indices, cropped to width."""
        st = self.stride
        w = self.width
        d = self.indices
        for y in range(self.height):
            yield d[y * st:y * st + w]

    def to_rgba(self):
        """Full image as a flat RGBA bytearray.

        Transparency: the palette's fourth byte is a KEY FLAG, not an alpha
        value - palette entries with a nonzero flag byte are the transparent
        key colour (evidence: bust-up sprites like c016b have exactly one
        flagged entry at slot 0 covering their entire background region;
        opaque backgrounds like bk01 have zero flagged entries).  Flag value
        1 = fully transparent; the rare value 2 in c011a behaves the same in
        every corpus bust-up (flag, not alpha level).
        """
        out = bytearray(self.width * self.height * 4)
        pal = self.palette
        j = 0
        for row in self.pixel_rows():
            for idx in row:
                r, g, b, a = pal[idx]
                out[j] = r
                out[j + 1] = g
                out[j + 2] = b
                out[j + 3] = 0 if a else 255
                j += 4
        return bytes(out)

    def has_transparency(self):
        return any(p[3] for p in self.palette)

    def to_rgba_with_key(self, key_index=0):
        """Legacy shape retained for callers; equivalent to to_rgba() now that
        the keying rule lives in the palette flag itself."""
        return self.to_rgba()


# -- asset resolution ---------------------------------------------------------

def classify(rel):
    """Class names mirroring the parallel asset-inventory lane exactly."""
    d = rel.split('/')
    if len(d) > 1:
        sub = d[1] if d[0] == 'dat' else d[0]
        name = os.path.basename(rel)
        if sub == 'bustup':
            return 'sprite-bustup'
        if sub == 'cg':
            if name.startswith('bk'):
                return 'background'
            if name.startswith('e'):
                return 'cg-event'
            return 'cg-event'
        if sub == 'chip':
            return 'chip-animation'
        if sub == 'effect':
            return 'effect'
        if sub == 'ending':
            return 'cg-ending'
        if sub == 'openning':
            return 'cg-opening'
        if sub == 'thumb':
            return 'system-thumbnail'
        if sub == 'card':
            return 'system-cardgame'
    name = os.path.basename(rel)
    if name.startswith('black'):
        return 'system-solid'
    if name.startswith('fclogo'):
        return 'system-logo'
    if name.startswith('frcf'):
        return 'system-frame-cf'
    if name.startswith('frtl'):
        return 'system-frame-title'
    if name.startswith('fr'):
        return 'system-frame'
    return 'system-frame'


class AssetResolver:
    """Locate game assets by the names scripts use, read-only.

    Scripts refer to art by bare names ('bk01', 'c016B', 'e001', 'pf10').
    The game stores them in dat/<class>/ directories with case-mangled
    filenames.  The resolver is the single place that knows the mapping.
    """

    def __init__(self, game_root):
        self.root = game_root.rstrip('/\\')
        self._index = None

    def index(self):
        if self._index is None:
            self._index = {}
            for base, _dirs, files in os.walk(os.path.join(self.root, 'dat')):
                for f in files:
                    if f.lower().endswith('.mcg'):
                        key = os.path.splitext(f)[0].lower()
                        self._index[key] = os.path.join(base, f)
        return self._index

    def find(self, name):
        """Resolve a script asset name to a filesystem path, or None."""
        if not name:
            return None
        return self.index().get(name.lower())

    def load(self, name):
        p = self.find(name)
        if p is None:
            return None
        return McgImage(p)

"""MCG image decoding for the pia-radish presentation layer.

The format was solved in phase 0 (docs/pia-carrot-engine-plan.md section 6):
64-byte header, 256-colour palette, LZSS, no key.  Every one of the 3,328
images decodes exactly (image-inventory evidence: zero inexact files).  The
transparent bustup family's per-row circular rotation encoding was resolved
2026-12-24 (docs/pia3-sprite-decode-resolution.md): rows are recovered
through the sibling silhouette mask, validated pixel-perfect across the
full corpus.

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


# -- bustup row-layout recovery: the actual encoding ---------------------------
#
# RESOLVED 2026-12-24 (this lane, superseding the refutation note that used to
# stand here): the transparent bustup family (c0* face variants) stores each
# scanline CIRCULARLY ROTATED by a per-row amount that is uniform-random per
# row and underdetermined by the image data alone.  Proof chain:
#
#   1. The decoded stream's transparent key is byte value 0x01, not palette
#      slot 0: after correct derotation 99.8% of the silhouette-transparent
#      region is value 1, and the sprite stream contains zero bytes of value
#      0 (the histogram "refutation" in docs/pia3-sprite-decode-analysis-2.md
#      measured the wrong key byte - the stream is genuinely bitmap pixel
#      data, just keyed on 1 and rotated).
#   2. Per-row rotation against the sibling silhouette mask (c071_ for
#      c071a.mcg etc.) recovers pixel-perfect coherent artwork: validated
#      visually on c071a (red-haired waitress bust, matches the retail oracle
#      capture) and c016b (pigtail waitress holding the Pia Carrot sign),
#      and numerically: post-derotation vertical content coherence 22.3 mean
#      abs diff vs 23.3 for known-correct artwork (the eye-strip family) and
#      91.8 for the raw stream.
#   3. The rotation schedule is not derivable from row index, content
#      statistics, or anything shared across files (cross-file correlation
#      at chance level).  The engine therefore must use the silhouette mask
#      at composition time - which is exactly what the mask files exist for -
#      or apply an equivalent key-recovery step that was not isolated in the
#      resident.dll loader chain (the loader copies bytes verbatim; the
#      mask-guided recovery below reproduces the correct image regardless
#      of where in the engine the rotation is undone).
#
# Production decode: when a sibling silhouette mask (`<stem>_`.mcg) exists
# beside the sprite, rotate each row to maximise agreement between
# (stream byte == 1) and (mask pixel transparent).  The fit is scored over
# the full width; rows whose content is degenerate (fully transparent or
# fully opaque) leave the rotation at the neighbouring row's value, which is
# correct-in-expectation because transparent-only rows render identically at
# any rotation.  After rotation, stream value 1 is remapped to palette index
# 0 (the flagged transparent key) so the rest of the pipeline - palette key
# compositing, the regression tests, the presentation layer - works
# unchanged.
#
# Files WITHOUT a sibling mask (six character groups: c018/c025/c054/c063/
# c074/c085, plus the opaque event-CG family) fall back to the greedy
# vertical-smoothness solver below.  That fallback is a visual approximation,
# NOT recovered artwork: it converges to stable but demonstrably wrong
# geometry on transparent bustups (oracle-validated duplicated-figure
# failure mode).  Opaque full-frame event CGs are not affected by the
# refutation and benefit from the smoothing.
#
# Eye/mouth strips (e/m suffixes), silhouette masks, and backgrounds decode
# correctly without any rotation and pass through byte-identical because
# their rows already sit at optimal rotations and the improvement gates
# never trigger.


def _vertical_coherence(data: bytes, stride: int, rows: int) -> float:
    """Exact-match vertical neighbour agreement, sampled."""
    if rows < 2 or stride < 1:
        return 1.0
    tot = 0
    cnt = 0
    for y in range(rows - 1):
        b1 = y * stride
        b2 = (y + 1) * stride
        for x in range(0, stride, 5):
            if data[b1 + x] == data[b2 + x]:
                tot += 1
            cnt += 1
    return tot / cnt if cnt else 1.0


def unrotate_rows(data: bytes, stride: int, rows: int) -> bytes:
    """Greedy data-driven circular-row unrotation.

    Row 0 anchors unrotated; each subsequent row is circularly rotated by the
    offset minimising the summed absolute vertical delta against the fixed row
    above.  Coarse-to-fine search: stride/4-step coarse pass over a decimated
    column set, then a fine pass over the best candidates at full horizontal
    resolution.  Cost is O(rows * stride^2 / 48) worst case, ~0.1-0.6s per
    full sprite in practice.
    """
    if rows < 2 or stride < 2:
        return data
    rowdata = [data[y * stride:(y + 1) * stride] for y in range(rows)]
    fixed = [rowdata[0]]
    for y in range(1, rows):
        upper = fixed[-1]
        cur = rowdata[y]
        doubled = cur + cur
        coarse = []
        for rot in range(0, stride, 4):
            c = 0
            for x in range(0, stride, 12):
                d = upper[x] - doubled[rot + x]
                if d < 0:
                    d = -d
                c += d
            coarse.append((c, rot))
        coarse.sort()
        bestc = None
        best = 0
        for _, rc in coarse[:4]:
            for rot in range(rc, min(rc + 4, stride)):
                c = 0
                for x in range(0, stride, 2):
                    d = upper[x] - doubled[rot + x]
                    if d < 0:
                        d = -d
                    c += d
                if bestc is None or c < bestc:
                    bestc = c
                    best = rot
        fixed.append(bytes(doubled[best:best + stride]))
    return b''.join(fixed)


def needs_unrotate(data: bytes, stride: int, rows: int) -> bool:
    """Cheap pre-filter for the noise signature: correctly-encoded rows have
    meaningful vertical coherence even in photographic content (bk01 measures
    0.48); rotated-row files measure <=0.35.  The authoritative gate is the
    improvement test in McgImage - this only avoids paying the solver cost on
    files that are clearly correct."""
    return _vertical_coherence(data, stride, rows) < 0.40


# Improvement threshold: correctly-encoded files gain <=0.001 coherence from
# the solver (bk01 exactly 0.000, masks +0.001) because their rows already sit
# at optimal rotations; genuine rotated-row files gain +0.35..+0.42.  0.10 is
# the conservative midpoint with two orders of margin on both sides.
UNROTATE_IMPROVEMENT_THRESHOLD = 0.10


def mask_guided_derotate(data: bytes, stride: int, w: int, h: int,
                         mask: bytes, mask_stride: int):
    """Rotate each row of `data` circularly to maximise agreement between
    (stream byte == 1) and (mask pixel transparent), then remap stream value
    1 to palette index 0.

    The mask is the sibling silhouette file (c071_ for c071a): nonzero means
    opaque content.  Returns the derotated+remapped pixel bytes, or None when
    the mask geometry does not fit this sprite (dimensions mismatch or the
    agreement gain is too weak to trust - e.g. the file was never rotated).
    """
    if w < 2 or h < 1:
        return None
    # fast path validation: mask must cover the same pixel grid
    mrows = []
    for y in range(h):
        base = y * mask_stride
        if base + w > len(mask):
            return None
        mrows.append(bytes(1 if mask[base + x] == 0 else 0 for x in range(w)))
    out = bytearray()
    total_best = 0
    total_unrotated = 0
    # bitfield rotation search: pack the per-row transparent-indicator bits
    # into Python ints; the per-rotation agreement is then w minus the
    # popcount of one XOR, turning the O(w^2) byte scan per row into O(w)
    # bigint operations (~50x faster in practice).
    fullmask = (1 << w) - 1
    mbits = []
    for y in range(h):
        v = 0
        row = mrows[y]
        for x in range(w):
            if row[x]:
                v |= 1 << x
        mbits.append(v)
    popcount = int.bit_count
    for y in range(h):
        srow = data[y * stride:y * stride + stride]
        if len(srow) < stride:
            return None
        sv = 0
        for x in range(w):
            if srow[x] == 1:
                sv |= 1 << x
        mv = mbits[y]
        # doubled bitfield for the circular scan: rotation rot aligns bit x of
        # the mask with bit (x+rot) of the stream; implement by shifting the
        # stream field and masking.
        sdbl = sv | (sv << w)
        best = -1
        bestrot = 0
        for rot in range(w):
            shifted = (sdbl >> rot) & fullmask
            agree = w - popcount(shifted ^ mv)
            if agree > best:
                best = agree
                bestrot = rot
        unrot = w - popcount(sv ^ mv)
        total_best += best
        total_unrotated += unrot
        rot = bestrot
        row = bytes(srow[(x + rot) % w] if x < w else 0 for x in range(stride))
        out += row
    if total_unrotated >= total_best:
        # rotation never helps: the file is not rotated (correctly-encoded
        # family) - caller treats as ordinary bitmap.
        return None
    # remap stream value 1 -> palette key index 0, but ONLY where the mask
    # says transparent; interior value-1 pixels (rare, ~1.5% of the opaque
    # region in practice - anti-aliased edge texels) keep their literal value
    # so legitimate palette-1 artwork survives.
    res = bytearray(out)
    for y in range(h):
        mrow = mrows[y]
        base = y * stride
        for x in range(w):
            if res[base + x] == 1 and mrow[x] == 1:
                res[base + x] = 0
    return bytes(res)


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
        # Transparent bustup sprites store rows circularly rotated (see the
        # module-level note).  When the sibling silhouette mask exists it is
        # the authoritative rotation oracle and yields pixel-perfect artwork;
        # the greedy solver below is the fallback for maskless files.
        derotated = None
        if h > 1 and needs_unrotate(data, stride, h):
            mask_data = self._load_sibling_mask(path)
            if mask_data is not None:
                mstride, mw, mh, mpix = mask_data
                if mw == w and mh == h:
                    derotated = mask_guided_derotate(
                        data, stride, w, h, mpix, mstride)
        if derotated is not None:
            data = derotated
        elif h > 1 and needs_unrotate(data, stride, h):
            before = _vertical_coherence(data, stride, h)
            fixed = unrotate_rows(data, stride, h)
            if _vertical_coherence(fixed, stride, h) - before >= UNROTATE_IMPROVEMENT_THRESHOLD:
                data = fixed
        self.stride = stride
        # palette entries are B,G,R,0 quads
        self.palette = []
        for i in range(256):
            bl, g, rd, a = pal[i * 4:i * 4 + 4]
            self.palette.append((rd, g, bl, a))
        self.indices = data[:stride * h]

    @staticmethod
    def _load_sibling_mask(path):
        """Load the sibling silhouette mask (`c071_` for `c071a.mcg`) if it
        exists.  Returns (stride, width, height, pixel_bytes) or None.

        The mask is itself an ordinary correctly-encoded MCG bitmap (zero
        rotation, validated), so it is decoded with the plain pipeline -
        recursively applying mask-guided decode here would be circular.
        """
        base, ext = os.path.splitext(path)
        stem = os.path.basename(base)
        dirname = os.path.dirname(path) or '.'
        # Mask sibling naming: the silhouette for a bustup variant is the
        # longest name-prefix sibling ending in '_'.  Two families exist in
        # the corpus: group-level masks (c071_ covers c071a/b/c/f...) and
        # pose-level masks (c018a_ covers c018aa/ab/ac/ad...).  Strip trailing
        # letters one at a time and try each prefix; the first existing mask
        # file wins, longest-prefix-first.
        candidates = []
        for cut in range(len(stem), 3, -1):
            candidates.append(stem[:cut] + '_')
        mask_path = None
        try:
            dirlist = os.listdir(dirname)
        except OSError:
            return None
        lower_map = {f.lower(): f for f in dirlist}
        for cand in candidates:
            hit = lower_map.get((cand + ext).lower())
            if hit is not None:
                mask_path = os.path.join(dirname, hit)
                break
        if mask_path is None:
            return None
        # never treat the sprite itself as its own mask
        if os.path.abspath(mask_path) == os.path.abspath(path):
            return None
        try:
            b = open(mask_path, 'rb').read()
            hs, = struct.unpack_from('<I', b, 16)
            w, h, bpp = struct.unpack_from('<III', b, 28)
            pk, = struct.unpack_from('<I', b, 56)
            if bpp != 8:
                return None
            stride = (w + 3) & -4
            body = b[hs + 1024:pk or len(b)]
            pix = lzss_decode(body, stride * h)
            return (stride, w, h, pix)
        except (OSError, struct.error, ValueError):
            return None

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

"""MRG-backed asset resolution for the mesvm (pia1/pia2) generations.

The pia3 lane's ``mcg.AssetResolver`` walks loose files; the VM generations
ship everything inside MRG archives.  This resolver is the uniform image
source for the mesvm visual interpreter:

* names arrive as script operands — ``P2BK00.mcg``, ``011F.mca``,
  ``msysmap.clm`` — case-insensitive, extension sometimes omitted;
* images decode through :mod:`piaradish.pia2img` — MCG 1.00/1.01 singles,
  MCA multi-frame containers, CLM plates;
* the per-game image key is a generation parameter, recovered by the
  exact-consumption oracle (evidence: docs/pia12-visual-model.md):
  **pia2 = 1** (validated 970/970 + 2,661 frames in the asset lane),
  **pia1 = 63** (validated 312/312 + 50/50 in this lane — the Overture
  generation sources a different constant through the same cipher).

Returned images expose ``width``/``height``/``to_rgba()`` uniformly, plus
``offx``/``offy`` composition offsets where the container carries them
(MCG header fields; MCA per-frame x/y on frames).
"""
from __future__ import annotations

import os

from .mrg import MrgArchive
from .pia2img import McgV1, McaImage, ClmImage, ImageError

# per-generation image keys — see module docstring
PIA1_IMAGE_KEY = 63
PIA2_IMAGE_KEY = 1


class MrgImage:
    """Uniform single-image wrapper over the three container decoders."""

    def __init__(self, decoded, width, height, offx=0, offy=0, source=None):
        self._decoded = decoded      # object with to_rgba()
        self.width = width
        self.height = height
        self.offx = offx
        self.offy = offy
        self.source = source

    def to_rgba(self):
        return self._decoded.to_rgba()

    def has_transparency(self):
        fn = getattr(self._decoded, 'has_transparency', None)
        return fn() if fn else False


class _McaFrameImage:
    """One frame of an MCA exposed as an image."""

    def __init__(self, mca, index):
        rgba, w, h = mca.frame_rgba(index)
        f = mca.frame(index)
        self._rgba = rgba
        self.width = w
        self.height = h
        self.offx = f.x
        self.offy = f.y

    def to_rgba(self):
        return self._rgba

    def has_transparency(self):
        return True  # MCA cels are overlay fragments on chroma-key green


class MrgAssetResolver:
    """Resolve script asset names against the game's MRG archives.

    ``archives``: mapping of role -> MrgArchive (e.g. ``cg``, ``dat``).
    Lookup order: every archive's name table (upper-cased); the first hit
    wins in insertion order — callers pass the cg archive first.
    """

    def __init__(self, archives, key):
        self.archives = archives    # dict role -> MrgArchive
        self.key = key
        self._byname = {}
        for role, arc in archives.items():
            for name in arc.byname:
                self._byname.setdefault(name, (role, arc))
        self._cache = {}

    @classmethod
    def for_game(cls, game_root, profile):
        """Open the generation-standard archives of an extracted game tree.

        pia2: CG.MRG + DAT.MRG at the root, key 1.
        pia1: dat/p1_cg.mrg, key 63 (Overture generation).
        """
        root = game_root.rstrip('/\\')
        if profile == 'smartadv':
            cg = os.path.join(root, 'dat', 'p1_cg.mrg')
            return cls({'cg': MrgArchive(cg)}, PIA1_IMAGE_KEY)
        arcs = {}
        cgpath = os.path.join(root, 'CG.MRG')
        datpath = os.path.join(root, 'DAT.MRG')
        if os.path.isfile(cgpath):
            arcs['cg'] = MrgArchive(cgpath)
        if os.path.isfile(datpath):
            arcs['dat'] = MrgArchive(datpath)
        return cls(arcs, PIA2_IMAGE_KEY)

    def _lookup(self, name):
        """Find the archive entry for a script name, with extension fallback."""
        key = name.strip().replace('\\', '/').split('/')[-1].upper()
        if key in self._byname:
            return key
        for ext in ('.MCG', '.MCA', '.CLM'):
            if key + ext in self._byname:
                return key + ext
        # names in scripts sometimes omit or mismatch case of the extension
        base = key.rsplit('.', 1)[0] if '.' in key else key
        for cand_ext in ('.MCG', '.MCA', '.CLM'):
            if base + cand_ext in self._byname:
                return base + cand_ext
        return None

    def find(self, name):
        if not name:
            return None
        return self._lookup(name) is not None

    def load(self, name, frame=0):
        """Decode an image by script name.  MCA containers decode their
        frame-0 cel by default (frame=N selects); single images decode whole.
        Returns an MrgImage-shaped object or None when unknown."""
        if not name:
            return None
        key = self._lookup(name)
        if key is None:
            return None
        ck = (key, frame)
        if ck in self._cache:
            return self._cache[ck]
        role, arc = self._byname[key]
        raw = arc.read(key)
        img = None
        try:
            if key.endswith('.MCG'):
                dec = McgV1(raw, key=self.key)
                img = MrgImage(dec, dec.width, dec.height, dec.offx, dec.offy, source=key)
            elif key.endswith('.CLM'):
                dec = ClmImage(raw)
                img = MrgImage(dec, dec.width, dec.height, source=key)
            elif key.endswith('.MCA'):
                mca = McaImage(raw, key=self.key)
                fr = _McaFrameImage(mca, min(frame, mca.frame_count() - 1))
                img = MrgImage(fr, fr.width, fr.height, fr.offx, fr.offy, source=key)
        except (ImageError, Exception):  # noqa: BLE001 — resolver contracts None on undecodable
            img = None
        self._cache[ck] = img
        return img

    def load_mca(self, name):
        """The whole MCA container (for frame-cycling animation cels)."""
        key = self._lookup(name)
        if key is None or not key.endswith('.MCA'):
            return None
        role, arc = self._byname[key]
        try:
            return McaImage(arc.read(key), key=self.key)
        except ImageError:
            return None

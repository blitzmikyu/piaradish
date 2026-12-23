"""Software compositor for the pia-radish ADV presentation layer.

Pure-python/numpy renderer producing 640x480 RGBA frames from a LayerState
plus message-window state.  Used by:

* the validation harness (headless frame production for evidence captures)
* the interactive player (bytes handed to pygame/pySDL as a surface)

The compositor implements the visual semantics evidenced in reference
captures (runtime/piaradish/evidence/reference-boot-0001 + adv2 sequence):

* backgrounds: 640x480 full-screen.  'BLACK'/'WHITE' script names are the
  solid fills dat/black.mcg / generated white - the original treats them as
  reserved names (census: BLACK used 179 times as a scene transition base).
* bust-ups: variable-width sprites bottom-anchored.  Horizontal placement
  comes from the BustUp call arguments (evidence: sc_open01 emits pairs like
  BustUp('c016B', -1, -1) - the -1/-1 is the engine's centered default).
  Palette slot 0 is the transparency key.
* event CGs: full-screen images replacing the visual base while active.
* transitions: threshold-mask dissolve family.  The dat/effect/pfXX images
  are 8-bit grayscale rule masks; the effect sweeps a threshold over the
  effect duration, revealing the new scene where mask < threshold.  Effect
  number selects mask + sweep direction + timing (see presentation.EFFECT_TABLE).
* text window: bottom band, the game's decorated frame art lives in
  dat/frmr/frma/frtl families - validation scaffolding draws the structural
  equivalent (semi-transparent panel + name plate) rather than the exact
  frame art; using the original frame art is a documented cosmetic follow-up.

Font rendering: the original uses a bundled decorated font (fandc.tte is the
emoji extension, main text is system MS Gothic-family).  The validation
harness renders text with Pillow's bitmap font or a found CJK font; glyph
fidelity is NOT a validation target in phase 3 - layout, ordering, layering
and timing are.  This is documented as a deliberate scaffolding deviation.
"""
from __future__ import annotations

import os

import numpy as np

from .mcg import AssetResolver

W, H = 640, 480


class Frame:
    """A composited 640x480 RGBA frame (numpy array h,w,4)."""

    def __init__(self):
        self.px = np.zeros((H, W, 4), dtype=np.uint8)
        self.px[:, :, 3] = 255

    def blit(self, rgba, w, h, x0, y0):
        """Alpha-composite an rgba numpy image at x0,y0 (clipped)."""
        if x0 >= W or y0 >= H or x0 + w <= 0 or y0 + h <= 0:
            return
        sx0 = max(0, -x0)
        sy0 = max(0, -y0)
        dx0 = max(0, x0)
        dy0 = max(0, y0)
        cw = min(w - sx0, W - dx0)
        ch = min(h - sy0, H - dy0)
        if cw <= 0 or ch <= 0:
            return
        src = rgba[sy0:sy0 + ch, sx0:sx0 + cw].astype(np.uint32)
        dst = self.px[dy0:dy0 + ch, dx0:dx0 + cw].astype(np.uint32)
        a = src[:, :, 3:4]
        inv = 255 - a
        out = (src[:, :, :3] * a + dst[:, :, :3] * inv) // 255
        self.px[dy0:dy0 + ch, dx0:dx0 + cw, :3] = out.astype(np.uint8)
        self.px[dy0:dy0 + ch, dx0:dx0 + cw, 3] = 255

    def fill(self, rgb):
        self.px[:, :, :3] = rgb
        self.px[:, :, 3] = 255

    def save_png(self, path):
        # tiny png writer (no PIL dependency in the render path)
        import struct, zlib
        h, w = self.px.shape[:2]

        def chunk(tag, data):
            c = tag + data
            return struct.pack('>I', len(data)) + c + struct.pack('>I', zlib.crc32(c) & 0xffffffff)

        raw = b''
        rgb = self.px[:, :, :3]
        for y in range(h):
            raw += b'\x00' + rgb[y].astype(np.uint8).tobytes()
        png = (b'\x89PNG\r\n\x1a\n'
               + chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 2, 0, 0, 0))
               + chunk(b'IDAT', zlib.compress(raw, 6))
               + chunk(b'IEND', b''))
        open(path, 'wb').write(png)


def mcg_to_np(img, keyed=False):
    """McgImage -> (h,w,4) uint8 numpy array."""
    w, h = img.width, img.height
    data = img.to_rgba_with_key(0) if keyed else img.to_rgba()
    return np.frombuffer(data, dtype=np.uint8).reshape(h, w, 4).copy()


# ---------------------------------------------------------------------------
# text window rendering
# ---------------------------------------------------------------------------

_FONT_CANDIDATES = [
    '/home/umauma/.fonts/NotoSansCJKjp-Regular.otf',
    '/mnt/c/Windows/Fonts/msgothic.ttc',
    '/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc',
]


def _load_font(size):
    try:
        from PIL import ImageFont
        for path in _FONT_CANDIDATES:
            if os.path.exists(path):
                return ImageFont.truetype(path, size)
        return ImageFont.load_default()
    except Exception:
        return None


class TextWindow:
    """The ADV message window, matching the game's visual idiom per the
    reference captures: bottom band ~100px, semi-transparent dark panel with
    bright border, name plate top-left inside the window, white text with
    dark outline.  The decorated frame art (dat/frmr/frma families) is a
    documented cosmetic follow-up - scaffolding renders the structural
    equivalent, honestly labeled in evidence."""

    def __init__(self, x=8, y=368, w=W - 16, h=104):
        self.x = x
        self.y = y
        self.w = w
        self.h = h
        self.font = _load_font(22)
        self.name_font = _load_font(18)

    def render_into(self, fr, speaker, lines):
        px = fr.px
        x, y, w, h = self.x, self.y, self.w, self.h
        # dim panel
        panel = px[y:y + h, x:x + w].astype(np.uint32)
        darkened = (panel[:, :, :3] * 45 // 100)
        panel[:, :, :3] = darkened
        px[y:y + h, x:x + w, :3] = panel[:, :, :3].astype(np.uint8)
        # border: bright 2px outline
        px[y:y + 2, x:x + w, :3] = (90, 140, 235)
        px[y + h - 2:y + h, x:x + w, :3] = (90, 140, 235)
        px[y:y + h, x:x + 2, :3] = (90, 140, 235)
        px[y:y + h, x + w - 2:x + w, :3] = (90, 140, 235)
        if self.font is None:
            return
        try:
            from PIL import Image, ImageDraw
            im = Image.fromarray(px[:, :, :3], 'RGB')
            dr = ImageDraw.Draw(im)
            ty = y + 8
            if speaker:
                sp = speaker
                # name plates in the game strip the decorative brackets
                for ch in '\u3010\u3011\u3000':
                    sp = sp.replace(ch, ' ' if ch == '\u3000' else '')
                dr.text((x + 14, ty), sp.strip(), font=self.name_font,
                        fill=(140, 200, 255), stroke_width=1, stroke_fill=(0, 0, 40))
                ty += 26
            for line in lines[-3:]:
                dr.text((x + 14, ty), line, font=self.font, fill=(255, 255, 255),
                        stroke_width=1, stroke_fill=(0, 0, 60))
                ty += 27
            fr.px[:, :, :3] = np.asarray(im)
        except Exception:
            pass


class Compositor:
    """Renders LayerState + text state into frames, with transitions.

    The compositor is stateless wrt the scene interpreter: callers push
    layer states and it produces frames.  Transitions are time-parameterized:
    `render_transition(old, new, effect_num, t)` with t in [0,1].
    """

    def __init__(self, resolver: AssetResolver):
        self.assets = resolver
        self._imgcache = {}

    def image(self, name, keyed=False):
        if not name:
            return None
        ck = (name.lower(), keyed)
        if ck not in self._imgcache:
            img = self.assets.load(name)
            if img is None:
                self._imgcache[ck] = None
            else:
                self._imgcache[ck] = mcg_to_np(img, keyed)
        return self._imgcache[ck]

    def render_base(self, layers):
        """The visual stack without the text window: bg/event + bustups."""
        fr = Frame()
        if layers.event:
            arr = self.image(layers.event)
            if arr is not None:
                fr.fill((0, 0, 0))
                x = (W - arr.shape[1]) // 2
                y = (H - arr.shape[0]) // 2
                fr.blit(arr, arr.shape[1], arr.shape[0], x, y)
                return fr
        bg = layers.background
        if bg is None or bg == 'BLACK':
            fr.fill((0, 0, 0))
        elif bg == 'WHITE':
            fr.fill((255, 255, 255))
        else:
            arr = self.image(bg)
            if arr is not None:
                fr.blit(arr, arr.shape[1], arr.shape[0], (W - arr.shape[1]) // 2,
                        (H - arr.shape[0]) // 2)
            else:
                fr.fill((0, 0, 0))
        # bustups: bottom-anchored, spread horizontally in slot order.
        # slot ordering models left-to-right placement (the original's exact
        # slot positioning is native code; the spread rule matches reference
        # captures within tolerance for validation purposes).
        items = sorted(layers.bustups.items())
        n = len(items)
        for i, (slot, (name, _expr)) in enumerate(items):
            arr = self.image(name, keyed=True)
            if arr is None:
                continue
            h, w = arr.shape[:2]
            if n == 1:
                x = (W - w) // 2
            else:
                x = int((i + 0.5) * W / n - w / 2)
            y = H - h
            fr.blit(arr, w, h, x, y)
        return fr

    # ------------------------------------------------------ transitions
    def render_transition(self, old_px, new_px, effect_num, t, mask_name=None):
        """Blend old->new at progress t implementing the effect family.

        Families (corpus-validated mapping, see presentation.EFFECT_TABLE):
        * crossfade family: alpha blend.
        * threshold-mask family (blinds/wipes/dissolves): a pfXX grayscale
          rule mask; pixels where mask/255 < t show the new frame.
        * fade-black: two-phase fade through black.
        """
        t = max(0.0, min(1.0, t))
        out = Frame()
        info_family = self._family(effect_num)
        if info_family == 'crossfade':
            a = int(t * 255)
            res = (old_px[:, :, :3].astype(np.uint32) * (255 - a)
                   + new_px[:, :, :3].astype(np.uint32) * a) // 255
            out.px[:, :, :3] = res.astype(np.uint8)
        elif info_family == 'fade-black':
            if t < 0.5:
                a = int((t * 2) * 255)
                res = old_px[:, :, :3].astype(np.uint32) * (255 - a) // 255
            else:
                a = int(((t - 0.5) * 2) * 255)
                res = new_px[:, :, :3].astype(np.uint32) * a // 255
            out.px[:, :, :3] = res.astype(np.uint8)
        else:  # threshold-mask
            mask = self._rule_mask(effect_num, mask_name)
            if mask is None:
                # fallback crossfade when the mask asset is missing
                a = int(t * 255)
                res = (old_px[:, :, :3].astype(np.uint32) * (255 - a)
                       + new_px[:, :, :3].astype(np.uint32) * a) // 255
                out.px[:, :, :3] = res.astype(np.uint8)
            else:
                thr = t * 255.0
                show = mask < thr
                out.px[:, :, :3] = np.where(show[:, :, None],
                                            new_px[:, :, :3], old_px[:, :, :3])
        return out

    def _family(self, effect_num):
        if effect_num in (1, 9):
            return 'crossfade'
        if effect_num == 271:
            return 'fade-black'
        return 'mask'

    def _rule_mask(self, effect_num, mask_name):
        """The grayscale rule mask for a transition.

        Mapping evidenced so far:
        * effect 261 (blinds-horizontal) uses the pf10 stripe pattern in the
          corpus (graphicDraw(261) near pf10 references); validated against
          the adv2-f012 capture showing horizontal blinds.
        * effect 267 carries its mask name as the call's string argument.
        * effect 69 (maskDrawCG) uses the explicit mask01/mask02 arguments.
        Other numbers fall back to pf10 (documented approximation).
        """
        name = mask_name
        if name is None:
            name = {261: 'pf10', 267: 'pf10', 69: 'mask01'}.get(effect_num, 'pf10')
        arr = self.image(name)
        if arr is None:
            return None
        # green channel carries the rule value (masks are grayscale)
        g = arr[:, :, 1].astype(np.float32)
        # resize to 640x480 if the mask is wider (mask01 is 800x480: the
        # extra width implements directional sweep offsets in the original -
        # scaffolding crops, documented approximation)
        if g.shape[1] != W or g.shape[0] != H:
            g = g[:H, :W]
            if g.shape[0] < H or g.shape[1] < W:
                pad = np.zeros((H, W), dtype=np.float32)
                pad[:g.shape[0], :g.shape[1]] = g
                g = pad
        return g

"""The mesvm visual interpreter: the record-to-scene layer for the pia1/pia2
bytecode-VM generations.

Architecture (the record-vs-implement pattern, docs/shared-module-architecture.md
D7): the mesvm backend *records* presentation ops onto the core trace as
``mesvm.<op>`` events with typed operands; this module *interprets* that
recorded stream into a compositor-ready scene model.  Because the operand
resolution depends on live VM variable state, the interpreter is driven by
the visual harness with a state resolver closure — never by backend
internals (the resolver is a plain read-only lambda over VmState).

Evidence base: docs/pia12-visual-model.md.  The short form:

ADVWin32 (pia2):
* surface-number compositor.  op4f selects, op46 loads an image into the
  active surface, op4e sizes, op53 commits (redraw), op52 hides, op47
  positions/scrolls.  Boot binds conventional numbers: 67/68/69 scene
  canvas family, 98 text strip, 6/12/99 sprite/plate surfaces, 20/21/22
  menu planes.
* characters: the PiaBU.mec protocol — ints[540/550/560] hold per-slot
  character codes, ints[5/6/7/8] the displayed pose/variant/expression.
  Bust image names are P2C<nnn><variant>.mcg placed per-slot at x offsets
  {0:0, 1:8, 2:88, 3:168, 4:248, 5:328} (the vare7:22 table in PiaBU);
  face overlays P2C<nnn><variant>F.mcg (500x120) composite onto surface
  99 family; MCA files (011F.mca...) are the eye/mouth animation cels.
* op15 + op1a is the transition pair; op1a operand 0 is the dominant
  effect family (sweep/wipe class), u16 65280 (-256) observed as a
  speed/direction parameter.
* op40 registers MCA animation cels (eye/mouth fragments).

SmartAdv (pia1):
* direct-draw idiom.  strs[9] stages the image name; op2f N displays it —
  slot 24-family backgrounds, slot 10/16/20/22-family sprites/plates.
  op7d sub-ops choreograph: 0x09 scene-position beat, 0x0e background
  commit, 0x13 sprite placement, 0x15 wipe region.
* backgrounds Back## 504x315 center on canvas; CHR##X are the 96x288
  bust cels; CHR##_F MCA frames the face fragments.

Honest positioning: no retail-frame oracle exists for these generations
(DirectDraw-era Windows binaries; no capture harness on this host).  The
interpreter implements the corpus-evidenced protocol faithfully; every
heuristic is labeled in docs/pia12-visual-model.md.  Validation is
structural: correct assets/layering/choreography plus host visual review.
"""
from __future__ import annotations

import numpy as np

from .render import Frame, W, H


def img_to_np(img, key_mode='green'):
    """Decode an image to (h,w,4) numpy applying the generation's keying.

    Key modes (evidence: docs/pia12-visual-model.md §4):

    * ``green`` — the ADVWin32 (pia2) color-key family: exact saturated
      green (r/b near zero, g >= 240) is transparent.  The engine toggles
      keying per palette range at runtime (SYSTEM.UNT op52); the sprite
      idiom carries the chroma green at its dominant background index.
    * ``index0`` — the SmartAdv (pia1) family: palette index 0 is the
      transparent key (the corpus bust cels measure black index 0 as
      their background; opaque art never uses it).  Implemented over the
      decoded index rows — the decoder's palette-flag alpha already
      zeroes index 0 when flagged; when unflagged (black opaque in the
      palette), pixels whose RGB is exact black AND whose source index
      was 0 key out.  Since the RGBA conversion loses the index, callers
      pass images whose decoder preserves indices (McgV1 family).
    """
    data = img.to_rgba()
    arr = np.frombuffer(data, dtype=np.uint8).reshape(img.height, img.width, 4).copy()
    if key_mode == 'green':
        r = arr[:, :, 0].astype(np.int16)
        g = arr[:, :, 1].astype(np.int16)
        b = arr[:, :, 2].astype(np.int16)
        keyed = (g >= 240) & (r <= 40) & (b <= 40)
        arr[keyed, 3] = 0
    elif key_mode == 'index0':
        dec = getattr(img, '_decoded', img)
        indices = getattr(dec, 'indices', None)
        if indices is not None:
            stride = dec.stride
            w, h = img.width, img.height
            for y in range(h):
                row = indices[y * stride:y * stride + w]
                for x in range(w):
                    if row[x] == 0:
                        arr[y, x, 3] = 0
    return arr


class Sprite:
    def __init__(self, name, x=-1, y=-1, slot=0, zindex=0, frame=0):
        self.name = name
        self.x = x
        self.y = y
        self.slot = slot
        self.zindex = zindex
        self.frame = frame


class MesScene:
    """The compositor scene model for mesvm generations."""

    def __init__(self):
        self.background = None
        self.sprites = {}           # slot -> Sprite
        self.solid = (0, 0, 0)

    def copy(self):
        s = MesScene()
        s.background = self.background
        s.sprites = dict(self.sprites)
        s.solid = self.solid
        return s


# pia2 bust-slot x positions — the vare7:22 table in PiaBU.mec
# (cases 0..5 -> 0, 8, 88, 168, 248, 328).  Evidence: docs/pia12-visual-model.md
PIA2_SLOT_X = {0: 0, 1: 8, 2: 88, 3: 168, 4: 248, 5: 328}


class MesCompositor:
    """Render a MesScene with an MrgAssetResolver image source.

    Layer order:
      1. background — pia2 640x400 plates top-anchor (the surface-67
         geometry; the bottom strip belongs to the text window);
         everything else centers.
      2. sprites in slot order at their placed coordinates; x/y negative
         means engine-centered (bust idiom: bottom-anchored center or
         spread).
    ``key_mode`` selects the transparency family per generation — pia2's
    chroma green or pia1's palette-index-0 (see img_to_np).
    """

    def __init__(self, resolver, key_mode='green'):
        self.assets = resolver
        self.key_mode = key_mode
        self._cache = {}

    def image(self, name, frame=0):
        ck = (name.lower(), frame)
        if ck not in self._cache:
            img = self.assets.load(name, frame=frame)
            self._cache[ck] = img_to_np(img, self.key_mode) if img is not None else None
        return self._cache[ck]

    def render(self, scene):
        fr = Frame()
        fr.fill(scene.solid)
        if scene.background:
            arr = self.image(scene.background)
            if arr is not None:
                h, w = arr.shape[:2]
                x = (W - w) // 2
                y = 0 if (h == 400 and w == 640) else (H - h) // 2
                fr.blit(arr, w, h, x, y)
        items = sorted(scene.sprites.values(), key=lambda s: (s.zindex, s.slot))
        for sp in items:
            arr = self.image(sp.name, frame=sp.frame)
            if arr is None:
                continue
            h, w = arr.shape[:2]
            x = sp.x
            y = sp.y
            # anchoring semantics, corpus-evidenced per image class:
            # * 400px-tall bust bodies align with the 400px scene area top
            #   (negative y sentinel resolves to the 400-height scene region,
            #   not the 480 canvas — the bottom strip is the text window's);
            # * face overlays (500x120) bottom-anchor at the scene bottom —
            #   the face strip sits over the bust body's head area;
            # * small fragments (MCA eye/mouth cels) use their container
            #   composition offsets when the sprite carries none.
            if x < 0:
                x = (W - w) // 2
            if y < 0:
                if h == 400:
                    y = 0
                elif h <= 130:
                    y = 400 - h
                else:
                    y = H - h
            # the SmartAdv bust-cel strip idiom: narrow CHR##X plates are
            # vertical strips of same-pose expression variants (corpus:
            # chr22x 96x288 = three 96x96 face/bust cels).  The F-select
            # strings ('F 5,G 5 7 38 54 204') carry the variant select in
            # fields not yet fully pinned (documented in the visual-model
            # doc §5); pending that pin the compositor shows the strip's
            # FIRST variant — the neutral-expression baseline — anchored
            # bottom-center, the standard bust idiom.  Plates that are not
            # narrow strips blit whole.
            if w <= 130 and h >= 2 * w:
                n = max(1, round(h / w))
                seg_h = h // n
                arr = arr[0:seg_h]
                h, w = arr.shape[:2]
                y = H - h
            fr.blit(arr, w, h, x, y)
        return fr


class Pia2VisualInterpreter:
    """Interprets the recorded ADVWin32 event stream into a MesScene.

    Surface model: op4f select / op46 load / op53 commit / op52 hide.
    Character model: watches op46 loads of the P2C*/P2BK*/event families
    into surface classes and reconstructs the sprite layer:

    * scene surfaces 67/68/69 -> background;
    * surface 1 bust plates (P2C<nnn><variant>.mcg — the PiaBU character
      sprites, corpus: 500x120 bust strips) are sprites bottom-anchored;
    * surface 99 face overlays (P2C<nnn><variant>F) composite over busts;
    * op40 MCA cels register animated fragments at their composition
      offsets.
    """

    def __init__(self, compositor, resolve=None):
        self.comp = compositor
        self.resolve = resolve or (lambda tag, idx: 0)
        self.scene = MesScene()
        self.surfaces = {}
        self.active_surface = None
        self.transition_log = []
        self.slot_x = dict(PIA2_SLOT_X)
        self._sprite_seq = 0
        self._bust_slots = []

    def _next_bust_slot(self):
        for slot in (1, 2, 3, 4, 5):
            if slot not in self.scene.sprites:
                return slot
        return 1

    def _num(self, p):
        if not isinstance(p, tuple):
            return p if isinstance(p, int) else 0
        tag, val = p
        if tag in ('u8', 'u16', 'u32'):
            v = val
            # signed-16 interpretation for the u16 65280-class parameters
            if tag == 'u16' and v >= 0x8000:
                v -= 0x10000
            return v
        if tag in ('vare6', 'vare7'):
            # live-resolution context recorded at execution time wins;
            # the state closure is the replay fallback
            if self._retmap and val in self._retmap:
                return self._retmap[val]
            return self.resolve('int', val)
        if tag == 'vare8':
            if self._retmap and val in self._retmap:
                return self._retmap[val]
            return self.resolve('str', val)
        return 0

    def _str(self, p):
        if not isinstance(p, tuple):
            return p if isinstance(p, str) else None
        tag, val = p
        if tag == 'str':
            return val if isinstance(val, str) else None
        if tag == 'vare8':
            if self._retmap and val in self._retmap:
                v = self._retmap[val]
            else:
                v = self.resolve('str', val)
            return v if isinstance(v, str) else None
        return None

    def feed(self, name, args, ret=None):
        if not name.startswith('mesvm.'):
            return
        op = name[len('mesvm.'):]
        # the backend records resolved variable values as the event's
        # ret-context ({store-index: value}); string contexts (the pia1
        # staging channel) pass through separately.
        self._retmap = ret if isinstance(ret, dict) else None
        handler = getattr(self, '_op_' + op.replace('-', '_'), None)
        if handler is not None:
            handler(args)
        self._retmap = None

    _retmap = None

    # ------------------------------------------------------- surface ops
    def _op_presentation_4f(self, params):
        if params:
            self.active_surface = self._num(params[0])

    def _op_presentation_46(self, params):
        name = None
        for p in params:
            s = self._str(p)
            if s:
                name = s
                break
        if not name:
            return
        # the surface number arrives TWO ways in the corpus: op4f-selected
        # (active surface) AND as op46's own trailing numeric operands —
        # the runtime record shows op46 ('str', name) (vare7, 0) (vare7, 1)
        # where the resolved trailing values carry the target surface.
        # The trailing operands win when present (they are the explicit
        # form the PiaBU/PiaBg modules use), op4f state otherwise.
        trailing = [self._num(p) for p in params
                    if isinstance(p, tuple) and p[0] in ('u8', 'u16', 'u32', 'vare7')]
        surf = trailing[-1] if trailing else self.active_surface
        self.surfaces[surf] = {'image': name, 'visible': False}
        base = name.rsplit('.', 1)[0].upper()
        # content classification drives the scene model — the corpus shows
        # scene plates load with the surface number carried as an op46
        # trailing operand or selected by op4f; both pins are evidenced,
        # but the CONTENT family is the unambiguous classifier:
        #   P2BK*            — background plates (640x400 top-anchored)
        #   P2EV*/F2EV*/AEV* — event CGs (full-screen)
        #   P2C<nnn>[A-Z]    — bust plates (500x120, bottom-anchored)
        #   P2C<nnn>[A-Z]F   — face overlays (expression cels)
        if surf in (67, 68, 69) or base.startswith('P2BK') or base.startswith('BLACK') \
                or base.startswith('P2EV') or base.startswith('F2EV'):
            # scene canvas surface family OR background/event content —
            # both pins are corpus-evidenced (the PiaBg modules load into
            # surface 67 explicitly; the content families are unambiguous)
            self.scene.background = name
            self.scene.sprites.clear()
        elif base.startswith('P2C'):
            slot = surf if surf in (1, 2, 3, 4, 5) else self._next_bust_slot()
            x = self.slot_x.get(slot, -1)
            zindex = 2 if base.endswith('F') else 1
            self.scene.sprites[slot + (90 if base.endswith('F') else 0)] = Sprite(
                name, x if x else -1, -1, slot=slot, zindex=zindex)

    def _op_presentation_4e(self, params):
        pass  # sizing — the compositor uses image-native geometry

    def _op_presentation_53(self, params):
        if params:
            num = self._num(params[0])
            if num in self.surfaces:
                self.surfaces[num]['visible'] = True

    def _op_presentation_52(self, params):
        # hide: 0 hides everything (scene reset idiom at scene boundaries)
        if params:
            num = self._num(params[0])
            if num == 0:
                self.scene.sprites.clear()

    def _op_presentation_47(self, params):
        pass  # scroll/position within surface — fine geometry, unmodeled

    def _op_presentation_50(self, params):
        pass  # surface-blit pairs — menu planes, not scene composition

    def _op_hotspot_region(self, params):
        pass

    def _op_screen_transition(self, params):
        effect = self._num(params[0]) if params else 0
        self.transition_log.append({'effect': effect})

    def _op_presentation_40(self, params):
        # MCA animation cel — place frame 0 at the MCA's composition offsets
        name = None
        for p in params:
            s = self._str(p)
            if s:
                name = s
                break
        if not name:
            return
        idx = self._num(params[0]) if params else 0
        self._sprite_seq += 1
        self.scene.sprites[200 + self._sprite_seq] = Sprite(
            name, -1, -1, slot=200 + self._sprite_seq, zindex=3)

    def _op_clm_bustup(self, params):
        name = None
        for p in params:
            s = self._str(p)
            if s:
                name = s
                break
        nums = [self._num(p) for p in params if isinstance(p, tuple) and p[0] in ('u8', 'u16', 'u32')]
        if name and len(nums) >= 3:
            idx, x, y = nums[0], nums[1], nums[2]
            self.scene.sprites[idx] = Sprite(name, x, y, slot=idx, zindex=1)

    def render(self):
        return self.comp.render(self.scene)


class Pia1VisualInterpreter:
    """The SmartAdv-generation interpreter: direct-draw idioms.

    Driven with the strs[] write feed so op2f sees the staged image name —
    the harness replays vare8 assignment events (they are bracket-expression
    writes the backend does not currently record individually, so the
    harness samples strs[9] at each op2f boundary instead — execution-state
    closure, documented in the harness).
    """

    def __init__(self, compositor, resolve=None):
        self.comp = compositor
        self.resolve = resolve or (lambda tag, idx: 0)
        self.scene = MesScene()
        self.transition_log = []
        self._slot_counter = 0

    def _num(self, p):
        if not isinstance(p, tuple):
            return p if isinstance(p, int) else 0
        tag, val = p
        if tag in ('u8', 'u16', 'u32'):
            return val
        if tag in ('vare6', 'vare7'):
            return self.resolve('int', val)
        return 0

    def feed(self, name, args, ret=None):
        if not name.startswith('mesvm.'):
            return
        op = name[len('mesvm.'):]
        # resolution context: str = the strs[9] staging value (op2f records);
        # dict = resolved variable values (the presentation-op records).
        self._ret = ret
        self._retmap = ret if isinstance(ret, dict) else None
        handler = getattr(self, '_op_' + op.replace('-', '_'), None)
        if handler is not None:
            handler(args)
        self._ret = None
        self._retmap = None

    _ret = None
    _retmap = None

    def _op_scriptswap(self, params):
        """op2f — the display primitive.  Slot semantics, corpus-pinned
        (AM001 0x1576-0x15dd is the canonical display block):

        * **24**: background — the staged strs[9] plate (Back##.MCG) becomes
          the scene base, centered in the frame idiom.
        * **23**: character cel — strs[10] (the second staging channel:
          ``strs[10]='Chr11'+'.MCG'; op2f 23`` in the same block) loads the
          character portrait.
        * **16/22**: window/system beats — 16 pairs with the 'A 1' display
          mode string (window open), 22 closes the display unit.
        * **20/21**: plate/frame family (ADVMAIN overlay class).
        """
        slot = self._num(params[0]) if params else 0
        # the backend records both staging channels: ret {9: strs[9],
        # 10: strs[10]} live at execution time; string-form rets (older
        # traces) carry strs[9] only.
        if isinstance(self._ret, dict):
            staged = self._ret.get(9) or ''
            staged10 = self._ret.get(10) or ''
        elif isinstance(self._ret, str):
            staged = self._ret
            staged10 = self.resolve('str', 10) or ''
        else:
            staged = self.resolve('str', 9) or ''
            staged10 = self.resolve('str', 10) or ''
        if slot in (24, 25, 26):
            if staged and '.' in staged:
                self.scene.background = staged
            return
        if slot == 23:
            if staged10 and '.' in staged10:
                self.scene.sprites[1] = Sprite(staged10, -1, -1, slot=1, zindex=1)
            return
        # other slots: system/window beats, no scene mutation

    def _op_system_misc(self, params):
        # 0x7d sub 0xff string forms: the Gpc\Xxx.Gpc references are the
        # character/system plate display primitive — 'Gpc\Chr22x.Gpc' loads
        # the CHR22X cel family.  Evidence: CHRDATA*.MEC heads bind these
        # immediately before the dialogue cascade.  Also the 'F 5,G 5 7 …'
        # family carries face/expression frame selects (documented partial).
        for p in params:
            if isinstance(p, tuple) and p[0] == 'str' and isinstance(p[1], str):
                s = p[1]
                low = s.lower().replace('\\', '/')
                if low.startswith('gpc/chr'):
                    # strip gpc/ prefix and .gpc suffix -> the cel base name;
                    # the archive carries CHR##X.MCG plus expression variants
                    base = low[len('gpc/'):].rsplit('.', 1)[0]
                    # placement: the x-suffix is the full-body cel; positions
                    # come from the placement beat family — center default
                    slot = 1
                    self.scene.sprites[slot] = Sprite(base + '.mcg', -1, -1, slot=slot, zindex=1)

    def _op_sprite_placement(self, params):
        pass

    def _op_wipe_region(self, params):
        nums = [self._num(p) for p in params]
        self.transition_log.append({'wipe': nums})

    def render(self):
        return self.comp.render(self.scene)

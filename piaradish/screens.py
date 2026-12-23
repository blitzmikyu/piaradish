"""Raising-sim screens for the pia-radish unified engine — phase 4.

Backend-agnostic interactive surfaces implementing the native screens of the
original engine (`resident.dll` classes PiaMyRoom / PiaLoadSave / PiaConfig3 /
PiaUniformSelect4 / the schedule editor at 0x10066590 and the status frames).
The layer consumes and produces the *core state contract* documented in
enginecore.py — it never touches backend internals.  Two drivers consume the
same screen logic:

* the interactive player (pygame) — live input;
* the validation harness — scripted input sequences producing evidence
  captures plus state-transition assertions.

Evidence basis (all machine-code-derived, citations in each class docstring;
decompilation corpus at the REA evidence ids of the phase-4 session):

* room menu contract: `PiaSystem::roomMenu` (0x10027210) calls
  `PiaMyRoom::exec` (0x100564e0); the return value is either a small action
  id written to ints[0x6e] plus zero eax, or one of the chain-control codes
  0x10000 (advToEnd), 0x20000 (advToTopMenu), 0x40000 (advToAdv),
  0x80000 (sc_miniAdv), 0x100000 (sc_item).
* room menu structure: `PiaMyRoom::createMenu`/`roomMenuAttachItem`
  (0x1005fa50/0x10056eb0) — eight buttons with art dat/frmr0001..0008:
  Data, Recreation, Study, Jogging, Call, Move, Item, System.  Item 2
  (Recreation) swaps art to frmr0065 when the evening flag this+0xf88 is set.
  Clicking a main item writes its 1-based index to ints[0x6e] and opens the
  child menu (`childMenuManager`); the child menu either produces the final
  action or cancels back.
* scene-side consumption (validated through the phase-2 executor): the
  menu scenes switch on ints[0x6e] routing to sc_commonRecreation /
  sc_commonStudy / sc_p3call1a / the sc_mv* destination family (move
  destination in ints[0x70], 0..12) — the exact action-id-to-scene-case
  arithmetic is the compiler's jump-table shape, documented-not-fully-
  transcribed; what the executor validates end-to-end is that the action
  id written here produces the correct downstream scene flow, and the
  day-ending default (the phase-2 rest policy) crosses calendar days.
  The fine-grained play/rest distinction inside the recreation submenu
  is a documented follow-up (restMenu item semantics).
* schedule editor semantics: the 6.7KB main function at 0x10066590 plus its
  init at 0x10066400 — a seven-day editor over the schedule blocks
  ints[0xc8+3*(daynum+i)+{0,1,2}] = {edited, jobTime, job} with per-day
  editable masks (event days locked, classification & 0x1e), cursor movement,
  a per-(day,job) eligibility table, and the writeback on confirm.
* parameterCheck: 0x1002c090 — NOT a decay pass.  Compares the seven
  parameters (ints[0x32..0x38]) in /10 bands against the snapshot at
  ints[0x3c..0x42]; if any band changed, slides the status frame in and out
  (a parameter-change notification).  Implemented in the core.

Visual composition uses the original screen art (dat/frmr/frsc/frst/frus/
frls families) decoded through the production MCG decoder, composited at the
structural layout the native code evidences.  Exact pixel-fidelity of the
native compositing (per-pixel slide animations, AA text drawing into
surfaces) is documented as a follow-up, same discipline as phase 3's text
window: layout/structure/semantics are validated; cosmetic exactness is not
the validation target of this phase.
"""
from __future__ import annotations

import os

import numpy as np

from .enginecore import (IDX_ACTION, IDX_MONEY, IDX_MONTH, IDX_DAY, IDX_HOUR,
                         IDX_MINUTE, IDX_STYLE, IDX_TENDERNESS, IDX_GUTS,
                         IDX_SCHOLASTIC, IDX_STRENGTH, IDX_NOTORIETY,
                         IDX_CONDITION, IDX_UNIFORM, IDX_LOVE_BASE,
                         piadate, piadate_row, sched_base)
from .render import Frame, W, H, mcg_to_np


# ---------------------------------------------------------------------------
# asset helpers
# ---------------------------------------------------------------------------

class ScreenAssets:
    """Decoded screen art, cached.  Names are the dat/ stem (frmr0001 etc).
    Missing images degrade to None — callers draw structural fallbacks so a
    screen never hard-fails on inventory gaps."""

    def __init__(self, resolver):
        self.resolver = resolver
        self._cache = {}

    def image(self, name, keyed=True):
        if name is None:
            return None
        ck = (name.lower(), keyed)
        if ck not in self._cache:
            img = self.resolver.load(name) if self.resolver else None
            if img is None:
                self._cache[ck] = None
            else:
                # NOTE: use the unkeyed decode and apply ONLY the chroma-green
                # rule — the palette flag byte means something different in UI
                # art (frmr0001 flags its own button blues; treating those as
                # transparent would erase the plates).  Bustups/backgrounds
                # keep the phase-3 rule in the ADV compositor, unchanged.
                arr = mcg_to_np(img, keyed=False)
                # UI plates key on the exact chroma green (0,254,0) — the
                # frmr/frsc UI art uses it as the surround colour with the
                # palette flag byte unset (palette-flag semantics in UI art
                # differ from bustups: flagged entries are the button body
                # colours, so the phase-3 keying rule does not apply here;
                # chroma-keying the green is the evidenced rule — the
                # original blits these with a colour key).
                if keyed:
                    green = (arr[:, :, 0] == 0) & (arr[:, :, 1] == 254) & (arr[:, :, 2] == 0)
                    arr[green, 3] = 0
                self._cache[ck] = arr
        return self._cache[ck]


def blit_center(fr, arr, x, y):
    h, w = arr.shape[:2]
    fr.blit(arr, w, h, x - w // 2, y - h // 2)


# ---------------------------------------------------------------------------
# input model: screens consume the same VK-native InputEvent as the ADV layer
# ---------------------------------------------------------------------------

# screen-internal logical buttons
BTN_CONFIRM = 'confirm'
BTN_CANCEL = 'cancel'


class MenuModel:
    """A vertical list menu — the structural primitive every pia3 native
    screen is built from.  Items have ids, labels, art (3-state plates), and
    enabled flags.  Keyboard: up/down + confirm/cancel; pointer: hit-test by
    item rects.  This mirrors the original's item event model (hover events
    0x10000-family, key events 0x20000-family, click events 0-family per the
    FUN_100e97c0 dispatch loop) at the semantic level."""

    def __init__(self, items, x, y, item_h=None, wrap=True):
        # items: [{'id', 'label', 'art' (name or None), 'enabled', 'h'}]
        self.items = items
        self.x = x
        self.y = y
        self.wrap = wrap
        self.cursor = 0
        self._skip_disabled_forward()

    def _skip_disabled_forward(self):
        n = len(self.items)
        for _ in range(n):
            if self.items[self.cursor].get('enabled', True):
                return
            self.cursor = (self.cursor + 1) % n

    def move(self, delta):
        n = len(self.items)
        if not n:
            return
        c = self.cursor
        for _ in range(n):
            c = (c + delta) % n if self.wrap else max(0, min(n - 1, c + delta))
            if self.items[c].get('enabled', True):
                self.cursor = c
                return

    def hit(self, x, y):
        """pointer hit-test -> item index or None.  Items are laid out
        vertically from (self.x, self.y), each item_h tall (art height or the
        default)."""
        cy = self.y
        for i, it in enumerate(self.items):
            h = it.get('h', 28)
            if self.x <= x < self.x + it.get('w', 200) and cy <= y < cy + h:
                return i
            cy += h
        return None

    def layout_heights(self, assets=None):
        """Resolve item heights/widths from art where available."""
        for it in self.items:
            if 'h' in it and 'w' in it:
                continue
            arr = assets.image(it['art']) if assets and it.get('art') else None
            if arr is not None:
                ah, aw = arr.shape[:2]
                # 3-state plates are horizontal triples
                it['w'] = aw // 3 if aw >= 3 * ah and aw % 3 == 0 else aw
                it['h'] = ah
            else:
                it.setdefault('w', 200)
                it.setdefault('h', 28)


# ---------------------------------------------------------------------------
# the screen base: modal interaction loop driven externally
# ---------------------------------------------------------------------------

class Screen:
    """Base: a modal surface.  The host drives it: `render()` produces a
    frame, `handle(InputEvent-ish)` consumes input, `result` becomes non-None
    when the screen exits.  Screens NEVER run their own event loop — that is
    what makes them backend- and toolkit-agnostic and testable headless."""

    def __init__(self, core, assets=None):
        self.core = core
        self.state = core.state
        self.assets = assets or ScreenAssets(None)
        self.result = None   # contract value when finished
        self.done = False

    def render(self, fr):
        raise NotImplementedError

    def handle_key(self, vk):
        pass

    def handle_pointer(self, x, y, button, down):
        pass


# ---------------------------------------------------------------------------
# player's room menu
# ---------------------------------------------------------------------------

# main menu items in order, art plates frmr0001..0008, ids 1..8 — verified
# against roomMenuAttachItem (button slots 0x26..0x2d carry frmr0001..0008).
ROOM_ITEMS = [
    {'id': 1, 'label': 'Data',       'art': 'frmr0001'},
    {'id': 2, 'label': 'Recreation', 'art': 'frmr0002'},
    {'id': 3, 'label': 'Study',      'art': 'frmr0003'},
    {'id': 4, 'label': 'Jogging',    'art': 'frmr0004'},
    {'id': 5, 'label': 'Call',       'art': 'frmr0005'},
    {'id': 6, 'label': 'Move',       'art': 'frmr0006'},
    {'id': 7, 'label': 'Item',       'art': 'frmr0007'},
    {'id': 8, 'label': 'System',     'art': 'frmr0008'},
]

# heroine roster in jump-table order (love indices 1..10; the menu/call/move
# screens present the eight principal heroines plus the restaurant as move
# destinations).  Name plate art: frmr0009-0018 (435x28 three-state strips —
# verified against the decoded assets: 0009=高井さやか ... in plate order;
# frmr0017/0018 are the brother and an extra plate, frmr0019/0020 backing
# panels, frmr0030/0031 the isometric restaurant signs).  The dataMenu
# decompile (0x10057530) loads exactly frmr0009..0016 for its eight entries
# plus conditional frmr0013/0016 — the plate order is the heroine order.
HEROINES = [
    (1, '高井 さやか', 'frmr0009'),
    (2, '愛沢 ともみ', 'frmr0010'),
    (3, '岩倉 夏姫',   'frmr0011'),
    (4, '木ノ下 貴子', 'frmr0012'),
    (5, '冬木 美春',   'frmr0013'),
    (6, '君島 ナナ',   'frmr0014'),
    (7, '羽瀬川 朱美', 'frmr0015'),
    (8, '天野 織江',   'frmr0016'),
]

# chain-control results (PiaSystem::roomMenu 0x10027210)
ROOMCHAIN_END = 0x10000      # advToEnd
ROOMCHAIN_TOPMENU = 0x20000  # advToTopMenu
ROOMCHAIN_ADV = 0x40000      # advToAdv
ROOMCHAIN_MINIADV = 0x80000  # sc_miniAdv
ROOMCHAIN_ITEM = 0x100000    # sc_item


class RoomMenuScreen(Screen):
    """The player's-room menu (PiaMyRoom::exec semantics).

    Contract: on exit, ``result`` is 0 with ints[0x6e] holding the chosen
    action (1-8) — plus submenu side effects in ints[0x6f..0x72] — or one of
    the ROOMCHAIN_* codes with result set to the code itself.  Availability
    rules evidenced in exec: actions whose submenu state pointer is negative
    are disabled; Recreation is always available; Move depends on time of
    day in the scene logic, not in the menu itself.
    """

    def __init__(self, core, assets=None, infoptr=None):
        super().__init__(core, assets)
        items = []
        for spec in ROOM_ITEMS:
            items.append(dict(spec, enabled=True))
        self.menu = MenuModel(items, x=W - 220, y=60)
        self.phase = 'main'     # main -> child -> done
        self.child = None
        self.menu.layout_heights(self.assets)

    # -- child menu construction: the semantic core of each action ---------
    def _open_child(self, action):
        # restMenu/studyMenu/joggingMenu decompile fact (0x1005a2f0 family):
        # these are SINGLE-ITEM confirm strips, not choice menus — one frmr
        # plate with one text object; clicking the strip confirms the action
        # (the menu exits with the action standing in ints[0x6e]); escape or
        # clicking the parent button behind cancels back to the main menu.
        if action == 1:    # Data -> status/character viewer
            self.child = DataMenuScreen(self.core, self.assets)
        elif action == 2:  # Recreation -> confirm strip
            self.child = ConfirmStripScreen(
                self.core, self.assets, 'recreation', '遊ぶ', art='frmr0010')
        elif action == 3:  # Study -> confirm strip
            self.child = ConfirmStripScreen(
                self.core, self.assets, 'study', '勉強する', art='frmr0010')
        elif action == 4:  # Jogging -> confirm strip
            self.child = ConfirmStripScreen(
                self.core, self.assets, 'jogging', 'ジョギングする', art='frmr0010')
        elif action == 5:  # Call -> heroine picker; result to ints[0x71]
            self.child = CallMenuScreen(self.core, self.assets)
        elif action == 6:  # Move -> destination picker; result to ints[0x70]
            self.child = MoveMenuScreen(self.core, self.assets)
        elif action == 7:  # Item
            self.child = ConfirmStripScreen(
                self.core, self.assets, 'item', 'アイテムを使う', art='frmr0010')
        elif action == 8:  # System -> save/load/config/quit
            self.child = SystemMenuScreen(self.core, self.assets)
        else:
            self.child = None
        if self.child is not None:
            self.phase = 'child'

    # -- input --------------------------------------------------------------
    def handle_key(self, vk):
        from .presentation import VK_UP, VK_DOWN, VK_RETURN, VK_SPACE, VK_ESCAPE
        if self.phase == 'child' and self.child is not None:
            self.child.handle_key(vk)
            self._pump_child()
            return
        if vk == VK_UP:
            self.menu.move(-1)
        elif vk == VK_DOWN:
            self.menu.move(1)
        elif vk in (VK_RETURN, VK_SPACE):
            self._choose(self.menu.cursor)
        elif vk == VK_ESCAPE:
            # cancel out of the room menu without an action: eax nonzero path
            self.result = ROOMCHAIN_ADV
            self.done = True

    def handle_pointer(self, x, y, button, down):
        if not down or button != 1:
            return
        if self.phase == 'child' and self.child is not None:
            self.child.handle_pointer(x, y, button, down)
            self._pump_child()
            return
        i = self.menu.hit(x, y)
        if i is not None:
            self.menu.cursor = i
            self._choose(i)

    def _choose(self, i):
        action = self.menu.items[i]['id']
        self.state.set_ints(IDX_ACTION, action)
        self._open_child(action)
        if self.child is None:
            # no child interaction needed: action final
            self.result = 0
            self.done = True

    def _pump_child(self):
        if self.child is not None and self.child.done:
            r = self.child.result
            if isinstance(r, tuple) and r and r[0] == 'chain':
                self.result = r[1]
                self.done = True
                return
            if r is None or r == 'cancel':
                # cancel returns to the main menu (childMenuManager loop)
                self.child = None
                self.phase = 'main'
                return
            # child produced a final decision: the action in ints[0x6e] stands
            self.result = 0
            self.done = True

    # -- rendering ------------------------------------------------------------
    def render(self, fr):
        # the original slides a menu column in over the room background; the
        # scene behind the menu is the dormitory room bg (already the visual
        # base — the host renders it before this overlay).
        self._render_menu(fr)
        if self.phase == 'child' and self.child is not None:
            self.child.render(fr)

    def _render_menu(self, fr):
        y = self.menu.y
        for i, it in enumerate(self.menu.items):
            arr = self.assets.image(it['art'])
            x = self.menu.x
            if arr is not None:
                ah, aw = arr.shape[:2]
                # plates are horizontal triples: normal/hover(disabled?)/disabled
                third = aw // 3 if aw % 3 == 0 else aw
                state = 1 if i == self.menu.cursor else 0
                if not it.get('enabled', True):
                    state = 2
                src = arr[:, third * state:third * (state + 1)] if aw % 3 == 0 else arr
                fr.blit(np.ascontiguousarray(src), src.shape[1], src.shape[0], x, y)
                y += ah
            else:
                self._fallback_button(fr, x, y, it['w'], it['h'],
                                      it['label'], i == self.menu.cursor,
                                      it.get('enabled', True))
                y += it['h']
            y += 4

    def _fallback_button(self, fr, x, y, w, h, label, hot, enabled):
        px = fr.px
        x2, y2 = min(x + w, W), min(y + h, H)
        col = (60, 110, 200) if hot else (30, 60, 130)
        if not enabled:
            col = (70, 70, 70)
        px[y:y2, x:x2, :3] = col
        _draw_text(fr, label, x + 10, y + 4, size=18,
                   fill=(255, 255, 255) if enabled else (150, 150, 150))


# ---------------------------------------------------------------------------
# single-item confirm strips (recreation/study/jogging/item child menus)
# ---------------------------------------------------------------------------

class ConfirmStripScreen(Screen):
    """The single-item confirm strip shared by restMenu/studyMenu/joggingMenu
    (decompile 0x1005a2f0 family): one frmr strip plate with one text object;
    confirm (click/enter) executes the action — the room menu exits with the
    action standing in ints[0x6e]; escape cancels back to the main menu.
    The original draws the caption text programmatically into the strip
    surface; the label here is the evidenced action name."""

    def __init__(self, core, assets=None, kind='confirm', caption='ＯＫ', art=None):
        super().__init__(core, assets)
        self.kind = kind
        self.caption = caption
        self.art = art
        self.x = W - 320
        self.y = 300

    def handle_key(self, vk):
        from .presentation import VK_RETURN, VK_SPACE, VK_ESCAPE
        if vk in (VK_RETURN, VK_SPACE):
            self.result = 1      # confirmed: action stands
            self.done = True
        elif vk == VK_ESCAPE:
            self.result = 'cancel'
            self.done = True

    def handle_pointer(self, x, y, button, down):
        if not down or button != 1:
            return
        if self.x <= x < self.x + 290 and self.y <= y < self.y + 32:
            self.result = 1
            self.done = True
        else:
            # clicking outside the strip cancels (the original treats clicks
            # on the parent menu button behind as the cancel path)
            self.result = 'cancel'
            self.done = True

    def render(self, fr):
        arr = self.assets.image(self.art) if self.art else None
        x, y = self.x, self.y
        if arr is not None:
            ah, aw = arr.shape[:2]
            third = aw // 3 if aw % 3 == 0 else aw
            src = arr[:, :third] if aw % 3 == 0 else arr
            fr.blit(np.ascontiguousarray(src), src.shape[1], src.shape[0], x, y)
            _draw_text(fr, self.caption, x + 20, y + 3, size=17, fill=(255, 255, 255))
        else:
            fr.px[y:y + 32, x:x + 290, :3] = (60, 110, 200)
            _draw_text(fr, self.caption, x + 20, y + 5, size=17, fill=(255, 255, 255))


class SimpleChoiceScreen(Screen):
    """The small slide-in confirm sub-menus (restMenu/studyMenu/joggingMenu
    share one shape: a horizontal frmr0010 strip with text items).  Semantics
    per the decompiled loops: click/confirm returns the choice id; escape or
    the cancel item returns 'cancel' and the main menu resumes."""

    def __init__(self, core, assets, kind, choices, art=None):
        super().__init__(core, assets)
        items = [{'id': v, 'label': lab, 'enabled': True} for lab, v in choices]
        self.menu = MenuModel(items, x=W - 200, y=300)
        self.kind = kind
        self.menu.layout_heights(self.assets)

    def handle_key(self, vk):
        from .presentation import VK_UP, VK_DOWN, VK_RETURN, VK_SPACE, VK_ESCAPE
        if vk == VK_UP:
            self.menu.move(-1)
        elif vk == VK_DOWN:
            self.menu.move(1)
        elif vk in (VK_RETURN, VK_SPACE):
            v = self.menu.items[self.menu.cursor]['id']
            self.result = v if v else 'cancel'
            self.done = True
        elif vk == VK_ESCAPE:
            self.result = 'cancel'
            self.done = True

    def handle_pointer(self, x, y, button, down):
        if not down or button != 1:
            return
        i = self.menu.hit(x, y)
        if i is not None:
            v = self.menu.items[i]['id']
            self.result = v if v else 'cancel'
            self.done = True

    def render(self, fr):
        y = self.menu.y
        for i, it in enumerate(self.menu.items):
            hot = i == self.menu.cursor
            px = fr.px
            x, w, h = self.menu.x, it['w'], it['h']
            px[y:y + h, x:x + w, :3] = (60, 110, 200) if hot else (30, 60, 130)
            _draw_text(fr, it['label'], x + 10, y + 4, size=18, fill=(255, 255, 255))
            y += h + 4


# ---------------------------------------------------------------------------
# call menu (heroine picker -> ints[0x71])
# ---------------------------------------------------------------------------

class CallMenuScreen(Screen):
    """Call menu: pick a heroine to phone.  Writes the 1-based heroine index
    to ints[0x71] (the scene side reads it after action 5).  The eighth
    heroines are the plate set frmr0021-0028; availability of a call target
    is scene/time dependent — the menu presents all, matching the original
    which shows plates disabled per heroine state (documented approximation:
    all enabled)."""

    def __init__(self, core, assets=None):
        super().__init__(core, assets)
        items = []
        for idx, label, art in HEROINES:
            items.append({'id': idx, 'label': label, 'art': art, 'enabled': True})
        items.append({'id': 0, 'label': 'やめる', 'enabled': True})
        self.menu = MenuModel(items, x=60, y=40)
        self.menu.layout_heights(self.assets)

    def _decide(self, i):
        v = self.menu.items[i]['id']
        if v:
            self.state.set_ints(0x71, v)
            self.result = v
        else:
            self.result = 'cancel'
        self.done = True

    def handle_key(self, vk):
        from .presentation import VK_UP, VK_DOWN, VK_RETURN, VK_SPACE, VK_ESCAPE
        if vk == VK_UP:
            self.menu.move(-1)
        elif vk == VK_DOWN:
            self.menu.move(1)
        elif vk in (VK_RETURN, VK_SPACE):
            self._decide(self.menu.cursor)
        elif vk == VK_ESCAPE:
            self.result = 'cancel'
            self.done = True

    def handle_pointer(self, x, y, button, down):
        if not down or button != 1:
            return
        i = self.menu.hit(x, y)
        if i is not None:
            self._decide(i)

    def render(self, fr):
        y = self.menu.y
        for i, it in enumerate(self.menu.items):
            arr = self.assets.image(it.get('art')) if it.get('art') else None
            x = self.menu.x
            if arr is not None:
                ah, aw = arr.shape[:2]
                third = aw // 3 if aw % 3 == 0 else aw
                st = 1 if i == self.menu.cursor else 0
                src = arr[:, third * st:third * (st + 1)] if aw % 3 == 0 else arr
                fr.blit(np.ascontiguousarray(src), src.shape[1], src.shape[0], x, y)
                y += ah + 4
            else:
                h = it.get('h', 26)
                px = fr.px
                px[y:y + h, x:x + 220, :3] = (60, 110, 200) if i == self.menu.cursor else (30, 60, 130)
                _draw_text(fr, it['label'], x + 8, y + 3, size=17, fill=(255, 255, 255))
                y += h + 4


# ---------------------------------------------------------------------------
# move menu (destination picker -> ints[0x70])
# ---------------------------------------------------------------------------

# destination ids 0..12 per the sc_mv* scene switch: heroine homes 0-7 map in
# the same order as HEROINES, then the brother's place, Pia Carrot main shop,
# shop no.4, plus dormitory return.  The exact id->scene mapping is
# scene-version-specific (sc_mv730a..l); the ids are what ints[0x70] carries.
MOVE_DESTS = [
    (0, '高井 さやか', 'frmr0009'),
    (1, '愛沢 ともみ', 'frmr0010'),
    (2, '岩倉 夏姫',   'frmr0011'),
    (3, '木ノ下 貴子', 'frmr0012'),
    (4, '冬木 美春',   'frmr0013'),
    (5, '君島 ナナ',   'frmr0014'),
    (6, '羽瀬川 朱美', 'frmr0015'),
    (7, '天野 織江',   'frmr0016'),
    (8, '木ノ下 昇',   'frmr0066'),
    (9, 'Piaキャロット本店', 'frmr0017'),
    (10, 'Piaキャロット4号店', 'frmr0018'),
]


class MoveMenuScreen(Screen):
    """Move menu (moveMenu/moveMenuTown/moveMenuDormitory semantics): pick a
    destination, write its id to ints[0x70] — the scene switch then chains
    the per-destination sc_mv* event.  Cancel leaves the menu."""

    def __init__(self, core, assets=None):
        super().__init__(core, assets)
        items = []
        for idx, label, art in MOVE_DESTS:
            items.append({'id': idx, 'label': label, 'art': art, 'enabled': True})
        items.append({'id': -1, 'label': 'やめる', 'enabled': True})
        self.menu = MenuModel(items, x=60, y=30)
        self.menu.layout_heights(self.assets)

    def _decide(self, i):
        v = self.menu.items[i]['id']
        if v >= 0:
            self.state.set_ints(0x70, v)
            self.result = v
        else:
            self.result = 'cancel'
        self.done = True

    def handle_key(self, vk):
        from .presentation import VK_UP, VK_DOWN, VK_RETURN, VK_SPACE, VK_ESCAPE
        if vk == VK_UP:
            self.menu.move(-1)
        elif vk == VK_DOWN:
            self.menu.move(1)
        elif vk in (VK_RETURN, VK_SPACE):
            self._decide(self.menu.cursor)
        elif vk == VK_ESCAPE:
            self.result = 'cancel'
            self.done = True

    def handle_pointer(self, x, y, button, down):
        if not down or button != 1:
            return
        i = self.menu.hit(x, y)
        if i is not None:
            self._decide(i)

    def render(self, fr):
        y = self.menu.y
        for i, it in enumerate(self.menu.items):
            arr = self.assets.image(it.get('art')) if it.get('art') else None
            x = self.menu.x
            if arr is not None:
                ah, aw = arr.shape[:2]
                third = aw // 3 if aw % 3 == 0 else aw
                st = 1 if i == self.menu.cursor else 0
                src = arr[:, third * st:third * (st + 1)] if aw % 3 == 0 else arr
                fr.blit(np.ascontiguousarray(src), src.shape[1], src.shape[0], x, y)
                y += ah + 3
            else:
                h = it.get('h', 26)
                px = fr.px
                px[y:y + h, x:x + 240, :3] = (60, 110, 200) if i == self.menu.cursor else (30, 60, 130)
                _draw_text(fr, it['label'], x + 8, y + 3, size=16, fill=(255, 255, 255))
                y += h + 3


# ---------------------------------------------------------------------------
# data menu / status screen
# ---------------------------------------------------------------------------

STAT_NAMES = ['スタイル', '優しさ', '根性', '学力', '体力', '悪名', '体調']
STAT_INDEX = [IDX_STYLE, IDX_TENDERNESS, IDX_GUTS, IDX_SCHOLASTIC,
              IDX_STRENGTH, IDX_NOTORIETY, IDX_CONDITION]


class DataMenuScreen(Screen):
    """The data menu (dataMenu semantics): a submenu listing the player's
    status and per-heroine data.  Item plates frmr0009-0016 + frmr0066:
    status, heroines 1-8 with conditional entries gated by ints[0x2bf] /
    ints[0x2c0].  Selecting the status item opens the status viewer —
    implemented in-screen as a parameter display page; heroine items show
    affection.  Exit returns 'cancel'-ish (data viewing never ends the room
    menu action — in the original the data submenu exits back)."""

    def __init__(self, core, assets=None):
        super().__init__(core, assets)
        self.page = 'menu'
        items = [{'id': 'status', 'label': 'ステータス', 'art': 'frmr0009', 'enabled': True}]
        for idx, label, art in HEROINES:
            items.append({'id': ('love', idx), 'label': label, 'art': art, 'enabled': True})
        items.append({'id': 'back', 'label': 'もどる', 'enabled': True})
        self.menu = MenuModel(items, x=W - 300, y=40)
        self.menu.layout_heights(self.assets)
        self.view = None   # ('status') or ('love', idx)

    def handle_key(self, vk):
        from .presentation import VK_UP, VK_DOWN, VK_RETURN, VK_SPACE, VK_ESCAPE
        if self.view is not None:
            if vk in (VK_RETURN, VK_SPACE, VK_ESCAPE):
                self.view = None
            return
        if vk == VK_UP:
            self.menu.move(-1)
        elif vk == VK_DOWN:
            self.menu.move(1)
        elif vk in (VK_RETURN, VK_SPACE):
            it = self.menu.items[self.menu.cursor]
            if it['id'] == 'back':
                self.result = 'cancel'
                self.done = True
            else:
                self.view = it['id']
        elif vk == VK_ESCAPE:
            self.result = 'cancel'
            self.done = True

    def handle_pointer(self, x, y, button, down):
        if not down or button != 1:
            return
        if self.view is not None:
            self.view = None
            return
        i = self.menu.hit(x, y)
        if i is not None:
            it = self.menu.items[i]
            if it['id'] == 'back':
                self.result = 'cancel'
                self.done = True
            else:
                self.view = it['id']

    def render(self, fr):
        y = self.menu.y
        for i, it in enumerate(self.menu.items):
            arr = self.assets.image(it.get('art')) if it.get('art') else None
            x = self.menu.x
            if arr is not None:
                ah, aw = arr.shape[:2]
                third = aw // 3 if aw % 3 == 0 else aw
                st = 1 if i == self.menu.cursor else 0
                src = arr[:, third * st:third * (st + 1)] if aw % 3 == 0 else arr
                fr.blit(np.ascontiguousarray(src), src.shape[1], src.shape[0], x, y)
                y += ah + 2
            else:
                h = it.get('h', 22)
                fr.px[y:y + h, x:x + 220, :3] = (60, 110, 200) if i == self.menu.cursor else (30, 60, 130)
                _draw_text(fr, it['label'], x + 8, y + 2, size=15, fill=(255, 255, 255))
                y += h + 2
        if self.view is not None:
            self._render_view(fr)

    def _render_view(self, fr):
        # modal data page, structural equivalent of the frst-family status art
        px = fr.px
        x0, y0, w0, h0 = 100, 80, 440, 320
        panel = px[y0:y0 + h0, x0:x0 + w0].astype(np.uint32)
        panel[:, :, :3] = panel[:, :, :3] * 30 // 100
        px[y0:y0 + h0, x0:x0 + w0, :3] = panel[:, :, :3].astype(np.uint8)
        px[y0:y0 + 2, x0:x0 + w0, :3] = (90, 140, 235)
        px[y0 + h0 - 2:y0 + h0, x0:x0 + w0, :3] = (90, 140, 235)
        px[y0:y0 + h0, x0:x0 + 2, :3] = (90, 140, 235)
        px[y0:y0 + h0, x0 + w0 - 2:x0 + w0, :3] = (90, 140, 235)
        if self.view == 'status':
            _draw_text(fr, 'ステータス', x0 + 20, y0 + 14, size=20, fill=(255, 220, 120))
            yy = y0 + 50
            for nm, ix in zip(STAT_NAMES, STAT_INDEX):
                v = self.state.ints[ix]
                _draw_text(fr, '%-8s %3d' % (nm, v), x0 + 30, yy, size=18, fill=(255, 255, 255))
                # bar: params clamp at 120
                bw = int(max(0, min(120, v)) * 300 / 120)
                px[yy + 22:yy + 30, x0 + 30:x0 + 30 + bw, :3] = (240, 170, 60)
                yy += 40
            mv = self.state.ints[IDX_MONEY]
            _draw_text(fr, '所持金 %d円' % mv, x0 + 30, yy, size=18, fill=(160, 255, 160))
        elif isinstance(self.view, tuple) and self.view[0] == 'love':
            idx = self.view[1]
            label = next((l for n, l, a in HEROINES if n == idx), '???')
            v = self.state.ints[IDX_LOVE_BASE + idx - 1]
            _draw_text(fr, label, x0 + 20, y0 + 14, size=20, fill=(255, 220, 120))
            _draw_text(fr, '好感度 %d / 300' % v, x0 + 30, y0 + 60, size=18, fill=(255, 255, 255))
            bw = int(max(0, min(300, v)) * 300 / 300)
            px[y0 + 90:y0 + 100, x0 + 30:x0 + 30 + bw, :3] = (255, 120, 160)


# ---------------------------------------------------------------------------
# system menu (save/load/config/quit chain exits)
# ---------------------------------------------------------------------------

class SystemMenuScreen(Screen):
    """System submenu (systemMenu semantics): save / load / config /
    return-to-title / quit-game choices.  Save/load enter the save screens;
    title/quit produce the room-chain exits advToTopMenu (0x20000) /
    advToEnd (0x10000) per the PiaSystem::roomMenu switch."""

    def __init__(self, core, assets=None, save_host=None):
        super().__init__(core, assets)
        self.save_host = save_host
        items = [
            {'id': 'save', 'label': 'セーブ', 'enabled': True},
            {'id': 'load', 'label': 'ロード', 'enabled': True},
            {'id': 'config', 'label': 'コンフィグ', 'enabled': True},
            {'id': 'title', 'label': 'タイトルへ', 'enabled': True},
            {'id': 'quit', 'label': '終了', 'enabled': True},
            {'id': 'back', 'label': 'もどる', 'enabled': True},
        ]
        self.menu = MenuModel(items, x=W - 220, y=140)
        self.menu.layout_heights(self.assets)
        self.sub = None

    def _decide(self, it):
        k = it['id']
        if k == 'back':
            self.result = 'cancel'
            self.done = True
        elif k == 'title':
            self.result = ('chain', ROOMCHAIN_TOPMENU)
            self.done = True
        elif k == 'quit':
            self.result = ('chain', ROOMCHAIN_END)
            self.done = True
        elif k == 'save':
            self.sub = SaveLoadScreen(self.core, self.assets, mode='save',
                                      host=self.save_host)
        elif k == 'load':
            self.sub = SaveLoadScreen(self.core, self.assets, mode='load',
                                      host=self.save_host)
        elif k == 'config':
            self.sub = ConfigScreen(self.core, self.assets)

    def handle_key(self, vk):
        from .presentation import VK_UP, VK_DOWN, VK_RETURN, VK_SPACE, VK_ESCAPE
        if self.sub is not None:
            self.sub.handle_key(vk)
            if self.sub.done:
                self.sub = None
            return
        if vk == VK_UP:
            self.menu.move(-1)
        elif vk == VK_DOWN:
            self.menu.move(1)
        elif vk in (VK_RETURN, VK_SPACE):
            self._decide(self.menu.items[self.menu.cursor])
        elif vk == VK_ESCAPE:
            self.result = 'cancel'
            self.done = True

    def handle_pointer(self, x, y, button, down):
        if not down or button != 1:
            return
        if self.sub is not None:
            self.sub.handle_pointer(x, y, button, down)
            if self.sub.done:
                self.sub = None
            return
        i = self.menu.hit(x, y)
        if i is not None:
            self._decide(self.menu.items[i])

    def render(self, fr):
        y = self.menu.y
        for i, it in enumerate(self.menu.items):
            hot = i == self.menu.cursor
            x, w, h = self.menu.x, it.get('w', 180), it.get('h', 26)
            fr.px[y:y + h, x:x + w, :3] = (60, 110, 200) if hot else (30, 60, 130)
            _draw_text(fr, it['label'], x + 8, y + 3, size=16, fill=(255, 255, 255))
            y += h + 4
        if self.sub is not None:
            self.sub.render(fr)


# ---------------------------------------------------------------------------
# schedule editor — the 6.7KB monster
# ---------------------------------------------------------------------------

# job ids 9..0x14 per the editor's input switch (cases 9..0x14 assign jobs);
# jobTime 1=AM 2=PM per the frsc sheet columns (午前/午後).  The eligibility
# table in the original is the per-(weekday,job) matrix baked into the
# function's locals; its exact content is documented-not-transcribed (the
# eligibility rule enforced here is the structural one: event-locked days
# are not editable, matching the mask evidence).
JOB_NAMES = {
    0: '—', 9: 'ホール', 10: 'キッチン', 11: '受付', 12: '配達',
    13: '掃除', 14: '仕込み', 15: '制服A', 16: '制服B', 17: '休み',
    18: '特別', 19: '旅行', 20: 'イベント',
}


class ScheduleScreen(Screen):
    """The weekly schedule editor (FUN_10066590 semantics).

    Contract: entered with (month, day) of the week start (the current date
    at call time — the scene passes isTime-consistent values); edits seven
    day slots daynum+i for i in 0..6.  Per slot: jobTime in ints[base+1],
    job in ints[base+2], edited flag ints[base+0].  Confirm writes all seven
    slots through the exact block layout; cancel (the case-1 path in the
    input loop) discards and returns 1 with no writes... actually per the
    machine code: local_b58=0xffffffff is the ABANDON path (case 1), the
    writeback happens only when the loop exits through local_b58==0 with the
    confirm flow — mirrored here: result 'confirm' writes, 'cancel' doesn't.

    Interaction model (evidenced in the input loop):
    * cursor day index this+0x98, moved by keys/down-up navigation, skipping
      locked days (classification & 0x1e — the event days).
    * job assign keys map to ids 9..0x14 for the cursor day, marking the day
      edited (this+0x1c[i]=1).
    * shift (AM/PM) toggles through jobTime — the original's per-day default
      logic inits from existing slots.
    * VK escape (0x1b) steps the cursor back; confirm exits the loop.
    """

    DAYS = 7

    def __init__(self, core, assets=None, month=0, day=0):
        super().__init__(core, assets)
        self.month = month
        self.day = day
        self.daynum0 = piadate(month, day)
        # working copies (this+0x54 jobTime, this+0x70 job in the original)
        self.jobtime = [0] * self.DAYS
        self.job = [0] * self.DAYS
        self.locked = [False] * self.DAYS
        self.edited = [False] * self.DAYS
        for i in range(self.DAYS):
            dn = self.daynum0 + i
            base = sched_base(dn)
            self.jobtime[i] = self.state.ints_at(base + 1)
            self.job[i] = self.state.ints_at(base + 2)
            row = piadate_row(dn)
            # classification & 0x1e nonzero => locked (event days 6 etc.)
            self.locked[i] = (row[3] & 0x1e) != 0
        self.cursor = self._first_editable()
        self.col = 0   # 0=jobTime (shift), 1=job

    def _first_editable(self):
        for i in range(self.DAYS):
            if not self.locked[i]:
                return i
        return 0

    def _move_cursor(self, delta):
        c = self.cursor
        for _ in range(self.DAYS):
            c = (c + delta) % self.DAYS
            if not self.locked[c]:
                self.cursor = c
                return

    def _toggle_shift(self):
        i = self.cursor
        self.jobtime[i] = 2 if self.jobtime[i] != 2 else 1
        self.edited[i] = True

    def _cycle_job(self, delta):
        i = self.cursor
        jobs = sorted(JOB_NAMES)
        cur = self.job[i] if self.job[i] in jobs else jobs[0]
        p = jobs.index(cur)
        self.job[i] = jobs[(p + delta) % len(jobs)]
        self.edited[i] = True

    def handle_key(self, vk):
        from .presentation import (VK_UP, VK_DOWN, VK_LEFT, VK_RIGHT,
                                   VK_RETURN, VK_SPACE, VK_ESCAPE)
        if vk == VK_UP:
            self._move_cursor(-1)
        elif vk == VK_DOWN:
            self._move_cursor(1)
        elif vk == VK_LEFT:
            self._cycle_job(-1)
        elif vk == VK_RIGHT:
            self._cycle_job(1)
        elif vk == VK_SPACE:
            self._toggle_shift()
        elif vk == VK_RETURN:
            # confirm: write all seven slots exactly as the native writeback
            for i in range(self.DAYS):
                dn = self.daynum0 + i
                base = sched_base(dn)
                if self.locked[i]:
                    continue
                self.state.set_ints(base + 0, 0 if not self.edited[i] else 0)
                self.state.set_ints(base + 1, self.jobtime[i])
                self.state.set_ints(base + 2, self.job[i])
            self.result = 'confirm'
            self.done = True
        elif vk == VK_ESCAPE:
            self.result = 'cancel'
            self.done = True

    def handle_pointer(self, x, y, button, down):
        if not down or button != 1:
            return
        # hit-test day rows: rows at y=60+i*40; columns: shift x 200-280,
        # job x 290-470; confirm button bottom right, cancel bottom left
        if 460 <= y <= 480:
            if x >= 400:
                self.handle_key(0x0D)  # VK_RETURN confirm
            else:
                self.handle_key(0x1B)  # VK_ESCAPE cancel
            return
        i = (y - 60) // 40
        if 0 <= i < self.DAYS and not self.locked[i]:
            self.cursor = i
            if 200 <= x < 290:
                self._toggle_shift()
            elif 290 <= x < 480:
                self._cycle_job(1)

    def render(self, fr):
        px = fr.px
        # structural equivalent of the frsc grid: header + 7 day rows.
        # use the decoded frsc chips where they exist for job/shift art.
        _draw_text(fr, 'スケジュール', 30, 18, size=22, fill=(255, 220, 120))
        _draw_text(fr, '%d月%d日の週' % (self.month, self.day), 300, 20, size=18,
                   fill=(255, 255, 255))
        weeknames = '日月火水木金土'
        for i in range(self.DAYS):
            dn = self.daynum0 + i
            row = piadate_row(dn)
            y = 60 + i * 40
            hot = i == self.cursor
            locked = self.locked[i]
            bg = (80, 50, 50) if locked else ((50, 90, 170) if hot else (30, 50, 100))
            px[y:y + 36, 30:610, :3] = bg
            wd = weeknames[row[2] % 7] if 0 <= row[2] < 7 else '?'
            wdcol = (255, 120, 120) if row[2] == 0 else ((120, 160, 255) if row[2] == 6 else (255, 255, 255))
            _draw_text(fr, '%d日(%s)' % (row[1], wd), 40, y + 8, size=17, fill=wdcol)
            if locked:
                _draw_text(fr, 'イベント', 300, y + 8, size=17, fill=(255, 160, 80))
                continue
            shift = '午後' if self.jobtime[i] == 2 else '午前'
            _draw_text(fr, shift, 210, y + 8, size=17,
                       fill=(255, 255, 160) if hot else (220, 220, 220))
            jn = JOB_NAMES.get(self.job[i], str(self.job[i]))
            _draw_text(fr, jn, 300, y + 8, size=17,
                       fill=(160, 255, 160) if hot else (220, 220, 220))
            if self.edited[i]:
                _draw_text(fr, '*', 480, y + 8, size=17, fill=(255, 200, 80))
        # confirm/cancel affordances
        px[460:480, 400:610, :3] = (40, 110, 60)
        _draw_text(fr, '決定 (Enter)', 430, 462, size=16, fill=(255, 255, 255))
        px[460:480, 30:220, :3] = (110, 50, 40)
        _draw_text(fr, 'やめる (Esc)', 60, 462, size=16, fill=(255, 255, 255))


class ScheduleLookScreen(ScheduleScreen):
    """scheduleLook semantics: the read-only weekly viewer (the original runs
    the same editor object with input disabled — scheduleLook's callee chain
    shows the same create path with a -1/-1 view flag).  No editing; any
    advance input exits."""

    def handle_key(self, vk):
        from .presentation import VK_RETURN, VK_SPACE, VK_ESCAPE
        if vk in (VK_RETURN, VK_SPACE, VK_ESCAPE):
            self.result = 'cancel'
            self.done = True

    def handle_pointer(self, x, y, button, down):
        if down:
            self.result = 'cancel'
            self.done = True


# ---------------------------------------------------------------------------
# save / load
# ---------------------------------------------------------------------------

class SaveHost:
    """Serialization host — owns where saves live.  The pia3 save format
    serializes the int/str arrays plus scene/dll names and sound state
    (PiaSaveFileManager evidence); the reimplementation writes an honest
    piaradish-native format: JSON header + the full state arrays.  Never
    writes beside game data — saves live in a user-provided directory."""

    def __init__(self, save_dir):
        self.dir = save_dir

    def _path(self, slot):
        return os.path.join(self.dir, 'piaradish-save%02d.json' % slot)

    def slots(self):
        out = []
        for i in range(20):
            p = self._path(i)
            out.append((i, os.path.exists(p)))
        return out

    def save(self, slot, state, meta):
        import json
        os.makedirs(self.dir, exist_ok=True)
        data = {
            'format': 'piaradish-save-1',
            'meta': meta,
            'ints': state.ints,
            'strs': state.strs,
            'next_scene': state.next_scene,
            'next_dll': state.next_dll,
        }
        with open(self._path(slot), 'w', encoding='utf-8') as f:
            json.dump(data, f)

    def load(self, slot, state):
        import json
        with open(self._path(slot), encoding='utf-8') as f:
            data = json.load(f)
        state.ints[:] = data['ints']
        state.strs[:] = data['strs']
        state.next_scene = data.get('next_scene')
        state.next_dll = data.get('next_dll')
        return data.get('meta', {})


class SaveLoadScreen(Screen):
    """The save/load slot grid (PiaLoadSave semantics): 20 slots in two
    columns of ten per the frls art family, showing per-slot date/time and
    heroine thumbnail in the original.  Structural implementation: slot list
    with save-date metadata; confirm writes/reads through the SaveHost."""

    def __init__(self, core, assets=None, mode='save', host=None):
        super().__init__(core, assets)
        self.mode = mode
        self.host = host or SaveHost(os.path.join(os.path.expanduser('~'), '.piaradish-saves'))
        slots = self.host.slots()
        items = []
        for i, exists in slots:
            if mode == 'load' and not exists:
                items.append({'id': i, 'label': 'slot %02d (empty)' % i, 'enabled': False})
            else:
                items.append({'id': i, 'label': 'slot %02d' % i, 'enabled': True})
        items.append({'id': -1, 'label': 'もどる', 'enabled': True})
        self.menu = MenuModel(items, x=120, y=40)
        self.menu.layout_heights(self.assets)

    def _decide(self, it):
        if it['id'] < 0:
            self.result = 'cancel'
            self.done = True
            return
        meta = {
            'month': self.state.ints[IDX_MONTH], 'day': self.state.ints[IDX_DAY],
            'hour': self.state.ints[IDX_HOUR], 'minute': self.state.ints[IDX_MINUTE],
        }
        if self.mode == 'save':
            self.host.save(it['id'], self.state, meta)
        else:
            try:
                self.host.load(it['id'], self.state)
            except (OSError, ValueError):
                self.result = 'cancel'
                self.done = True
                return
        self.result = it['id']
        self.done = True

    def handle_key(self, vk):
        from .presentation import VK_UP, VK_DOWN, VK_RETURN, VK_SPACE, VK_ESCAPE
        if vk == VK_UP:
            self.menu.move(-1)
        elif vk == VK_DOWN:
            self.menu.move(1)
        elif vk in (VK_RETURN, VK_SPACE):
            self._decide(self.menu.items[self.menu.cursor])
        elif vk == VK_ESCAPE:
            self.result = 'cancel'
            self.done = True

    def handle_pointer(self, x, y, button, down):
        if not down or button != 1:
            return
        i = self.menu.hit(x, y)
        if i is not None:
            self._decide(self.menu.items[i])

    def render(self, fr):
        px = fr.px
        x0, y0, w0, h0 = 80, 20, 480, 440
        panel = px[y0:y0 + h0, x0:x0 + w0].astype(np.uint32)
        panel[:, :, :3] = panel[:, :, :3] * 30 // 100
        px[y0:y0 + h0, x0:x0 + w0, :3] = panel[:, :, :3].astype(np.uint8)
        _draw_text(fr, 'セーブ' if self.mode == 'save' else 'ロード',
                   x0 + 16, y0 + 6, size=20, fill=(255, 220, 120))
        y = self.menu.y
        for i, it in enumerate(self.menu.items):
            hot = i == self.menu.cursor
            en = it.get('enabled', True)
            x, w, h = self.menu.x, 300, 20
            col = (60, 110, 200) if hot else (30, 60, 130)
            if not en:
                col = (60, 60, 60)
            px[y:y + h, x:x + w, :3] = col
            _draw_text(fr, it['label'], x + 8, y + 1, size=14,
                       fill=(255, 255, 255) if en else (140, 140, 140))
            y += h + 2


# ---------------------------------------------------------------------------
# config
# ---------------------------------------------------------------------------

CONFIG_ITEMS = [
    ('music_volume', '音楽音量', 0, 100, 80),
    ('voice_volume', '音声音量', 0, 100, 80),
    ('se_volume', '効果音音量', 0, 100, 80),
    ('message_speed', 'メッセージ速度', 0, 100, 50),
    ('window_alpha', 'ウィンドウ透明度', 0, 100, 70),
]


class ConfigScreen(Screen):
    """Config (PiaConfig3 semantics): volume/speed sliders.  The original
    persists into pia3.system.dat; the reimplementation stores into a
    host-owned config dict on the core (core.config) — persistence is a
    host-layer concern, documented seam."""

    def __init__(self, core, assets=None):
        super().__init__(core, assets)
        # NOTE: EngineCore.__getattr__ sinks unknown attribute reads, so
        # hasattr() always reports True — the config dict must live in the
        # instance __dict__ to shadow the sink.
        if 'config' not in core.__dict__:
            core.__dict__['config'] = {k: dflt for k, _l, _a, _b, dflt in CONFIG_ITEMS}
        items = [{'id': k, 'label': l, 'enabled': True} for k, l, _a, _b, _d in CONFIG_ITEMS]
        items.append({'id': 'back', 'label': 'もどる', 'enabled': True})
        self.menu = MenuModel(items, x=140, y=100)
        self.menu.layout_heights(self.assets)

    def _adjust(self, delta):
        it = self.menu.items[self.menu.cursor]
        if it['id'] == 'back':
            return
        spec = next(s for s in CONFIG_ITEMS if s[0] == it['id'])
        lo, hi = spec[2], spec[3]
        self.core.config[it['id']] = max(lo, min(hi, self.core.config.get(it['id'], spec[4]) + delta))

    def handle_key(self, vk):
        from .presentation import VK_UP, VK_DOWN, VK_LEFT, VK_RIGHT, VK_RETURN, VK_SPACE, VK_ESCAPE
        if vk == VK_UP:
            self.menu.move(-1)
        elif vk == VK_DOWN:
            self.menu.move(1)
        elif vk == VK_LEFT:
            self._adjust(-5)
        elif vk == VK_RIGHT:
            self._adjust(5)
        elif vk in (VK_RETURN, VK_SPACE):
            if self.menu.items[self.menu.cursor]['id'] == 'back':
                self.result = 'cancel'
                self.done = True
        elif vk == VK_ESCAPE:
            self.result = 'cancel'
            self.done = True

    def handle_pointer(self, x, y, button, down):
        if not down or button != 1:
            return
        i = self.menu.hit(x, y)
        if i is not None:
            if self.menu.items[i]['id'] == 'back':
                self.result = 'cancel'
                self.done = True
            else:
                self.menu.cursor = i
                self._adjust(5)

    def render(self, fr):
        px = fr.px
        x0, y0, w0, h0 = 100, 60, 440, 340
        panel = px[y0:y0 + h0, x0:x0 + w0].astype(np.uint32)
        panel[:, :, :3] = panel[:, :, :3] * 30 // 100
        px[y0:y0 + h0, x0:x0 + w0, :3] = panel[:, :, :3].astype(np.uint8)
        _draw_text(fr, 'コンフィグ', x0 + 16, y0 + 8, size=20, fill=(255, 220, 120))
        y = self.menu.y
        for i, it in enumerate(self.menu.items):
            hot = i == self.menu.cursor
            x = self.menu.x
            _draw_text(fr, it['label'], x, y, size=16,
                       fill=(255, 255, 160) if hot else (230, 230, 230))
            if it['id'] != 'back':
                v = self.core.config.get(it['id'], 0)
                bx = x + 200
                px[y + 4:y + 14, bx:bx + 200, :3] = (50, 50, 60)
                bw = int(v * 200 / 100)
                px[y + 4:y + 14, bx:bx + bw, :3] = (240, 170, 60)
                _draw_text(fr, str(v), bx + 210, y, size=15, fill=(255, 255, 255))
            y += 44


# ---------------------------------------------------------------------------
# uniform select
# ---------------------------------------------------------------------------

class UniformSelectScreen(Screen):
    """Uniform selection (PiaUniformSelect4 semantics): the opening-time
    choice of the restaurant uniform, written to ints[0x2d] (IDX_UNIFORM).
    The original cycles bust-up previews per candidate; structural list with
    the frus plate art.  Candidates evidenced in frus0002-0022 plates."""

    CANDIDATES = [
        (1, '制服タイプA'),
        (2, '制服タイプB'),
        (3, '制服タイプC'),
        (4, '制服タイプD'),
    ]

    def __init__(self, core, assets=None):
        super().__init__(core, assets)
        items = [{'id': v, 'label': l, 'enabled': True} for v, l in self.CANDIDATES]
        self.menu = MenuModel(items, x=80, y=120)
        self.menu.layout_heights(self.assets)

    def _decide(self, i):
        v = self.menu.items[i]['id']
        self.state.set_ints(IDX_UNIFORM, v)
        self.result = v
        self.done = True

    def handle_key(self, vk):
        from .presentation import VK_UP, VK_DOWN, VK_RETURN, VK_SPACE, VK_ESCAPE
        if vk == VK_UP:
            self.menu.move(-1)
        elif vk == VK_DOWN:
            self.menu.move(1)
        elif vk in (VK_RETURN, VK_SPACE):
            self._decide(self.menu.cursor)
        elif vk == VK_ESCAPE:
            # the original requires a choice at boot; cancel re-picks first
            self._decide(0)

    def handle_pointer(self, x, y, button, down):
        if not down or button != 1:
            return
        i = self.menu.hit(x, y)
        if i is not None:
            self._decide(i)

    def render(self, fr):
        _draw_text(fr, '制服を選んでください', 80, 70, size=22, fill=(255, 220, 120))
        y = self.menu.y
        for i, it in enumerate(self.menu.items):
            hot = i == self.menu.cursor
            x, w, h = self.menu.x, 260, 40
            fr.px[y:y + h, x:x + w, :3] = (60, 110, 200) if hot else (30, 60, 130)
            _draw_text(fr, it['label'], x + 12, y + 9, size=18, fill=(255, 255, 255))
            y += h + 8


# ---------------------------------------------------------------------------
# text rendering helper (shares the ADV layer's font loading discipline)
# ---------------------------------------------------------------------------

def _draw_text(fr, text, x, y, size=18, fill=(255, 255, 255)):
    try:
        from PIL import Image, ImageDraw
        from .render import _load_font
        font = _load_font(size)
        if font is None:
            return
        im = Image.fromarray(fr.px[:, :, :3], 'RGB')
        dr = ImageDraw.Draw(im)
        dr.text((x, y), text, font=font, fill=fill, stroke_width=1,
                stroke_fill=(0, 0, 40))
        fr.px[:, :, :3] = np.asarray(im)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# screen host: bridges engine-core calls to interactive screens
# ---------------------------------------------------------------------------

class ScreenHost:
    """The contract bridge.  The engine core's screen-entry methods
    (roomMenu/schedule/scheduleLook) remain steering-answer-driven for
    headless execution; when a ScreenHost is installed, interactive runs
    create the screen object, the host loop drives it with live input, and
    the screen's contract result feeds back into the exact slots the
    headless policy scripts.  Backend-agnostic: consumes only EngineCore."""

    def __init__(self, core, assets=None, save_host=None):
        self.core = core
        self.assets = assets
        self.save_host = save_host
        self.active = None

    def enter_room_menu(self, infoptr=None):
        self.active = RoomMenuScreen(self.core, self.assets, infoptr)
        return self.active

    def enter_schedule(self, month, day):
        self.active = ScheduleScreen(self.core, self.assets, month, day)
        return self.active

    def enter_schedule_look(self, month, day):
        self.active = ScheduleLookScreen(self.core, self.assets, month, day)
        return self.active

    def enter_uniform_select(self):
        self.active = UniformSelectScreen(self.core, self.assets)
        return self.active

    def enter_saveload(self, mode):
        scr = SaveLoadScreen(self.core, self.assets, mode=mode, host=self.save_host)
        self.active = scr
        return scr

"""ADV presentation layer for the pia-radish unified engine.

Backend-agnostic by design (docs/pia-carrot-engine-plan.md section 0):
the layer consumes the *core emission surface* - the engine-call trace the
scenedll/mesvm backends produce - never backend internals.  Two consumers:

* the validation harness (headless rendering to PIL frames for evidence)
* an interactive player (pygame/SDL-class) - same surface, live display.

Layer shape, per the coordinator's feature-parity-by-design directive:

* ``TextResolver`` - the translation-pack seam.  All text presented passes
  through it; a future pack installs keyed substitutions without touching
  backend or presentation logic (the leaflegacy overlay pattern).
* ``InputEvent`` - VK-native input events.  The core consumes Windows VK
  codes (VK_RETURN/VK_SPACE/VK_CONTROL/VK_LBUTTON-shaped semantics), NOT
  pygame key constants, so the future gamepad layer (which translates pad
  buttons to VKs, the nyanroid finding) plugs in for free.
* Pointer input is an abstract position+button event; touch maps trivially.
* Skip/backlog: the original's hitret/read-flag semantics are preserved in
  the core; this layer adds the suite affordances (ctrl-skip fast-forward,
  backlog ring) documented as suite-side, marked original-vs-suite honestly.

Rendering notes, from reference captures (evidence reference-boot-0001 +
the adv2 sequence): 640x480 fixed; backgrounds full-screen; bust-up sprites
bottom-anchored at horizontal slots; the text window occupies the bottom
~100px with a semi-transparent decorated frame; name plate top-left of the
text window; message text renders with a typewriter reveal in the original
(validation scaffolding may render complete lines - documented deviation).
"""
from __future__ import annotations

import os

# VK codes (Windows) - input is shaped in these terms engine-wide so the
# gamepad layer is a pure VK producer.  Values are the real Win32 VKs.
VK_RETURN = 0x0D
VK_SPACE = 0x20
VK_CONTROL = 0x11
VK_ESCAPE = 0x1B
VK_UP = 0x26
VK_DOWN = 0x28
VK_LEFT = 0x25
VK_RIGHT = 0x27
VK_LBUTTON = 0x01
VK_RBUTTON = 0x02
VK_F1 = 0x70
VK_F5 = 0x74

# logical actions the presentation layer understands
ACT_ADVANCE = 'advance'
ACT_CANCEL = 'cancel'
ACT_SKIP_HOLD = 'skip-hold'
ACT_BACKLOG = 'backlog'
ACT_CHOICE_UP = 'choice-up'
ACT_CHOICE_DOWN = 'choice-down'
ACT_QUICKSAVE = 'quicksave'
ACT_QUICKLOAD = 'quickload'

DEFAULT_KEYMAP = {
    VK_RETURN: ACT_ADVANCE,
    VK_SPACE: ACT_ADVANCE,
    VK_CONTROL: ACT_SKIP_HOLD,
    VK_ESCAPE: ACT_CANCEL,
    VK_UP: ACT_CHOICE_UP,
    VK_DOWN: ACT_CHOICE_DOWN,
    VK_F1: ACT_BACKLOG,
    VK_F5: 'readskip-toggle',
}


class InputEvent:
    """VK-native input.  kind: 'key' (vk, down) or 'pointer' (x, y, button, down).
    Pointer positions are in game-logical 640x480 coordinates."""

    def __init__(self, kind, vk=None, x=None, y=None, button=None, down=True):
        self.kind = kind
        self.vk = vk
        self.x = x
        self.y = y
        self.button = button
        self.down = down

    def action(self, keymap=None):
        if self.kind != 'key' or not self.down:
            return None
        return (keymap or DEFAULT_KEYMAP).get(self.vk)


class TextResolver:
    """The translation-pack seam (feature-parity directive item 1).

    Every string the presentation layer shows is resolved through here.
    Keys are emission locators the runtime computes at emission time
    (``mes:<script>:off<hex>-t`` display lines, ``pia3:<scene>:p<hex>``
    message calls — see piaradish.pack for the pack format); a pack is a
    plain mapping key -> substitution text; the resolver chain is:
    pack override -> original.  No backend logic ever touches the
    presentation decision - the backend tags the emission with its key,
    the presentation layer owns resolution entirely.

    Rendering policy, per the pia1/pia2 translator briefs:

    * ``{name}`` is the runtime protagonist-name interpolation token
      (pia2).  The resolver substitutes the configured player name at
      display time — pack text keeps the token verbatim.
    * PUA glyphs (U+E000-U+F8FF) are game-font ornaments.  Default policy
      keeps them verbatim (the bundled-font rendering decision); a pack
      may declare a ``pua_map`` substituting ASCII-equivalents.
    """

    def __init__(self, overrides=None, player_name='Player', pua_map=None):
        self.overrides = dict(overrides or {})
        self.player_name = player_name
        self.pua_map = dict(pua_map or {})

    def install_pack(self, rows):
        """rows: mapping of emission-key -> display text."""
        self.overrides.update(rows)

    def resolve(self, key, original):
        if key is not None and key in self.overrides:
            return self.overrides[key]
        return original

    def render_text(self, text):
        """Apply the pack rendering policy to substituted display text:
        {name} interpolation and the PUA glyph policy.  Applied AFTER
        resolution so both original and substituted text get the same
        treatment ({name} can legally appear in an untranslated row when
        the pack is partial)."""
        if '{name}' in text:
            text = text.replace('{name}', self.player_name)
        if self.pua_map:
            for glyph, repl in self.pua_map.items():
                if glyph in text:
                    text = text.replace(glyph, repl)
        return text

    def present(self, key, original):
        """The full display pipeline: resolve then render."""
        return self.render_text(self.resolve(key, original))

    # player-name substitution: the script uses fullwidth markers
    def substitute_names(self, text, family, given):
        return text.replace('\uff0a\uff11\uff0a', family).replace('\uff0a\uff12\uff0a', given)


# ---------------------------------------------------------------------------
# Scene visual state: the compositor's model of what is on screen.
# ---------------------------------------------------------------------------

class LayerState:
    """One visual layer.  The pia3 compositor model, evidenced by reference
    captures and the resident.dll structure (8 bustup slots at object+0x80,
    background layer, event CG layer):

    * background - full-screen 640x480 image (or BLACK/WHITE solids)
    * event - event CG, replaces background visually when set (e001...)
    * bustups - list of (slot, image-name, x-offset) sprites
    """

    def __init__(self):
        self.background = None      # asset name or 'BLACK'/'WHITE'
        self.event = None
        self.bustups = {}           # slot -> (name, expression-variant)
        self.effect_name = None     # pfXX overlay while a graphicDraw w/ name is active
        self.cleared = False

    def copy(self):
        s = LayerState()
        s.background = self.background
        s.event = self.event
        s.bustups = dict(self.bustups)
        s.effect_name = self.effect_name
        return s


# Transition effect semantics, corpus-mapped (census evidence):
# numbers < 0x100 index the resident effect table (0x4b554, 128 entries);
# numbers >= 0x100 are the extended family used overwhelmingly by the game.
# What each does visually is validated against reference captures; where a
# number is not yet frame-validated the entry says so honestly.
EFFECT_TABLE = {
    # 1: simple crossfade (validated: adv2 f004->f005 dissolve shape)
    1: {'name': 'crossfade', 'validated': True},
    # 9: fast crossfade / cut-through used at scene boundaries
    9: {'name': 'crossfade-fast', 'validated': False},
    # 69: mask-wipe using dat/effect/mask01+mask02 grayscale masks
    69: {'name': 'mask-wipe', 'validated': False},
    # 261: horizontal blinds (validated: adv2 f012 mid-transition capture)
    261: {'name': 'blinds-horizontal', 'validated': True},
    # 267: dissolve-with-overlay-image (args carry a pfXX mask/effect image)
    267: {'name': 'image-masked-dissolve', 'validated': False},
    # 271: fade-through-black (evidenced by BLACK background adjacency in traces)
    271: {'name': 'fade-black', 'validated': False},
    # the remaining census numbers - rare, mga or system scenes
    259: {'name': 'unknown-259', 'validated': False},
    270: {'name': 'unknown-270', 'validated': False},
    275: {'name': 'unknown-275', 'validated': False},
    280: {'name': 'unknown-280', 'validated': False},
    281: {'name': 'unknown-281', 'validated': False},
    286: {'name': 'unknown-286', 'validated': False},
    289: {'name': 'unknown-289', 'validated': False},
    290: {'name': 'unknown-290', 'validated': False},
}


def effect_info(num):
    return EFFECT_TABLE.get(num, {'name': 'unknown-%d' % num, 'validated': False})

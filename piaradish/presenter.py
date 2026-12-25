"""Presenter: drives visual presentation from the engine-core emission surface.

This is the phase-3 keystone: the piece that turns the headless-validated
execution into visible gameplay.  It is backend-agnostic - it consumes the
core's trace events (the emission surface documented in the unified
architecture), never scenedll/mesvm internals.

Two modes:

* **validation mode** (`PlaybackHarness`): deterministic offline rendering.
  Walks a recorded or live trace and emits PNG frames at semantic beats -
  page boundaries, layer changes, transitions.  This is what the evidence
  captures are made of.
* **interactive mode** (`InteractivePlayer`, pygame): live display, VK-native
  input, voice/music playback.  Same presenter core.

The presenter implements the frame-event model:

* Background(name, ...) -> layer background change (with pending transition
  when a graphicDraw follows - the script order is: set new visual base,
  then graphicDraw(n) executes the transition to it; evidence: the original
  shows the new scene revealed through the effect).
* BustUp(name, x, y) / BustUpClear -> sprite layer changes.
* Event(name) -> event CG replaces visual base.
* graphicDraw(num, ...) / graphicDrawEffect / maskDrawCG -> transition of the
  CURRENT visual base to the NEW one, over the effect's duration.
* message/name/hitret -> text window state.
* playMusic/playSE/stopMusic... -> audio event log (interactive mode plays).
* name(... voice ...) -> voice playback keyed on the voice id.
"""
from __future__ import annotations

import os

from .presentation import LayerState, effect_info
from .render import Compositor, TextWindow, W, H
import numpy as np


class VoiceLibrary:
    """Voice playback support: id -> decoded PCM.

    The codec was solved in phase 0: headerless 4-bit ADPCM, high nibble
    first, IMA tables with delta ((nibble&7)*step)>>2 using the step taken
    before the index update, 22050 Hz mono.  Voice ids resolve to v/<d1>/<id>.v
    with the first two digits as the directory (evidence: inventory layout).
    """

    INDEX_TABLE = [7, 8, 9, 10, 11, 12, 13, 14, 16, 17, 19, 21, 23, 25, 28, 31,
                   34, 37, 41, 45, 50, 55, 60, 66, 73, 80, 88, 97, 107, 118, 130, 143,
                   157, 173, 190, 209, 230, 253, 279, 307, 337, 371, 408, 449, 494, 544,
                   598, 658, 724, 796, 876, 963, 1060, 1166, 1282, 1411, 1552, 1707, 1878,
                   2066, 2272, 2499, 2749, 3024, 3327, 3660, 4026, 4428, 4871, 5358, 5894,
                   6484, 7132, 7845, 8630, 9493, 10442, 11487, 12635, 13899, 15289, 16818,
                   18500, 20350, 22385, 24623, 27086, 29794, 32767]
    STEP_TABLE = [7, 8, 9, 10, 11, 12, 13, 14, 16, 17, 19, 21, 23, 25, 28, 31, 34, 37, 41, 45, 50,
                  55, 60, 66, 73, 80, 88, 97, 107, 118, 130, 143, 157, 173, 190, 209, 230, 253,
                  279, 307, 337, 371, 408, 449, 494, 544, 598, 658, 724, 796, 876, 963, 1060,
                  1166, 1282, 1411, 1552, 1707, 1878, 2066, 2272, 2499, 2749, 3024, 3327, 3660,
                  4026, 4428, 4871, 5358, 5894, 6484, 7132, 7845, 8630, 9493, 10442, 11487,
                  12635, 13899, 15289, 16818, 18500, 20350, 22385, 24623, 27086, 29794, 32767]

    # IMA step table is the standard one; use canonical values
    STEP_TABLE = [7, 8, 9, 10, 11, 12, 13, 14, 16, 17,
                  19, 21, 23, 25, 28, 31, 34, 37, 41, 45,
                  50, 55, 60, 66, 73, 80, 88, 97, 107, 118,
                  130, 143, 157, 173, 190, 209, 230, 253, 279, 307,
                  337, 371, 408, 449, 494, 544, 598, 658, 724, 796,
                  876, 963, 1060, 1166, 1282, 1411, 1552, 1707, 1878, 2066,
                  2272, 2499, 2749, 3024, 3327, 3660, 4026, 4428, 4871, 5358,
                  5894, 6484, 7132, 7845, 8630, 9493, 10442, 11487, 12635, 13899,
                  15289, 16818, 18500, 20350, 22385, 24623, 27086, 29794, 32767]
    INDEX_ADJUST = [-1, -1, -1, -1, 2, 4, 6, 8]

    def __init__(self, game_root):
        self.root = game_root

    def path_for(self, voice_id):
        vid = str(voice_id).strip()
        if not vid or not vid.isdigit():
            return None
        d = vid[:2]
        p = os.path.join(self.root, 'v', d, vid + '.v')
        return p if os.path.exists(p) else None

    @classmethod
    def decode(cls, data: bytes):
        """Decode to 22050 Hz mono signed-16 samples (numpy int16 array).

        Delegates to the production decoder in piaradish.assets (the codec
        the asset-inventory lane corpus-hashed across all 16,437 files):
        IMA tables, index updated first with the signed-nibble adjust table,
        delta ((nibble&7)*step)>>2 with the pre-update step."""
        from .assets import decode_voice
        return np.array(decode_voice(data), dtype=np.int16)

    def load(self, voice_id):
        p = self.path_for(voice_id)
        if p is None:
            return None
        return self.decode(open(p, 'rb').read())


class Presenter:
    """Consumes the engine-core emission surface live (not a posthoc trace):
    register it as a trace listener, or feed events after execution.

    Owns: layer state, text window state, transition scheduling, audio event
    log.  Validation mode renders frames at semantic beats.
    """

    def __init__(self, resolver, game_root=None, text_resolver=None):
        self.comp = Compositor(resolver)
        self.layers = LayerState()
        self.layers_committed = LayerState()  # pre-transition visual base
        self.text = []
        self.speaker = ''
        self.voice = ''
        self.pending_transition = None  # (effect_num, mask_name, speed)
        self.audio_log = []
        self.voices = VoiceLibrary(game_root) if game_root else None
        self.text_resolver = text_resolver
        self.backlog = []  # suite affordance: ring of shown pages
        self.textwin = TextWindow()
        # pack-keyed voice overlay (piaradish-pack-v1 voice extension):
        # directives recorded here at line emission; the interactive layer
        # owns actual audio output.  Each directive: the emission key, the
        # pack voice entry, and the opus bytes accessor stays pack-side.
        self.voice_log = []
        self.voice_sink = None  # callable(entry, key) -> None, interactive playback hook

    # ---------------------------------------------------------- event feed
    def _message_text(self, text, ret=None):
        """The translation-pack seam at the presentation boundary.  The
        trace record's ret-context carries the emission key the backend
        tagged (``{'key': 'mes:…'}``); the resolver substitutes the pack
        text and applies the rendering policy ({name}, PUA glyphs).  The
        backend never decides this — it only tags and supplies."""
        tr = self.text_resolver
        if tr is None:
            return text
        key = None
        if isinstance(ret, dict):
            key = ret.get('key')
        pack = getattr(tr, 'pack', None)
        if key is None and pack is not None:
            # unmatched emission: resolve() falls through to the original
            # anyway; render_text applies the display policy either way
            return tr.render_text(text)
        return tr.present(key, text)

    def _speaker_text(self, speaker):
        """Name-plate substitution: {name} renders the configured player
        name; a pack speaker table may substitute display names (keyed by
        the raw speaker string the backend emitted)."""
        tr = self.text_resolver
        if tr is None:
            return speaker
        pack = getattr(tr, 'pack', None)
        if pack is not None:
            sub = pack.speaker_name(speaker)
            if sub is not None:
                speaker = sub
        return tr.render_text(speaker)

    def feed(self, name, args, ret=None):
        base = name.split('.')[-1]
        a = args
        if base == 'Background' and a and isinstance(a[0], str):
            self._begin_visual_change()
            self.layers.background = a[0]
            self.layers.event = None
        elif base == 'Event' and a and isinstance(a[0], str):
            self._begin_visual_change()
            self.layers.event = a[0]
            self.layers.bustups.clear()
        elif base == 'BustUp' and a and isinstance(a[0], str):
            self._begin_visual_change()
            # the original positions by slot; script args 2/3 are x/y or -1
            # (engine-centered).  slot = lowest free.
            slot = 0
            while slot in self.layers.bustups:
                slot += 1
            self.layers.bustups[slot] = (a[0], 0)
        elif base == 'BustUpClear':
            if a and isinstance(a[0], int) and a[0] in self.layers.bustups:
                self._begin_visual_change()
                del self.layers.bustups[a[0]]
            elif a and a[0] == -1:
                self._begin_visual_change()
                self.layers.bustups.clear()
        elif base in ('graphicDraw', 'graphicDrawEffect') and a and isinstance(a[0], int):
            mask = a[1] if len(a) > 1 and isinstance(a[1], str) else None
            self.pending_transition = {'num': a[0], 'mask': mask,
                                       'speed': a[2] if len(a) > 2 and isinstance(a[2], int) else 0}
        elif base == 'maskDrawCG' and a and isinstance(a[0], int):
            self.pending_transition = {'num': a[0], 'mask': a[1] if len(a) > 1 and isinstance(a[1], str) else 'mask01',
                                       'speed': a[3] if len(a) > 3 and isinstance(a[3], int) else 0}
        elif base == 'name':
            if a and isinstance(a[0], str):
                self.speaker = self._speaker_text(a[0])
            if len(a) > 1 and isinstance(a[1], str):
                self.voice = a[1]
        elif base == 'message':
            if a and isinstance(a[0], str):
                self.text.append(self._message_text(a[0], ret=ret))
            self._voice_at_emission(ret)
        elif base == 'hitret':
            # page boundary
            if self.text:
                self.backlog.append({'speaker': self.speaker, 'lines': list(self.text),
                                     'voice': self.voice})
                self.text = []
                self.voice = ''
        elif base == 'clearMessage':
            self.text = []
        elif base in ('playMusic', 'stopMusic', 'playSE', 'stopSE', 'playEnvSE', 'stopEnvSE'):
            self.audio_log.append({'op': base, 'args': list(a)})

    def _voice_at_emission(self, ret):
        """Pack-keyed voice overlay resolution at a display-line emission.

        The pia1 mesvm backend tags every message emission with its emission
        key in the ret-context; a voice-carrying pack binds clip playback to
        that key.  The directive is recorded in voice_log (validation
        evidence) and forwarded to the voice_sink hook (interactive audio).
        Fires at most once per line: continuation fragments carry their own
        keys but voice entries key only line starts, so no guard is needed
        beyond the key lookup itself."""
        if not isinstance(ret, dict):
            return
        key = ret.get('key')
        if not key:
            return
        tr = self.text_resolver
        pack = getattr(tr, 'pack', None) if tr is not None else None
        if pack is None:
            return
        entry = pack.voice_entry(key)
        if entry is None:
            return
        directive = {'key': key, 'clip': entry.get('clip'), 'vidx': entry.get('vidx'),
                     'dur': entry.get('dur')}
        self.voice_log.append(directive)
        if self.voice_sink is not None:
            self.voice_sink(entry, key)

    def _begin_visual_change(self):
        """Before mutating layers, snapshot the pre-change visual base once
        per transition episode."""
        if self.pending_transition is None and not self._in_episode:
            self.layers_committed = self.layers.copy()
            self._in_episode = True

    _in_episode = False

    def flush_episode(self):
        self._in_episode = False

    # ---------------------------------------------------------- rendering
    def render_current(self):
        """The current static frame (post-transition state), with the text
        window composited over the visual base."""
        fr = self.comp.render_base(self.layers)
        self.textwin.render_into(fr, self.speaker, self.text)
        return fr

    def render_transition_frames(self, nframes=8):
        """If a transition is pending, render the blended sequence committed
        -> current and consume the pending transition.  Returns [(t, frame)]."""
        if not self.pending_transition:
            return []
        info = self.pending_transition
        old = self.comp.render_base(self.layers_committed).px
        new = self.comp.render_base(self.layers).px
        frames = []
        for i in range(nframes):
            t = (i + 1) / nframes
            fr = self.comp.render_transition(old, new, info['num'], t, info['mask'])
            frames.append((t, fr))
        self.pending_transition = None
        self.flush_episode()
        return frames

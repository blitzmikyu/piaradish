"""Pack-keyed voice playback — the piaradish-pack-v1 voice overlay consumer.

The voice overlay (docs/translation-packs.md voice extension) binds PC-FX
opus clips to mesvm display-line emission keys.  The presenter resolves the
binding at emission time and fires a directive; this module is the
interactive-side sink: opus payload -> pygame-playable audio.

Design notes:

* pygame.mixer has no opus codec, so payloads decode through ffmpeg into a
  wav cache directory on first use.  ffmpeg is a runtime prerequisite of
  the validation player only — the engine core never shells out.
* Decoding is lazy and cached: a clip transcodes once per pack+cache-dir
  and the wav is reused across sessions.  Cache invalidation keys on the
  opus payload sha256.
* The sink is constructed with the loaded pack; bind it to a presenter via
  ``presenter.voice_sink = sink`` — the presenter calls it with
  ``(entry, key)`` at every keyed line emission.  Playback policy: a new
  directive interrupts the currently-playing voice (VN semantics: voice
  lines never overlap), matching the original PC-FX behavior where a new
  voice trigger replaces the channel content.
* Headless/validation consumers don't need this module at all: the
  presenter's ``voice_log`` is the structured evidence of what would play.
"""
from __future__ import annotations

import hashlib
import os
import subprocess
import tempfile


class PackVoiceSink:
    """Interactive voice playback sink for a voice-carrying pack."""

    def __init__(self, pack, cache_dir=None, enabled=True):
        self.pack = pack
        self.enabled = enabled
        if cache_dir is None:
            cache_dir = os.path.join(tempfile.gettempdir(), 'piaradish-voice-cache')
        self.cache_dir = cache_dir
        os.makedirs(cache_dir, exist_ok=True)
        self._channel = None
        self._last_clip = None
        self._take_active = False
        self.played = []  # audit log: (clip, key, kind) playback order

    # ---------------------------------------------------------- transcode
    def wav_for(self, clip):
        """Path of a transcoded wav for the clip's opus payload, or None."""
        blob = self.pack.voice_opus(clip)
        if not blob:
            return None
        digest = hashlib.sha256(blob).hexdigest()[:16]
        out = os.path.join(self.cache_dir, '%s-%s.wav' % (clip, digest))
        if os.path.exists(out) and os.path.getsize(out) > 44:
            return out
        r = subprocess.run([
            'ffmpeg', '-v', 'error', '-y',
            '-i', 'pipe:0', '-acodec', 'pcm_s16le', '-ar', '44100', '-ac', '1',
            out,
        ], input=blob, capture_output=True)
        if r.returncode != 0 or not os.path.exists(out):
            return None
        return out

    # ---------------------------------------------------------- sink api
    def __call__(self, entry, key):
        """Presenter voice_sink hook: play the entry's clip.

        Playback policy (piaradish-pack voice semantics):

        * per-line entries (no ``mode``): interrupt the currently-playing
          per-line voice — standard VN behavior, voice lines never overlap.
        * whole-take entries (``mode == 'take'``): the PC-FX phone-call
          semantic — the take is the entire conversation's tape.  Playback
          is fire-and-continue: text advances freely while the take streams.
          While a take is playing, per-line directives are SUPPRESSED (the
          take already carries their audio — playing them would double-voice
          the conversation); a new take directive supersedes the playing
          take (the player advanced into the next phone call — matches the
          original, where entering a new conversation restarts the tape).
          Natural completion ends playback; nothing re-fires.
        """
        clip = entry.get('clip')
        is_take = entry.get('mode') == 'take'
        # take-suppression decision is recorded in the audit log too — the
        # validation evidence needs the would-have-played directive stream.
        take_playing = (self._take_active and self._channel is not None
                        and self._channel.get_busy())
        if take_playing and not is_take:
            self.played.append((clip, key, 'suppressed-by-take'))
            return
        self.played.append((clip, key, 'take' if is_take else 'line'))
        if not self.enabled:
            return
        wav = self.wav_for(clip)
        if wav is None:
            return
        try:
            import pygame
            sound = pygame.mixer.Sound(wav)
            if self._channel is not None and self._channel.get_busy():
                self._channel.stop()
            self._channel = sound.play()
            self._last_clip = clip
            self._take_active = is_take
        except Exception:
            # audio failure must never break gameplay — validation harness
            # environment often has no audio device at all
            pass

    def stop(self):
        if self._channel is not None and self._channel.get_busy():
            self._channel.stop()
        self._take_active = False

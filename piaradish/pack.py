"""Translation overlay packs for the piaradish engine family.

The pack is the bridge between translation production (the batch/ingest
tooling in ``tools/pia_mes_translation_batch.py``, whose output is
``merged-en.jsonl`` keyed by stable extraction row ids) and runtime text
emission (the mesvm/scenedll backends, which emit text keyed by execution
locators).  The presentation layer owns resolution through
:class:`piaradish.presentation.TextResolver`; this module owns the pack
file format, the emission-key algebra, and the build machinery.

Pack format ``piaradish-pack-v1``
---------------------------------

A pack is a zip file (conventionally ``<game>-<version>.piapack``) with
three members::

    manifest.json   pack metadata + rendering policy
    lines.jsonl     display-line substitutions, one per line:
        {"key": "mes:7m28d.mes:off115-t",   emission key (see below)
         "id": "pia2:7m28d.mes:off115-t:xxxxxxxxxx",   extraction row id
         "en": "English display line",
         "frag": 0}
        frag=1 entries are continuation-fragment suppressions: the mesvm
        emits multi-op display lines as one event per text op, so the
        pack substitutes the whole English line at the line-START op and
        the empty string at every continuation op.  frag entries carry
        "en": "" and no "id".
    choices.jsonl   choice/menu caption substitutions:
        {"key": "mes:7m28d.mes:c1ab-c",
         "id":  "pia2:7m28d.mes:c1ab-c:xxxxxxxxxx",
         "slot": 3,           the vare8 string-store slot the caption writes
         "en": "English caption"}

manifest.json::

    {"format": "piaradish-pack-v1",
     "game": "pia2",
     "version": "0.1.0",
     "built": "utc iso",
     "source_rows": 16142, "translated_rows": 16142,
     "line_entries": 30000, "choice_entries": 500,
     "source_sha256": "sha256 of the merged-en.jsonl the pack was built from",
     "player_name_token": "{name}" | null,
     "pua_policy": "keep" | "map",
     "pua_map": {"U+E01E": "<3"},        only when policy is "map"
     "speakers": {"speaker-key": "Display Name"}}   optional name-plate table

Emission keys
-------------

Keys are locators the *runtime* can compute at emission time; the pack
build maps extraction rows onto them (extraction rows carry byte offsets,
so the mapping is exact):

* mesvm display lines: ``mes:<script-lowercase>:off<hexbyteoffset>-t``
  where the offset is the text op's own byte offset in the script.  A
  merged multi-op line keys at its first op; continuation ops key at
  their own offsets and the pack carries frag suppressions for them.
* mesvm choice captions: ``mes:<script-lowercase>:c<hexbyteoffset>-c``
  keyed at the 0x13 bracket op that writes the caption string variable.
* scenedll (pia3) messages: ``pia3:<scene>:p<hexpc>`` keyed at the
  message call's program counter.  (pia3 pack assembly is future work —
  the extraction rows carry the same pc as byte_offset, so the mapping
  is ready; no production corpus exists for pia3 in the current wave.)

Resolution semantics
--------------------

* A key present in the pack substitutes its English text for the emitted
  original at presentation time.  Absent keys pass the original through
  untranslated — a partial pack is a valid pack.
* ``{name}`` in substituted text is the protagonist-name interpolation
  token (pia2); the resolver replaces it with the configured player name
  at display time, never at pack build time.
* PUA glyphs (U+E000-U+F8FF) survive verbatim by default (``keep``) per
  the translator briefs — they are game-font ornaments the pack layer
  renders as-is.  ``map`` policy substitutes per ``pua_map``.
* Choice captions are not display-line emissions: the mesvm writes them
  into vare8 string variables through bracket expressions.  The backend
  consults the pack at the keyed bracket op and writes the English text
  into the same slot, so menu rendering (native-shape) picks it up
  through the unmodified game logic.
"""
from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path

PACK_FORMAT = 'piaradish-pack-v1'


def mes_line_key(script: str, off: int) -> str:
    return 'mes:%s:off%x-t' % (script.lower(), off)


def mes_choice_key(script: str, off: int) -> str:
    return 'mes:%s:c%x-c' % (script.lower(), off)


def pia3_key(scene: str, pc: int) -> str:
    return 'pia3:%s:p%x' % (scene.lower(), pc)


class TranslationPack:
    """A loaded translation overlay pack."""

    def __init__(self, manifest=None):
        self.manifest = manifest or {}
        self.lines = {}        # emission key -> english text ('' for frags)
        self.line_ids = {}     # emission key -> extraction row id (audit)
        self.choices = {}      # emission key -> (slot, english)
        self.choice_ids = {}
        self.voice = {}        # emission key -> voice entry dict (clip, vidx, ...)
        self.voice_blobs = {}  # clip member name -> compressed bytes (zip load)
        self._voice_zip = None  # lazy member access for zip-backed packs
        self.speakers = dict(self.manifest.get('speakers') or {})
        self.pua_policy = self.manifest.get('pua_policy', 'keep')
        self.pua_map = {}
        for k, v in (self.manifest.get('pua_map') or {}).items():
            try:
                cp = int(k[2:], 16) if k.upper().startswith('U+') else int(k, 16)
                self.pua_map[chr(cp)] = v
            except (ValueError, TypeError):
                continue

    @property
    def game(self):
        return self.manifest.get('game', '')

    # ------------------------------------------------------------ queries
    def line_override(self, key):
        """English substitution for a display-line emission key, or None."""
        return self.lines.get(key)

    def choice_override(self, key):
        """(slot, english) for a choice-caption bracket key, or None."""
        return self.choices.get(key)

    def speaker_name(self, speaker):
        return self.speakers.get(speaker)

    def voice_entry(self, key):
        """Voice entry for a display-line emission key, or None.

        The voice overlay is keyed on the same emission keys as text: the
        pia1 PC scripts are unvoiced, so the runtime never carries voice ids
        for them — the PC-FX voice pack binds audio to the line emission
        itself.  Entry shape::

            {"clip": "v083_c92226",       voice/<clip>.opus member name
             "vidx": 83,                   PC-FX voice-table index (audit)
             "lba": 92226, "byte_len": …,  disc provenance (audit)
             "alts": [{"clip": …, …}],     alternative takes (multi-vidx rows)
             "dur": 3.46}                  decoded duration seconds
        """
        return self.voice.get(key)

    def voice_opus(self, clip):
        """Compressed opus bytes for a voice clip member, or None."""
        if clip in self.voice_blobs:
            return self.voice_blobs[clip]
        if self._voice_zip is not None:
            try:
                return self._voice_zip.read('voice/%s.opus' % clip)
            except KeyError:
                return None
        return None

    # ------------------------------------------------------------ io
    @classmethod
    def load(cls, path):
        """Load a .piapack zip or an unpacked pack directory."""
        path = Path(path)
        pack = cls()
        if path.is_dir():
            manifest = json.loads((path / 'manifest.json').read_text(encoding='utf-8'))
            pack.manifest = manifest
            pack.__init__(manifest)
            _read_lines(pack, (path / 'lines.jsonl').read_text(encoding='utf-8'))
            ch = path / 'choices.jsonl'
            if ch.exists():
                _read_choices(pack, ch.read_text(encoding='utf-8'))
            vo = path / 'voice.jsonl'
            if vo.exists():
                _read_voice(pack, vo.read_text(encoding='utf-8'))
            vdir = path / 'voice'
            if vdir.is_dir():
                for vp in vdir.iterdir():
                    if vp.suffix == '.opus':
                        pack.voice_blobs[vp.stem] = vp.read_bytes()
            return pack
        with zipfile.ZipFile(str(path)) as zf:
            manifest = json.loads(zf.read('manifest.json').decode('utf-8'))
            pack.__init__(manifest)
            _read_lines(pack, zf.read('lines.jsonl').decode('utf-8'))
            if 'choices.jsonl' in zf.namelist():
                _read_choices(pack, zf.read('choices.jsonl').decode('utf-8'))
            if 'voice.jsonl' in zf.namelist():
                _read_voice(pack, zf.read('voice.jsonl').decode('utf-8'))
            # audio payload stays in the zip; members decode lazily through
            # voice_opus() so text-only consumers never pay the memory cost
            pack._voice_zip = zipfile.ZipFile(str(path))
        return pack

    def save(self, path):
        """Write the pack as a .piapack zip."""
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        manifest = dict(self.manifest)
        manifest['format'] = PACK_FORMAT
        with zipfile.ZipFile(str(path), 'w', zipfile.ZIP_DEFLATED) as zf:
            zf.writestr('manifest.json',
                        json.dumps(manifest, ensure_ascii=False, indent=1) + '\n')
            lines = []
            for key in sorted(self.lines):
                entry = {'key': key, 'en': self.lines[key]}
                if key in self.line_ids:
                    entry['id'] = self.line_ids[key]
                    entry['frag'] = 0
                else:
                    entry['frag'] = 1
                lines.append(json.dumps(entry, ensure_ascii=False, separators=(',', ':')))
            zf.writestr('lines.jsonl', '\n'.join(lines) + ('\n' if lines else ''))
            choices = []
            for key in sorted(self.choices):
                slot, en = self.choices[key]
                entry = {'key': key, 'slot': slot, 'en': en}
                if key in self.choice_ids:
                    entry['id'] = self.choice_ids[key]
                choices.append(json.dumps(entry, ensure_ascii=False, separators=(',', ':')))
            zf.writestr('choices.jsonl', '\n'.join(choices) + ('\n' if choices else ''))
            if self.voice:
                voice = []
                for key in sorted(self.voice):
                    ent = dict(self.voice[key])
                    ent['key'] = key
                    voice.append(json.dumps(ent, ensure_ascii=False, separators=(',', ':')))
                zf.writestr('voice.jsonl', '\n'.join(voice) + '\n')
                for clip in sorted(self.voice_blobs):
                    # opus is already compressed; store it uncompressed in the zip
                    zi = zipfile.ZipInfo('voice/%s.opus' % clip)
                    zi.compress_type = zipfile.ZIP_STORED
                    zf.writestr(zi, self.voice_blobs[clip])
        return path

    def resolver(self, player_name='Player'):
        """Build the presentation-layer TextResolver for this pack."""
        from .presentation import TextResolver
        tr = TextResolver(self.lines, player_name=player_name)
        tr.pack = self
        return tr


def _read_lines(pack, text):
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        entry = json.loads(line)
        pack.lines[entry['key']] = entry.get('en', '')
        if entry.get('id'):
            pack.line_ids[entry['key']] = entry['id']


def _read_choices(pack, text):
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        entry = json.loads(line)
        pack.choices[entry['key']] = (int(entry.get('slot', 0)), entry.get('en', ''))
        if entry.get('id'):
            pack.choice_ids[entry['key']] = entry['id']


def _read_voice(pack, text):
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        entry = json.loads(line)
        key = entry.pop('key')
        pack.voice[key] = entry


def hash_file(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()

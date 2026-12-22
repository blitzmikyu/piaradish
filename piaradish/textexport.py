"""Complete Japanese script export with stable translation IDs.

House-pattern extraction following the leaflegacy/binary-pot conventions:
rows carry stable ids, source text, script/position locators, speaker and
voice metadata, and scene context.  The natural row key is the ``hitret``
read-flag index — 34,399 distinct values, one per input wait, unique across
the whole script except the -1 sentinel.  Message lines are exported
individually (the engine accumulates lines into pages at runtime; page
regrouping is a presentation decision the translation pipeline makes, the
same shape as binary-pot's 4-line pages).

Row shape (JSONL, one per line)::

    {"id": "pia3:sc_sayaka01:h5001-l0:xxxxxxxxxx",
     "game": "pia3", "script": "sc_sayaka01", "locator": "h5001-l0",
     "hitret": 20481, "line": 0, "pc": "100086f6",
     "speaker": "【　心の声　】", "voice": "", "source": "…"}

`id` hashes game+script+locator+raw cp932 bytes so identical pooled strings
in different scenes never collide but re-extraction is bit-stable.
"""
from __future__ import annotations

import hashlib
import json
import re
import struct
from pathlib import Path

from .lifter import ScenarioImage, lift_all


def safe_token(text: str) -> str:
    out = re.sub(r'[^A-Za-z0-9_.-]+', '-', text).strip('-')
    return out or 'row'


def stable_row_id(game: str, script: str, locator: str, raw: bytes) -> str:
    key = (game + '\0' + script + '\0' + locator + '\0').encode('utf-8') + raw
    digest = hashlib.sha256(key).hexdigest()[:10]
    return f'{game}:{safe_token(script.lower())}:{safe_token(locator)}:{digest}'


def resolve_str(img: ScenarioImage, arg):
    """A concrete in-image pointer decodes; anything else returns None."""
    if isinstance(arg, int) and arg >= img.S.t1:
        return img.S.cstr(arg)
    return None


def scene_message_rows(img: ScenarioImage, ops: dict, scene: str):
    """Walk one scene's lifted ops in pc order, pairing name/message/hitret.

    Within a scene the compiled code is straight-line per path; ordering by
    pc reproduces the emission order on every individual path because the
    compiler lays out each path contiguously.  State: current speaker/voice
    carry forward until the next name call, exactly like the runtime.
    """
    rows = []
    speaker = ''
    voice = ''
    pending = []  # message lines since the last hitret
    pages = 0
    for pc, op in sorted(ops.items()):
        if op[0] != 'call':
            continue
        name, args = op[1], op[3]
        if name == 'PiaSystem.name' and args:
            label = resolve_str(img, args[0])
            if label is not None:
                speaker = label
            if len(args) > 1:
                v = resolve_str(img, args[1])
                voice = v if v is not None else ''
        elif name == 'PiaSystem.message' and args:
            text = resolve_str(img, args[0])
            if text is None:
                pending.append((pc, None, speaker, voice))
            else:
                pending.append((pc, text, speaker, voice))
        elif name == 'PiaSystem.hitret' and args:
            hid = args[0] if isinstance(args[0], int) else -1
            hid_signed = hid - (1 << 32) if hid >= 0x80000000 else hid
            for idx, (mpc, text, sp, vo) in enumerate(pending):
                rows.append({
                    'hitret': hid_signed,
                    'line': idx,
                    'pc': '%x' % mpc,
                    'hitret_pc': '%x' % pc,
                    'speaker': sp,
                    'voice': vo,
                    'source': text,
                    'unresolved': text is None,
                })
            if pending:
                pages += 1
            pending = []
    # trailing messages with no hitret (rare; scene-end text)
    for idx, (mpc, text, sp, vo) in enumerate(pending):
        rows.append({
            'hitret': 0, 'line': idx, 'pc': '%x' % mpc, 'hitret_pc': '',
            'speaker': sp, 'voice': vo, 'source': text, 'unresolved': text is None,
        })
    return rows


def extract_all(img: ScenarioImage, game='pia3'):
    """Extract every scene.  Returns (rows, stats, per_scene)."""
    ops_all, per, total = lift_all(img)
    all_rows = []
    per_scene = {}
    duphitret = {}
    for scene in sorted(ops_all):
        rows = scene_message_rows(img, ops_all[scene], scene)
        out_rows = []
        for row in rows:
            if row['source'] is None:
                src = ''
                raw = b''
            else:
                src = row['source']
                raw = src.encode('cp932', 'replace')
            locator = 'h%x-l%d' % (row['hitret'] & 0xffff if row['hitret'] >= 0 else row['hitret'], row['line']) \
                if row['hitret'] else 'tail-%s' % row['pc']
            out = {
                'id': stable_row_id(game, scene, locator + ':' + row['pc'], raw),
                'game': game,
                'script': scene,
                'locator': locator,
                'hitret': row['hitret'],
                'line': row['line'],
                'byte_offset': row['pc'],
                'hitret_pc': row['hitret_pc'],
                'speaker': row['speaker'],
                'voice': row['voice'],
                'source': src,
            }
            if row['unresolved']:
                out['notes'] = 'unresolved-text-pointer'
            out_rows.append(out)
        all_rows.extend(out_rows)
        per_scene[scene] = {
            'rows': len(out_rows),
            'unresolved': sum(1 for r in out_rows if r.get('notes')),
            'hitret_ids': sorted({r['hitret'] for r in out_rows if r['hitret']}),
        }
        for r in out_rows:
            if r['hitret']:
                duphitret.setdefault(r['hitret'], set()).add(scene)
    stats = {
        'rows': len(all_rows),
        'characters': sum(len(r['source']) for r in all_rows),
        'scenes_with_text': sum(1 for v in per_scene.values() if v['rows']),
        'distinct_hitret': len(duphitret),
        'reused_hitret': sum(1 for v in duphitret.values() if len(v) > 1),
        'distinct_strings': len({r['source'] for r in all_rows}),
        'unresolved_rows': sum(1 for r in all_rows if r.get('notes')),
        'voiced_rows': sum(1 for r in all_rows if r['voice']),
        'speakers': len({r['speaker'] for r in all_rows if r['speaker']}),
    }
    return all_rows, stats, per_scene, ops_all


def choice_rows(img: ScenarioImage, ops_all, game='pia3'):
    """Extract addSelectMess choice captions as their own row stream."""
    rows = []
    for scene in sorted(ops_all):
        idx = 0
        for pc, op in sorted(ops_all[scene].items()):
            if op[0] == 'call' and op[1] == 'PiaSystem.addSelectMess' and op[3]:
                text = resolve_str(img, op[3][0])
                if text is None:
                    continue
                locator = 'sel-%s-%d' % ('%x' % pc, idx)
                raw = text.encode('cp932', 'replace')
                rows.append({
                    'id': stable_row_id(game, scene, locator, raw),
                    'game': game, 'script': scene, 'locator': locator,
                    'byte_offset': '%x' % pc,
                    'source': text, 'notes': 'choice-caption',
                })
                idx += 1
    return rows


def system_rows(img: ScenarioImage, ops_all, game='pia3'):
    """Japanese strings in scenario .data not reached by the lifted ops.

    Two honest classes, both translation-relevant but neither attributable to
    a scene position:

    * ``table-driven`` — no direct code reference at all.  Place/date-location
      names and similar inventory text consumed through pointer tables by the
      native screens.  Row key: the string's own address, which is stable
      because .data layout is fixed for a given binary build.
    * ``engine-internal`` — referenced by code inside the engine's own static
      copy (error messages, effect-system documentation strings) rather than
      by scene flow.
    """
    import struct as _st
    S = img.S
    used = set()
    for o_ in ops_all.values():
        for x in o_.values():
            if x[0] != 'call':
                continue
            argsets = [x[3]]
            if len(x) > 4:
                argsets = x[4]
            for v in argsets:
                for a in v:
                    if isinstance(a, int) and a >= S.t1:
                        used.add(a)
    d0 = 0x10377000
    blob = S.img[d0 - S.base:0x10501000 - S.base]
    code = S.img[S.t0 - S.base:S.t1 - S.base]
    rows = []
    for m in re.finditer(rb'[^\0]{4,}', blob):
        if not re.match(rb'[\x81-\x9f\xe0-\xfc]', m.group()):
            continue
        try:
            t = m.group().decode('cp932')
        except UnicodeDecodeError:
            continue
        if not re.search('[぀-ヿ一-鿿]', t):
            continue
        addr = d0 + m.start()
        if addr in used:
            continue
        has_ref = code.find(_st.pack('<I', addr)) >= 0
        kind = 'engine-internal' if has_ref else 'table-driven'
        locator = 'sys-%x' % addr
        raw = t.encode('cp932', 'replace')
        rows.append({
            'id': stable_row_id(game, '_system', locator, raw),
            'game': game, 'script': '_system', 'locator': locator,
            'byte_offset': '%x' % addr,
            'source': t, 'notes': kind,
        })
    return rows


def write_workspace(rows: list, extras: dict, outdir: str):
    out = Path(outdir)
    out.mkdir(parents=True, exist_ok=True)
    with (out / 'source-ja.jsonl').open('w', encoding='utf-8', newline='\n') as fp:
        for row in rows:
            fp.write(json.dumps(row, ensure_ascii=False) + '\n')
    for name, data in extras.items():
        (out / name).write_text(json.dumps(data, ensure_ascii=False, indent=1) + '\n', encoding='utf-8')

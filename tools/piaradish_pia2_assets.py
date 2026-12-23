#!/usr/bin/env python3
"""pia2 asset inventory/validation lane.

usage::

    python3 tools/piaradish_pia2_assets.py inventory PIA2_ROOT OUTDIR
    python3 tools/piaradish_pia2_assets.py probe-images PIA2_ROOT OUTDIR [--limit N]

PIA2_ROOT is the owner's extracted Pia Carrot 2 directory (the tree with
CG.MRG / SOUND.MRG / DAT.MRG / MES.MRG).  Game data never enters the
repository: outputs are small structured evidence files under OUTDIR.

* ``inventory`` decodes every member of every archive, recording per-member
  decode status, sizes, method census, and FNV-1a hashes of decoded output —
  the inventory-level corpus validation.
* ``probe-images`` renders a sample of decodable images (CLM plates, MCG/MCA
  frames) to PNG visual proofs.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import zlib
import struct
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from piaradish.mrg import MrgArchive, extract_member  # noqa: E402
from piaradish.pia2img import McgV1, McaImage, ClmImage, ImageError  # noqa: E402


def fnv64(data):
    h = 1469598103934665603
    for byte in data:
        h ^= byte
        h = (h * 1099511628211) & 0xFFFFFFFFFFFFFFFF
    return format(h, 'x')


def write_png(path, width, height, rgba):
    raw = bytearray()
    stride = width * 4
    for y in range(height):
        raw.append(0)
        raw += rgba[y * stride:(y + 1) * stride]
    comp = zlib.compress(bytes(raw), 6)

    def chunk(tag, payload):
        c = struct.pack('>I', len(payload)) + tag + payload
        c += struct.pack('>I', zlib.crc32(tag + payload) & 0xFFFFFFFF)
        return c
    hdr = struct.pack('>IIBBBBB', width, height, 8, 6, 0, 0, 0)
    with open(path, 'wb') as f:
        f.write(b'\x89PNG\r\n\x1a\n')
        f.write(chunk(b'IHDR', hdr))
        f.write(chunk(b'IDAT', comp))
        f.write(chunk(b'IEND', b''))


def cmd_inventory(args):
    root = Path(args.game_root)
    out = Path(args.outdir)
    out.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    report = {}
    rows = []
    for arc in ('CG.MRG', 'DAT.MRG', 'SOUND.MRG', 'MES.MRG', 'VOICE.MRG'):
        path = root / arc
        if not path.exists():
            continue
        a = MrgArchive(str(path))
        census = {}
        extc = {}
        ok = 0
        fails = []
        image_stats = {'mcg_ok': 0, 'mcg_fail': 0, 'mca_ok': 0, 'mca_fail': 0,
                       'mca_frames': 0, 'clm_ok': 0, 'clm_fail': 0}
        for e in a.entries:
            ext = e.name.upper().rsplit('.', 1)[-1] if '.' in e.name else '?'
            census[e.method] = census.get(e.method, 0) + 1
            key = (ext, e.method)
            extc['%s/m%d' % key] = extc.get('%s/m%d' % key, 0) + 1
            row = {'archive': arc, 'name': e.name, 'method': e.method,
                   'size': e.size, 'unpacked': e.unpacked}
            try:
                raw = extract_member(a.blob, e)
                row['decoded'] = len(raw)
                row['fnv'] = fnv64(raw[:65536])  # sample hash — evidence-scale
                ok += 1
                # image-level validation
                try:
                    if ext == 'CLM':
                        img = ClmImage(raw)
                        img.to_rgba()
                        row['image'] = 'clm-ok %dx%dx%d' % (img.width, img.height, img.bpp)
                        image_stats['clm_ok'] += 1
                    elif ext == 'MCA':
                        mca = McaImage(raw)
                        nf = mca.frame_count()
                        for i in range(nf):
                            mca.frame_rgba(i)
                        row['image'] = 'mca-ok frames=%d bpp=%d' % (nf, mca.bpp)
                        image_stats['mca_ok'] += 1
                        image_stats['mca_frames'] += nf
                    elif ext == 'MCG':
                        img = McgV1(raw)
                        img.to_rgba()
                        # Since 2026-12-23 the pixel pipeline is fully
                        # validated: key-1 cipher over the compressed body +
                        # LZSS reproduces coherent artwork — see
                        # docs/pia2-asset-formats.md section 3/4.
                        row['image'] = 'mcg-ok %dx%d' % (img.width, img.height)
                        image_stats['mcg_ok'] += 1
                except (ImageError, Exception) as ex:  # noqa: BLE001 — corpus census must not die on one bad member
                    row['image'] = 'fail: %s' % str(ex)[:60]
                    if ext == 'CLM':
                        image_stats['clm_fail'] += 1
                    elif ext == 'MCA':
                        image_stats['mca_fail'] += 1
                    elif ext == 'MCG':
                        image_stats['mcg_fail'] += 1
            except Exception as ex:  # noqa: BLE001
                row['error'] = str(ex)[:80]
                fails.append((e.name, str(ex)[:80]))
            rows.append(row)
        report[arc] = {
            'entries': len(a.entries), 'flavor': a.flavor, 'method_census': census,
            'ext_method_census': extc, 'extract_ok': ok, 'extract_fail': len(fails),
            'fail_samples': fails[:8], 'image_stats': image_stats,
        }
    with open(out / 'pia2-asset-inventory.json', 'w', encoding='utf-8') as f:
        json.dump(report, f, indent=1)
    with open(out / 'pia2-asset-inventory.jsonl', 'w', encoding='utf-8') as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + '\n')
    print(json.dumps({k: {'entries': v['entries'], 'extract_ok': v['extract_ok'],
                          'image_stats': v['image_stats']} for k, v in report.items()}, indent=1))
    print('elapsed %.1fs' % (time.time() - t0))
    return 0


def cmd_probe_images(args):
    root = Path(args.game_root)
    out = Path(args.outdir)
    out.mkdir(parents=True, exist_ok=True)
    written = []
    d = MrgArchive(str(root / 'DAT.MRG'))
    clms = [e for e in d.entries if e.name.upper().endswith('.CLM')]
    limit = args.limit or 6
    for e in clms[:limit]:
        raw = extract_member(d.blob, e)
        img = ClmImage(raw)
        png = out / ('clm-%s.png' % e.name.lower().replace('.clm', ''))
        write_png(str(png), img.width, img.height, img.to_rgba())
        written.append(png.name)
    # MCG/MCA visual proofs: the key-1 pixel decode validated 2026-12-23.
    cg = MrgArchive(str(root / 'CG.MRG'))
    mcgs = [e for e in cg.entries if e.name.upper().endswith('.MCG')]
    # pick a spread across the archive rather than the first few albums
    picks = [mcgs[i] for i in range(0, len(mcgs), max(1, len(mcgs) // limit))][:limit]
    for e in picks:
        raw = extract_member(cg.blob, e)
        img = McgV1(raw)
        png = out / ('mcg-%s.png' % e.name.lower().replace('.mcg', ''))
        write_png(str(png), img.width, img.height, img.to_rgba())
        written.append(png.name)
    mcas = [e for e in cg.entries if e.name.upper().endswith('.MCA')]
    picks = [mcas[i] for i in range(0, len(mcas), max(1, len(mcas) // limit))][:limit]
    for e in picks:
        raw = extract_member(cg.blob, e)
        mca = McaImage(raw)
        rgba, fw, fh = mca.frame_rgba(0)
        png = out / ('mca-%s-f0.png' % e.name.lower().replace('.mca', ''))
        write_png(str(png), fw, fh, rgba)
        written.append(png.name)
    print('wrote', len(written), 'pngs:', written)
    return 0


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('inventory')
    p.add_argument('game_root')
    p.add_argument('outdir')
    p.set_defaults(fn=cmd_inventory)
    p = sub.add_parser('probe-images')
    p.add_argument('game_root')
    p.add_argument('outdir')
    p.add_argument('--limit', type=int, default=6)
    p.set_defaults(fn=cmd_probe_images)
    args = ap.parse_args()
    return args.fn(args)


if __name__ == '__main__':
    sys.exit(main())

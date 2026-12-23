"""MRG archive reader for the pia1/pia2 asset family.

Reimplements the two GARbro-documented (MIT) MRG index flavors, validated
against all 8 archives in the two game trees during the generation
analysis (docs/pia-radish-generation-analysis section 2.5):

* **v1-original** — pia2 generation: entries 0x20 bytes, names 0x0E,
  key-guess decryption of the index (the key is recoverable from the
  known plaintext of the final offset, which must equal the file size).
* **v2-overture** — pia1 generation: entries 0x57 bytes, names 0x40,
  checksum-keyed table decryption (key 0x285EE76F), method-0 member
  encryption keyed per-entry-name.

Decompression: method 1/3 LZSS implemented (the GARbro ring-buffer flavor,
frame 0x1000, pos 0xfee, count = hi nibble + 3).  Method 2/3 arithmetic
decompression transcribed from GARbro's MrgDecoder (ArcFormats/FC01/ArcMRG.cs,
MIT) — see arith_unpack().  In the pia2 corpus method 2 is used only by MCA
multi-frame images inside CG.MRG; scripts and MCG images are stored or LZSS.
"""
from __future__ import annotations

import os
import struct


class MrgError(Exception):
    pass


class ArithmeticCodedPending(MrgError):
    """Retained for backwards compatibility: method-2 arithmetic decoding is
    now implemented in arith_unpack(); nothing raises this any more."""


def _rotl8(v, n):
    return ((v << n) | (v >> (8 - n))) & 0xFF


def _rotl32(v, n):
    return ((v << n) | (v >> (32 - n))) & 0xFFFFFFFF


def name_checksum(name):
    """GARbro GetNameChecksum: uppercase, skip dots, c += ch + (c << 6)."""
    if not name:
        return 0
    checksum = ord(name[0].upper())
    for ch in name:
        if ch != '.':
            checksum = (checksum + ord(ch.upper()) + (checksum << 6)) & 0xFFFFFFFF
    return checksum


def decrypt_index_v2(data, checksum, key=0x285EE76F):
    """MRG/2 Overture table-driven xor."""
    table = bytearray(0x100)
    c = checksum & 0xFFFFFFFF
    k = key & 0xFFFFFFFF
    for i in range(0x100):
        rotc = ((c << 16) | (c >> 16)) & 0xFFFFFFFF
        n = (k + rotc) & 0xFFFFFFFF
        k = c
        c = (c + n) & 0xFFFFFFFF
        table[i] = c & 0xFF
    out = bytearray(data)
    for i in range(len(out)):
        out[i] ^= table[i & 0xFF]
    return bytes(out)


def decrypt_index_v1(data, key, length=None):
    """MRG original byte cipher: rotl byte 1, xor key, key += remaining length.

    This is exactly the cipher prologue of the GRAPHIC.UNT unpacker at
    0x10005706-0x10005726 (``rol al,1 / xor al,bl / add bl,cl`` with cl the
    low byte of the remaining-count register), applied over the *compressed*
    input bytes in place before LZSS decompression runs.  ``length`` defaults
    to the full buffer; the MCG single-image path of the engine effectively
    covers one byte less than the member body (see pia2img).
    """
    out = bytearray(data)
    k = key & 0xFF
    idx = 0
    remaining = len(data) if length is None else length
    while remaining > 0:
        v = out[idx]
        out[idx] = _rotl8(v, 1) ^ k
        k = (k + remaining) & 0xFF
        idx += 1
        remaining -= 1
    return bytes(out)


def guess_key_v1(filesize, index):
    v = index[-1]
    v = _rotl8(v, 1)
    key = v ^ ((filesize >> 24) & 0xFF)
    remaining = 1
    last_offset = v ^ key
    for i in range(len(index) - 2, len(index) - 5, -1):
        key = (key - (remaining + 1)) & 0xFF
        remaining += 1
        v = _rotl8(index[i], 1)
        last_offset = ((last_offset << 8) | (v ^ key)) & 0xFFFFFFFF
    if last_offset != filesize:
        return None
    while remaining < len(index):
        remaining += 1
        key = (key - remaining) & 0xFF
    return key


def lzss_unpack(data, outsize):
    """GARbro-flavor LZSS: frame 0x1000, initial pos 0xfee, count nibble+3."""
    out = bytearray()
    frame = bytearray(0x1000)
    frame_pos = 0xfee
    frame_mask = 0xfff
    src = 0
    remaining = len(data)
    while remaining > 0:
        ctl = data[src]
        src += 1
        remaining -= 1
        bit = 1
        while remaining > 0 and bit != 0x100:
            if len(out) >= outsize:
                return bytes(out)
            if ctl & bit:
                b = data[src]
                src += 1
                remaining -= 1
                frame[frame_pos] = b
                frame_pos = (frame_pos + 1) & frame_mask
                out.append(b)
            else:
                if remaining < 2:
                    return bytes(out)
                offset = data[src] | (data[src + 1] << 8)
                src += 2
                remaining -= 2
                count = (offset >> 12) + 3
                while count:
                    count -= 1
                    if len(out) >= outsize:
                        break
                    offset &= frame_mask
                    v = frame[offset]
                    offset += 1
                    frame[frame_pos] = v
                    frame_pos = (frame_pos + 1) & frame_mask
                    out.append(v)
            bit <<= 1
    return bytes(out)


def arith_unpack(data, outsize=None):
    """GARbro MrgDecoder arithmetic decompressor, transcribed to Python.

    Layout: u32 XOR-masked output size, 256-byte cumulative frequency table,
    4-byte XOR key at +0x104 (recovers outsize), then big-endian bitstream.
    Method-2 output is raw; method 3 chains LZSS over this output.

    When outsize is None the embedded size is used (raw stream start).
    When outsize is given the caller may pass a slice already past the
    4-byte size field (GARbro's ``MrgDecoder(data, index, size)`` shape);
    this function expects the full stream including the size field.
    """
    if len(data) < 0x108:
        raise MrgError('arith stream too short: %d' % len(data))
    if outsize is None:
        outsize = struct.unpack_from('<I', data, 0)[0] ^ struct.unpack_from('<I', data, 0x104)[0]
    src = 4
    # InitTable: cumulative frequencies over byte symbols.
    word = []
    byte_table = []
    d = 0
    for i in range(0x100):
        c = data[src]
        src += 1
        word.append((d, c))
        d += c
        byte_table.extend([i] * c)
    quant = d
    if quant == 0 or quant > 0x10000:
        raise MrgError('arith bad quant %d' % quant)
    # GetMask
    dd = (quant - 1) >> 8
    mask = 0xFF
    while dd > 0:
        dd >>= 1
        mask = (mask << 1) | 1
    scale = 0x10000 // quant
    a = struct.unpack_from('>I', data, src)[0]
    src += 4
    b = 0
    c = 0xFFFFFFFF
    out = bytearray()
    n = len(data)
    while len(out) < outsize:
        c = ((c >> 8) * scale) >> 8
        if c == 0:
            raise MrgError('arith range collapsed')
        v = (a - b) // c
        if v >= len(byte_table):
            raise MrgError('arith decode desync: v %d >= table %d' % (v, len(byte_table)))
        sym = byte_table[v]
        out.append(sym)
        lo, hi = word[sym]
        b = (b + lo * c) & 0xFFFFFFFF
        c = (c * hi) & 0xFFFFFFFF
        while (((c + b) & 0xFFFFFFFF) ^ b) & 0xFF000000 == 0:
            if src >= n:
                return bytes(out)
            a = ((a << 8) & 0xFFFFFFFF) | data[src]
            b = (b << 8) & 0xFFFFFFFF
            c = (c << 8) & 0xFFFFFFFF
            src += 1
        while c <= mask:
            if src >= n:
                return bytes(out)
            c = ((~b & mask) << 8) & 0xFFFFFFFF
            a = ((a << 8) & 0xFFFFFFFF) | data[src]
            b = (b << 8) & 0xFFFFFFFF
            src += 1
    return bytes(out)


class Entry:
    def __init__(self):
        self.name = ''
        self.offset = 0
        self.size = 0
        self.method = 0
        self.unpacked = 0
        self.key = 0
        self.arckey = 0


def open_mrg(path):
    """Open an MRG archive and decode its index.

    Returns ``(blob, entries, flavor)`` — blob is the whole archive bytes,
    entries the decoded index rows, flavor 'v1-original' or 'v2-overture'.
    """
    with open(path, 'rb') as f:
        blob = f.read()
    if blob[:4] != b'MRG\x00':
        raise MrgError('not MRG: %s' % path)
    _key1, key2index = struct.unpack_from('<HH', blob, 4)
    index_size = struct.unpack_from('<I', blob, 8)[0] - 0x10
    count = struct.unpack_from('<i', blob, 12)[0]
    index = blob[0x10:0x10 + index_size]
    entries = []
    base = os.path.basename(path)
    if key2index >= 2:
        # MRG/2 Overture layout: entries 0x57 bytes, names 0x40
        arc_checksum = name_checksum(base)
        dec = decrypt_index_v2(index, arc_checksum)
        cur = 0
        next_offset = struct.unpack_from('<I', dec, cur + 0x4F)[0]
        for i in range(count):
            e = Entry()
            raw = dec[cur:cur + 0x40]
            e.name = raw.split(b'\0')[0].decode('cp932', errors='replace')
            e.offset = next_offset
            next_offset = struct.unpack_from('<I', dec, cur + 0xA6)[0]
            e.size = next_offset - e.offset
            e.method = struct.unpack_from('<H', dec, cur + 0x45)[0]
            e.unpacked = struct.unpack_from('<I', dec, cur + 0x41)[0]
            if e.method == 0:
                e.arckey = arc_checksum
                e.key = name_checksum(e.name)
            entries.append(e)
            cur += 0x57
        return blob, entries, 'v2-overture'
    # original MRG: entries 0x20 bytes, names 0x0E
    key = guess_key_v1(len(blob), index)
    if key is None:
        raise MrgError('key guess failed: %s' % path)
    dec = decrypt_index_v1(index, key)
    cur = 0
    next_offset = struct.unpack_from('<I', dec, cur + 0x1C)[0]
    for i in range(count):
        e = Entry()
        raw = dec[cur:cur + 0x0E]
        e.name = raw.split(b'\0')[0].decode('cp932', errors='replace')
        e.offset = next_offset
        e.method = dec[cur + 0x12]
        next_offset = struct.unpack_from('<I', dec, cur + 0x3C)[0]
        e.size = next_offset - e.offset
        e.unpacked = struct.unpack_from('<I', dec, cur + 0x0E)[0]
        entries.append(e)
        cur += 0x20
    return blob, entries, 'v1-original'


def extract_member(blob, e):
    """Decode one member to its final bytes."""
    data = blob[e.offset:e.offset + e.size]
    if e.method == 0 and e.key:
        # v2 method-0 entries are encrypted with the name-keyed table
        return decrypt_index_v2(data, e.key, e.arckey)
    if e.method == 1:
        return lzss_unpack(data, e.unpacked)
    if e.method in (2, 3):
        if len(data) < 0x108:
            # too short for the arithmetic preamble: GARbro passes through,
            # method-3-short is additionally LZSS'd per the v1 OpenEntry
            return lzss_unpack(data, e.unpacked) if e.method == 3 else data
        mid = arith_unpack(data)
        # method 2 chains LZSS over the arithmetic-decoded intermediate
        # (encoder: LZSS first, arithmetic second); method 3 is arithmetic
        # alone.  The index UnpackedSize is the FINAL size for method 2.
        if e.method == 2:
            return lzss_unpack(mid, e.unpacked)
        return mid
    return data


class MrgArchive:
    """Convenience: an opened archive with member access by upper-case name."""

    def __init__(self, path):
        self.path = path
        self.blob, self.entries, self.flavor = open_mrg(path)
        self.byname = {}
        for e in self.entries:
            self.byname[e.name.upper()] = e

    def names(self):
        return [e.name for e in self.entries]

    def read(self, name):
        e = self.byname.get(name.upper())
        if e is None:
            raise KeyError(name)
        return extract_member(self.blob, e)

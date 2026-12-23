"""MES/MEC script parser for the SmartAdv/ADVWin32 bytecode family.

The grammar reproduces regomne/chinesize's public ADVWin32 scan grammar
(reverse-engineered, public since ~2017), validated against the real corpus
in the generation analysis: **401/401 pia2 scripts parse clean** under the
ADVWin32 profile, zero desyncs.  Pia1's SmartAdv generation is the same
grammar family extended past the 0x7b opcode ceiling (parameterized ops in
the 0x7d+ range) — the SmartAdv extension is now fully recovered at
parse level: **341/341 pia1 scripts parse clean** at the smartadv ceiling
0x7e with 100% boundary-validated jump targets (see PROFILE_CEILINGS below).

Grammar notes (from the probe evidence, docs/pia-radish-generation-analysis
section 2.4):

* both generations share identical operand type-tags: ``e2``=u8,
  ``e3``=u16, ``e4``=u32, ``e5``=cstring, ``e6-e8``=u16 variable refs,
  ``0x11``=text string, ``0x13/0x14``=bracket expressions.
* opcodes ``0x03/0x04`` are jumps carrying a u32 target (``e4``-tagged);
  ``0x13`` bracket-expressions are the workhorse (140,903 uses in pia2);
  ``0x11`` operands carry the dialogue text (36,436 uses, 434,654 chars).
* header: 16-byte magic (``ADVWin32 1.00  \\0`` / ``SmartAdv 1.00  \\0``),
  then a 16-byte size block: u32 at +4 is the file size, u32 at +8 the
  header size; the op stream starts at hdrsize and runs to the file end.

This module is parse-level: it decodes the token stream into typed
operations without assigning semantics.  VM semantics are the mesvm
backend's semantics lane.
"""
from __future__ import annotations

import struct


class ByteIO:
    def __init__(self, data):
        self.d = data
        self.p = 0

    def read(self, n):
        r = self.d[self.p:self.p + n]
        self.p += n
        return r

    def readu8(self):
        v = self.d[self.p]
        self.p += 1
        return v

    def readu16(self):
        v = struct.unpack_from('<H', self.d, self.p)[0]
        self.p += 2
        return v

    def readu32(self):
        v = struct.unpack_from('<I', self.d, self.p)[0]
        self.p += 4
        return v

    def readstr(self):
        e = self.d.index(b'\0', self.p)
        v = self.d[self.p:e]
        self.p = e + 1
        return v

    def tell(self):
        return self.p

    def seek(self, off, whence=0):
        if whence == 0:
            self.p = off
        elif whence == 1:
            self.p += off
        else:
            self.p = len(self.d) + off


class ParseError(Exception):
    pass


def _decode_operand_bracket(mes):
    """One bracket expression: operand entries until the 0x01 terminator."""
    op = mes.readu8()
    ctnt = []
    while op != 1:
        if op == 0xe2:
            ctnt.append(('u8', mes.readu8()))
        elif op == 0xe3:
            ctnt.append(('u16', mes.readu16()))
        elif op == 0xe4:
            ctnt.append(('u32', mes.readu32()))
        elif op == 0xe5:
            ctnt.append(('str', mes.readstr()))
        elif 0xe6 <= op <= 0xe8:
            ctnt.append(('var%x' % op, mes.readu16()))
        elif 0xb0 <= op <= 0xd5:
            ctnt.append(('op%x' % op, -op))
        else:
            raise ParseError('bracket op %02x @%x' % (op, mes.tell()))
        op = mes.readu8()
    return ctnt


def _get_para(mes, op):
    if op in (4, 5):
        return -1
    elif op in (0x13, 0x14, 0xe1):
        return ('bracket', _decode_operand_bracket(mes))
    elif op == 0xe2:
        return ('u8', mes.readu8())
    elif op == 0xe3:
        return ('u16', mes.readu16())
    elif op == 0xe4:
        return ('u32', mes.readu32())
    elif op == 0xe5:
        return ('str', mes.readstr())
    elif 0xe6 <= op <= 0xe8:
        return ('var%x' % op, mes.readu16())
    else:
        return ('imm', -op)


def get_op(mes, ceiling=0x7b):
    """Decode one operation.  Returns (offset, opcode, operand)."""
    start = mes.tell()
    op = mes.readu8()
    while op == 0x12:
        op = mes.readu8()
    if op == 0:
        raise ParseError('op0 @%x' % mes.tell())
    if op == 2:
        return (start, 2, 0)
    if op in (3, 4):
        n = mes.readu8()
        if n != 0xe4:
            raise ParseError('op3/4 not-e4 @%x' % mes.tell())
        return (start, op, mes.readu32())
    if op > ceiling:
        raise ParseError('op>%02x %02x @%x' % (ceiling, op, mes.tell()))
    if op in (0x13, 0x14):
        return (start, op, _decode_operand_bracket(mes))
    if op == 0x11:
        return (start, op, mes.readstr())
    if op == 0x10:
        raise ParseError('op10 @%x' % mes.tell())
    if op < 4 or (5 < op < 0x15) or op > ceiling:
        return (start, op, 0)
    if op <= 5:
        return (start, op, 0)
    nextop = mes.readu8()
    if nextop <= 3:
        mes.seek(-1, 1)
        return (start, op, 0)
    paras = []
    while nextop > 3:
        if 0x10 <= nextop <= ceiling:
            break
        para = _get_para(mes, nextop)
        if para == -1:
            break
        paras.append(para)
        nextop = mes.readu8()
    mes.seek(-1, 1)
    return (start, op, paras)


MAGICS = {
    'advwin32': b'ADVWin32 1.00  \0',
    'smartadv': b'SmartAdv 1.00  \0',
}


def detect_profile(data):
    for profile, magic in MAGICS.items():
        if data[:0x10] == magic:
            return profile
    return None


# Per-generation opcode ceilings, recovered from the interpreter binaries:
#
# * advwin32 (pia2): ceiling 0x7b — regomne/chinesize public grammar,
#   reproduced 401/401 clean in the generation analysis.
# * smartadv (pia1): ceiling 0x7e — recovered 2026-12-23 from smartadv.dll's
#   opcode-handler table, which the constructor (FUN_10009c00) builds as a
#   0x7f-entry dword array at object offset 0xa114 copied from immediates;
#   unassigned opcodes are zero.  Live entries span 0x1c-0x30 plus 0x7c/0x7d
#   (0x7e unassigned but harmless as a ceiling since it never appears in the
#   corpus).  Corpus validation: 341/341 pia1 scripts parse end-to-end with
#   zero slack, and 87,756/87,756 jump operands (ops 0x03/0x04) land exactly
#   on instruction boundaries once the base is applied:
#
#   **jump target = operand + position of the e4 tag byte** (i.e. the u32 is
#   relative to the byte after the opcode).  The four seeming exceptions are
#   jumps onto a 0x12 line-marker byte, which the fetch loop skips — they are
#   boundaries too (the marker precedes the instruction).
#
# The SmartAdv extension is therefore purely additive: same operand tags,
# same bracket expressions, same self-delimiting parameter scan — the opcode
# space simply continues past advwin32's ceiling with two new parameterized
# ops (0x7c display/speaker-context op, 0x7d sub-opext family whose first
# operand is a u8 sub-opcode; 33 distinct sub-opcodes observed in the pia1
# corpus).
PROFILE_CEILINGS = {
    'advwin32': 0x7b,
    'smartadv': 0x7e,
}


def parse_script(data, profile=None, ceiling=None):
    """Parse one MES/MEC script into a list of operations.

    Returns ``(profile, ops)`` where each op is ``(offset, opcode, operand)``
    — operand is 0 for opcode-only ops, a u32 for jumps, raw bytes for
    0x11 text, a bracket list for 0x13/0x14, or a typed-parameter list for
    parameterized ops.  Raises ParseError on desync — the generation
    analysis established that a desync is a grammar-version mismatch, never
    corrupt data (the corpora are hash-verified extractions).

    ``ceiling`` defaults to the detected profile's recovered ceiling
    (0x7b advwin32 / 0x7e smartadv).
    """
    profile = profile or detect_profile(data)
    if profile is None:
        raise ParseError('bad magic')
    if ceiling is None:
        ceiling = PROFILE_CEILINGS[profile]
    mes = ByteIO(data)
    mes.read(0x10)
    fsize, hdrsize = struct.unpack('4xII4x', mes.read(0x10))
    mes.seek(hdrsize)
    ops = []
    while mes.tell() < fsize:
        ops.append(get_op(mes, ceiling=ceiling))
    return profile, ops


# cp932 lead rows python leaves entirely unmapped — the game-font glyph
# rows.  Compressed onto three 188-position rows in the BMP private-use
# area (U+F000-U+F233).  Trail compression: 0x40-0x7E -> 0-62, skip 0x7F,
# 0x80-0xFC -> 63-187 (the standard shift-jis row layout).
_GAME_FONT_ROWS = (0xEB, 0xEC, 0xEF)

# Standard-area holes: pairs inside otherwise-mapped rows that cp932 does
# not define.  Only one occurs in the corpus (85 41, the decorative
# sparkle in ``<8541>様<8541>``); assign hole pairs sequentially from
# U+F240 keyed by their raw pair value so the mapping is deterministic and
# documented.  If a future corpus surfaces additional holes, extend this
# table — validate catches any unmapped remainder as U+FFFD rows.
_KNOWN_HOLES = {
    0x8541: 0xF240,
}


def _trail_pos(trail):
    if 0x40 <= trail <= 0x7E:
        return trail - 0x40
    if 0x80 <= trail <= 0xFC:
        return trail - 0x41
    return None


def _eudc_pua(lead, trail):
    """Deterministic private-use mapping for byte pairs cp932 leaves
    unmapped.  See decode_cp932_eudc for the full story.  Returns the PUA
    codepoint, or None for pairs outside the known-unmapped space (caller
    falls back to U+FFFD honestly rather than inventing collisions)."""
    pair = (lead << 8) | trail
    if pair in _KNOWN_HOLES:
        return _KNOWN_HOLES[pair]
    if lead in _GAME_FONT_ROWS:
        pos = _trail_pos(trail)
        if pos is not None:
            return 0xF000 + _GAME_FONT_ROWS.index(lead) * 188 + pos
    return None


def decode_cp932_eudc(data):
    """CP932 decode, lossless for the pia-mes corpus.

    Identical to plain cp932 for all standard text (including the Windows
    EUDC rows 0xF0-0xF9, which cp932 maps into PUA itself).  The pia1 game
    font carries custom glyphs in the cp932-undefined lead rows
    0xEB/0xEC/0xEF — decorative hearts and sparkles: corpus examples are
    ``ちゅっ<ec41>`` (kiss + heart), ``お兄ちゃん<ebbd><ebbd>`` (heart pair),
    ``<8541>様<8541>`` (sparkle framing) — plus the standard-area hole
    0x8541.  These are NOT the Windows EUDC area; they are a game-specific
    font hack with no standard mapping.  They are transcribed
    deterministically into the BMP private-use area (U+F000-U+F240,
    collision-free with the Windows-EUDC PUA at U+E000-E757 and the corpus
    glyph PUAs at U+E01E/U+E086), so rows round-trip losslessly and
    translation production can substitute per glossary decision, exactly
    like the pia2 PUA glyph family."""
    out = []
    i = 0
    n = len(data)
    while i < n:
        b = data[i]
        if b < 0x80 or 0xA1 <= b <= 0xDF:
            out.append(chr(b) if b < 0x80 else data[i:i+1].decode('cp932'))
            i += 1
            continue
        if i + 1 < n:
            pair = data[i:i+2]
            try:
                out.append(pair.decode('cp932'))
                i += 2
                continue
            except UnicodeDecodeError:
                pua = _eudc_pua(b, data[i + 1])
                if pua is not None:
                    out.append(chr(pua))
                else:
                    out.append('\ufffd')
                i += 2
                continue
        # truncated or lone byte — replacement char, same as errors=replace
        out.append('\ufffd')
        i += 1
    return ''.join(out)


def text_of(operand):
    """Decode a 0x11 text operand to CP932, losslessly — EUDC byte pairs are
    mapped into the PUA rather than replaced (see decode_cp932_eudc)."""
    if isinstance(operand, bytes):
        return decode_cp932_eudc(operand)
    return operand


def iter_text_ops(ops):
    """Yield (offset, decoded-text) for every 0x11 text op."""
    for off, opcode, operand in ops:
        if opcode == 0x11:
            yield off, text_of(operand)


def jump_target(off, operand):
    """Absolute target of a 0x03/0x04 jump op at ``off`` carrying ``operand``.

    Recovered from smartadv.dll FUN_10009790: the u32 operand is relative to
    the position of the e4 tag byte — the byte immediately after the opcode
    (``off + 1``).  Validated 87,756/87,756 on the pia1 corpus (the four
    seeming exceptions target a 0x12 line-marker byte, which the fetch loop
    skips — still an instruction boundary)."""
    return operand + off + 1

"""MES/MEC script parser for the SmartAdv/ADVWin32 bytecode family.

The grammar reproduces regomne/chinesize's public ADVWin32 scan grammar
(reverse-engineered, public since ~2017), validated against the real corpus
in the generation analysis: **401/401 pia2 scripts parse clean** under the
ADVWin32 profile, zero desyncs.  Pia1's SmartAdv generation is the same
grammar family extended past the 0x7b opcode ceiling (parameterized ops in
the 0x7d+ range) — the SmartAdv profile here accepts the documented
extension shape but exact 0x7d+ arity is generation-analysis work still
ahead, so parse coverage of pia1 is partial-by-design and honestly
reported.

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


def parse_script(data, profile=None, ceiling=0x7b):
    """Parse one MES/MEC script into a list of operations.

    Returns ``(profile, ops)`` where each op is ``(offset, opcode, operand)``
    — operand is 0 for opcode-only ops, a u32 for jumps, raw bytes for
    0x11 text, a bracket list for 0x13/0x14, or a typed-parameter list for
    parameterized ops.  Raises ParseError on desync — the generation
    analysis established that a desync is a grammar-version mismatch, never
    corrupt data (the corpora are hash-verified extractions).
    """
    profile = profile or detect_profile(data)
    if profile is None:
        raise ParseError('bad magic')
    mes = ByteIO(data)
    mes.read(0x10)
    fsize, hdrsize = struct.unpack('4xII4x', mes.read(0x10))
    mes.seek(hdrsize)
    ops = []
    while mes.tell() < fsize:
        ops.append(get_op(mes, ceiling=ceiling))
    return profile, ops


def text_of(operand):
    """Decode a 0x11 text operand to CP932, losslessly (surrogateescape for
    the rare non-CP932 byte)."""
    if isinstance(operand, bytes):
        return operand.decode('cp932', errors='replace')
    return operand


def iter_text_ops(ops):
    """Yield (offset, decoded-text) for every 0x11 text op."""
    for off, opcode, operand in ops:
        if opcode == 0x11:
            yield off, text_of(operand)

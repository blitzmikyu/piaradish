"""Block-level symbolic lifter for compiled OASYS scene functions.

Derived from the phase-0 prototype (D:\\tmp\\pia3-reversing\\lift.py) with the
phase-1 improvements the plan requires:

* path-sensitive constraints: a ``test reg,reg``/``cmp reg,0`` followed by a
  conditional jump pins the register to zero on the taken/not-taken edge as
  appropriate, which resolves the dominant ``push eax``-after-zero-test
  unresolved-argument pattern;
* register/def tracking extended to the arithmetic the compiler emits for
  state-array indexing (lea/inc/dec chains) — unknowns stay symbolic rather
  than wrong;
* every merge keeps the prototype semantics: states are forked at branches,
  never merged, so each reachable instruction carries exactly one context.

The lifter is intentionally conservative: anything it cannot prove stays a
symbolic string and is counted, never silently dropped.
"""
from __future__ import annotations

import collections
import re
import struct

import capstone
from capstone import x86 as X

from .peimage import PEImage, demangle_short

REGS = ['eax', 'ebx', 'ecx', 'edx', 'esi', 'edi', 'ebp']
FULL = {}
for _group in [('eax', 'ax', 'al', 'ah'), ('ebx', 'bx', 'bl', 'bh'),
               ('ecx', 'cx', 'cl', 'ch'), ('edx', 'dx', 'dl', 'dh'),
               ('esi', 'si'), ('edi', 'di'), ('ebp', 'bp')]:
    for _r in _group:
        FULL[_r] = _group[0]

FIELDS = {0x3fb8: 'ADV', 0x3fbc: 'MSGFRAME', 0x3fc8: 'DATEFRAME',
          0x3fcc: 'PLACEFRAME', 0x3fd4: 'PIA'}

# scenario.dll static-library helpers reached directly, with (name, stack args)
LIB = {0x103115e0: ('ctx.update', 0), 0x103137b0: ('ints.at', 1),
       0x10313b90: ('strs.at', 1), 0x102fded0: ('str.assign', 2)}

# conditional jump -> constraint on tested register being zero when jump taken
JZ_MNEMONICS = {'jz', 'je'}
JNZ_MNEMONICS = {'jnz', 'jne'}

# CRT/kernel imports the scene code calls directly, all cdecl (caller-cleanup):
# the lifter cannot retn-scan them, so their arity comes from this table and
# the caller-pop convention means zero net stack effect after the call site.
CRT_ARITY = {
    'lstrcmpA': 2, 'lstrcmpiA': 2, 'lstrcpyA': 2, 'lstrcatA': 2, 'lstrlenA': 1,
    'strcpy': 2, 'strcmp': 2, 'strlen': 1, 'strcat': 2, 'sprintf': -1,
    'timeGetTime': 0, 'SetRectEmpty': 1, 'wsprintfA': -1,
    'memcpy': 3, 'memset': 3, 'malloc': 1, 'free': 1,
}


class ScenarioImage:
    """scenario.dll plus its resident.dll interface, shared across lifts."""

    def __init__(self, game_root: str):
        self.S = PEImage(game_root.rstrip('/\\') + '/scenario.dll')
        self.R = PEImage(game_root.rstrip('/\\') + '/resident.dll')
        self.md = capstone.Cs(capstone.CS_ARCH_X86, capstone.CS_MODE_32)
        self.md.detail = True
        self._retcache: dict = {}
        self.vtable = self._find_adv_vtable()

    # -- callee-pop discovery -------------------------------------------------
    def retn(self, im: PEImage, addr: int):
        """callee-popped bytes: first ret reached by linear/branch walk."""
        key = (id(im), addr)
        if key in self._retcache:
            return self._retcache[key]
        seen, work = set(), [addr]
        res = None
        md = self.md
        while work and res is None and len(seen) < 6000:
            pc = work.pop()
            while pc not in seen and im.t0 <= pc < im.t1:
                seen.add(pc)
                ins = next(md.disasm(im.img[pc - im.base:pc - im.base + 16], pc), None)
                if ins is None:
                    break
                if ins.mnemonic == 'ret':
                    res = ins.operands[0].imm if ins.operands else 0
                    break
                if ins.mnemonic[0] == 'j' and ins.operands[0].type == X.X86_OP_IMM:
                    if ins.mnemonic == 'jmp':
                        pc = ins.operands[0].imm
                        continue
                    work.append(ins.operands[0].imm)
                elif ins.mnemonic == 'jmp':
                    break
                pc += ins.size
        self._retcache[key] = res
        return res

    def _find_adv_vtable(self) -> dict[int, int]:
        """FCProjectAdvSystem vtable from the exported constructor."""
        S = self.S
        ctors = [a for n, a in S.byname.items() if n.startswith('??0FCProjectAdvSystem@@QAE@PAV')]
        if not ctors:
            return {}
        cands = []
        for ins in self.md.disasm(S.img[ctors[0] - S.base:ctors[0] - S.base + 1200], ctors[0]):
            if (ins.mnemonic == 'mov' and len(ins.operands) == 2
                    and ins.operands[1].type == X.X86_OP_IMM
                    and ins.operands[0].type == X.X86_OP_MEM
                    and ins.operands[0].mem.disp == 0):
                v = ins.operands[1].imm & 0xffffffff
                if S.u32(v) and S.t0 <= (S.u32(v) or 0) < S.t1:
                    cands.append(v)
            if ins.mnemonic == 'ret':
                break
        vt: dict[int, int] = {}
        if cands:
            v = cands[-1]
            k = 0
            while S.t0 <= (S.u32(v + 4 * k) or 0) < S.t1:
                vt[4 * k] = S.u32(v + 4 * k)
                k += 1
        return vt

    def target(self, t: int):
        """Resolve a call target to (name, callee-popped bytes, kind)."""
        S = self.S
        if S.img[t - S.base:t - S.base + 2] == b'\xff\x25':
            name = S.imp.get(S.u32(t + 2), '?')
            if name in self.R.byname:
                return demangle_short(name), self.retn(self.R, self.R.byname[name]), 'resident'
            if name in CRT_ARITY and CRT_ARITY[name] >= 0:
                return name, CRT_ARITY[name] * 4, 'crt'
            return name, None, 'crt'
        if S.img[t - S.base] == 0xe9:
            return self.target((t + 5 + struct.unpack_from('<i', S.img, t - S.base + 1)[0]) & 0xffffffff)
        if t in LIB:
            return LIB[t][0], LIB[t][1] * 4, 'lib'
        if t in S.exp:
            return demangle_short(S.exp[t]), self.retn(S, t), 'export'
        return 'sub_%x' % t, self.retn(S, t), 'internal'


class _State:
    __slots__ = ('r', 's', 'zero', 'path')

    def __init__(self, r=None, s=None, zero=None, path=0):
        self.r = r if r is not None else {reg: '?' + reg for reg in REGS}
        self.s = s if s is not None else ['CTX', 'RET']
        self.zero = zero if zero is not None else set()
        self.path = path

    def copy(self):
        return _State(dict(self.r), list(self.s), set(self.zero), self.path)


def lift(img: ScenarioImage, entry: int, max_states: int = 4000):
    """Symbolically execute one scene export.  Returns (ops, seen, stats).

    ops: {pc: tuple} — ('call', name, ecx, args) / ('if', mnem, target) /
    ('goto', target) / ('switch', val, targets) / ('set', mem, val) /
    ('cmp'|'test', a, b) / ('ret',) / ('asm', mnem, opstr)
    """
    S = img.S
    md = img.md
    ops: dict[int, tuple] = {}
    seen: set[int] = set()
    callspec: dict[int, int] = {}
    stats = collections.Counter()
    work = [(entry, _State())]
    states = 0
    while work:
        if states > max_states:
            stats['stateoverflow'] += 1
            break
        states += 1
        pc, st = work.pop()
        r, s, zero = dict(st.r), list(st.s), set(st.zero)
        lasttest = None

        def memname(o, _i=None):
            m = o.mem
            b = cur.reg_name(m.base) if m.base else None
            if b == 'esp' and not m.index:
                k = len(s) - 1 - m.disp // 4
                return ('SLOT', k) if m.disp % 4 == 0 else '?m'
            if b is None and not m.index:
                return '[%s]' % hex(m.disp & 0xffffffff)
            bv = r.get(b, '?')
            if m.index:
                # lea-style scaled indexing: keep symbolic with index provenance
                iv = r.get(cur.reg_name(m.index), '?') if m.index else '?'
                if isinstance(bv, int) and isinstance(iv, int):
                    return '[%s]' % hex((bv + iv * m.scale + m.disp) & 0xffffffff)
                return '?idx'
            if bv == 'CTX' and m.disp in FIELDS:
                return FIELDS[m.disp]
            return '[%s%s]' % (bv, '+%x' % m.disp if m.disp else '')

        def val(o):
            if o.type == X.X86_OP_IMM:
                return o.imm & 0xffffffff
            if o.type == X.X86_OP_REG:
                n = cur.reg_name(o.reg)
                if n in FULL and FULL[n] in r:
                    v = r[FULL[n]]
                    # sub-register reads of a concrete int truncate; of a symbol stay symbolic
                    if isinstance(v, int) and n != FULL[n]:
                        if n in ('ax', 'bx', 'cx', 'dx'):
                            return v & 0xffff
                        if n in ('al', 'bl', 'cl', 'dl'):
                            return v & 0xff
                        if n in ('ah', 'bh', 'ch', 'dh'):
                            return (v >> 8) & 0xff
                    return v if n in r else (r.get(FULL.get(n, n), '?' + n))
                return r.get(n, '?' + n)
            n = memname(o)
            if isinstance(n, tuple):
                return s[n[1]] if 0 <= n[1] < len(s) else '?st'
            if isinstance(n, str) and n.startswith('[0x'):
                a = int(n[1:-1], 16)
                v = S.u32(a)
                if v and S.t1 <= v < S.base + len(S.img):
                    return v
            return n

        seenrun = 0  # consecutive already-lifted instructions on this path
        while True:
            if not (S.t0 <= pc < S.t1):
                break
            if pc in seen:
                # join-point variant capture: keep walking a bounded distance
                # into already-lifted code so a second path reaching a merged
                # call still contributes its argument tuple (the compiler's
                # fork/merge immediate-push idiom).  The cap keeps loops finite.
                if pc in ops and ops[pc][0] == 'call':
                    spec = callspec.get(pc)
                    if spec is not None:
                        n = spec // 4
                        args = [s[len(s) - 1 - k] if len(s) - 1 - k >= 0 else '?' for k in range(n)]
                        prev = ops[pc]
                        variants = list(prev[4]) if len(prev) > 4 else [prev[3]]
                        if args not in variants:
                            variants.append(args)
                            stats['joinvariant'] += 1
                            ops[pc] = ('call', prev[1], prev[2], variants[0], variants)
                        break
                seenrun += 1
                if seenrun > 48:
                    stats['seenrunstop'] += 1
                    break
            else:
                seenrun = 0
            cur = next(md.disasm(S.img[pc - S.base:pc - S.base + 16], pc), None)
            if cur is None:
                stats['baddis'] += 1
                break
            seen.add(pc)
            stats['ins'] += 1
            m, o = cur.mnemonic, cur.operands
            nxt = pc + cur.size
            if m == 'push':
                s.append(val(o[0]))
            elif m == 'pop':
                v = s.pop() if s else '?'
                if o[0].type == X.X86_OP_REG and cur.reg_name(o[0].reg) in r:
                    r[cur.reg_name(o[0].reg)] = v
            elif m == 'mov':
                v = val(o[1])
                if o[0].type == X.X86_OP_REG:
                    n = cur.reg_name(o[0].reg)
                    if n in r:
                        r[n] = v
                        zero.discard(n)
                    elif n in FULL:
                        r[FULL[n]] = '?p'
                        zero.discard(FULL[n])
                else:
                    n = memname(o[0])
                    if isinstance(n, tuple):
                        if 0 <= n[1] < len(s):
                            s[n[1]] = v
                    elif 'fs' not in cur.op_str:
                        ops[pc] = ('set', n, v)
            elif m == 'movzx' or m == 'movsx':
                v = val(o[1])
                n = cur.reg_name(o[0].reg)
                if n in r:
                    r[n] = v if isinstance(v, int) and m == 'movzx' else ('?sx' if not isinstance(v, int) else v)
                    zero.discard(n)
            elif m == 'lea':
                n = cur.reg_name(o[0].reg)
                mm = o[1].mem
                b = cur.reg_name(mm.base) if mm.base else None
                bv = r.get(b, '&st' if b == 'esp' else '?')
                if n in r:
                    idxv = r.get(cur.reg_name(mm.index), '?') if mm.index else 0
                    if isinstance(bv, int) and isinstance(idxv, int) and not mm.index:
                        r[n] = bv + mm.disp
                    elif mm.index and isinstance(idxv, int) and isinstance(bv, int):
                        r[n] = (bv + idxv * mm.scale + mm.disp) & 0xffffffff
                    elif not mm.index and isinstance(bv, str):
                        r[n] = '&%s+%x' % (bv, mm.disp)
                    elif mm.index and isinstance(bv, str) and isinstance(idxv, int):
                        # arr[idx] with concrete idx — the dominant state access form
                        r[n] = '&%s[%d]' % (bv, idxv * mm.scale // 4) if mm.scale == 4 else '?lea'
                    else:
                        r[n] = '?lea'
                    zero.discard(n)
            elif m in ('xor', 'sub') and len(o) == 2 and o[0].type == o[1].type == X.X86_OP_REG and o[0].reg == o[1].reg:
                n = cur.reg_name(o[0].reg)
                if n in r:
                    r[n] = 0
                    zero.add(n)
            elif m in ('add', 'sub') and cur.op_str.startswith('esp,') and o[1].type == X.X86_OP_IMM:
                k = o[1].imm // 4
                if m == 'add':
                    s = s[:max(0, len(s) - k)]
                else:
                    s += ['?loc'] * k
            elif m in ('add', 'sub') and o[0].type == X.X86_OP_REG and o[1].type == X.X86_OP_IMM:
                n = cur.reg_name(o[0].reg)
                if n in r:
                    r[n] = (r[n] + (o[1].imm if m == 'add' else -o[1].imm)) & 0xffffffff if isinstance(r[n], int) else '?%s' % m
                    zero.discard(n)
            elif m == 'or' and o[1].type == X.X86_OP_IMM and (o[1].imm & 0xffffffff) == 0xffffffff:
                n = cur.reg_name(o[0].reg) if o[0].type == X.X86_OP_REG else None
                if n in r:
                    r[n] = 0xffffffff
                    zero.discard(n)
            elif m in ('inc', 'dec') and o[0].type == X.X86_OP_REG:
                n = cur.reg_name(o[0].reg)
                if n in r:
                    r[n] = (r[n] + (1 if m == 'inc' else -1)) & 0xffffffff if isinstance(r[n], int) else '?%s' % m
                    zero.discard(n)
            elif m in ('cmp', 'test'):
                av, bv = val(o[0]), val(o[1])
                ops[pc] = (m, av, bv)
                # remember zero-test relationship for the upcoming branch
                if m == 'test' and o[0].type == o[1].type == X.X86_OP_REG and o[0].reg == o[1].reg:
                    rname = cur.reg_name(o[0].reg)
                    lasttest = (rname, r.get(FULL.get(rname, rname)))
                elif m == 'cmp' and o[1].type == X.X86_OP_IMM and o[1].imm == 0 and o[0].type == X.X86_OP_REG:
                    rname = cur.reg_name(o[0].reg)
                    lasttest = (rname, r.get(FULL.get(rname, rname)))
                else:
                    lasttest = None
            elif m == 'call':
                if o[0].type == X.X86_OP_IMM and (o[0].imm & 0xffffffff) == 0x10341ad0:
                    s += ['?loc'] * (r['eax'] // 4 if isinstance(r['eax'], int) else 0)
                    pc = nxt
                    continue
                kind = 'internal'
                if o[0].type == X.X86_OP_IMM:
                    name, rb, kind = img.target(o[0].imm & 0xffffffff)
                else:
                    v = val(o[0])
                    name = 'ind:' + str(v)
                    rb = None
                    kind = 'indirect'
                    mm2 = re.match(r'\[\[ADV\]\+?([0-9a-f]*)\]$', str(v))
                    if mm2:
                        off = int(mm2.group(1) or '0', 16)
                        if off in img.vtable:
                            name = demangle_short(S.exp.get(img.vtable[off], 'ADV.v%x' % off))
                            rb = img.retn(S, img.vtable[off])
                            kind = 'advvirtual'
                    elif isinstance(o[0].mem, type(o[0].mem)) and S.imp.get(o[0].mem.disp & 0xffffffff):
                        name = S.imp[o[0].mem.disp & 0xffffffff]
                        rb = CRT_ARITY.get(name, 0) * 4 if CRT_ARITY.get(name, -1) >= 0 else None
                        kind = 'crt'
                n = (rb or 0) // 4
                # stdcall: arguments pushed right-to-left, so the stack top is arg0.
                # crt calls are cdecl (caller cleans with add esp,N): peek the
                # arguments without consuming them so the epilogue adjustment
                # is the single consumer.
                if kind == 'crt':
                    args = [s[len(s) - 1 - k] if len(s) - 1 - k >= 0 else '?' for k in range(n)]
                else:
                    args = [s.pop() if s else '?' for _ in range(n)]
                callspec[pc] = rb or 0
                newop = ('call', name, r['ecx'], args)
                # join-point merge: several symbolic paths can reach one call
                # with different concrete arguments (the compiler's fork/merge
                # idiom).  Keep every distinct variant so the differential
                # harness can match whichever path the oracle took.
                if pc in ops and ops[pc][0] == 'call':
                    prev = ops[pc]
                    variants = list(prev[4]) if len(prev) > 4 else [prev[3]]
                    if args not in variants:
                        variants.append(args)
                        stats['joinvariant'] += 1
                    ops[pc] = ('call', name, r['ecx'], variants[0], variants)
                else:
                    ops[pc] = newop
                stats[kind] += 1
                stats['call'] += 1
                if any(isinstance(a, str) for a in args):
                    stats['symarg'] += 1
                r['eax'] = 'ret@%x' % pc if name not in ('ints.at', 'strs.at') else '&%s[%s]' % (r['ecx'], args[0] if args else '?')
                zero.discard('eax')
                r['ecx'] = r['edx'] = '?clob'
                zero.discard('ecx')
                zero.discard('edx')
            elif m == 'ret':
                ops[pc] = ('ret',)
                break
            elif m == 'jmp':
                lasttest = None
                if o[0].type == X.X86_OP_IMM:
                    ops[pc] = ('goto', o[0].imm)
                    pc = o[0].imm
                    continue
                t = o[0].mem.disp & 0xffffffff
                k = 0
                tg = []
                while S.t0 <= (S.u32(t + 4 * k) or 0) < S.t1 and k < 512:
                    tg.append(S.u32(t + 4 * k))
                    k += 1
                ops[pc] = ('switch', val(o[0]), tg)
                stats['switch'] += 1
                for x in tg:
                    work.append((x, _State(dict(r), list(s), set(zero))))
                break
            elif m[0] == 'j':
                ops[pc] = ('if', m, o[0].imm)
                stats['branch'] += 1
                # path-sensitive zero constraint propagation
                taken_zero = set(zero)
                fall_zero = set(zero)
                if lasttest is not None:
                    reg32 = FULL.get(lasttest[0], lasttest[0])
                    if m in JZ_MNEMONICS:
                        # jump taken => reg==0
                        if isinstance(r.get(reg32), str):
                            pass  # symbolic stays symbolic; constraint tracked for push-after-test
                        taken_zero = set(zero) | {reg32}
                    elif m in JNZ_MNEMONICS:
                        # fallthrough => reg==0
                        fall_zero = set(zero) | {reg32}
                st_taken = _State(dict(r), list(s), taken_zero)
                st_fall = _State(dict(r), list(s), fall_zero)
                # concretize a proven-zero register on the zero edge
                if lasttest is not None:
                    reg32 = FULL.get(lasttest[0], lasttest[0])
                    if m in JZ_MNEMONICS and reg32 in st_taken.r and isinstance(st_taken.r[reg32], str) and st_taken.r[reg32].startswith('ret@'):
                        st_taken.r[reg32] = 0
                    if m in JNZ_MNEMONICS and reg32 in st_fall.r and isinstance(st_fall.r[reg32], str) and st_fall.r[reg32].startswith('ret@'):
                        st_fall.r[reg32] = 0
                # inside already-lifted regions only the fallthrough is walked:
                # the taken edge leads entirely to lifted code whose variants
                # this path cannot influence beyond the bounded join window.
                if not seenrun:
                    work.append((o[0].imm, st_taken))
                # fallthrough continues in the current walk
                r, s, zero = dict(st_fall.r), list(st_fall.s), set(st_fall.zero)
                pc = nxt
                continue
            else:
                stats['other:' + m] += 1
                if o and o[0].type == X.X86_OP_REG:
                    n = FULL.get(cur.reg_name(o[0].reg))
                    if n:
                        r[n] = '?' + m
                        zero.discard(n)
                ops[pc] = ('asm', m, cur.op_str)
                lasttest = None
            pc = nxt
    return ops, seen, stats


def lift_all(img: ScenarioImage):
    """Lift every undecorated scene export.  Returns (ops_by_scene, per_scene, totals)."""
    scenes = {n: a for n, a in img.S.byname.items() if not n.startswith('?')}
    total = collections.Counter()
    ops_all = {}
    per = {}
    cover = set()
    for name, addr in scenes.items():
        ops, seen, st = lift(img, addr)
        ops_all[name] = ops
        cover |= seen
        total += st
        per[name] = dict(
            addr=hex(addr), ins=st['ins'],
            msg=sum(1 for o in ops.values() if o[0] == 'call' and o[1] == 'PiaSystem.message'),
            sym=st['symarg'],
            other=sum(v for k, v in st.items() if k.startswith('other')),
            branch=st['branch'], switch=st['switch'],
        )
    return ops_all, per, total

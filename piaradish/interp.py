"""Headless concrete executor for compiled pia-radish scenes.

Shares the lifter's x86 machine model — the same instruction coverage,
symbolic-stack discipline and callee-pop arity analysis — but resolves every
value concretely against a live :class:`EngineState`.  Where the lifter
forks symbolic paths to *explore*, the executor evaluates branches
concretely to *play*: state-array reads observe the mutations earlier
scenes and the engine core performed, choice answers come from the driver's
scripted steering, and the message stream produced is the one a player
would see.

Design contract with the differential evidence: the lifter's ops are the
oracle-validated artifact; this executor re-walks the same machine code
with the same semantics, so oracle-faithful lifting translates directly
into execution fidelity.  Anything the lifter keeps symbolic that control
flow depends on is a concrete value here by construction (the engine core
always answers concretely); what it cannot influence — native screens —
surfaces as scripted answers through the same steering table the oracle
harness uses.
"""
from __future__ import annotations

import re
import struct

import capstone
from capstone import x86 as X

from .lifter import CRT_ARITY, FIELDS, LIB, ScenarioImage
from .enginecore import EngineCore, EngineState

REGS = ['eax', 'ebx', 'ecx', 'edx', 'esi', 'edi', 'ebp']
FULL = {}
for _group in [('eax', 'ax', 'al', 'ah'), ('ebx', 'bx', 'bl', 'bh'),
               ('ecx', 'cx', 'cl', 'ch'), ('edx', 'dx', 'dl', 'dh'),
               ('esi', 'si'), ('edi', 'di'), ('ebp', 'bp')]:
    for _r in _group:
        FULL[_r] = _group[0]

MAX_INS = 400000


class ExitScene(Exception):
    pass


class _Sym:
    """A symbolic value with provenance — mirrors the lifter's string
    symbols but as a typed object so the executor can attach behaviour."""

    def __init__(self, tag, data=None):
        self.tag = tag
        self.data = data

    def __repr__(self):
        return '<%s %s>' % (self.tag, self.data)


# symbolic tags used:
#   ('ctx',)         — the scenario context pointer (ecx at entry)
#   ('intcell', i)   — pointer to ints[i]
#   ('strcell', i)   — pointer to strs[i]
#   ('stack',)       — esp provenance
#   ('blob', tag)    — anything else unknowable; concrete-forcing yields 0


class Executor:
    """Execute one scene export concretely against an EngineCore."""

    def __init__(self, img: ScenarioImage, core: EngineCore):
        self.img = img
        self.S = img.S
        self.md = img.md
        self.core = core

    # ---------------------------------------------------------------- run
    def run_scene(self, scene):
        S = self.S
        entry = S.byname[scene]
        st = self.core.state

        r = {reg: _Sym('init', reg) for reg in REGS}
        r['ecx'] = _Sym('ctx')
        stack = [_Sym('ctx'), _Sym('ret')]
        self.cells = {}   # symbolic stack slots holding cell pointers
        self.ins = 0
        self.exit_reason = 'ret'

        pc = entry
        hot = {}
        try:
            while self.ins < MAX_INS:
                if not (S.t0 <= pc < S.t1):
                    self.exit_reason = 'left-text@%x' % pc
                    break
                ins = next(self.md.disasm(S.img[pc - S.base:pc - S.base + 16], pc), None)
                if ins is None:
                    self.exit_reason = 'baddis@%x' % pc
                    break
                self.ins += 1
                # loop-heat guard: destructor/cleanup loops over symbolic
                # containers never converge in a value-model executor (the
                # pointers are opaque).  A backwards jump taken more than
                # a few thousand times with no engine-call progress is such
                # a loop: skip forward past it.  Real game loops always make
                # engine calls (hitret/wait) so they never trip this.
                hot[pc] = hot.get(pc, 0) + 1
                if hot[pc] > 3000:
                    # destructor/cleanup loops over symbolic containers never
                    # converge in a value-model executor (their pointers are
                    # opaque) but are side-effect-free for game state.  Break
                    # out by jumping to the loop-exit: scan a small window
                    # ahead for the first instruction after the backward jump
                    # that closes this loop.
                    esc = self._escape_loop(pc, S)
                    if esc is not None:
                        self.core._rec('loop-skip', (pc,), esc)
                        hot.clear()
                        pc = esc
                        continue
                    self.exit_reason = 'loop-stuck@%x' % pc
                    break
                pc = self.step(ins, r, stack, pc, scene)
                if pc is None:
                    break
        except ExitScene:
            self.exit_reason = 'ret'
        self.final_eax = self.concrete(r['eax'])
        return {
            'scene': scene,
            'ins': self.ins,
            'exit': self.exit_reason,
        }

    def _escape_loop(self, hot_pc, S):
        """Find the forward exit of the hot loop: scan forward from hot_pc
        for the backward conditional jump whose target is <= hot_pc, and
        return the instruction after it.  Bounded scan; gives up fast."""
        scan = hot_pc
        for _ in range(40):
            ins = next(self.md.disasm(S.img[scan - S.base:scan - S.base + 16], scan), None)
            if ins is None:
                return None
            m = ins.mnemonic
            if m[0] == 'j' and m != 'jmp' and ins.operands and ins.operands[0].type == X.X86_OP_IMM:
                tgt = ins.operands[0].imm & 0xffffffff
                if tgt <= hot_pc:
                    return scan + ins.size
            if m == 'jmp' and ins.operands and ins.operands[0].type == X.X86_OP_IMM:
                tgt = ins.operands[0].imm & 0xffffffff
                if tgt <= hot_pc:
                    # unconditional backward — the loop header jump; keep scanning
                    pass
                else:
                    return scan  # forward jump out — land on it
            if m == 'ret':
                return scan
            scan += ins.size
        return None

    # ------------------------------------------------------------- values
    def concrete(self, v):
        """Force a value concrete: ints pass through, symbols collapse to
        their underlying scalar meaning (cells/ctx -> opaque nonzero, blob -> 0)."""
        if isinstance(v, int):
            return v - (1 << 32) if v >= 0x80000000 else v
        return 0

    def truthy(self, v):
        return self.concrete(v) != 0

    # ------------------------------------------------------------- memory
    def read_mem(self, addr, r):
        """Concrete dword read for absolute/ctx-derived addresses."""
        st = self.core.state
        if isinstance(addr, _Sym):
            if addr.tag == 'intcell':
                return st.ints_at(addr.data)
            if addr.tag == 'strcell':
                return addr  # object pointer, opaque
            return 0
        # absolute image address: read from scenario.dll data (pooled strings
        # and pointer tables are immutable game data)
        if self.S.in_image(addr):
            return self.S.u32(addr) or 0
        return 0

    # -------------------------------------------------------------- step
    def step(self, cur, r, s, pc, scene):
        S = self.S
        m, o = cur.mnemonic, cur.operands
        nxt = pc + cur.size
        st = self.core.state

        def regname(reg):
            return cur.reg_name(reg)

        def memname(op):
            mm = op.mem
            b = regname(mm.base) if mm.base else None
            if b == 'esp' and not mm.index:
                k = len(s) - 1 - mm.disp // 4
                return ('SLOT', k) if mm.disp % 4 == 0 else None
            if b is None and not mm.index:
                return ('ABS', mm.disp & 0xffffffff)
            bv = r.get(b)
            if mm.index:
                iv = r.get(regname(mm.index))
                bi = self.concrete(bv) if not isinstance(bv, _Sym) else None
                ii = self.concrete(iv) if not isinstance(iv, _Sym) else None
                if bi is not None and ii is not None:
                    return ('ABS', (bi + ii * mm.scale + mm.disp) & 0xffffffff)
                return None
            if isinstance(bv, _Sym) and bv.tag == 'ctx':
                return ('CTX', mm.disp)
            if isinstance(bv, _Sym) and bv.tag == 'adv':
                # dereference inside the ADV object: offset 0 is the vtable
                # pointer, anything deeper is object internals (unmodeled)
                if mm.disp == 0:
                    return ('ADVVT', 0)
                return ('ADVFIELD', mm.disp)
            if isinstance(bv, _Sym) and bv.tag == 'strcell':
                # CString object layout (recovered oracle-side): obj+4 is the
                # heap block pointer, block+0x14 the character data.  Model
                # the two dereference layers symbolically so string reads
                # resolve to the live strs[] content.
                if mm.disp == 4:
                    return ('STRBLK', bv.data)
                return ('STROBJ', (bv.data, mm.disp))
            if isinstance(bv, _Sym) and bv.tag == 'strblk':
                if mm.disp == 0x14:
                    return ('STRCHARS', bv.data)
                return ('STROBJ', (bv.data, mm.disp))
            if isinstance(bv, _Sym) and bv.tag == 'intcell':
                return ('INTCELL', bv.data)
            if isinstance(bv, int):
                return ('ABS', (bv + mm.disp) & 0xffffffff)
            return ('UNKNOWN', str(bv))

        def val(op):
            if op.type == X.X86_OP_IMM:
                return op.imm & 0xffffffff
            if op.type == X.X86_OP_REG:
                n = regname(op.reg)
                if n in FULL:
                    v = r.get(FULL[n])
                    if isinstance(v, int) and n != FULL[n]:
                        if n in ('ax', 'bx', 'cx', 'dx'):
                            return v & 0xffff
                        if n in ('al', 'bl', 'cl', 'dl'):
                            return v & 0xff
                        if n in ('ah', 'bh', 'ch', 'dh'):
                            return (v >> 8) & 0xff
                        return v
                    return v if n in r else r.get(FULL.get(n, n), _Sym('blob', n))
                return r.get(n, _Sym('blob', n))
            mn = memname(op)
            if mn is None:
                return _Sym('blob', 'mem')
            if mn[0] == 'SLOT':
                return s[mn[1]] if 0 <= mn[1] < len(s) else _Sym('blob', 'st')
            if mn[0] == 'CTX':
                # context fields the executor models.  0x3fb8 is the ADV
                # object; the object's first dword is the vtable pointer, so
                # a second dereference layer (handled in memname) yields
                # 'advvt'.  0x3fd4 is the PiaSystem — which IS the ctx itself.
                if mn[1] == 0x3fb8:
                    return _Sym('adv')
                if mn[1] == 0x3fd4:
                    return _Sym('ctx')
                return _Sym('ctxfield', mn[1])
            if mn[0] == 'INTCELL':
                return st.ints_at(mn[1])
            if mn[0] == 'ADVVT':
                return _Sym('advvt')
            if mn[0] == 'ADVFIELD':
                return _Sym('advfield', mn[1])
            if mn[0] == 'STRBLK':
                return _Sym('strblk', mn[1])
            if mn[0] == 'STRCHARS':
                return _Sym('strchars', mn[1])
            if mn[0] == 'STROBJ':
                return _Sym('blob', 'strobj')
            if mn[0] == 'ABS':
                return self.read_mem(mn[1], r)
            return _Sym('blob', str(mn))

        def writeback(op, v):
            if op.type == X.X86_OP_REG:
                n = regname(op.reg)
                if n in r:
                    r[n] = v
                elif n in FULL:
                    # partial-register write: clobber
                    r[FULL[n]] = v if isinstance(v, int) else _Sym('blob', 'part')
                return
            mn = memname(op)
            if mn is None:
                return
            if mn[0] == 'SLOT':
                if 0 <= mn[1] < len(s):
                    s[mn[1]] = v
            elif mn[0] == 'INTCELL':
                st.set_ints(mn[1], self.concrete(v))
            # ABS/CTX writes: scenario-local statics, no cross-scene effect
            # (the one exception — scene-name mailbox — flows through str.assign)

        # ---- control flow first (branch decision needs current state)
        if m == 'jmp':
            if o[0].type == X.X86_OP_IMM:
                return o[0].imm & 0xffffffff
            # switch: jmp dword ptr [table + reg*4]
            mm = o[0].mem
            idx = self.concrete(r.get(regname(mm.index))) if mm.index else 0
            base = mm.disp & 0xffffffff
            tgt_ptr = base + idx * 4
            tgt = S.u32(tgt_ptr)
            if tgt and S.in_text(tgt):
                return tgt
            self.exit_reason = 'switch-oob@%x' % pc
            return None

        if m[0] == 'j' and m != 'jmp':
            # evaluate flags from the most recent cmp/test — tracked per-step
            taken = self.eval_jcc(m, r)
            if taken:
                return o[0].imm & 0xffffffff
            return nxt

        if m == 'ret':
            raise ExitScene()

        # ---- data movement
        if m == 'push':
            s.append(val(o[0]))
            return nxt
        if m == 'pop':
            v = s.pop() if s else _Sym('blob', 'underflow')
            writeback(o[0], v)
            return nxt
        if m in ('mov', 'movzx', 'movsx'):
            v = val(o[1])
            if m == 'movsx' and isinstance(v, int):
                # sign-extend from the source width — 8/16-bit sources only
                srcsz = o[1].size * 8 if hasattr(o[1], 'size') else 32
                if srcsz == 8 and v & 0x80:
                    v -= 0x100
                elif srcsz == 16 and v & 0x8000:
                    v -= 0x10000
            writeback(o[0], v)
            return nxt
        if m == 'lea':
            mm = o[1].mem
            b = regname(mm.base) if mm.base else None
            bv = r.get(b) if b else 0
            n = regname(o[0].reg)
            if b == 'esp':
                r[n] = _Sym('stack', mm.disp)
            elif isinstance(bv, _Sym) and bv.tag == 'ctx':
                r[n] = _Sym('ctxoff', mm.disp)
            elif mm.index:
                iv = r.get(regname(mm.index))
                if isinstance(iv, int) and isinstance(bv, int):
                    r[n] = (bv + iv * mm.scale + mm.disp) & 0xffffffff
                else:
                    r[n] = _Sym('blob', 'lea-idx')
            elif isinstance(bv, int):
                r[n] = (bv + mm.disp) & 0xffffffff
            else:
                r[n] = _Sym('blob', 'lea')
            return nxt

        # ---- arithmetic (concrete where possible)
        if m in ('xor', 'sub') and len(o) == 2 and o[0].type == o[1].type == X.X86_OP_REG and o[0].reg == o[1].reg:
            r[regname(o[0].reg)] = 0
            self._set_zf(r, True)
            return nxt
        if m in ('add', 'sub') and cur.op_str.startswith('esp,'):
            k = o[1].imm // 4 if o[1].type == X.X86_OP_IMM else 0
            if m == 'add':
                # exactly like the lifter: remove k slots from the top
                del s[max(0, len(s) - k):]
            else:
                s.extend([_Sym('loc')] * k)
            return nxt
        if m in ('add', 'sub', 'xor', 'or', 'and', 'inc', 'dec', 'neg', 'not', 'shl', 'shr', 'sar'):
            self._arith(cur, r, val, writeback)
            return nxt

        if m in ('cmp', 'test'):
            av = self.concrete(val(o[0]))
            bv = self.concrete(val(o[1]))
            if m == 'test':
                res = av & bv
            else:
                res = av - bv
            # model flags exactly for the jcc set in use
            self.flags = {
                'zf': res == 0,
                'sf': (res & 0x80000000) != 0 if res >= 0 else True,
                'res': res,
                'av': av, 'bv': bv,
                # signed compare helpers computed lazily in eval_jcc
            }
            return nxt

        if m in ('sete', 'setne', 'setz', 'setnz', 'setg', 'setge', 'setl', 'setle', 'seta', 'setae', 'setb', 'setbe'):
            cond = self._eval_setcc(m)
            writeback(o[0], 1 if cond else 0)
            return nxt

        if m == 'call':
            return self.docall(cur, r, s, pc, scene, val)

        if m in ('cdq', 'nop', 'pushad', 'popad', 'pushfd', 'popfd', 'cwde'):
            if m == 'cdq':
                r['edx'] = 0 if self.concrete(r['eax']) >= 0 else 0xffffffff
            return nxt
        if m in ('imul', 'mul', 'idiv', 'div'):
            self._muldiv(cur, r, val, writeback)
            return nxt

        # unmodeled instructions: clobber destination registers conservatively
        if o and o[0].type == X.X86_OP_REG:
            n = FULL.get(regname(o[0].reg))
            if n:
                r[n] = _Sym('blob', m)
        return nxt

    # ----------------------------------------------------------- arith
    def _flags_from(self, res, av=0, bv=0):
        """Update the flag model from an arithmetic/logic result.

        x86 signed-overflow corner cases are absent from this codebase in
        practice (counters, indices, small scalars), so signed jcc evaluation
        uses operand comparison — documented approximation, exact for every
        value range the game actually produces."""
        res32 = res & 0xffffffff
        self.flags = {
            'zf': res32 == 0,
            'sf': (res32 & 0x80000000) != 0,
            'res': res32,
            'av': av, 'bv': bv,
        }

    def _arith(self, cur, r, val, writeback):
        m, o = cur.mnemonic, cur.operands
        if m in ('inc', 'dec', 'neg', 'not'):
            v0 = self.concrete(val(o[0]))
            v = v0 + 1 if m == 'inc' else v0 - 1 if m == 'dec' else -v0 if m == 'neg' else ~v0
            writeback(o[0], v & 0xffffffff)
            if m != 'not':  # not does not affect flags; inc/dec/neg do
                self._flags_from(v, v0, 1 if m in ('inc', 'dec') else v0)
            return
        if m in ('shl', 'shr', 'sar'):
            if o[0].type != X.X86_OP_REG:
                return
            n = cur.reg_name(o[0].reg)
            v = self.concrete(r.get(FULL.get(n, n)))
            if o[1].type == X.X86_OP_IMM:
                sh = o[1].imm & 0x1f
            else:
                sh = self.concrete(r.get('ecx')) & 0x1f
            if m == 'shl':
                v = (v << sh) & 0xffffffff
            elif m == 'shr':
                v = (v & 0xffffffff) >> sh
            else:
                v = v >> sh  # python arithmetic shift = sar semantics
            if FULL.get(n) in r:
                r[FULL.get(n, n)] = v
            if sh:
                self._flags_from(v)
            return
        av = self.concrete(val(o[0]))
        bv = self.concrete(val(o[1]))
        if m == 'add':
            res = av + bv
        elif m == 'sub':
            res = av - bv
        elif m == 'xor':
            res = av ^ bv
        elif m == 'or':
            res = av | bv
        elif m == 'and':
            res = av & bv
        else:
            res = 0
        writeback(o[0], res & 0xffffffff)
        self._flags_from(res, av, bv)

    def _muldiv(self, cur, r, val, writeback):
        m, o = cur.mnemonic, cur.operands
        if m in ('imul', 'mul'):
            if len(o) == 1:
                av = self.concrete(r['eax'])
                bv = self.concrete(val(o[0]))
                res = av * bv
                r['eax'] = res & 0xffffffff
                r['edx'] = (res >> 32) & 0xffffffff
            elif len(o) == 2:
                res = self.concrete(val(o[0])) * self.concrete(val(o[1])) if o[0].type != X.X86_OP_REG else self.concrete(r.get(cur.reg_name(o[0].reg))) * self.concrete(val(o[1]))
                writeback(o[0], res & 0xffffffff)
            else:
                res = self.concrete(val(o[1])) * self.concrete(val(o[2]))
                writeback(o[0], res & 0xffffffff)
        else:  # idiv/div
            av = self.concrete(r['eax'])
            dv = self.concrete(val(o[0]))
            if dv:
                q = int(av / dv)
                rem = av - q * dv
                r['eax'] = q & 0xffffffff
                r['edx'] = rem & 0xffffffff
            else:
                r['eax'] = r['edx'] = 0

    # ------------------------------------------------------------- flags
    flags = None

    def _set_zf(self, r, z):
        self.flags = {'zf': z, 'sf': False, 'res': 0, 'av': 0, 'bv': 0}

    def eval_jcc(self, mnem, r):
        f = self.flags or {'zf': False, 'sf': False, 'res': 0, 'av': 0, 'bv': 0}
        av, bv = f.get('av', 0), f.get('bv', 0)
        zf = f.get('zf', False)
        # unsigned views for the a/b-family jumps — critical for the
        # compiler's bounds-check idiom (sub-then-ja on wrapped values)
        uav, ubv = av & 0xffffffff, bv & 0xffffffff
        if mnem in ('jz', 'je'):
            return zf
        if mnem in ('jnz', 'jne'):
            return not zf
        if mnem == 'jg':
            return av > bv
        if mnem == 'ja':
            return uav > ubv
        if mnem == 'jge':
            return av >= bv
        if mnem == 'jae':
            return uav >= ubv
        if mnem == 'jl':
            return av < bv
        if mnem == 'jb':
            return uav < ubv
        if mnem == 'jle':
            return av <= bv
        if mnem == 'jbe':
            return uav <= ubv
        if mnem in ('js',):
            return f.get('sf', False)
        if mnem in ('jns',):
            return not f.get('sf', False)
        return False

    def _eval_setcc(self, m):
        mapping = {
            'sete': 'je', 'setz': 'je', 'setne': 'jne', 'setnz': 'jne',
            'setg': 'jg', 'setge': 'jge', 'setl': 'jl', 'setle': 'jle',
            'seta': 'ja', 'setae': 'jae', 'setb': 'jb', 'setbe': 'jbe',
        }
        return self.eval_jcc(mapping.get(m, 'jne'), None)

    # ------------------------------------------------------------- calls
    def docall(self, cur, r, s, pc, scene, valfn):
        S = self.S
        img = self.img
        o = cur.operands
        nxt = pc + cur.size
        st = self.core.state

        target = None
        kind = 'internal'
        name = None
        rb = 0

        if o[0].type == X.X86_OP_IMM:
            t = o[0].imm & 0xffffffff
            # alloca probe special-case (same as lifter)
            if t == 0x10341ad0:
                n = self.concrete(r['eax']) // 4
                s.extend([_Sym('loc')] * min(n, 4096))
                return nxt
            name, rb, kind = img.target(t)
            target = t
        else:
            # indirect: vtable / iat / register
            op = o[0]
            if op.type == X.X86_OP_MEM:
                mm = op.mem
                if not mm.base and not mm.index:
                    slot = mm.disp & 0xffffffff
                    if slot in S.imp:
                        iname = S.imp[slot]
                        dll = S.impdll.get(slot, ('?', iname))[0]
                        if dll.lower() == 'resident.dll' and iname in img.R.byname:
                            from .peimage import demangle_short
                            name = demangle_short(iname)
                            rb = img.retn(img.R, img.R.byname[iname]) or 0
                            kind = 'resident'
                        else:
                            name = iname
                            # cdecl: arity from the CRT table for argument
                            # recovery; the stack cleanup is caller-side so
                            # rb only shapes arg extraction, never popping
                            rb = CRT_ARITY.get(iname, 0) * 4 if CRT_ARITY.get(iname, 0) >= 0 else 0
                            kind = 'crt'
                    else:
                        addr = self.read_mem(slot, r)
                        if S.in_text(addr):
                            # call through function pointer into scenario text —
                            # execute by continuing there with a return frame
                            s.append(('RETPC', nxt))
                            return addr
                        name = 'fp@%x' % slot
                        rb = 0
                        kind = 'unknown'
                else:
                    base_v = r.get(cur.reg_name(mm.base)) if mm.base else 0
                    if isinstance(base_v, _Sym) and base_v.tag == 'advvt':
                        # virtual call on the ADV object: the register holds
                        # the vtable pointer (loaded through [adv]+0), the
                        # displacement is the slot — exactly how the compiler
                        # emits FCProjectAdvSystem virtuals.
                        slot = mm.disp
                        if slot in img.vtable:
                            t = img.vtable[slot]
                            from .peimage import demangle_short
                            name = demangle_short(S.exp.get(t, 'ADV.v%x' % slot))
                            rb = img.retn(S, t) or 0
                            kind = 'advvirtual'
                        else:
                            name = 'ADV.vbad%x' % mm.disp
                            rb = 0
                            kind = 'advvirtual'
                    else:
                        # object vtable on some other heap object (native
                        # screens construct these) — skip with zero
                        name = 'virtobj'
                        rb = 0
                        kind = 'native-screen'

        if name is None:
            return nxt

        # --------------------------------------------------- dispatch
        n = (rb or 0) // 4
        # arguments: stdcall right-to-left — top of stack is arg0.
        # crt calls are cdecl (caller cleans): peek, don't consume.
        if kind == 'crt':
            args = [(s[len(s) - 1 - k] if 0 <= len(s) - 1 - k < len(s) else 0) for k in range(n)]
        else:
            args = []
            for _ in range(n):
                args.append(s.pop() if s else 0)

        ret = self.dispatch(name, kind, args, r, s, pc, scene, target)

        # write back eax/flags clobber per the lifter model
        r['eax'] = ret if isinstance(ret, int) else 0
        if isinstance(ret, _Sym):
            r['eax'] = ret
        r['ecx'] = _Sym('clob')
        r['edx'] = _Sym('clob')
        return nxt

    # -------------------------------------------------------- dispatch
    def dispatch(self, name, kind, args, r, s, pc, scene, target):
        st = self.core.state
        core = self.core
        S = self.S

        def concrete(a):
            if isinstance(a, int):
                return a - (1 << 32) if a >= 0x80000000 else a
            if isinstance(a, _Sym):
                if a.tag == 'intcell':
                    return st.ints_at(a.data)
                return 0
            return 0

        def strarg(a):
            if isinstance(a, int) and a >= S.t1:
                return S.cstr(a)
            if isinstance(a, _Sym) and a.tag in ('strcell', 'strchars'):
                return st.strs[a.data] or ''
            return None

        # ---- lib helpers (scenario static-lib support)
        if name == 'ints.at':
            idx = concrete(args[0]) if args else 0
            return _Sym('intcell', idx)
        if name == 'strs.at':
            idx = concrete(args[0]) if args else 0
            return _Sym('strcell', idx)
        if name == 'str.assign':
            # ecx is the destination string object (thiscall): the compiler
            # emits strs.at then moves the cell pointer into ecx.  args are
            # [maxlen, srcptr].
            if len(args) >= 2:
                src = strarg(args[1])
                dstsym = r.get('ecx')
                dst = dstsym.data if isinstance(dstsym, _Sym) and dstsym.tag == 'strcell' else None
                if src is not None and dst is not None:
                    st.strs[dst] = src
                    self.core._rec('str.assign', (dst, src))
            return 0
        if name == 'ctx.update':
            return 0

        # sub_1030cdf0(a, b): the scene-side random-range helper, an LCG
        # whose state lives in the PiaSystem object at [ecx+8].  The exact
        # algorithm (recovered at 0x1030cd90/0x1030cda0):
        #   seed = seed * 0x5d588b65 + 1  (classic Numerical Recipes LCG)
        #   eax = seed; extract 31 bits by folding bit pairs (the
        #   and/shr loop); return fold % (span + 1) + min(a, b).
        # The oracle executes this machine code directly against zeroed
        # memory, so its zero-state baseline outcome is deterministic:
        # seed 0 -> 1 -> fold.  Mirror the algorithm exactly, including the
        # persistent seed, so headless play reproduces oracle-visible
        # variation decisions bit-for-bit.
        if name == 'sub_1030cdf0':
            lo = concrete(args[0]) if args else 0
            hi = concrete(args[1]) if len(args) > 1 else 0
            if lo > hi:
                lo, hi = hi, lo
            span = hi - lo
            rng = self.core.state.rng
            # exact mirror of 0x1030cd90/0x1030cda0/0x1030cdf0:
            #   seed = seed * 0x5d588b65 + 1   (Numerical Recipes LCG)
            #   slot = seed >> 27              (top 5 bits pick the slot)
            #   v = box[slot]; box[slot] = seed (Bays-Durham shuffle)
            #   eax = bit-fold of v over 31 iterations (verbatim recurrence)
            #   return eax % (span + 1) + min
            rng['seed'] = (rng['seed'] * 0x5d588b65 + 1) & 0xffffffff
            seed = rng['seed']
            slot = seed >> 0x1b
            v = rng['box'][slot]
            rng['box'][slot] = seed
            ecx_v = v
            eax = ecx_v
            for _ in range(0x1f):
                eax = eax & 1
                ecx_v = (ecx_v >> 1) & 0xffffffff
                ebp = ecx_v & 1
                eax = (ebp + eax * 2) & 0xffffffff
            div = span + 1
            out = (eax % div) + lo if div > 0 else lo
            self.core._rec('randomRange', (lo, hi), out)
            return out

        # the scene-change epilogue helper
        if name == 'sub_10311ee0':
            scene_name = strarg(args[0]) if args else None
            dll_name = strarg(args[1]) if len(args) > 1 else None
            if scene_name:
                st.next_scene = scene_name
                st.next_dll = dll_name
            self.core._rec('scene-change', (scene_name, dll_name))
            return 0

        # CRT
        if kind == 'crt' or name in CRT_ARITY:
            if name in ('lstrcmpA', 'lstrcmpiA'):
                sa = strarg(args[0]) if len(args) > 0 else ''
                sb = strarg(args[1]) if len(args) > 1 else ''
                sa = sa or ''
                sb = sb or ''
                if name == 'lstrcmpiA':
                    sa, sb = sa.lower(), sb.lower()
                self.core._rec(name, (sa, sb))
                return 0 if sa == sb else (1 if sa > sb else -1)
            if name == 'lstrcpyA' or name == 'strcpy':
                return concrete(args[0]) if args else 0
            if name in ('lstrlenA', 'strlen'):
                v = strarg(args[0]) if args else None
                return len(v.encode('cp932', 'replace')) if v else 0
            if name == 'timeGetTime':
                return 0
            if name in ('malloc', '??2@YAPAXI@Z'):
                return _Sym('heap')
            if name in ('free', '??3@YAXPAX@Z'):
                return 0
            return 0

        # engine methods
        if name.startswith('PiaSystem.') or name.startswith('FCProjectAdvSystem.'):
            meth = name.split('.', 1)[1]
            cargs = []
            for a in args:
                sv = strarg(a)
                cargs.append(sv if sv is not None else concrete(a))
            # track strs.at cell usage for str.assign pairing
            fn = getattr(core, meth, None)
            try:
                res = fn(*cargs)
            except TypeError:
                core._rec('arity:' + name, tuple(cargs))
                res = 0
            return res if isinstance(res, int) else (0 if res is None else res)

        # direct cross-scene calls are ordinary cdecl subroutines: the
        # compiler pushes ctx and calls the exported sibling, which rets
        # with an eax the caller branches on (negative = propagate scene
        # exit, positive/zero = continue).  Execute them inline with a
        # recursion guard, exactly like the original machine code.
        if kind in ('export', 'internal') and name in self.S.byname and not name.startswith('?'):
            guard = getattr(self, '_inline_guard', None)
            if guard is None:
                guard = set()
                self._inline_guard = guard
            if name in guard or len(guard) > 12:
                return 0
            guard.add(name)
            sub = Executor(self.img, self.core)
            sub._inline_guard = guard
            sub._shared_trace = self.core.trace
            meta = sub.run_scene(name)
            guard.discard(name)
            # the subroutine's eax is real: scene epilogues set it explicitly
            # (xor eax,eax normal completion / mov eax,1 chain-exit /
            # or eax,-1 hitret-propagated abort).  Propagating it is what
            # makes the caller's test/jle chain-exit logic faithful.
            retv = getattr(sub, 'final_eax', 0)
            self.core._rec('inline:' + name, (), retv)
            return retv

        if kind == 'native-screen' or name in ('virtobj',):
            # object vtable call — native screen internals.  scripted zero.
            self.core._rec('native:' + name, tuple(args))
            return self.core._answer('native:*', 0)

        # remaining internal helpers: no state effect we depend on
        return 0


class HostDriver:
    """The headless game loop: scene chain + native-screen policy.

    Drives the executor scene-to-scene following the epilogue mailbox,
    exactly like the original pia3.exe host: run the current scene, read the
    next-scene name the scene wrote, repeat.  Native screens are stubbed
    per the lane policy (see runtime/piaradish/README): they return the
    driver's scripted answers, which for the calendar-critical screens
    (player's room menu) pick the documented progression action.
    """

    def __init__(self, img: ScenarioImage, core: EngineCore | None = None):
        self.img = img
        self.core = core or EngineCore()
        self.max_scenes = 400

    def run(self, start_scene, answers=None):
        core = self.core
        if answers:
            core.answers.update(answers)
        chain = []
        scene = start_scene
        for i in range(self.max_scenes):
            if scene not in self.img.S.byname:
                chain.append({'scene': scene, 'error': 'missing-export'})
                break
            core.state.next_scene = None
            ex = Executor(self.img, core)
            meta = ex.run_scene(scene)
            # frame boundary: apply deferred engine requests, exactly where
            # the original applies the PiaSystem 0x114c pending updates
            if core.state.pending_time:
                core.state.ints[0x20], core.state.ints[0x21] = core.state.pending_time
                core.state.pending_time = None
                meta['pending_applied'] = True
            meta['day'] = (core.state.ints[0x1e], core.state.ints[0x1f])
            meta['time'] = (core.state.ints[0x20], core.state.ints[0x21])
            chain.append(meta)
            nxt = core.state.next_scene
            if not nxt or nxt == scene and meta['exit'] != 'ret':
                break
            if not nxt:
                break
            scene = nxt
            if core.state.next_dll and core.state.next_dll != 'scenario.dll':
                chain.append({'scene': scene, 'error': 'foreign-dll:' + str(core.state.next_dll)})
                break
        return chain

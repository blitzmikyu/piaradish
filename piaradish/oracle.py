"""x86 emulation oracle for compiled OASYS scene functions.

Runs original scenario.dll machine code in Unicorn with every engine call
intercepted at the call site.  The oracle does not execute a single
instruction of resident.dll: imported engine methods and ADV virtual calls
are skipped by a synthetic return stub, their arguments recovered from the
stack through the same callee-pop analysis the lifter uses.  The scenario
context object is real memory with a real C++ container implementation for
the state arrays (ints/strs), because scene control flow depends on their
contents; everything else is a recorded stub.

This is the behavioural reference the lifted form is validated against: for
the same initial state and the same stubbed engine answers, original code and
lifted code must emit the same engine-call sequence.
"""
from __future__ import annotations

import struct

from unicorn import UC_ARCH_X86, UC_MODE_32, Uc
from unicorn.x86_const import (UC_X86_REG_EAX, UC_X86_REG_EBP, UC_X86_REG_EBX,
                               UC_X86_REG_ECX, UC_X86_REG_EDI, UC_X86_REG_EDX,
                               UC_X86_REG_EIP, UC_X86_REG_ESI, UC_X86_REG_ESP)

from .lifter import LIB, ScenarioImage
from .peimage import demangle_short

# memory map layout (scenario.dll keeps its preferred base)
CTX_BASE = 0x20000000
CTX_SIZE = 0x10000
STACK_BASE = 0x30000000
STACK_SIZE = 0x40000
STACK_TOP = STACK_BASE + STACK_SIZE - 16
HEAP_BASE = 0x40000000
HEAP_SIZE = 0x100000
STUB_BASE = 0x50000000
TRAMP_BASE = 0x50010000
TEB_BASE = 0x50020000

ADV_THIS = HEAP_BASE + 0x1000
ADV_VTBL = HEAP_BASE + 0x2000

INTS_COUNT = 1024
STRS_COUNT = 64
INTS_OFF = 0x18
INTARR_VEC = 0x3fa4  # ebp-relative vector object used by ints.at via ecx=ebp+0x3fa4


class EngineLog:
    def __init__(self):
        self.calls: list[dict] = []

    def add(self, name, args, ecx, pc, stringified):
        self.calls.append({'name': name, 'args': args, 'ecx': ecx, 'pc': pc, 'text': stringified})


class Oracle:
    """Emulate one scene export from scenario.dll."""

    def __init__(self, img: ScenarioImage, *, ints: dict | None = None, answers: dict | None = None,
                 trampolines: bool = False):
        self.img = img
        self.S = img.S
        self.mu = Uc(UC_ARCH_X86, UC_MODE_32)
        self.log = EngineLog()
        self.answers = answers or {}
        self.ints_init = dict(ints or {})
        self.heap_ptr = HEAP_BASE + 0x8000
        self.tramp_ptr = TRAMP_BASE
        self.tramp_for = {}
        # IAT trampoline resolution extends oracle reach into the system
        # scenes (register-indirect CRT calls) but is not yet the validated
        # default: the 2026-12-22 differential baseline ran with import
        # thunks intercepted at the call site only.
        self.use_trampolines = trampolines
        self.stop_reason = None
        self.ins_count = 0
        self.max_ins = 2_000_000
        self.max_calls = 20000
        self._map()
        self._setup_ctx()
        self._install_hooks()

    # ------------------------------------------------------------------ map
    def _map(self):
        mu = self.mu
        S = self.S
        size = (len(S.img) + 0xfff) & ~0xfff
        mu.mem_map(S.base, size)
        mu.mem_write(S.base, bytes(S.img))
        mu.mem_map(CTX_BASE, CTX_SIZE)
        mu.mem_map(STACK_BASE, STACK_SIZE)
        mu.mem_map(HEAP_BASE, HEAP_SIZE)
        mu.mem_map(STUB_BASE, 0x1000)
        mu.mem_map(TRAMP_BASE, 0x10000)
        mu.mem_map(TEB_BASE, 0x1000)
        # resolve imports the way the Windows loader would, except every
        # target is one of our trampolines: each IAT slot gets a unique
        # trampoline address so both `call [iat]` and `mov reg,[iat]; call reg`
        # routes unambiguously identify the imported function.  Without this
        # the raw file IAT holds hint/name garbage and register-indirect CRT
        # calls (the MSVC6 compiler's favourite) escape into the void.
        self.tramp_for = {}
        self.import_at_tramp = {}
        if self.use_trampolines:
            tramp = TRAMP_BASE
            for iat, (dll, name) in S.impdll.items():
                mu.mem_write(tramp, b'\xc3')  # ret — execution never arrives; hook intercepts first
                self.w32(iat, tramp)
                self.import_at_tramp[tramp] = (dll, name)
                tramp += 0x10
                if tramp >= TRAMP_BASE + 0x10000:
                    raise RuntimeError('trampoline region exhausted')
        # single 'ret' instruction used as the universal skip stub
        mu.mem_write(STUB_BASE, b'\xc3')
        # MSVC SEH prologues read fs:[0]/fs:[8] and write fs:[0].  Unicorn's
        # x86-32 emulation uses a flat zero fs base, so those accesses land on
        # linear page 0.  Mapping it makes them harmless: [0] holds the SEH
        # chain terminator and the rest tolerates frame-pointer scribble.
        mu.mem_map(0, 0x1000)
        mu.mem_write(0, struct.pack('<I', 0xffffffff) + b'\0' * 0xffc)

    def _setup_ctx(self):
        mu = self.mu
        S = self.S
        ctx = CTX_BASE
        # ADV object: vtable pointer + backing store
        adv_vtable_src = self._find_adv_vtable_addr()
        # copy the real vtable contents into our heap replica
        entries = []
        for k in range(256):
            v = S.u32(adv_vtable_src + 4 * k)
            entries.append(v if v else 0)
        mu.mem_write(ADV_VTBL, struct.pack('<%dI' % len(entries), *entries))
        mu.mem_write(ADV_THIS, struct.pack('<I', ADV_VTBL))
        # ctx fields
        self.w32(ctx + 0x3fb8, ADV_THIS)      # ADV
        self.w32(ctx + 0x3fd4, ctx)            # PIA -> the PiaSystem is ctx itself
        self.w32(ctx + 0x3fbc, 0)              # MSGFRAME null is fine
        self.w32(ctx + 0x3fc8, 0)
        self.w32(ctx + 0x3fcc, 0)
        # ints: flat array at ctx+0x18 (1024 dwords) AND the vector mirror at
        # ctx+0x3fa4.  ints.at is called with ecx = ebp+0x18 AND ecx = ebp+0x3fa4
        # in different scenes: make the vector object point into the same memory.
        ints_mem = ctx + INTS_OFF
        for k in range(INTS_COUNT):
            self.w32(ints_mem + 4 * k, self.ints_init.get(k, 0))
        # vector object at ctx+0x3fa4: {start, finish, end} MSVC6 vector layout
        vec = ctx + INTARR_VEC
        self.w32(vec + 0, ints_mem)
        self.w32(vec + 4, ints_mem)
        self.w32(vec + 8, ints_mem + 4 * INTS_COUNT)
        # strs vector at ctx+0x24: array of 64 string objects 12 bytes each.
        # MSVC6 CString-flavoured layout recovered from str.assign:
        #   obj+4 -> heap block; block+0x14 -> char data pointer.
        strs_mem = HEAP_BASE + 0x4000
        blk_mem = HEAP_BASE + 0x5000
        dat_mem = HEAP_BASE + 0x7000
        for k in range(STRS_COUNT):
            obj = strs_mem + 12 * k
            blk = blk_mem + 0x20 * k
            dat = dat_mem + 0x100 * k
            self.w32(obj + 0, 0)
            self.w32(obj + 4, blk)       # heap block
            self.w32(obj + 8, 0)
            self.w32(blk + 0x14, dat)    # block+0x14 -> characters
        vec2 = ctx + 0x24
        self.w32(vec2 + 0, strs_mem)
        self.w32(vec2 + 4, strs_mem)
        self.w32(vec2 + 8, strs_mem + 12 * STRS_COUNT)

    def _find_adv_vtable_addr(self):
        S = self.S
        ctors = [a for n, a in S.byname.items() if n.startswith('??0FCProjectAdvSystem@@QAE@PAV')]
        cands = []
        import capstone
        md = capstone.Cs(capstone.CS_ARCH_X86, capstone.CS_MODE_32)
        md.detail = True
        for ins in md.disasm(S.img[ctors[0] - S.base:ctors[0] - S.base + 1200], ctors[0]):
            if (ins.mnemonic == 'mov' and len(ins.operands) == 2
                    and ins.operands[1].type == 2
                    and ins.operands[0].type == 3
                    and ins.operands[0].mem.disp == 0):
                v = ins.operands[1].imm & 0xffffffff
                if S.u32(v) and S.t0 <= (S.u32(v) or 0) < S.t1:
                    cands.append(v)
            if ins.mnemonic == 'ret':
                break
        return cands[-1]

    def w32(self, addr, val):
        self.mu.mem_write(addr, struct.pack('<I', val & 0xffffffff))

    def r32(self, addr):
        return struct.unpack('<I', self.mu.mem_read(addr, 4))[0]

    # ---------------------------------------------------------------- hooks
    def _install_hooks(self):
        from unicorn import UC_HOOK_CODE, UC_HOOK_MEM_READ_UNMAPPED, UC_HOOK_MEM_WRITE_UNMAPPED, UC_HOOK_MEM_FETCH_UNMAPPED, UC_HOOK_INSN_INVALID
        self.mu.hook_add(UC_HOOK_CODE, self._on_code, user_data=self)
        self.mu.hook_add(UC_HOOK_MEM_READ_UNMAPPED | UC_HOOK_MEM_WRITE_UNMAPPED | UC_HOOK_MEM_FETCH_UNMAPPED, self._on_unmapped, user_data=self)
        self.mu.hook_add(UC_HOOK_INSN_INVALID, self._on_invalid, user_data=self)

    def _on_invalid(self, mu, user):
        self.stop_reason = 'invalid-ins@%x' % mu.reg_read(UC_X86_REG_EIP)
        mu.emu_stop()
        return False

    def _on_unmapped(self, mu, access, addr, size, value, user):
        self.stop_reason = 'unmapped-%s@%x eip=%x' % (access, addr, mu.reg_read(UC_X86_REG_EIP))
        mu.emu_stop()
        return False

    # ------------------------------------------------------------- analysis
    def _classify_call(self, pc):
        """Return (target, kind, retbytes, display-name) for the call at pc, or None."""
        S = self.S
        img = self.img
        code = S.read(pc, 8)
        if code is None or len(code) < 5:
            return None
        if code[0] == 0xe8:
            tgt = (pc + 5 + struct.unpack_from('<i', code, 1)[0]) & 0xffffffff
            name, rb, kind = img.target(tgt)
            return tgt, kind, rb, name
        if code[0] == 0xff and code[1] == 0x15:
            # call dword ptr [iat] — import thunk used directly (CRT)
            iat = struct.unpack_from('<I', code, 2)[0]
            name = S.imp.get(iat, 'iat@%x' % iat)
            return iat, 'crt', None, name
        if code[0] == 0xff and code[1] in (0x10, 0x11, 0x12, 0x13, 0x14, 0x15, 0x16, 0x17) or \
           code[0] == 0xff and 0x50 <= code[1] <= 0x57 or code[0] == 0xff and 0x90 <= code[1] <= 0x97:
            # call dword ptr [reg+disp] — virtual call, almost always the ADV vtable
            return None  # handled dynamically in the hook
        return None

    def _vtable_slot(self, pc):
        """For a call dword ptr [reg+disp] at pc, compute the target now."""
        import capstone
        md = capstone.Cs(capstone.CS_ARCH_X86, capstone.CS_MODE_32)
        md.detail = True
        ins = next(md.disasm(self.S.read(pc, 8), pc), None)
        if ins is None:
            return None, None
        op = ins.operands[0]
        if op.type != 3:
            return None, None
        m = op.mem
        regmap = {0: UC_X86_REG_EAX, 1: UC_X86_REG_ECX, 2: UC_X86_REG_EDX, 3: UC_X86_REG_EBX,
                  5: UC_X86_REG_EBP, 6: UC_X86_REG_ESI, 7: UC_X86_REG_EDI}
        base = self.mu.reg_read(regmap.get(m.base, UC_X86_REG_EAX)) if m.base else 0
        addr = (base + m.disp) & 0xffffffff
        tgt = self.r32(addr)
        # which ADV vtable slot?
        slot = None
        if base == ADV_VTBL or (self.r32(ADV_THIS) == base):
            slot = m.disp
        return tgt, (addr, slot, m.disp, base)

    # ------------------------------------------------------------ execution
    def run(self, scene_name):
        S = self.S
        entry = S.byname[scene_name]
        mu = self.mu
        # set up stack: return address points at a magic sentinel we catch
        ret_sentinel = STUB_BASE
        esp = STACK_TOP
        self.w32(esp, ret_sentinel)     # return address (retn pops it after callee frame)
        self.w32(esp + 4, CTX_BASE)     # argument: scenario ctx
        mu.reg_write(UC_X86_REG_ESP, esp)
        mu.reg_write(UC_X86_REG_EBP, 0)
        self.scene = scene_name
        self.done = False
        self._in_hook_call = False
        try:
            mu.emu_start(entry, ret_sentinel)
        except Exception as exc:  # unicorn.UcError and friends
            self.stop_reason = self.stop_reason or 'error: %s' % exc
        if self.stop_reason and 'error' in self.stop_reason:
            pass
        elif mu.reg_read(UC_X86_REG_EIP) == ret_sentinel or self.done:
            self.done = True
        return {
            'scene': scene_name,
            'calls': self.log.calls,
            'stop': self.stop_reason or ('clean' if self.done else 'limit'),
            'ins': self.ins_count,
        }

    def _on_code(self, mu, addr, size, user):
        self.ins_count += 1
        if self.ins_count > self.max_ins:
            self.stop_reason = 'ins-limit'
            mu.emu_stop()
            return
        if getattr(self, 'trace', None) is not None:
            self.trace.append(addr)
        # scene epilogue ret landed on the sentinel: end of emulation
        if addr == STUB_BASE:
            self.done = True
            mu.emu_stop()
            return
        # import trampoline: execution arrived at a resolved import target
        if TRAMP_BASE <= addr < TRAMP_BASE + 0x10000 and addr in self.import_at_tramp:
            dll, name = self.import_at_tramp[addr]
            # attribute to the true call site when it was an indirect route
            sitepc = getattr(self, '_last_indirect_pc', None) or addr
            self._last_indirect_pc = None
            if dll.lower() == 'resident.dll' and name in self.img.R.byname:
                rb = self.img.retn(self.img.R, self.img.R.byname[name]) or 0
                self._skip_engine(mu, sitepc, demangle_short(name), rb)
            else:
                self._do_crt(mu, sitepc, name)
            return
        S = self.S
        # only intercept inside scenario.dll text
        if not S.in_text(addr):
            return
        code = S.read(addr, 8)
        if not code or len(code) < 2:
            return
        # fs:[0] reads — patch to TEB.  unicorn maps fs base 0 by default on
        # linux hosts; if the read faults the unmapped hook stops the run, so
        # instead pre-write at the effective address when fs base is zero.
        if code[0] == 0xe8:
            self._handle_direct_call(mu, addr, code)
        elif code[0] == 0xff:
            self._handle_indirect_call(mu, addr, code)

    # ------------------------------------------------------- call handling
    def _handle_direct_call(self, mu, pc, code):
        tgt = (pc + 5 + struct.unpack_from('<i', code, 1)[0]) & 0xffffffff
        img = self.img
        S = self.S
        # resolved target identity (follow thunks)
        raw = tgt
        while S.img[tgt - S.base] == 0xe9 and S.in_text(tgt):
            tgt = (tgt + 5 + struct.unpack_from('<i', S.img, tgt - S.base + 1)[0]) & 0xffffffff
        is_import_thunk = S.img[tgt - S.base:tgt - S.base + 2] == b'\xff\x25'
        if tgt in LIB:
            self._do_lib(mu, pc, tgt)
            return
        if is_import_thunk:
            iat = S.u32(tgt + 2)
            impname = S.imp.get(iat, '?')
            dll, short = self.img.S.impdll.get(iat, ('?', impname))
            if dll.lower() == 'resident.dll':
                self._skip_engine(mu, pc, demangle_short(impname), self.img.retn(self.img.R, self.img.R.byname.get(impname, 0)) or 0)
                return
            self._do_crt(mu, pc, impname)
            return
        # scenario-internal targets run natively — except exported engine-side
        # helpers in scenario's own static ADV copy that we do NOT intercept
        # (create/destroy etc. mutate internal state we don't model; running
        # them is fine because they only touch heap memory)
        return

    def _handle_indirect_call(self, mu, pc, code):
        # only care about call dword ptr [reg+disp] forms through the ADV vtable
        modrm = code[1]
        if not (0x10 <= modrm <= 0x17 or 0x50 <= modrm <= 0x57 or 0x90 <= modrm <= 0x97 or modrm == 0x15):
            return
        import capstone
        from capstone import x86 as CX
        regmap = {CX.X86_REG_EAX: UC_X86_REG_EAX, CX.X86_REG_ECX: UC_X86_REG_ECX,
                  CX.X86_REG_EDX: UC_X86_REG_EDX, CX.X86_REG_EBX: UC_X86_REG_EBX,
                  CX.X86_REG_EBP: UC_X86_REG_EBP, CX.X86_REG_ESI: UC_X86_REG_ESI,
                  CX.X86_REG_EDI: UC_X86_REG_EDI}
        md = capstone.Cs(capstone.CS_ARCH_X86, capstone.CS_MODE_32)
        md.detail = True
        ins = next(md.disasm(code, pc), None)
        if ins is None or not ins.operands:
            return
        # remember the last indirect call site: when it routes into an import
        # trampoline the trampoline handler attributes the engine call here.
        self._last_indirect_pc = pc
        op = ins.operands[0]
        if op.type != 3 or op.mem.index:
            return
        base = mu.reg_read(regmap.get(op.mem.base, CX.X86_REG_EAX)) if op.mem.base else 0
        eff = (base + op.mem.disp) & 0xffffffff
        # absolute indirect through an import slot: call dword ptr [IAT].
        # intercept at the call site with the imported function's semantics —
        # lstrcmpA answers steer scene flow, so skipping them generically is
        # not neutral.  (With trampolines enabled the IAT holds trampoline
        # addresses and execution would arrive there anyway; intercepting
        # here first is equivalent and keeps pc attribution exact.)
        if not op.mem.base:
            if (eff & 0xffffffff) in self.S.imp:
                impname = self.S.imp[eff]
                dll = self.S.impdll.get(eff, ('?', impname))[0]
                if dll.lower() == 'resident.dll' and impname in self.img.R.byname:
                    rb = self.img.retn(self.img.R, self.img.R.byname[impname]) or 0
                    self._skip_engine(mu, pc, demangle_short(impname), rb)
                else:
                    self._do_crt(mu, pc, impname)
                return
            # absolute indirect through a non-import data pointer: never let a
            # scalar-global byte pattern redirect execution out of the image.
            tgt = self.r32(eff)
            if not self.S.in_text(tgt) and not (TRAMP_BASE <= tgt < TRAMP_BASE + 0x10000):
                self._skip_generic(mu, pc, 'fp@%x' % eff, 0)
                return
        # is this a vtable call on our ADV object?
        adv_vt = self.r32(ADV_THIS)
        if base != adv_vt:
            # virtual call on some other object — vtables of internal classes
            # point into scenario .rdata and their targets are real code; let
            # them run unless they leave the scenario image.
            tgt = self.r32(eff)
            if not self.S.in_text(tgt):
                self._skip_generic(mu, pc, 'virt@%x' % tgt, 0)
            return
        slot = op.mem.disp
        tgt = self.r32(eff)
        name = demangle_short(self.S.exp.get(tgt, 'ADV.v%x' % slot))
        rb = self.img.retn(self.S, tgt) or 0
        self._skip_engine(mu, pc, name, rb)

    # --------------------------------------------------------- skip helpers
    def _read_args(self, mu, count):
        # two interception geometries: at the call site (before the call
        # executes) esp already points at arg0; at a trampoline the call has
        # executed so the return address occupies [esp] and arg0 is [esp+4].
        esp = mu.reg_read(UC_X86_REG_ESP)
        eip = mu.reg_read(UC_X86_REG_EIP)
        base = esp + 4 if TRAMP_BASE <= eip < TRAMP_BASE + 0x10000 else esp
        args = []
        for k in range(count):
            args.append(self.r32(base + 4 * k))
        return args

    def _stringify(self, args):
        out = []
        for a in args:
            t = self.S.cstr(a)
            if t is not None and a >= self.S.t1:
                out.append(t)
            else:
                out.append(a if a < 0x80000000 else a - (1 << 32))
        return out

    def _skip_engine(self, mu, pc, name, retbytes):
        nargs = (retbytes or 0) // 4
        args = self._read_args(mu, nargs)
        text = self._stringify(args)
        ecx = mu.reg_read(UC_X86_REG_ECX)
        self.log.add(name, args, ecx, pc, text)
        if len(self.log.calls) > self.max_calls:
            self.stop_reason = 'call-limit'
            mu.emu_stop()
            return
        # scripted answers keyed by method name or name+pc
        key2 = '%s@%x' % (name, pc)
        if key2 in self.answers:
            ret = self.answers[key2]
        elif self.semantic_queries and name in self.SEMANTIC_METHODS:
            ret = self._semantic_answer(name, args)
        else:
            ret = self.answers.get(name, self.answers.get('*', 0))
        # semantic state effects: calls that mutate engine-visible memory
        # must mutate the oracle's ints[] image too, or later state queries
        # compare executor-truth against oracle-amnesia.  chipAnime's time
        # advancement is the dominant case (work-shift scenes branch on
        # job/love after the time-lapse; without this the oracle sits at
        # morning time while the executor correctly reaches evening).
        if self.semantic_queries:
            self._semantic_effect(name, args)
        self._do_skip(mu, retbytes, ret)

    def _semantic_effect(self, name, args):
        """State mutations mirrored into oracle ints[] memory (semantic mode)."""
        base = CTX_BASE + INTS_OFF

        def wi(idx, val):
            self.w32(base + 4 * idx, val & 0xffffffff)

        def signed(a):
            return a - (1 << 32) if a >= 0x80000000 else a

        meth = name.split('.', 1)[-1]
        cargs = [signed(a) for a in args]
        if meth == 'chipAnime' and len(cargs) >= 5:
            # (name, h1, m1, h2, m2, ...): the time-lapse ends at h2:m2
            h2, m2 = cargs[3], cargs[4]
            if 0 <= h2 < 48 and 0 <= m2 < 120:
                wi(0x20, h2 % 24)
                wi(0x21, m2 % 60)
        elif meth == 'setTime' and len(cargs) >= 3:
            hour, minute, flag = cargs[0] % 24, cargs[1] % 60, cargs[2]
            if flag:
                wi(0x20, hour)
                wi(0x21, minute)
        elif meth == 'setDate' and len(cargs) >= 2:
            wi(0x1e, cargs[0])
            wi(0x1f, cargs[1])
        elif meth == 'setDateTime' and len(cargs) >= 4:
            wi(0x1e, cargs[0])
            wi(0x1f, cargs[1])
            wi(0x20, cargs[2] % 24)
            wi(0x21, cargs[3] % 60)
        elif meth == 'forwardTime' and len(cargs) >= 2 and cargs[1]:
            cur_h = self.r32(base + 4 * 0x20)
            cur_m = self.r32(base + 4 * 0x21)
            total = cur_m + cargs[0]
            carry = int(total / 60)
            wi(0x20, (cur_h + carry) % 24)
            wi(0x21, total - carry * 60)
        elif meth == 'addLove' and len(cargs) >= 2:
            from .enginecore import love_index, LOVE_CLAMP
            c = cargs[0]
            if 1 <= c <= 10:
                cur = self.r32(base + 4 * love_index(c))
                v = cur + cargs[1]
                v = max(0, min(LOVE_CLAMP, v))
                wi(love_index(c), v)
        elif meth in ('addTenderness', 'addStyle', 'addGuts', 'addScholastic',
                      'addStrength', 'addNotoriety', 'addCondition') and cargs:
            idx = {'addStyle': 0x32, 'addTenderness': 0x33, 'addGuts': 0x34,
                   'addScholastic': 0x35, 'addStrength': 0x36, 'addNotoriety': 0x37,
                   'addCondition': 0x38}[meth]
            cur = self.r32(base + 4 * idx)
            wi(idx, min(0x78, cur + cargs[0]))
        elif meth == 'addMoney' and cargs:
            cur = self.r32(base + 4 * 0x28)
            wi(0x28, max(0, min(0x1869f, cur + cargs[0])))
        elif meth == 'actionClear':
            for idx in (0x82, 0x72, 0x71, 0x70, 0x6f, 0x6e):
                wi(idx, 0)

    # ------------------------------------------------------ semantic mode
    # Pure state-query methods the oracle can answer truthfully from its
    # own ints[] memory image instead of a scripted constant.  This is the
    # multi-state-validation enabler: at non-zero initial states a zero
    # scripted answer is the WRONG oracle truth for these queries — the
    # original machine code would compute a nonzero value.  Read-only
    # methods only; anything mutating still falls to the scripted table.
    SEMANTIC_METHODS = frozenset({
        'PiaSystem.isDay', 'PiaSystem.isWeek', 'PiaSystem.isTime',
        'PiaSystem.isDayAfter', 'PiaSystem.isTimeAfter',
        'PiaSystem.job', 'PiaSystem.jobTime',
        'PiaSystem.love', 'PiaSystem.condition', 'PiaSystem.money',
        'PiaSystem.tenderness', 'PiaSystem.style', 'PiaSystem.guts',
        'PiaSystem.scholastic', 'PiaSystem.strength', 'PiaSystem.notoriety',
        'PiaSystem.topLove', 'PiaSystem.parameterCheck',
    })
    semantic_queries = False

    def _semantic_answer(self, name, args):
        """Evaluate a state query against the live ints[] memory."""
        from .enginecore import piadate, weekday_of, sched_base, love_index
        base = CTX_BASE + INTS_OFF

        def ri(idx):
            v = self.r32(base + 4 * idx)
            return v - (1 << 32) if v >= 0x80000000 else v

        def signed(a):
            return a - (1 << 32) if a >= 0x80000000 else a

        month, day, hour, minute = ri(0x1e), ri(0x1f), ri(0x20), ri(0x21)
        meth = name.split('.', 1)[1]
        cargs = [signed(a) for a in args]
        if meth == 'isWeek':
            return 1 if cargs and weekday_of(month, day) == cargs[0] else 0
        if meth == 'isDay':
            if len(cargs) == 2:
                return 1 if month == cargs[0] and day == cargs[1] else 0
            if len(cargs) >= 4:
                dcur = piadate(month, day)
                dlo = piadate(cargs[0], cargs[1])
                dhi = piadate(cargs[2], cargs[3])
                return 1 if dcur and dlo and dlo <= dcur <= (dhi or dlo) else 0
            return 0
        if meth == 'isDayAfter':
            dcur = piadate(month, day)
            dref = piadate(cargs[0], cargs[1]) if len(cargs) >= 2 else 0
            return 1 if dcur and dref and dcur >= dref else 0
        if meth == 'isTime':
            if len(cargs) == 2:
                return 1 if hour == cargs[0] and minute == cargs[1] else 0
            if len(cargs) >= 4:
                cur = hour * 60 + minute
                return 1 if cargs[0] * 60 + cargs[1] <= cur <= cargs[2] * 60 + cargs[3] else 0
            return 0
        if meth == 'isTimeAfter':
            cur = hour * 60 + minute
            return 1 if len(cargs) >= 2 and cur >= cargs[0] * 60 + cargs[1] else 0
        if meth in ('job', 'jobTime'):
            if len(cargs) >= 2:
                d = piadate(cargs[0], cargs[1])
            else:
                d = piadate(month, day)
            if not d:
                return 0
            return ri(sched_base(d) + (2 if meth == 'job' else 1))
        if meth == 'love':
            if len(cargs) == 1:
                c = cargs[0]
                return ri(love_index(c)) if 1 <= c <= 10 else 0
            return 0
        if meth == 'topLove':
            order = [1, 7, 5, 6, 3, 8, 4, 2, 9, 10]
            best, bestv = 1, ri(love_index(1))
            for c in order[1:]:
                v = ri(love_index(c))
                if bestv < v:
                    bestv, best = v, c
            return best
        if meth == 'money':
            return ri(0x28)
        if meth == 'condition':
            return ri(0x38)
        if meth == 'tenderness':
            return ri(0x33)
        if meth == 'style':
            return ri(0x32)
        if meth == 'guts':
            return ri(0x34)
        if meth == 'scholastic':
            return ri(0x35)
        if meth == 'strength':
            return ri(0x36)
        if meth == 'notoriety':
            return ri(0x37)
        return 0

    def _skip_generic(self, mu, pc, name, retbytes):
        self.log.add(name, [], mu.reg_read(UC_X86_REG_ECX), pc, [])
        self._do_skip(mu, retbytes, self.answers.get('*', 0))

    def _do_skip(self, mu, retbytes, retval):
        esp = mu.reg_read(UC_X86_REG_ESP)
        eip = mu.reg_read(UC_X86_REG_EIP)
        if TRAMP_BASE <= eip < TRAMP_BASE + 0x10000:
            # trampoline interception: the call already executed, the return
            # address is on the stack, callee retn pops retbytes more.
            retaddr = self.r32(esp)
            mu.reg_write(UC_X86_REG_ESP, (esp + 4 + (retbytes or 0)) & 0xffffffff)
        else:
            # call-site interception: the call has NOT executed.  emulate the
            # full call+retn sequence: retaddr = instruction after the call,
            # net esp = esp + retbytes (return push cancels its own slot).
            inslen = self._insn_len_at(eip)
            retaddr = (eip + inslen) & 0xffffffff
            mu.reg_write(UC_X86_REG_ESP, (esp + (retbytes or 0)) & 0xffffffff)
        mu.reg_write(UC_X86_REG_EAX, retval & 0xffffffff)
        mu.reg_write(UC_X86_REG_EIP, retaddr)

    def _insn_len_at(self, pc):
        import capstone
        md = capstone.Cs(capstone.CS_ARCH_X86, capstone.CS_MODE_32)
        code = self.S.read(pc, 16)
        ins = next(md.disasm(code, pc), None)
        return ins.size if ins else 5

    # ------------------------------------------------------------- lib/crt
    def _do_lib(self, mu, pc, tgt):
        name, narg = LIB[tgt]
        args = self._read_args(mu, narg)
        ecx = mu.reg_read(UC_X86_REG_ECX)
        ret = 0
        ctx = CTX_BASE
        if name == 'ints.at':
            idx = args[0] if args else 0
            idx = struct.unpack('<i', struct.pack('<I', idx))[0]  # signed
            mem = ctx + INTS_OFF
            ret = mem + 4 * idx
        elif name == 'strs.at':
            idx = args[0] if args else 0
            ret = HEAP_BASE + 0x4000 + 12 * idx
        elif name == 'str.assign':
            # args: maxlen, srcptr — copy bytes through the CString layout:
            # obj+4 -> block, block+0x14 -> character storage.
            obj = ecx
            maxlen, srcp = args[0], args[1]
            data = self.S.read(srcp, maxlen + 1) if self.S.in_image(srcp) else None
            if data is not None:
                nul = data.find(b'\0')
                payload = data[:nul if nul >= 0 else len(data)]
                blk = self.r32(obj + 4)
                dst = self.r32(blk + 0x14) if blk else 0
                if dst:
                    mu.mem_write(dst, payload[:maxlen] + b'\0')
        elif name == 'ctx.update':
            pass
        self.log.add(name, args, ecx, pc, self._stringify(args))
        self._do_skip(mu, narg * 4, ret)

    def _do_crt(self, mu, pc, name):
        # CRT functions the scene code uses directly: lstrcmpA and friends.
        if name in ('lstrcmpA', 'lstrcmpiA'):
            a, b = self._read_args(mu, 2)
            sa = self._read_cstr_any(a) or b''
            sb = self._read_cstr_any(b) or b''
            if name == 'lstrcmpiA':
                sa, sb = sa.lower(), sb.lower()
            ret = 0 if sa == sb else (1 if sa > sb else -1)
            self.log.add(name, [a, b], mu.reg_read(UC_X86_REG_ECX), pc, [sa.decode('cp932', 'replace'), sb.decode('cp932', 'replace')])
            self._do_skip(mu, 8, ret & 0xffffffff)
            return
        # unknown CRT: skip with zero, minimal arity guess (they are cdecl, so
        # the CALLER cleans the stack — retbytes 0 is correct)
        self.log.add('crt:' + name, [], mu.reg_read(UC_X86_REG_ECX), pc, [])
        self._do_skip(mu, 0, 0)

    def _read_cstr_any(self, addr):
        for base, size in ((CTX_BASE, CTX_SIZE), (HEAP_BASE, HEAP_SIZE), (STACK_BASE, STACK_SIZE)):
            if base <= addr < base + size:
                data = bytes(self.mu.mem_read(addr, min(0x1000, base + size - addr)))
                nul = data.find(b'\0')
                return data[:nul if nul >= 0 else len(data)]
        if self.S.in_image(addr):
            return self.S.cstr_bytes(addr)
        return None

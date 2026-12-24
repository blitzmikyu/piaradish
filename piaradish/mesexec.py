"""Execution semantics for the SmartAdv/ADVWin32 bytecode VM family.

Recovered from SYSTEM.UNT (pia2, ADVWin32 generation) machine code —
evidence: Ghidra decompilation of the interpreter objects, documented in
``docs/pia2-mesvm-semantics.md``.  Architecture as recovered:

* The script object is a C++ object whose vtable *is* the engine API
  surface (table at .rdata 0x1004baa4, 91 entries).  The opcode dispatch
  loop (FUN_1001de60) calls ``param_1[0xb] + opcode*4`` — the opcode
  handler table at 0x1005050c indexed directly by the opcode byte.
* The operand pre-scan (FUN_1001d9d0) builds a linked list of typed
  operand nodes from the e2/e3/e4/e5/e6/e7/e8 tags.
* Bracket expressions (op 0x13 statement / 0x14 conditional) evaluate on a
  typed operand frame with operators 0xb0-0xd5 — the operator handler
  table DAT_10050428, each handler decompiled.  The corpus shape census
  (140,903 op-0x13 uses) shows the dominant shapes::

      target-lv  value-expr...  opcb        assignment (opcb x141,554)
      lv expr opcb lv2 expr opcb             chained assignment (C-style)

  opcb pops the rhs value and writes it through the variable reference
  below it — the double-opcb shape ``579 538 12 opcb opcb`` decodes
  unambiguously as ``var538 = 12; var579 = 12`` (C chained assignment),
  which pins the operator's arity and order.  Arithmetic operators are
  RPN binary/unary over the operand frame.
* Variables are physically three stores matching the IScriptRegister
  evidence: vare6 = byte-array flags (vtable +0x48 reads a byte as bool),
  vare7 = dword-array ints (vtable +0x4c), vare8 = interned strings
  (vtable +0x5c, a string pool keyed by id).

Honest-coverage policy: opcodes whose semantics are not yet recovered stop
the unit with ``unimplemented-op:XX`` — the parse-level backend's contract
unchanged; what changed is that the census leaders are implemented and the
stop line moves deep into real game flow.
"""
from __future__ import annotations


def _s32(v):
    v &= 0xffffffff
    return v - (1 << 32) if v >= 0x80000000 else v


def _num(v):
    if isinstance(v, str):
        return 0
    return v or 0


def eval_bracket(vm, entries):
    """Evaluate one bracket expression (op 0x13/0x14 operand).

    Frame model (validated against the chained-assignment shape): tokens
    scan left to right; variable refs push (storeclass, index) references,
    literals push values; operators reduce the top of the frame.  opcb
    pops the rhs value and writes it through the reference slot below,
    leaving the written value as the slot's value (so chained assignments
    compose).  Arithmetic operators dereference their operands eagerly.
    Returns the frame's final top value — the expression result the
    original leaves in object field 0xf4 (the condition register).
    """
    frame = []
    for tag, val in entries:
        if tag in ('u8', 'u16', 'u32'):
            frame.append(('val', val))
        elif tag == 'str':
            if isinstance(val, bytes):
                try:
                    s = val.decode('cp932')
                except UnicodeDecodeError:
                    from .mesparse import decode_cp932_eudc
                    s = decode_cp932_eudc(val)
            else:
                # str operands already decoded — pack substitution writes
                # English caption text into the bracket in place
                s = val
            frame.append(('val', s))
        elif tag in ('vare6', 'vare7', 'vare8'):
            frame.append(('ref', tag, val))
        elif tag.startswith('op'):
            opcode = -val
            _apply_operator(vm, frame, opcode)
        else:
            raise ValueError('bracket entry %r' % (tag,))
    if not frame:
        return 0
    return _value_of(vm, frame[-1])


def _value_of(vm, slot):
    if slot[0] == 'val':
        return slot[1]
    # reference slot: read the variable
    _tag, tag, index = slot
    if tag == 'vare6':
        return vm.flags[index]
    if tag == 'vare7':
        return vm.ints[index]
    return vm.strs[index]


def _write_ref(vm, slot, value):
    _tag, tag, index = slot
    if tag == 'vare6':
        vm.flags[index] = 1 if value else 0
    elif tag == 'vare7':
        vm.ints[index] = _num(value)
    else:
        vm.strs[index] = value


def _apply_operator(vm, frame, opcode):
    """Apply one expression operator to the frame.  Binary operators
    consume the top two slots and push a value slot; unary consume one.
    Assignment (opcb) writes through the reference slot below the rhs.
    Evidence: SYSTEM.UNT operator table, per-opcode decompilation."""
    if opcode == 0xca:
        return
    if opcode == 0xcb:
        # assignment: rhs on top, target reference below.  The written
        # value becomes the slot value (chained assignment composes).
        if len(frame) >= 2:
            rhs = _value_of(vm, frame.pop())
            target = frame[-1]
            if target[0] == 'ref':
                _write_ref(vm, target, rhs)
                frame[-1] = ('val', rhs)
            else:
                frame[-1] = ('val', rhs)
        return

    def binop():
        rhs = _value_of(vm, frame.pop()) if frame else 0
        lhs = _value_of(vm, frame.pop()) if frame else 0
        return lhs, rhs

    def push(v):
        frame.append(('val', v))

    if opcode in (0xb1, 0xb3):  # increment family
        v = _num(_value_of(vm, frame.pop() if frame else ('val', 0)))
        push(v + 1)
        return
    if opcode in (0xb2, 0xb4):  # decrement family
        v = _num(_value_of(vm, frame.pop() if frame else ('val', 0)))
        push(v - 1)
        return
    if opcode == 0xb5:  # negate
        push(-_num(_value_of(vm, frame.pop() if frame else ('val', 0))))
        return
    if opcode == 0xb6:  # bitnot
        push(_s32(~_num(_value_of(vm, frame.pop() if frame else ('val', 0)))))
        return
    if opcode == 0xb7:  # logical not
        push(1 if _num(_value_of(vm, frame.pop() if frame else ('val', 0))) == 0 else 0)
        return

    if opcode in (0xb0, 0xbb):  # add / string concat
        a, b = binop()
        if isinstance(a, str) or isinstance(b, str):
            push(str(a) + str(b))
        else:
            push(_num(a) + _num(b))
        return
    if opcode == 0xbc:
        a, b = binop()
        push(_num(a) - _num(b))
        return
    if opcode == 0xb8:
        a, b = binop()
        push(_num(a) * _num(b))
        return
    if opcode == 0xb9:
        a, b = binop()
        b = _num(b)
        push(0 if b == 0 else int(_num(a) / b))
        return
    if opcode == 0xba:
        a, b = binop()
        b = _num(b)
        if b == 0:
            push(0)
        else:
            q = int(_num(a) / b)
            push(_num(a) - q * b)
        return
    if opcode == 0xbd:
        a, b = binop()
        push(_num(a) << (_num(b) & 0x1f))
        return
    if opcode == 0xbe:
        a, b = binop()
        push((_num(a) & 0xffffffff) >> (_num(b) & 0x1f))
        return
    if opcode == 0xbf:
        a, b = binop()
        push(1 if _s32(_num(a)) < _s32(_num(b)) else 0)
        return
    if opcode == 0xc0:
        a, b = binop()
        push(1 if _s32(_num(a)) <= _s32(_num(b)) else 0)
        return
    if opcode == 0xc1:
        a, b = binop()
        push(1 if _s32(_num(a)) > _s32(_num(b)) else 0)
        return
    if opcode == 0xc2:
        a, b = binop()
        push(1 if _s32(_num(a)) >= _s32(_num(b)) else 0)
        return
    if opcode == 0xc3:
        a, b = binop()
        if isinstance(a, str) or isinstance(b, str):
            push(1 if a == b else 0)
        else:
            # dword arithmetic: variable stores and inline operands are
            # physically 32-bit — negative literals encode as their u32
            # two's-complement (the corpus shape: ``u32:4294967295`` is
            # -1, written by scripts testing the -1 offset parameters).
            # Compare in the signed reading so -1 == 4294967295 exactly
            # like the retail dword compare.
            push(1 if _s32(_num(a)) == _s32(_num(b)) else 0)
        return
    if opcode == 0xc4:
        a, b = binop()
        if isinstance(a, str) or isinstance(b, str):
            push(1 if a != b else 0)
        else:
            push(1 if _s32(_num(a)) != _s32(_num(b)) else 0)
        return
    if opcode == 0xc5:
        a, b = binop()
        push(_num(a) & _num(b))
        return
    if opcode == 0xc6:
        a, b = binop()
        push(_num(a) ^ _num(b))
        return
    if opcode == 0xc7:
        a, b = binop()
        push(_num(a) | _num(b))
        return
    if opcode == 0xc8:
        a, b = binop()
        push(1 if (_num(a) != 0 and _num(b) != 0) else 0)
        return
    if opcode == 0xc9:
        a, b = binop()
        push(1 if (_num(a) != 0 or _num(b) != 0) else 0)
        return
    # compound-assign family inside value position: arithmetic on the top
    # two values (the corpus uses these rarely outside assignment frames).
    compound = {
        0xcc: lambda a, b: a + b,
        0xcd: lambda a, b: a - b,
        0xce: lambda a, b: a * b,
        0xcf: lambda a, b: 0 if b == 0 else int(a / b),
        0xd0: lambda a, b: 0 if b == 0 else a - int(a / b) * b,
        0xd1: lambda a, b: a << (b & 0x1f),
        0xd2: lambda a, b: (a & 0xffffffff) >> (b & 0x1f),
        0xd3: lambda a, b: a & b,
        0xd4: lambda a, b: a ^ b,
    }
    if opcode in compound:
        a, b = binop()
        push(compound[opcode](_num(a), _num(b)))
        return
    if opcode == 0xd5:
        a, b = binop()
        if isinstance(a, str) or isinstance(b, str):
            push(str(a) + str(b))
        else:
            push(_num(a) + _num(b))
        return
    vm.unknown_expr_ops.add(opcode)

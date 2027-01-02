"""Decode 68000 instructions and emit flat, byte-addressed instruction effects."""

from typing import NamedTuple

from deity_informant_ir import Instruction, Op, Opcode as O, Provider, Site, Value

from . import _alu as alu
from ._ir import (
    A,
    CCR,
    D,
    SP,
    SR,
    USP,
    Builder,
    Registers,
    const,
    part,
)

#: Operand kinds: the mode, and past 6 the register of mode 7.
_DN, _AN, _IND, _INC, _DEC, _DISP, _INDEX, _WORD, _LONG, _PC, _PC_INDEX, _IMM = range(12)
_ANY = frozenset(range(12))
_DATA = _ANY - {_AN}
_ALTERABLE = _ANY - {_PC, _PC_INDEX, _IMM}
_DATA_ALTERABLE = _DATA & _ALTERABLE
_MEMORY_ALTERABLE = _DATA_ALTERABLE - {_DN}
_CONTROL = frozenset((_IND, _DISP, _INDEX, _WORD, _LONG, _PC, _PC_INDEX))
_SIZES = (1, 2, 4)


def _undefined(code):
    return NotImplementedError(f"undefined 68000 opcode {code:04x}")


class _Operand(NamedTuple):
    """A register or immediate ``value``, or the ``address`` of one in memory."""

    b: Builder
    width: int
    value: Value | None = None
    address: Value | None = None

    def load(self):
        return self.value or self.b.load(self.address, width=self.width)

    def store(self, value, **order):
        if self.value:
            self.b.move(self.value, value)
        else:
            self.b.store(self.address, value, **order)


def _kind(field):
    mode, register = field >> 3 & 7, field & 7
    return mode + register if mode == 7 else mode


def _indexed(b, base):
    extension = b.immediate(2).offset
    register = (*D, *A)[extension >> 12]
    offset = register if extension & 0x800 else b.sext(part(register, 2), 4)
    return b.add(b.op(O.INT_ADD, base, offset), b.sext(const(extension), 4))


def _address(b, kind, register, width):
    """The address of a memory operand, after its side effect on the register."""
    base = A[register]
    step = 2 if width == 1 and base is SP else width
    if kind == _IND:
        return base
    if kind == _INC:
        address = b.copy(base)
        b.op(O.INT_ADD, base, step, dst=base)
        return address
    if kind == _DEC:
        return b.op(O.INT_SUB, base, step, dst=base)
    if kind in (_WORD, _LONG):
        return b.sext(b.immediate(2 if kind == _WORD else 4), 4)
    if kind in (_PC, _PC_INDEX):
        base = const(b.fall, 4)
    if kind in (_INDEX, _PC_INDEX):
        return _indexed(b, base)
    return b.add(base, b.sext(b.immediate(2), 4))


def _operand(b, code, width, allowed):
    """The operand of an opcode's low six bits."""
    kind, register = _kind(code & 63), code & 7
    if kind not in allowed or (kind == _AN and width == 1):
        raise _undefined(code)
    if kind in (_DN, _AN):
        return _Operand(b, width, part((A if kind else D)[register], width))
    if kind == _IMM:
        return _Operand(b, width, b.immediate(width))
    return _Operand(b, width, address=_address(b, kind, register, width))


def _size(code):
    size = code >> 6 & 3
    if size == 3:
        raise _undefined(code)
    return _SIZES[size]


def _jump(b, target):
    if target.space == "c":
        return Op(O.BRANCH, (), aux=target.offset % b.modulus)
    return Op(O.BRANCHIND, (b.op(O.INT_AND, target, b.modulus - 1),))


def _call(b, target):
    saved = const(b.fall, 4)
    if target.space != "c":
        target = b.op(O.INT_AND, target, b.modulus - 1)
        b.push(saved)
        return Op(O.BRANCHIND, (target,))
    b.push(saved)
    return Op(O.CALL, (saved,), aux=target.offset % b.modulus)


def _return(b):
    return Op(O.RETURN, (b.op(O.INT_AND, b.pull(4), b.modulus - 1),))


def _leave(b, condition):
    """Go to the next instruction where ``condition`` holds."""
    b.ops.append(Op(O.CBRANCH, (condition,), aux=b.fall))


def _set_sr(b, value):
    """The supervisor bit stays set, as a change of stack is not modelled."""
    if value.space == "c" and not value.offset & 0x2000:
        raise NotImplementedError("leaving supervisor mode requires a stack model")
    b.move(SR, b.op(O.INT_OR, b.op(O.INT_AND, value, 0xA71F), 0x2000))


def _set_ccr(b, value):
    b.op(O.INT_AND, part(value, 1), alu.ALL, dst=CCR)


#: The logical operations of line 0.
_LOGIC = {0: O.INT_OR, 1: O.INT_AND, 5: O.INT_XOR}


def _immediate_to_status(b, code, kind):
    if kind not in _LOGIC or code & 0x80:
        raise _undefined(code)
    value = b.immediate(2)
    if code & 0x40:
        if kind == 1 and not value.offset & 0x2000 or kind == 5 and value.offset & 0x2000:
            raise NotImplementedError("leaving supervisor mode requires a stack model")
        _set_sr(b, b.op(_LOGIC[kind], SR, value))
    else:
        _set_ccr(b, b.op(_LOGIC[kind], CCR, part(value, 1)))


def _bit_operation(b, code, number):
    """BTST, BCHG, BCLR or BSET of a long register or a byte in memory."""
    kind, in_register = code >> 6 & 3, not code & 0x38
    allowed = _DATA_ALTERABLE if kind else _DATA if code & 0x100 else _DATA - {_IMM}
    operand = _operand(b, code, 4 if in_register else 1, allowed)
    width = operand.width
    mask = b.op(O.INT_LEFT, const(1, width), b.op(O.INT_AND, number, 8 * width - 1))
    value = operand.load()
    clear = b.op(O.INT_EQUAL, b.op(O.INT_AND, value, mask), 0)
    if kind == 1:
        operand.store(b.op(O.INT_XOR, value, mask))
    elif kind == 2:
        operand.store(b.op(O.INT_AND, value, b.op(O.INT_XOR, mask, -1)))
    elif kind == 3:
        operand.store(b.op(O.INT_OR, value, mask))
    alu.set_flags(b, alu.Z, b.shift(clear, 2))


def _move_peripheral(b, code):
    """MOVEP: alternate bytes."""
    register, width = D[code >> 9 & 7], 4 if code & 0x40 else 2
    address = _address(b, _DISP, code & 7, width)
    for i in range(width):
        at, index = b.add(address, 2 * i) if i else address, width - 1 - i
        if code & 0x80:
            b.store(at, part(register, 1, index))
        else:
            b.move(part(register, 1, index), b.load(at))


def _immediates(b, code):
    """Line 0."""
    kind = code >> 9 & 7
    if code & 0x138 == 0x108:
        return _move_peripheral(b, code)
    if code & 0x100:
        return _bit_operation(b, code, part(D[kind], 1))
    if kind == 4:
        return _bit_operation(b, code, b.immediate(1))
    if kind == 7:
        raise _undefined(code)
    if code & 63 == 0x3C:
        return _immediate_to_status(b, code, kind)
    width = _size(code)
    value = b.immediate(width)
    operand = _operand(b, code, width, _DATA_ALTERABLE)
    return _combine(b, kind, operand, value)


def _combine(b, kind, operand, value):
    """Line 0's operation ``kind`` of an operand with a value."""
    left = operand.load()
    if kind in _LOGIC:
        result = alu.logical(b, b.op(_LOGIC[kind], left, value))
    elif kind == 3:
        result = alu.add(b, left, value)
    else:
        result = alu.subtract(b, left, value, compare=kind == 6)
    if kind != 6:
        operand.store(result, low_first=operand.width == 4)


def _move(b, code):
    """Lines 1 to 3."""
    width = {1: 1, 2: 4, 3: 2}[code >> 12]
    source = _operand(b, code, width, _ANY)
    value = source.load()
    field = (code >> 3 & 0x38) | (code >> 9 & 7)
    kind = _kind(field)
    if kind == _AN:
        if width == 1:
            raise _undefined(code)
        b.move(A[field & 7], b.sext(value, 4))
        return
    if kind in (_INC, _DEC) and value.space == "r":
        value = b.copy(value)
    if kind not in _DATA_ALTERABLE:
        raise _undefined(code)
    target = _operand(b, field, width, _DATA_ALTERABLE)
    target.store(alu.logical(b, value), low_first=width == 4 and kind == _DEC)


def _unary(b, code):
    """NEGX, CLR, NEG, NOT and TST, and the moves of the status register among them."""
    kind = code >> 9 & 7
    if code & 0xC0 == 0xC0:
        return _status(b, code, kind)
    width = _size(code)
    operand = _operand(b, code, width, _DATA_ALTERABLE)
    value = operand.load()
    if kind == 5:
        alu.logical(b, value)
        return None
    if kind == 1:
        result = const(0, width)
        alu.set_flags(b, alu.NZVC, const(alu.Z))
    elif kind == 3:
        result = alu.logical(b, b.op(O.INT_XOR, value, -1))
    else:
        result = alu.subtract(b, const(0, width), value, extend=not kind)
    operand.store(result, low_first=width == 4)
    return None


def _status(b, code, kind):
    if kind == 0:
        operand = _operand(b, code, 2, _DATA_ALTERABLE)
        if operand.address:
            operand.load()
        operand.store(SR)
    elif kind in (2, 3):
        value = _operand(b, code, 2, _DATA).load()
        (_set_ccr if kind == 2 else _set_sr)(b, value)
    elif kind == 5:
        operand = _operand(b, code, 1, _DATA_ALTERABLE)
        value = operand.load()
        alu.logical(b, value)
        operand.store(b.op(O.INT_OR, value, 0x80))
    else:
        raise _undefined(code)


def _move_multiple(b, code):
    width, loading = 4 if code & 0x40 else 2, code & 0x400
    listed = b.immediate(2).offset
    kind, register = _kind(code & 63), code & 7
    allowed = _CONTROL | {_INC} if loading else _CONTROL - {_PC, _PC_INDEX} | {_DEC}
    if kind not in allowed:
        raise _undefined(code)
    chosen = [r for i, r in enumerate((*D, *A)) if listed >> (15 - i if kind == _DEC else i) & 1]
    base = A[register]
    if kind in (_IND, _INC, _DEC):
        address = b.copy(base)
    else:
        address = _address(b, kind, register, width)
    if kind == _DEC:
        for i, source in enumerate(reversed(chosen), 1):
            b.store(b.add(address, -i * width), part(source, width), low_first=width == 4)
        b.op(O.INT_SUB, address, len(chosen) * width, dst=base)
        return
    for i, target in enumerate(chosen):
        at = b.add(address, i * width) if i else address
        if loading:
            b.move(target, b.sext(b.load(at, width=width), 4))
        else:
            b.store(at, part(target, width))
    if kind == _INC:
        b.op(O.INT_ADD, address, len(chosen) * width, dst=base)


def _frame(b, code):
    """LINK, UNLK and MOVE USP."""
    register, kind = A[code & 7], code >> 3 & 3
    if kind == 2:
        offset = b.sext(b.immediate(2), 4)
        b.push(b.copy(register))
        b.move(register, SP)
        b.op(O.INT_ADD, SP, offset, dst=SP)
    elif kind == 3:
        b.move(SP, register)
        b.move(register, b.pull(4))
    elif kind:
        b.move(register, USP)
    else:
        b.move(USP, register)


def _system(b, code):
    """Opcodes 4E40 to 4E7F."""
    if 0x4E50 <= code < 0x4E70:
        return _frame(b, code)
    if code == 0x4E71:
        return None
    if code == 0x4E75:
        return _return(b)
    if code == 0x4E77:
        _set_ccr(b, b.pull(2))
        return _return(b)
    if code < 0x4E50 or code in (0x4E70, 0x4E72, 0x4E73, 0x4E76):
        raise NotImplementedError(f"opcode {code:04x} requires an exception or device model")
    raise _undefined(code)


def _decimal_negate(b, code):
    operand = _operand(b, code, 1, _DATA_ALTERABLE)
    operand.store(alu.decimal(b, const(0), operand.load(), subtracting=True))


def _single_register(b, code):
    """SWAP and EXT."""
    register = D[code & 7]
    if code < 0x4880:
        parts = b.shift(register, 16), b.shift(register, -16)
        b.move(register, alu.logical(b, b.join(*parts)))
    else:
        width = 4 if code & 0x40 else 2
        value = b.sext(part(register, width // 2), width)
        b.move(part(register, width), alu.logical(b, value))


def _miscellaneous(b, code):
    """Line 4."""
    if code & 0x1C0 == 0x1C0:
        address = _operand(b, code, 4, _CONTROL).address
        b.move(A[code >> 9 & 7], address)
    elif code & 0x1C0 == 0x180:
        _operand(b, code, 2, _DATA)
        raise NotImplementedError("CHK requires an exception model")
    elif code == 0x4AFC:
        _emulated(b, code)
    elif code & 0x100:
        raise _undefined(code)
    elif code & 0xFF80 == 0x4E80:
        address = _operand(b, code, 4, _CONTROL).address
        return _jump(b, address) if code & 0x40 else _call(b, address)
    elif code & 0xFFC0 == 0x4E40:
        return _system(b, code)
    elif code & 0xFFF8 in (0x4840, 0x4880, 0x48C0):
        _single_register(b, code)
    elif code & 0xFFC0 == 0x4800:
        _decimal_negate(b, code)
    elif code & 0xFFC0 == 0x4840:
        address = _operand(b, code, 4, _CONTROL).address
        b.push(b.copy(address) if address is SP else address)
    elif code & 0xFB80 == 0x4880:
        _move_multiple(b, code)
    elif code & 0x0E00 in (0x800, 0xC00, 0xE00):
        raise _undefined(code)
    else:
        _unary(b, code)
    return None


def _condition(b, code):
    number = code >> 8 & 15
    return const(1 - number) if number < 2 else alu.condition(b, number)


def _quick(b, code):
    """Line 5: ADDQ, SUBQ, Scc and DBcc."""
    if code & 0xC0 == 0xC0:
        condition = _condition(b, code)
        if code & 0x38 == 8:
            return _decrement_branch(b, code, condition)
        operand = _operand(b, code, 1, _DATA_ALTERABLE)
        if operand.address:
            operand.load()
        operand.store(b.op(O.INT_MULT, condition, 0xFF))
        return None
    width, amount = _size(code), (code >> 9 & 7) or 8
    operand = _operand(b, code, width, _ALTERABLE)
    if code & 0x38 == 8:
        register = A[code & 7]
        b.op(O.INT_SUB if code & 0x100 else O.INT_ADD, register, amount, dst=register)
        return None
    _combine(b, 2 if code & 0x100 else 3, operand, const(amount, width))
    return None


def _decrement_branch(b, code, condition):
    base = const(b.fall, 4)
    target = b.add(base, b.sext(b.immediate(2), 4))
    if condition.space != "c" or condition.offset:
        _leave(b, condition)
    counter = part(D[code & 7], 2)
    b.op(O.INT_SUB, counter, 1, dst=counter)
    more = b.op(O.INT_NOTEQUAL, counter, 0xFFFF)
    return Op(O.CBRANCH, (more,), aux=target.offset % b.modulus)


def _branch(b, code):
    """Line 6: BRA, BSR and Bcc."""
    base, near = const(b.fall, 4), const(code)
    target = b.add(base, b.sext(near if near.offset else b.immediate(2), 4))
    number = code >> 8 & 15
    if number == 0:
        return _jump(b, target)
    if number == 1:
        return _call(b, target)
    return Op(O.CBRANCH, (alu.condition(b, number),), aux=target.offset % b.modulus)


def _quick_move(b, code):
    """Line 7."""
    if code & 0x100:
        raise _undefined(code)
    b.move(D[code >> 9 & 7], alu.logical(b, b.sext(const(code), 4)))


def _pair(b, code, operation, width, **options):
    """An operation of two data registers, or of the memory below two address registers."""
    numbers = code & 7, code >> 9 & 7
    if code & 8:
        low_first = width == 4
        right = b.load(_address(b, _DEC, numbers[0], width), width=width, low_first=low_first)
        address = _address(b, _DEC, numbers[1], width)
        left = b.load(address, width=width, low_first=low_first)
        b.store(address, operation(b, left, right, **options), low_first=low_first)
    else:
        right, left = (part(D[n], width) for n in numbers)
        b.move(left, operation(b, left, right, **options))


def _by_line(b, code, kind, allowed):
    """An operation between a data register and an operand, in either direction."""
    width, register = _size(code), D[code >> 9 & 7]
    if code & 0x100:
        target = _DATA_ALTERABLE if kind == 5 else _MEMORY_ALTERABLE
        _combine(b, kind, _operand(b, code, width, target), part(register, width))
    else:
        value = _operand(b, code, width, allowed).load()
        _combine(b, kind, _Operand(b, width, part(register, width)), value)


def _divide(b, code):
    register = D[code >> 9 & 7]
    divisor = _operand(b, code, 2, _DATA).load()
    result = alu.divide(
        b, register, divisor, signed=code & 0x100, overflow=lambda condition: _leave(b, condition)
    )
    b.move(register, result)


def _or_divide(b, code):
    """Line 8."""
    if code & 0xC0 == 0xC0:
        _divide(b, code)
    elif code & 0x1F0 == 0x100:
        _pair(b, code, alu.decimal, 1, subtracting=True)
    else:
        _by_line(b, code, 0, _DATA)


def _and_multiply(b, code):
    """Line C."""
    register = D[code >> 9 & 7]
    if code & 0xC0 == 0xC0:
        value = _operand(b, code, 2, _DATA).load()
        b.move(register, alu.multiply(b, part(register, 2), value, signed=code & 0x100))
    elif code & 0x1F0 == 0x100:
        _pair(b, code, alu.decimal, 1, subtracting=False)
    elif code & 0x1F8 in (0x140, 0x148, 0x188):
        left = A[code >> 9 & 7] if code & 0x1F8 == 0x148 else register
        right = (A if code & 8 else D)[code & 7]
        saved = b.copy(left)
        b.move(left, right)
        b.move(right, saved)
    else:
        _by_line(b, code, 1, _DATA)


def _add_subtract(b, code):
    """Lines 9 and D."""
    adding = code >> 12 == 13
    if code & 0xC0 == 0xC0:
        value = b.sext(_operand(b, code, 4 if code & 0x100 else 2, _ANY).load(), 4)
        register = A[code >> 9 & 7]
        b.op(O.INT_ADD if adding else O.INT_SUB, register, value, dst=register)
    elif code & 0x130 == 0x100:
        _pair(b, code, alu.add if adding else alu.subtract, _size(code), extend=True)
    else:
        _by_line(b, code, 3 if adding else 2, _ANY)


def _compare(b, code):
    """Line B."""
    if code & 0xC0 == 0xC0:
        value = b.sext(_operand(b, code, 4 if code & 0x100 else 2, _ANY).load(), 4)
        alu.subtract(b, A[code >> 9 & 7], value, compare=True)
    elif code & 0x138 == 0x108:
        width = _size(code)
        right = b.load(_address(b, _INC, code & 7, width), width=width)
        left = b.load(_address(b, _INC, code >> 9 & 7, width), width=width)
        alu.subtract(b, left, right, compare=True)
    elif code & 0x100:
        _by_line(b, code, 5, _DATA)
    else:
        _by_line(b, code, 6, _ANY)


def _shift(b, code):
    """Line E."""
    left = bool(code & 0x100)
    if code & 0xC0 == 0xC0:
        if code & 0x800:
            raise _undefined(code)
        operand, kind = _operand(b, code, 2, _MEMORY_ALTERABLE), code >> 9 & 3
        operand.store(alu.shift(b, kind, operand.load(), const(1), left=left))
        return
    value, number = part(D[code & 7], _size(code)), code >> 9 & 7
    count = b.op(O.INT_AND, part(D[number], 1), 63) if code & 0x20 else const(number or 8)
    b.move(value, alu.shift(b, code >> 3 & 3, value, count, left=left))


def _emulated(_b, code):
    raise NotImplementedError(f"opcode {code:04x} requires an exception model")


_LINES = (
    _immediates,
    _move,
    _move,
    _move,
    _miscellaneous,
    _quick,
    _branch,
    _quick_move,
    _or_divide,
    _add_subtract,
    _emulated,
    _compare,
    _and_multiply,
    _add_subtract,
    _shift,
    _emulated,
)


class M68000(Provider):
    """Lift a single instruction at a caller-supplied site."""

    name = "68000"
    register_bytes = len(Registers().pack())
    #: The longest encoding: an opcode, a long immediate and a long address.
    fetch_bytes = 10
    address_bits = Builder.address_bits

    @staticmethod
    def effects(site: Site, data: bytes) -> Instruction:
        """Consume exactly one instruction from the beginning of data."""
        if not 0 <= site.pc.offset < 1 << M68000.address_bits:
            raise ValueError("PC outside 68000 address space")
        if site.pc.offset & 1:
            raise NotImplementedError("an odd PC requires an exception model")
        b = Builder(site, data)
        code = b.immediate(2, "opcode").offset
        return b.finish(_LINES[code >> 12](b, code))

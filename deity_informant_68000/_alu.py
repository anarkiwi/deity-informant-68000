"""68000 arithmetic and condition codes."""

from deity_informant_ir import Opcode as O

from ._ir import CCR, const, part, top

C, V, Z, N, X = (1 << i for i in range(5))
NZVC = N | Z | V | C
ALL = X | NZVC


def set_flags(b, changed, *parts):
    """Replace the condition codes ``changed`` by the union of ``parts``."""
    if changed != ALL:
        parts = (b.op(O.INT_AND, CCR, ALL & ~changed), *parts)
    b.move(CCR, b.join(*parts) if parts else const(0))


def bit(b, value, number=0):
    """Bit ``number`` of a value, 0 or 1 in a byte."""
    byte = b.shift(part(value, 1, number // 8), -(number % 8))
    return b.op(O.INT_AND, byte, 1)


def sign(b, value):
    return b.shift(top(value), -7)


def negative(b, value):
    return b.shift(sign(b, value), 3)


def zero(b, value, *, sticky=False):
    """Z of a result. A multiple-precision one only clears it."""
    found = b.shift(b.test(O.INT_EQUAL, value, 0), 2)
    return b.op(O.INT_AND, found, CCR) if sticky else found


def logical(b, value):
    """The codes of a moved or logical result, which leave X."""
    set_flags(b, NZVC, negative(b, value), zero(b, value))
    return value


def _arithmetic(b, opcode, left, right, *, extend, changed):
    """A sum or difference. ``left - right`` carries and overflows as the sum of ``right`` and
    the result, which is ``left``, does."""
    result = b.op(opcode, left, right)
    if extend:
        result = b.op(opcode, result, b.zext(bit(b, CCR, 4), left.width))
    total, other = (result, left) if opcode == O.INT_ADD else (left, result)
    x, y, out = top(other), top(right), top(total)
    wrong = b.op(O.INT_AND, b.op(O.INT_XOR, x, out), b.op(O.INT_XOR, y, out))
    overflow = b.op(O.INT_AND, b.shift(wrong, -6), V)
    if extend:
        either = b.op(O.INT_AND, b.op(O.INT_OR, x, y), b.op(O.INT_XOR, out, 0xFF))
        carry = b.shift(b.join(b.op(O.INT_AND, x, y), either), -7)
    else:
        carry = b.test(O.INT_LESS, total, right)
    codes = [negative(b, result), zero(b, result, sticky=extend), overflow, carry]
    if changed & X:
        codes.append(b.shift(carry, 4))
    set_flags(b, changed, *codes)
    return result


def add(b, left, right, *, extend=False):
    return _arithmetic(b, O.INT_ADD, left, right, extend=extend, changed=ALL)


def subtract(b, left, right, *, extend=False, compare=False):
    changed = NZVC if compare else ALL
    return _arithmetic(b, O.INT_SUB, left, right, extend=extend, changed=changed)


def decimal(b, left, right, *, subtracting):
    """ABCD and SBCD. N and V, undefined in the manual, follow the chip: V is a sign the
    decimal adjustment changed, to set in a sum and to clear in a difference."""
    opcode = O.INT_SUB if subtracting else O.INT_ADD
    left, right = b.zext(left, 2), b.zext(right, 2)
    binary = b.op(opcode, b.op(opcode, left, right), b.zext(bit(b, CCR, 4), 2))
    digits = b.op(O.INT_XOR, b.op(O.INT_XOR, left, right), binary)
    half = b.op(O.INT_AND, b.shift(digits, -4), 1)
    if subtracting:
        borrow = b.op(O.INT_AND, b.shift(binary, -8), 1)
        result = b.op(O.INT_SUB, binary, b.op(O.INT_MULT, half, 6))
        result = b.op(O.INT_SUB, result, b.op(O.INT_MULT, borrow, 0x60))
        carry = b.op(O.INT_AND, b.shift(b.join(result, binary), -8), 1)
    else:
        low = b.test(O.INT_LESS, const(9, 2), b.op(O.INT_AND, binary, 15))
        adjust = b.op(O.INT_MULT, b.join(half, b.zext(low, 2)), 6)
        result = b.op(O.INT_ADD, binary, adjust)
        high = b.zext(b.test(O.INT_LESS, const(0x9F, 2), result), 2)
        result = b.op(O.INT_ADD, result, b.op(O.INT_MULT, high, 0x60))
        carry = high
    carry, result = part(carry, 1), part(result, 1)
    adjusted = b.op(O.INT_XOR, part(binary, 1), result)
    changed = b.op(O.INT_AND, adjusted, part(binary, 1) if subtracting else result)
    overflow = b.op(O.INT_AND, b.shift(changed, -6), V)
    codes = negative(b, result), zero(b, result, sticky=True), overflow, carry
    set_flags(b, ALL, *codes, b.shift(carry, 4))
    return result


def multiply(b, left, right, *, signed):
    widen = b.sext if signed else b.zext
    return logical(b, b.op(O.INT_MULT, widen(left, 4), widen(right, 4)))


def _negate_if(b, value, flag):
    """Two's complement where ``flag`` is 1."""
    flag = b.zext(flag, value.width)
    fill = b.op(O.INT_SUB, const(0, value.width), flag)
    return b.op(O.INT_ADD, b.op(O.INT_XOR, value, fill), flag)


def divide(b, dividend, divisor, *, signed, overflow):
    """The remainder and quotient words of a long by a word, by restoring division.

    ``overflow(condition)`` leaves the instruction where a quotient needs more than a word. It
    also takes a zero divisor. The chip then sets N, which the manual leaves undefined.
    """
    if signed:
        signs = sign(b, dividend), sign(b, divisor)
        dividend = _negate_if(b, dividend, signs[0])
        divisor = _negate_if(b, divisor, signs[1])
    set_flags(b, NZVC, const(N | V))
    overflow(b.test(O.INT_LESSEQUAL, divisor, part(dividend, 2, 2)))
    work, step = b.zext(dividend, 8), b.shift(b.zext(divisor, 8), 16)
    for _ in range(16):
        work = b.shift(work, 1)
        fits = b.zext(b.test(O.INT_LESSEQUAL, step, work), 8)
        work = b.op(O.INT_ADD, b.op(O.INT_SUB, work, b.op(O.INT_MULT, step, fits)), fits)
    quotient, remainder = part(work, 2), part(work, 2, 2)
    if signed:
        differ = b.op(O.INT_XOR, *signs)
        limit = b.op(O.INT_ADD, b.zext(differ, 2), 0x7FFF)
        overflow(b.test(O.INT_LESS, limit, quotient))
        quotient = _negate_if(b, quotient, differ)
        remainder = _negate_if(b, remainder, signs[0])
    logical(b, quotient)
    return b.join(b.shift(b.zext(remainder, 4), 16), b.zext(quotient, 4))


def _left(b, value, count, *, arithmetic):
    bits = 8 * value.width
    wide = b.op(O.INT_LEFT, b.zext(value, 8), count)
    result, carry = part(wide, value.width), bit(b, wide, bits)
    if not arithmetic:
        return result, carry, ()
    changes = b.op(O.INT_XOR, value, b.shift(value, 1))
    kept = b.op(O.INT_RIGHT, b.op(O.INT_LEFT, changes, count), count)
    return result, carry, (b.shift(b.test(O.INT_NOTEQUAL, kept, changes), 1),)


def _right(b, value, count, *, arithmetic):
    """An arithmetic shift of a negative value is the complement of its complement's."""
    if arithmetic:
        flag = sign(b, value)
        fill = b.op(O.INT_SUB, const(0, value.width), b.zext(flag, value.width))
        value = b.op(O.INT_XOR, value, fill)
    wide = b.op(O.INT_RIGHT, b.shift(b.zext(value, 8), 1), count)
    result, carry = part(b.shift(wide, -1), value.width), bit(b, wide)
    if arithmetic:
        result = b.op(O.INT_XOR, result, fill)
        shifted = b.test(O.INT_NOTEQUAL, count, 0)
        carry = b.op(O.INT_AND, b.op(O.INT_XOR, carry, flag), shifted)
    return result, carry, ()


def _remainder(b, count, modulus):
    """A count below 64 modulo ``modulus``."""
    if count.space == "c":
        return const(count.offset % modulus)
    for multiple in (4 * modulus, 2 * modulus, modulus):
        if multiple < 64:
            over = b.test(O.INT_LESSEQUAL, const(multiple), count)
            count = b.op(O.INT_SUB, count, b.op(O.INT_MULT, over, multiple))
    return count


def _rotate(b, value, count, *, left, extend):
    bits = 8 * value.width
    if extend:
        value = b.join(b.zext(value, 8), b.shift(b.zext(bit(b, CCR, 4), 8), bits))
    size = bits + extend
    count = _remainder(b, count, size)
    other = b.op(O.INT_SUB, const(size), count)
    counts = (count, other) if left else (other, count)
    result = b.join(b.op(O.INT_LEFT, value, counts[0]), b.op(O.INT_RIGHT, value, counts[1]))
    if extend:
        return part(result, bits // 8), bit(b, result, bits)
    return result, bit(b, result, 0 if left else bits - 1)


def shift(b, kind, value, count, *, left):
    """Shift by a byte count below 64. ``kind`` is 0 arithmetic, 1 logical, 2 through X, 3
    a plain rotation."""
    flags = ()
    moved = b.test(O.INT_NOTEQUAL, count, 0)
    if kind < 2:
        result, carry, flags = (_left if left else _right)(b, value, count, arithmetic=not kind)
        kept = b.op(O.INT_AND, CCR, b.op(O.INT_MULT, b.op(O.INT_XOR, moved, 1), X))
        flags = (*flags, b.shift(carry, 4), kept)
    else:
        result, carry = _rotate(b, value, count, left=left, extend=kind == 2)
        if kind == 2:
            flags = (b.shift(carry, 4),)
        else:
            carry = b.op(O.INT_AND, carry, moved)
    changed = NZVC if kind == 3 else ALL
    set_flags(b, changed, negative(b, result), zero(b, result), carry, *flags)
    return result


def condition(b, number):
    """Whether condition ``number`` above 1 holds, 0 or 1 in a byte."""
    pair = number >> 1
    if pair < 6:
        value = b.op(O.INT_AND, CCR, {1: C | Z, 2: C, 3: Z, 4: V, 5: N}[pair])
    else:
        value = b.op(O.INT_AND, b.op(O.INT_XOR, b.shift(CCR, -2), CCR), V)
        if pair == 7:
            value = b.join(value, b.op(O.INT_AND, CCR, Z))
    return b.test(O.INT_NOTEQUAL if number & 1 else O.INT_EQUAL, value, 0)

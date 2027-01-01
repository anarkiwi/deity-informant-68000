"""Byte-addressed 68000 registers, instruction fetch and IR emission."""

from struct import Struct
from typing import NamedTuple

from deity_informant_ir import Access, Address, Instruction, Op, Opcode as O, Span, Value

#: The 24 address lines.
MOD = 1 << 24
#: The longest encoding: an opcode, a long immediate and a long address.
FETCH_BYTES = 10


class Registers(NamedTuple):
    """The register file: D0 to D7, A0 to A7, the user stack pointer and SR, low byte first.

    A7 is the stack pointer in use.
    """

    d: tuple[int, ...] = (0,) * 8
    a: tuple[int, ...] = (0,) * 8
    usp: int = 0
    sr: int = 0x2700

    def pack(self) -> bytes:
        return _LAYOUT.pack(*self.d, *self.a, self.usp, self.sr)

    @classmethod
    def unpack(cls, data: bytes) -> "Registers":
        values = _LAYOUT.unpack(data)
        return cls(values[:8], values[8:16], *values[16:])


_LAYOUT = Struct("<17IH")
D = tuple(Value("r", 4 * i, 4, ()) for i in range(8))
A = tuple(Value("r", 32 + 4 * i, 4, ()) for i in range(8))
SP = A[7]
USP = Value("r", 64, 4, ())
SR = Value("r", 68, 2, ())
CCR = Value("r", 68, 1, ())


def const(value, width=1, origins=()):
    return Value("c", value % (1 << (8 * width)), width, origins)


def part(value, width, index=0):
    """``width`` bytes of a value from byte ``index``, counting from the least significant."""
    if value.space == "c":
        origins = value.origins[index : index + width]
        return const(value.offset >> (8 * index), width, origins)
    return Value(value.space, value.offset + index, width, ())


def top(value):
    """The most significant byte."""
    return part(value, 1, value.width - 1)


class Builder:
    """Consume the words of one instruction, then collect its operations and accesses."""

    def __init__(self, site, data):
        self.site = site
        self.data = data
        self.size = 0
        self.ops = []
        self.accesses = []
        self.temps = 0

    @property
    def fall(self):
        return (self.site.pc.offset + self.size) % MOD

    def _fetch(self, role):
        if self.size == len(self.data):
            raise ValueError("truncated instruction")
        at = Address(self.site.pc.space, self.fall)
        self.accesses.append(Access(0, self.size, "fetch", role, 1, const(at.offset, 4), MOD, at))
        self.size += 1
        return self.data[self.size - 1], at

    def immediate(self, width, role="operand"):
        """A big-endian operand. Its origins follow the value's bytes, least significant first.
        A byte is the low half of a word."""
        fetched = [self._fetch(role) for _ in range(max(width, 2))]
        value = int.from_bytes(bytes(v for v, _ in fetched), "big")
        return part(const(value, len(fetched), tuple(at for _, at in reversed(fetched))), width)

    def finish(self, transfer):
        pc = self.site.pc
        spans = (Span(pc, min(self.size, MOD - pc.offset)),)
        if pc.offset + self.size > MOD:
            spans += (Span(Address(pc.space, 0), self.fall),)
        last = transfer or Op(O.BRANCH, (), aux=self.fall)
        return Instruction(self.site, spans, (*self.ops, last), tuple(self.accesses))

    def op(self, opcode, left, right=None, *, dst=None):
        if isinstance(right, int):
            right = const(right, left.width)
        if dst is None:
            dst = self.temp(left.width)
        self.ops.append(Op(opcode, (left,) if right is None else (left, right), dst))
        return dst

    def test(self, opcode, left, right):
        """A comparison, 0 or 1 in a byte."""
        return self.op(opcode, left, right, dst=self.temp(1))

    def temp(self, width):
        self.temps += width
        return Value("u", self.temps - width, width, ())

    def move(self, dst, src):
        self.op(O.COPY, src, dst=dst)

    def copy(self, value):
        return self.op(O.COPY, value)

    def zext(self, value, width):
        if value.width == width:
            return value
        if value.space == "c":
            return const(value.offset, width, value.origins)
        return self.op(O.INT_ZEXT, value, dst=self.temp(width))

    def sext(self, value, width):
        if value.width == width:
            return value
        sign = 1 << (8 * value.width - 1)
        if value.space == "c":
            return const((value.offset ^ sign) - sign, width, value.origins)
        flipped = self.op(O.INT_XOR, self.zext(value, width), sign)
        return self.op(O.INT_SUB, flipped, sign)

    def shift(self, value, count):
        """Shift left by a constant, right where it is negative."""
        if not count:
            return value
        return self.op(O.INT_LEFT if count > 0 else O.INT_RIGHT, value, const(abs(count)))

    def join(self, first, *rest):
        for value in rest:
            first = self.op(O.INT_OR, first, value)
        return first

    def add(self, left, right):
        """Add, folding two constants."""
        if isinstance(right, int):
            right = const(right, left.width)
        if left.space == right.space == "c":
            return const(left.offset + right.offset, left.width, left.origins + right.origins)
        return self.op(O.INT_ADD, left, right)

    def _cells(self, address, width):
        """The bus addresses of a big-endian value, from its most significant byte. A word is an
        even byte and the odd one beside it."""
        for i in range(0, width, 2):
            at = self.add(address, i) if i else address
            if at.space == "c":
                at = const(at.offset % MOD, 4, at.origins)
                yield at
                if width > 1:
                    yield const(at.offset | 1, 4, at.origins)
            else:
                at = self.op(O.INT_AND, at, MOD - 1)
                yield at
                if width > 1:
                    yield self.op(O.INT_OR, at, 1)

    def _bus(self, direction, address, value):
        index = len(self.ops)
        ordinal = 0 if index else self.size
        base = Address("m", address.offset) if address.space == "c" else None
        self.accesses.append(Access(index, ordinal, direction, "data", 1, address, MOD, base))
        if direction == "read":
            self.ops.append(Op(O.LOAD, (address,), value))
        else:
            self.ops.append(Op(O.STORE, (address, value)))

    def _order(self, address, width, low_first):
        cells = [(at, width - 1 - i) for i, at in enumerate(self._cells(address, width))]
        return cells[2:] + cells[:2] if low_first else cells

    def load(self, address, width, *, low_first=False):
        """Read into a temporary, a long as two words."""
        value = self.temp(width)
        for at, i in self._order(address, width, low_first):
            self._bus("read", at, part(value, 1, i))
        return value

    def store(self, address, value, *, low_first=False):
        """Write a value, a long as two words."""
        for at, i in self._order(address, value.width, low_first):
            self._bus("write", at, part(value, 1, i))

    def push(self, value, **order):
        self.op(O.INT_SUB, SP, value.width, dst=SP)
        self.store(SP, value, **order)

    def pull(self, width):
        value = self.load(SP, width)
        self.op(O.INT_ADD, SP, width, dst=SP)
        return value

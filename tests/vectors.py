"""Read SingleStepTests' 68000 vectors."""

from struct import Struct
from typing import NamedTuple

from deity_informant_68000 import Registers

_PAIR, _STATE, _CELL = Struct("<II"), Struct("<II19I2II"), Struct("<IH")
_CYCLE, _BUS = Struct("<BI"), Struct("<5I")


class State(NamedTuple):
    """Registers with A7 the stack pointer in use, the address after the prefetched words, and
    memory."""

    registers: Registers
    pc: int
    prefetch: tuple[int, int]
    ram: dict[int, int]


class Case(NamedTuple):
    """One instruction, its data accesses by byte, and whether it made an address error."""

    name: str
    before: State
    after: State
    accesses: list
    misaligned: bool


def _state(data, at):
    _, _, *d, usp, ssp, sr, pc, first, second, count = _STATE.unpack_from(data, at)
    at += _STATE.size
    ram = {}
    for address, word in _CELL.iter_unpack(data[at : at + count * _CELL.size]):
        ram |= {address: word >> 8, address | 1: word & 255}
    stacks = (ssp, usp) if sr & 0x2000 else (usp, ssp)
    registers = Registers(tuple(d[:8]), (*d[8:], stacks[0]), stacks[1], sr)
    return at + count * _CELL.size, State(registers, pc, (first, second), ram)


def _accesses(data, at):
    """The bytes of data accesses, which have function code 1 or 5."""
    _, count = _PAIR.unpack_from(data, at + _PAIR.size)
    at += 2 * _PAIR.size
    accesses, misaligned = [], False
    for _ in range(count):
        kind, _ = _CYCLE.unpack_from(data, at)
        at += _CYCLE.size
        if not kind:
            continue
        code, address, _, upper, lower = _BUS.unpack_from(data, at)
        at += _BUS.size
        misaligned |= kind > 3
        if code & 3 == 1:
            cells = [address & ~1] * upper + [address | 1] * lower
            directions = {1: ["write"], 2: ["read"], 3: ["read", "write"]}.get(kind, [])
            accesses += [(direction, cell) for direction in directions for cell in cells]
    return at, accesses, misaligned


def read(path):
    """Yield the :class:`Case` of each test of a file."""
    data = path.read_bytes()
    _, count = _PAIR.unpack_from(data)
    at = _PAIR.size
    for _ in range(count):
        at += _PAIR.size
        size = int.from_bytes(data[at + 8 : at + 12], "little")
        name = data[at + 12 : at + 12 + size].decode()
        at, before = _state(data, at + 12 + size)
        at, after = _state(data, at)
        at, accesses, misaligned = _accesses(data, at)
        yield Case(name, before, after, accesses, misaligned)

"""Execute the emitted operations and compare them to an independent 68000."""

from collections import defaultdict
from itertools import islice
from pathlib import Path

import capstone
from deity_informant_ir import Address, InstructionEffects, Site, reference as ir
from deity_informant_ir.testing import conform
import pytest

from deity_informant_68000 import FETCH_BYTES, M68000, Registers

from .vectors import read

PROVIDER: InstructionEffects = M68000()
TOP = 1 << 24
SUPERVISOR = 0x2000
VECTORS = Path(__file__).resolve().parents[1] / ".vectors"
REFUSED = set("CHK ILLEGAL_LINEA ILLEGAL_LINEF RESET RTE STOP TRAP TRAPV".split())
PRIVILEGED = set("ANDItoSR EORItoSR ORItoSR MOVEtoSR MOVEfromUSP MOVEtoUSP".split())
FILES = sorted(path.name.partition(".json")[0] for path in VECTORS.glob("*.json.bin"))


def _effects(data, pc=0x1000):
    return PROVIDER.effects(Site(Address("m", pc), "flat", 0), data)


def _execute(data, pc, file, memory):
    """Check the instruction ``data`` starts and run it on the reference interpreter. Return
    the next PC and its data accesses in order."""
    trace = []

    def bus(access, address, value=None):
        trace.append((access.direction, address))
        if value is not None:
            memory[address] = value
        return memory[address]

    block = ir.check(_effects(data, pc), data, M68000)
    return ir.step(block, file, bus, TOP)[0], trace


def _run(text, registers=Registers(), pc=0x1000, ram=()):
    file, memory = bytearray(registers.pack()), defaultdict(int, ram)
    target, trace = _execute(bytes.fromhex(text), pc, file, memory)
    return target, Registers.unpack(bytes(file)), memory, trace


def _compare(case, data, pc, memory):
    """Equal the vector, which fetches operands relative to PC as program and reads a word past
    a MOVEM to registers."""
    code = case.before.prefetch[0]
    file = bytearray(case.before.registers.pack())
    target, trace = _execute(data, pc, file, memory)
    accesses = case.accesses
    if code & 0xFB80 == 0x4C80 or code & 0xFF80 == 0x4C80:
        last = accesses[-2:]
        assert {direction for direction, _ in last} <= {"read"}, case.name
        accesses = accesses[:-2]
    if code & 63 in (0x3A, 0x3B):
        trace = [access for access in trace if access[0] == "write"]
    assert target == (case.after.pc - 4) % TOP, (case.name, pc)
    assert Registers.unpack(bytes(file)) == case.after.registers, case.name
    assert {at: memory[at] for at in case.after.ram} == case.after.ram, case.name
    assert trace == accesses, case.name


def test_vectors_are_present():
    assert len(FILES) == 127 and REFUSED | PRIVILEGED <= set(FILES)


def _cases(name):
    """Each case of a vector file that neither traps nor leaves supervisor state, with its
    address, the bytes there and its memory."""
    for case in read(VECTORS / f"{name}.json.bin"):
        states = case.before.registers.sr & case.after.registers.sr
        if case.misaligned or (name in PRIVILEGED and not states & SUPERVISOR):
            continue
        pc = (case.before.pc - 4) % TOP
        memory = defaultdict(int, case.before.ram)
        for i, word in enumerate(case.before.prefetch):
            memory[(pc + 2 * i) % TOP] = word >> 8
            memory[(pc + 2 * i + 1) % TOP] = word & 255
        yield case, pc, bytes(memory[(pc + i) % TOP] for i in range(FETCH_BYTES)), memory


@pytest.mark.parametrize("name", FILES)
def test_vectors(name):
    compared = 0
    for case, pc, data, memory in _cases(name):
        if name in REFUSED:
            with pytest.raises(NotImplementedError, match="requires"):
                _effects(data, pc)
        else:
            _compare(case, data, pc, memory)
        compared += 1
    assert compared > 300


def _encodings():
    """The first instructions of each vector file that is lifted, at their addresses."""
    for name in sorted(set(FILES) - REFUSED):
        for _, pc, data, _ in islice(_cases(name), 8):
            yield pc, ir.check(_effects(data, pc), data, M68000).code


def test_conformance():
    """The suite then probes the last address, which is odd and so needs an exception model."""
    encodings = list(_encodings())
    assert len(encodings) == 8 * (len(FILES) - len(REFUSED))
    with pytest.raises(NotImplementedError, match="odd PC"):
        conform(M68000, encodings)


def test_opcodes():
    """Capstone knows CAS2 of later chips, and takes a branch to an odd address for a long one."""
    decoder = capstone.Cs(capstone.CS_ARCH_M68K, capstone.CS_MODE_M68K_000)
    differing = set()
    for code in range(0xA000):
        data = code.to_bytes(2, "big") + bytes.fromhex("0004000400040004")
        known = next(decoder.disasm(data, 0x1000), None)
        try:
            _effects(data)
            accepted = True
        except NotImplementedError as error:
            accepted = "undefined" not in str(error)
        if accepted != (known is not None and not known.mnemonic.startswith("dc")):
            differing.add(code)
    assert differing == {0x0CFC, 0x0EFC} | {0x60FF + 0x100 * i for i in range(16)}


@pytest.mark.parametrize("code", ["4afc", "46fc 0700", "027c dfff", "0a7c 2000", "41c0", "4180"])
def test_refused(code):
    with pytest.raises(NotImplementedError):
        _effects(bytes.fromhex(code))


def test_bounds():
    with pytest.raises(NotImplementedError, match="odd PC"):
        _effects(b"\x4e\x71", 0x1001)
    with pytest.raises(ValueError, match="outside"):
        _effects(b"\x4e\x71", TOP)
    with pytest.raises(ValueError, match="truncated"):
        _effects(bytes.fromhex("2039 0012 34"))


def test_wrapping_fetch():
    instruction = _effects(bytes.fromhex("303c 1234"), TOP - 2)
    assert [(s.start.offset, s.length) for s in instruction.bytes] == [(TOP - 2, 2), (0, 2)]
    assert _run("303c 1234", pc=TOP - 2)[:2] == (2, Registers(d=(0x1234, *[0] * 7), sr=0x2700))


def test_longest_encoding():
    target, _, memory, trace = _run("23fc 00000700 ffff8800")
    assert target == 0x1000 + FETCH_BYTES
    assert trace == [("write", 0xFF8800 + i) for i in range(4)] and memory[0xFF8802] == 7


def test_origins():
    """A long immediate and a long address are whole operand fields."""
    values = [
        v for op in _effects(bytes.fromhex("23fc 12345678 00002000")).operations for v in op.inputs
    ]
    immediate = next(
        v for v in values if v.space == "c" and v.width == 4 and v.offset == 0x12345678
    )
    assert [a.offset for a in immediate.origins] == [0x1005, 0x1004, 0x1003, 0x1002]
    address = next(v for v in values if v.space == "c" and v.offset == 0x2000)
    assert [a.offset for a in address.origins] == [0x1009, 0x1008, 0x1007, 0x1006]


def test_transfers():
    call = _effects(bytes.fromhex("4eb9 00012344")).operations[-1]
    assert (call.opcode, call.aux, call.inputs[0].offset) == ("CALL", 0x12344, 0x1006)
    assert [_effects(bytes.fromhex(c)).operations[-1].opcode for c in ("4e90", "4ed0", "4e75")] == [
        "BRANCHIND",
        "BRANCHIND",
        "RETURN",
    ]


def test_registers_round_trip():
    registers = Registers(tuple(range(8)), tuple(range(8, 16)), 16, 0x2704)
    assert len(registers.pack()) == 70 and Registers.unpack(registers.pack()) == registers

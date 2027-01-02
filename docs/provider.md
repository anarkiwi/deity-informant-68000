# 68000 instruction effects

`M68000` subclasses the IR `Provider` and declares `name`, `register_bytes`, `fetch_bytes`
and `address_bits`. `M68000.effects(site, data)` implements the IR v1 `InstructionEffects` protocol.
Supply consecutive bytes in fetch order, including any wrapping tail at
address zero. `FETCH_BYTES` is the longest encoding. The provider consumes one
instruction and preserves the site's mapping and variant. A truncated instruction
raises the IR's `Truncated`, a `ValueError`, and an out-of-range PC raises `ValueError`.

## Supported encodings

All 68000 opcodes are supported in supervisor mode, except those that raise
`NotImplementedError`:

| Refused | Needs |
|---|---|
| CHK, TRAP, TRAPV, RTE, ILLEGAL, lines A and F, an odd PC | an exception model |
| STOP, RESET | an interrupt or device model |
| ANDI, EORI and MOVE to SR with an immediate that clears S | a change of stack |
| Undefined opcodes and address modes | |

These are assumed of a program and not checked:

* It runs in supervisor mode. A computed value moved to SR keeps S set.
* It reads and writes words and longs at even addresses.
* It does not divide by zero. The effects are then those of an overflow.

The effects omit cycle timing, prefetch and the word that a MOVEM to registers reads past its
last. They include the read that CLR, Scc and MOVE from SR make of the memory they write.

## IR conventions

* `Registers` packs D0 to D7, A0 to A7, USP and SR into the register space `r`, low byte first.
  A7 is the stack pointer in use.
* Memory is big-endian and accessed by byte. The bytes of a word are in address order. The
  words of a long are in the chip's order, which for some writes is the low word first.
* Bus addresses are masked to 24 bits and held in 32-bit values.
* Constants in `c` keep the addresses of their operand bytes as origins, in the
  order of the value's bytes. An operand's origins thus descend.
* Fetch spans split at zero. Fetches precede data accesses in operation and ordinal order. Data
  and stack accesses use memory `m`.
* JMP, BSR and JSR with a constant address use `aux` of BRANCH or CALL. CALL's input is the
  saved address. A computed JSR pushes and ends with BRANCHIND. RTS and RTR end with RETURN.
* DBcc and a divide can leave by a CBRANCH to the next instruction before their last operation.

## Verification

The [tests](../tests/test_provider.py) execute the emitted operations on the IR's reference
interpreter for every vector of
[SingleStepTests](https://github.com/SingleStepTests/m68000), generated from MAME's microcoded
68000, and compare registers, memory and the order of data accesses. Vectors that start in user
mode or make an address error are outside the provider's scope. Condition codes the manual leaves
undefined follow the vectors, as does LINK A7, which stores the stack pointer's old value.

The opcodes the provider accepts are compared with those
[Capstone](https://www.capstone-engine.org/) decodes.

The IR's conformance suite also probes each instruction at the last address of memory,
which is odd, so it ends there with the provider's refusal of an odd PC.

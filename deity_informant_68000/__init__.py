"""68000 instruction provider for Deity Informant IR."""

from ._ir import Registers
from .provider import M68000

FETCH_BYTES = M68000.fetch_bytes

__all__ = ["FETCH_BYTES", "M68000", "Registers"]

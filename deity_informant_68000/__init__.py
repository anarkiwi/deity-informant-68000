"""68000 instruction provider for Deity Informant IR."""

from ._ir import FETCH_BYTES, Registers
from .provider import M68000

__all__ = ["FETCH_BYTES", "M68000", "Registers"]

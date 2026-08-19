"""Dominions 6 file checksum ("domsum").

Every .2h and .trn ends with a u16 trailer: a table-driven rolling sum of all
bytes before it. The game's host/--verify path enforces it ("Error: corrupted
file"), while the interactive client is tolerant. Reverse-engineered from
Dominions6.exe (the verify routine):

    acc = 0
    for b in data[:-2]:
        acc = (acc + TABLE[(acc + b) & 0xFF]) & 0xFFFFFFFF
    trailer u16 == acc & 0xFFFF

TABLE is 256 u32 constants embedded in the game binary (a fixed random-number
table), bundled here as data/domsum_table.bin.  ftherlnd does not carry the
trailer.  Any tool that edits a .2h must call fix_trailer() afterwards or the
edited file will be rejected at hosting time.
"""
from __future__ import annotations

import os
import struct

_TABLE = None


def _table():
    global _TABLE
    if _TABLE is None:
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        path = os.path.join(here, "data", "domsum_table.bin")
        with open(path, "rb") as f:
            _TABLE = struct.unpack("<256I", f.read(1024))
    return _TABLE


def domsum(data: bytes) -> int:
    """The rolling checksum of `data` (the file content WITHOUT its trailer)."""
    t = _table()
    acc = 0
    for b in data:
        acc = (acc + t[(acc + b) & 0xFF]) & 0xFFFFFFFF
    return acc & 0xFFFF


def check(data: bytes) -> bool:
    """True if a whole .2h/.trn image has a valid trailer."""
    if len(data) < 2:
        return False
    want = struct.unpack_from("<H", data, len(data) - 2)[0]
    return domsum(data[:-2]) == want


def fix_trailer(data: bytearray) -> bytearray:
    """Recompute and write the trailing u16 in place; returns the same buffer."""
    struct.pack_into("<H", data, len(data) - 2, domsum(bytes(data[:-2])))
    return data

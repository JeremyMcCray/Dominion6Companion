"""Low-level binary cursor + Dominions 6 primitive readers.

Ported from serde_dom5 (https://github.com/blitzserver/serde_dom5, AGPL-ish blitzserver
ecosystem, structure knowledge only). All values little-endian fixed-size ("bincode
fixint" equivalent).
"""
from __future__ import annotations

import struct


class ParseError(Exception):
    def __init__(self, msg, pos=None):
        super().__init__(f"{msg} (at offset {pos if pos is not None else '?'})")
        self.pos = pos


class Cursor:
    __slots__ = ("data", "pos")

    def __init__(self, data: bytes, pos: int = 0):
        self.data = data
        self.pos = pos

    def remaining(self) -> int:
        return len(self.data) - self.pos

    def peek(self, n: int) -> bytes:
        return self.data[self.pos : self.pos + n]

    def take(self, n: int) -> bytes:
        if self.pos + n > len(self.data):
            raise ParseError(f"EOF taking {n} bytes", self.pos)
        b = self.data[self.pos : self.pos + n]
        self.pos += n
        return b

    def skip(self, n: int):
        self.take(n)

    # -- fixed-size ints --------------------------------------------------
    def u8(self):  return self.take(1)[0]
    def i8(self):  return struct.unpack("<b", self.take(1))[0]
    def u16(self): return struct.unpack("<H", self.take(2))[0]
    def i16(self): return struct.unpack("<h", self.take(2))[0]
    def u32(self): return struct.unpack("<I", self.take(4))[0]
    def i32(self): return struct.unpack("<i", self.take(4))[0]
    def u64(self): return struct.unpack("<Q", self.take(8))[0]
    def i64(self): return struct.unpack("<q", self.take(8))[0]
    def f32(self): return struct.unpack("<f", self.take(4))[0]

    def arr(self, fmt_fn, n):
        return [fmt_fn() for _ in range(n)]

    # -- dominions primitives --------------------------------------------
    def dom_string(self) -> str:
        """C string where every byte is XORed with 0x4F; 0x4F itself terminates."""
        out = bytearray()
        while True:
            b = self.u8()
            if b == 0x4F:
                return out.decode("latin-1")
            out.append(b ^ 0x4F)

    def dom_secret(self) -> str:
        """Rolling-XOR obfuscated string (passwords etc.)."""
        out = bytearray()
        magic = 0x78
        while True:
            b = self.u8()
            c = b ^ magic
            if c == 0:
                return out.decode("latin-1")
            out.append(c)
            magic = (c + magic) & 0xFF

    def length_prefixed_vec(self, len_fn, elem_fn, offset=0, max_len=-1):
        """Length prefix of type len_fn, then that many elem_fn records.

        A length equal to the type's max value means empty vec.
        Some vecs store len-1 (offset=1).
        """
        ln = len_fn()
        maxv = {self.u8: 0xFF, self.u16: 0xFFFF, self.u32: 0xFFFFFFFF,
                self.i8: 0x7F, self.i16: 0x7FFF, self.i32: 0x7FFFFFFF}.get(len_fn)
        if maxv is not None and ln == maxv:
            return []
        if ln < 0:
            raise ParseError(f"Negative length prefix {ln}", self.pos)
        ln += offset
        if max_len != -1 and ln > max_len:
            raise ParseError(f"Length-prefixed vec too long: {ln} > {max_len}", self.pos)
        return [elem_fn() for _ in range(ln)]

    def terminated_map(self, key_fn, val_fn, term=-1):
        """Repeated (key, value) records until key == term. Returns list of pairs
        (keys can repeat / order matters for us)."""
        out = []
        while True:
            k = key_fn()
            if k == term:
                return out
            out.append((k, val_fn()))

    def dom6_packed_array(self, elem_fn):
        """Dom6 'WtfIsThis' array: u8 field_size, i8 len (or i16 if negative), records."""
        fsize = self.u8()
        ln = self.i8()
        if ln < 0:
            ln = self.i16()
        return {"field_size": fsize, "values": [elem_fn() for _ in range(ln)]}

    def expect_i16(self, value, label=""):
        pos = self.pos
        v = self.i16()
        if v != value:
            raise ParseError(f"Bad i16 sentinel {label}: got 0x{v & 0xFFFF:x}, want 0x{value & 0xFFFF:x}", pos)
        return v

    def expect_i32(self, value, label=""):
        pos = self.pos
        v = self.i32()
        if v != value:
            raise ParseError(f"Bad i32 sentinel {label}: got 0x{v & 0xFFFFFFFF:x}, want 0x{value & 0xFFFFFFFF:x}", pos)
        return v

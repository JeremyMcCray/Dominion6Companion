"""Decoder for the Dom6 Kingdom struct: national gold treasury + magic-gem inventory.

Reverse-engineered (v6.36/6.37 files) by hosting a disposable local game repeatedly
and diffing consecutive .trn files, then cross-validating the layout against six of
the user's real (online) games and the dom5-era serde_dom5 Kingdom definition.
See TECHNICAL_NOTES.md ("Kingdom struct - gold & gems") for the full methodology.

Layout
------
The kingdom vector begins right after the LandVec 0xFFFFFFFF terminator and holds
one back-to-back record per nation (including pseudo-nations 0-4), terminated by
u32 0xFFFFFFFF. Each record is ~3.9 KB and variable-length (3874..3973 observed).
Offsets relative to the record's first byte (the nation-id field):

    +0   i32  nation_id
    +4   u16  magic 0x3102
    +6   i32  gold treasury          <- VALIDATED (exact per-turn accumulation)
    +10  u16  unknown (constant per nation; NOT research)
    +12  i32  nation_id (repeated)
    +16  u16  unknown
    +18  u16  capital province id    <- matches known capitals in all samples
    +20  u16  nation_id (repeated)
    +22  i16  kingdom type: 1=human, 2=AI, 3=special (serde_dom5 KingdomType;
              -1/-2 = defeated)
    ...  undecoded fixed arrays and 0xFF slot tables (filled with data in
         long-running games, so they are NOT usable as anchors)
    tail (matches the end of serde_dom5's dom5 Kingdom):
      [i32 x 10]      <- first 8 = GEM INVENTORY in path order F A W E S D N B
                         (VALIDATED); i32[8] is small and varies (not research,
                         not monotonic - unknown); i32[9] = 0 in all samples
      3 x var-array   <- each: u8 field_size (1..8), i8 len (if negative: i16 len
                         follows), then len*field_size bytes of records.
                         Usually (1,0) i.e. the bytes 01 00; player nations often
                         have a ~55-80 byte first array (per-nation byte table).
      u16 0x2286      <- record end sentinel

Locating the gems: the record END is found by scanning for the 0x2286 sentinel
whose following bytes start a valid next kingdom record (or the vector's
0xFFFFFFFF terminator) - the same backtracking used for land records. The gem
array is then found by a reverse fit: the unique offset q such that q+40 is
followed by exactly three well-formed var-arrays ending precisely at the
sentinel. This fit was unique for every record in every sampled game (one
near-collision was resolved by the len*field_size record size).

Validation
----------
- Gold @ +6: increased by income-minus-upkeep across 4 consecutive hosted turn
  pairs; plausible (0..10k) in all 9 real-game .trn files sampled.
- Gems: the test nation's capital sites give exactly F1 W1 E1 S2 per turn; the
  8 i32s increased by exactly that every hosted turn pair, other paths staying
  0. In real games all decoded inventories are plausible (0..200 per path) and
  the .2h (previous turn) vs .trn (current) diff of the user's own record
  changed ONLY gold and one gem slot.
- Research: NOT found in this struct - nothing accumulates like research points
  across turns. Not decoded; do not guess.
"""
from __future__ import annotations

import struct

from .binreader import Cursor
from . import trn

KINGDOM_MAGIC = 0x3102
KINGDOM_END = b"\x86\x22"  # u16 sentinel 0x2286 ends every kingdom record
GEM_PATHS = ("F", "A", "W", "E", "S", "D", "N", "B")


def _kingdoms_start(data: bytes) -> int | None:
    """Byte offset of the first kingdom record (just past the LandVec terminator)."""
    c = Cursor(data)
    h = trn.parse_header(c)
    if h["file_type"] != 1:  # only the .trn carries the full kingdom vector
        return None
    trn.parse_body_prefix(c, h["version"])
    _, after = trn.parse_lands(data, c.pos)
    if after + 4 > len(data):
        return None
    if struct.unpack_from("<I", data, after)[0] != 0xFFFFFFFF:
        return None
    return after + 4


def _valid_start(data: bytes, p: int) -> bool:
    if p + 6 > len(data):
        return False
    nid = struct.unpack_from("<i", data, p)[0]
    magic = struct.unpack_from("<H", data, p + 4)[0]
    return magic == KINGDOM_MAGIC and 0 <= nid <= 500


def iter_kingdoms(data: bytes):
    """Yield (nation_id, start, end) for each kingdom record in a .trn."""
    p = _kingdoms_start(data)
    if p is None:
        return
    while _valid_start(data, p):
        nid = struct.unpack_from("<i", data, p)[0]
        # locate the record end: the 0x2286 sentinel, verified by what follows
        search = p + 100  # a kingdom record is always far larger than this
        end = None
        while True:
            idx = data.find(KINGDOM_END, search)
            if idx < 0 or idx - p > 100_000:
                break
            cand = idx + 2
            nxt_term = (cand + 4 <= len(data) and
                        struct.unpack_from("<I", data, cand)[0] == 0xFFFFFFFF)
            if _valid_start(data, cand) or nxt_term:
                end = cand
                break
            search = idx + 1
        if end is None:
            return
        yield nid, p, end
        p = end


def _skip_var_array(rec: bytes, p: int) -> int | None:
    """Skip one tail var-array: u8 field_size, i8 len (i16 if negative),
    then len*field_size record bytes. Returns the offset after it, or None."""
    if p + 2 > len(rec):
        return None
    fsize = rec[p]
    if not (1 <= fsize <= 8):
        return None
    ln = struct.unpack_from("<b", rec, p + 1)[0]
    p += 2
    if ln < 0:
        if p + 2 > len(rec):
            return None
        ln = struct.unpack_from("<h", rec, p)[0]
        p += 2
        if ln < 0:
            return None
    p += ln * fsize
    return p if p <= len(rec) else None


def _find_gem_array(rec: bytes) -> int | None:
    """Offset (within the record) of the 8xi32 gem array.

    The record tail is [i32 x 10][var-array x 3][u16 0x2286]; find the unique q
    where three well-formed var-arrays parsed from q+40 end exactly at the
    sentinel. Returns None unless the fit is unique and the values plausible."""
    sentinel = len(rec) - 2
    fits = []
    for q in range(sentinel - 46, max(sentinel - 500, 0), -1):
        p = q + 40
        for _ in range(3):
            p = _skip_var_array(rec, p)
            if p is None:
                break
        if p == sentinel:
            gems = struct.unpack_from("<8i", rec, q)
            if all(0 <= g <= 100_000 for g in gems):
                fits.append(q)
    return fits[0] if len(fits) == 1 else None


def parse_kingdom(data: bytes, nation_id: int) -> dict | None:
    """Decode gold treasury + gem inventory for one nation from raw .trn bytes.

    Returns {"gold": int|None, "gems": {"F","A","W","E","S","D","N","B"}|None,
    "capital": int|None, "kingdom_type": int|None} or None if the nation's
    kingdom record cannot be located. Fields degrade to None individually when
    their values are implausible - never guesses.
    """
    try:
        for nid, s, e in iter_kingdoms(data):
            if nid != nation_id:
                continue
            out = {"gold": None, "gems": None, "capital": None, "kingdom_type": None}

            gold = struct.unpack_from("<i", data, s + 6)[0]
            if -1_000_000 <= gold <= 10_000_000:
                out["gold"] = gold

            cap = struct.unpack_from("<H", data, s + 18)[0]
            if 1 <= cap <= 5000:
                out["capital"] = cap

            ktype = struct.unpack_from("<h", data, s + 22)[0]
            if -2 <= ktype <= 3:
                out["kingdom_type"] = ktype

            rec = data[s:e]
            q = _find_gem_array(rec)
            if q is not None:
                gems = struct.unpack_from("<8i", rec, q)
                out["gems"] = dict(zip(GEM_PATHS, gems))
            return out
    except Exception:
        return None
    return None


def parse_kingdom_file(path: str, nation_id: int | None = None) -> dict | None:
    """Convenience: parse a .trn file; nation defaults to the file's own nation."""
    with open(path, "rb") as f:
        data = f.read()
    if nation_id is None:
        c = Cursor(data)
        nation_id = trn.parse_header(c)["nationid"]
    return parse_kingdom(data, nation_id)

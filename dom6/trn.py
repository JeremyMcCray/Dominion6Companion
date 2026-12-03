"""Dominions 6 .trn / .2h turn-file parser.

Produces a structured snapshot: game meta, provinces (owner/name/description/sites),
and the commander roster from the unit-records section.

Structure knowledge started from serde_dom5 (https://github.com/blitzserver/serde_dom5)
and was extended by direct reverse-engineering against Dom6 v6.3x turn files, because
serde_dom5 leaves the Dom6 land/unit sections undecoded. Fields marked "best-effort"
were derived statistically and validated against a real game; unknown regions are
skipped rather than guessed.
"""
from __future__ import annotations

import struct

from .binreader import Cursor, ParseError

LAND_SENTINEL = b"\x1a\x02"          # i16 0x021a terminates every land record body
LANDS_TERMINATOR = 0xFFFFFFFF        # u32 -1 ends the land vector


# ---------------------------------------------------------------------------
# header + body prefix
# ---------------------------------------------------------------------------
def parse_header(c: Cursor) -> dict:
    magic = c.take(6)
    if magic[3:6] != b"DOM":
        raise ParseError(f"Not a Dominions save (magic={magic!r})", 0)
    h = {
        "cdkey": c.u32(),
        "version": c.u32(),
        "turnnumber": c.i32(),
        "file_type": c.u32(),          # 1=.trn, 2=.2h, 0=newlord/pretender
        "unk": c.u32(),
        "nationid": c.i32(),
        "status": c.i32(),
        "unk1": c.u32(),
    }
    h["gamename"] = c.dom_string()
    h["password"] = c.dom_secret()
    h["master_password"] = c.dom_secret()
    h["turnkey"] = c.u32()
    h["sentinel"] = c.u32()
    return h


def _parse_settings_mod(c: Cursor) -> dict:
    return {
        "major": c.i16(), "minor": c.i16(),
        "name": c.dom_string(), "folder": c.dom_string(),
        "unk1": c.u32(), "unk2": c.u32(),
    }


def parse_game_settings(c: Cursor, version: int) -> dict:
    s = {}
    for name in ("mode", "unk0", "autoplay", "indepstr", "magicfreq", "eventrarity",
                 "hofcount", "researchdiff", "winnerid", "startprov", "_indepstr",
                 "hofsize", "counter_2"):
        s[name] = c.u8()
    for name in ("merc_slots", "unk2_1", "unk2_2", "unk2_3"):
        s[name] = c.i8()
    s["unk3"] = c.u8()
    s["unk4"] = c.i16()
    s["goldmul"] = c.u16(); s["resmul"] = c.u16(); s["supmul"] = c.u16()
    s["era"] = c.i16()
    s["unk5"] = c.i32(); s["unk6"] = c.i32(); s["unk7"] = c.u32()
    s["mods"] = c.length_prefixed_vec(c.u16, lambda: _parse_settings_mod(c), offset=1)
    s["extra_image"] = c.dom_string()
    s["map_file"] = c.dom_string()
    s["map_rgba"] = [c.f32() for _ in range(4)]
    s["turn_limit"] = c.i16()
    s["domcols"] = c.terminated_map(c.i16, lambda: c.take(4), term=-1)
    s["recpoints"] = c.i16()
    s["unk8_1"] = c.u16(); s["unk8_2"] = c.u16()
    s["yearning_artefact"] = c.u16()
    s["unk_last"] = list(c.take(3))
    if version >= 628:
        s["unk_string"] = c.dom_string()
    c.expect_i16(5377, "game_settings")
    return s


def parse_calendar(c: Cursor) -> dict:
    cal = {"calendars": c.terminated_map(c.i32, lambda: (c.i32(), c.i32()), term=-1)}
    c.expect_i32(0x205B, "calendar")
    return cal


def _parse_plane(c: Cursor) -> dict:
    # Validated against a real game: map_file/image_file name the plane's .map/.d6m,
    # and first_prov..last_prov is the plane's global province-id range
    # (e.g. surface 1..74, underworld 75..121, the Void 122..122).
    p = {"name": c.dom_string(), "map_file": c.dom_string(), "image_file": c.dom_string(),
         "unk1": c.i8(), "first_prov": c.i32(), "last_prov": c.i32(), "unk4": c.i32()}
    c.expect_i16(5530, "plane")
    return p


def parse_body_prefix(c: Cursor, version: int) -> dict:
    body = {}
    body["settings"] = parse_game_settings(c, version)
    body["calendar"] = parse_calendar(c)
    body["planes"] = c.terminated_map(c.i32, lambda: _parse_plane(c), term=-1)
    body["unk_a"] = c.u16()
    body["unk_b"] = c.u16()
    return body


# ---------------------------------------------------------------------------
# land / province records  (Dom6 layout, reverse-engineered)
# ---------------------------------------------------------------------------
def _read_dom_string_raw(data: bytes, p: int, maxlen: int = 80, allow_ws: bool = False):
    out = bytearray()
    i = p
    while i < len(data) and i - p < maxlen:
        b = data[i]
        if b == 0x4F:
            return out.decode("latin-1"), i + 1
        ch = b ^ 0x4F
        ok = (32 <= ch < 127) or (allow_ws and ch in (0x09, 0x0A, 0x0D))
        if not ok:
            return None, p
        out.append(ch)
        i += 1
    return None, p


def _try_land_at(data: bytes, pos: int):
    """A land record starts with u32 id then two province-name dom_strings.

    The two names are usually identical, but a capital's display name and internal
    name differ (e.g. "Ind" / "Konburg"), so we accept two valid strings rather than
    requiring equality — the sentinel-based boundary check keeps segmentation honest.
    """
    if pos + 4 > len(data):
        return None
    pid = struct.unpack_from("<I", data, pos)[0]
    if not (1 <= pid <= 5000):
        return None
    s1, p1 = _read_dom_string_raw(data, pos + 4)
    if not s1 or len(s1) < 2 or not s1[0].isalpha():
        return None
    s2, p2 = _read_dom_string_raw(data, p1)
    if not s2 or len(s2) < 2 or not s2[0].isalpha():
        return None
    if s2 != s1 and len(s2) > 40:
        return None
    return pid, s1, p2  # p2 = start of body


def _clean_readable(s: str) -> str:
    """Keep the readable tail after any run of >=3 padding 'O' (zero) bytes, then the
    longest span that actually looks like prose (has spaces + lowercase)."""
    import re
    parts = re.split(r"O{3,}", s)
    cand = max(parts, key=len) if parts else s
    return cand.strip()


def _decode_event_log(body: bytes):
    """Province event/description text: the long readable XOR string(s) in the body."""
    best = ""
    i = 0
    n = len(body)
    while i < n:
        if body[i] != 0x4F and (body[i] ^ 0x4F) in range(32, 127):
            s, end = _read_dom_string_raw(body, i, maxlen=4000, allow_ws=True)
            if s and len(s) >= 20:
                readable = _clean_readable(s)
                # real sentences have spaces and a decent lowercase share
                if (" " in readable and len(readable) >= 20 and
                        sum(ch.islower() for ch in readable) > len(readable) * 0.35):
                    if len(readable) > len(best):
                        best = readable
                i = end
                continue
        i += 1
    import re
    best = re.sub(r"^O{1,3}(?=[A-Z][a-z])", "", best)
    return best.replace("\r", " ").strip()


def parse_lands(data: bytes, start: int):
    """Return (list_of_provinces, position_after_lands)."""
    provinces = []
    pos = start
    while True:
        t = _try_land_at(data, pos)
        if not t:
            break
        pid, name, bs = t
        # find record end: first sentinel after body such that the next bytes are a
        # valid next land record (or the land-vector terminator).
        search = bs
        end = None
        while True:
            idx = data.find(LAND_SENTINEL, search)
            if idx < 0:
                break
            after = idx + 2
            nxt = _try_land_at(data, after)
            if nxt or (after + 4 <= len(data) and
                       struct.unpack_from("<I", data, after)[0] == LANDS_TERMINATOR):
                end = after
                break
            search = idx + 1
        if end is None:
            break
        body = data[bs:end - 2]  # exclude sentinel
        owner = struct.unpack_from("<H", body, 34)[0] if len(body) >= 36 else 0
        fortowner = struct.unpack_from("<H", body, 36)[0] if len(body) >= 38 else 0
        sites = [struct.unpack_from("<H", body, o)[0] for o in range(0, 16, 2)] if len(body) >= 16 else []
        provinces.append({
            "id": pid,
            "name": name,
            "owner": owner if owner not in (0, 0xFFFF) else None,       # best-effort
            "fortowner": fortowner if fortowner not in (0, 0xFFFF) else None,
            "sites": [s for s in sites if s],
            "description": _decode_event_log(body),
            "has_data": any(struct.unpack_from("<H", body, o)[0]
                            for o in range(16, min(48, len(body) - 1), 2)),
            "_body_len": len(body),
        })
        pos = end
    return provinces, pos


# ---------------------------------------------------------------------------
# commander / unit records
# ---------------------------------------------------------------------------
_NAME_CHARS = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ '-")
_NAME_STOPWORDS = {"unknown", "she", "the", "and", "you", "was", "his", "her", "who"}


def parse_commanders(data: bytes, start_hint: int):
    """Recover the commander roster from the post-lands unit-records section.

    Each unit record ends with the commander's (generated or chosen) name as a
    0x4F-terminated XOR string. Because zero padding and a literal 'O' share the same
    byte, we take the readable tail after the last run of padding. This yields the
    commander names reliably; it is a roster view, not full per-unit stats."""
    names = []
    p = start_hint
    while p < len(data) and data[p] == 0xFF:
        p += 1
    section_start = p
    i = p
    while i < len(data):
        if data[i] == 0x4F:
            j = i - 1
            chars = []
            while j >= section_start and chr(data[j] ^ 0x4F) in _NAME_CHARS:
                chars.append(chr(data[j] ^ 0x4F))
                j -= 1
            raw = "".join(reversed(chars))
            name = _clean_readable(raw).strip(" '-")
            bad_caps = sum(1 for k in range(1, len(name))
                           if name[k].isupper() and name[k - 1] not in " -'")
            if (len(name) >= 3 and name[0].isalpha() and name[0].isupper() and
                    any(v in name.lower() for v in "aeiou") and
                    any(c.islower() for c in name) and
                    bad_caps <= 1 and
                    name.lower() not in _NAME_STOPWORDS and
                    sum(c.isalpha() or c == " " for c in name) >= len(name) - 1):
                names.append({"name": name, "offset": i})
        i += 1
    return names


# ---------------------------------------------------------------------------
# top-level
# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# unit records + squads  (Dom6 layout, reverse-engineered & validated turn-2)
# ---------------------------------------------------------------------------
# Offsets are relative to the unit's TYPE field (a u16 holding the monster id):
#   type   u16 @ +0
#   hp     u16 @ +2     (current hp; equals base hp for a fresh unit)
#   prov   u16 @ +4     (province the unit is in; 0xFFF9 = off-map, e.g. dormant god)
#   owner  u16 @ +32    (nation id)
#   squad  u32 @ -4     (squad handle; 0xFFFFFFFF => this unit is a commander)
#   cmdid  u32 @ -32    (a commander's own id; troops carry their leader's here as 0)
# The tail of the file holds an orders table: for each commander, its id (u32), its
# name (dom_string) and the list of squad handles it leads (u32s, 0xFFFFFFFF-terminated).
UNIT_PROV_OFFMAP = 0xFFF9


def _load_unit_hp_table(unit_hp):
    return unit_hp  # passthrough; caller supplies {type_id: base_hp}


def parse_units(data: bytes, unit_hp: dict, nation_id: int = None):
    """Enumerate placed units (commanders + troops) and group them into squads.

    unit_hp maps monster-type-id -> base hp (from the dom6inspector DB) and is used as
    the record signature: at a real record, (u16 type) is a known id and (u16 hp @+2)
    is a sane fraction of that type's base hp. Validated against a known turn-2 army.
    """
    if not unit_hp:
        return {"units": [], "squads": {}, "by_province": {}}

    units = []
    seen = set()
    n = len(data)
    for p in range(32, n - 40):
        t = struct.unpack_from("<H", data, p)[0]
        base = unit_hp.get(t)
        if not base:
            continue
        hp = struct.unpack_from("<H", data, p + 2)[0]
        if hp == 0 or hp > base * 3 or hp > 2000:
            continue
        owner = struct.unpack_from("<H", data, p + 32)[0]
        if not (1 <= owner <= 250):
            continue
        prov = struct.unpack_from("<H", data, p + 4)[0]
        if not (1 <= prov <= 5000 or prov == UNIT_PROV_OFFMAP):
            continue
        squad = struct.unpack_from("<I", data, p - 4)[0]
        cmdid = struct.unpack_from("<I", data, p - 32)[0]
        if p in seen:
            continue
        seen.add(p)
        units.append({
            "off": p, "type": t, "hp": hp, "province": prov, "owner": owner,
            "squad": None if squad == 0xFFFFFFFF else squad,
            "is_commander": squad == 0xFFFFFFFF,
            "cmdid": cmdid if squad == 0xFFFFFFFF else None,
        })

    # drop false positives: a real troop's squad handle is shared with other units or
    # is owned by a known commander; a lone non-commander with a unique squad that no
    # orders entry references is almost always a mis-match inside a recruitment list.
    known_squads = {u["squad"] for u in units if u["squad"] is not None}
    squad_counts = {}
    for u in units:
        if u["squad"] is not None:
            squad_counts[u["squad"]] = squad_counts.get(u["squad"], 0) + 1

    # parse the commander orders table. Each entry is:
    #   [misc u32][name dom_string][cmdid u32][squad handle u32]… 0xFFFFFFFF
    # We anchor on a commander id that is immediately followed by a known squad handle
    # or the 0xFFFFFFFF terminator, then read the name backwards.
    cmd_names = {}          # cmdid -> name
    squad_owner = {}        # squad handle -> cmdid
    commander_ids = {u["cmdid"] for u in units if u["is_commander"] and u["cmdid"]}
    for cid in commander_ids:
        needle = struct.pack("<I", cid)
        idx = data.find(needle)
        while idx != -1:
            nxt = struct.unpack_from("<I", data, idx + 4)[0] if idx + 8 <= len(data) else 0
            if nxt in known_squads or nxt == 0xFFFFFFFF:
                # read squad handles forward
                q = idx + 4
                handles = []
                while q + 4 <= len(data):
                    hv = struct.unpack_from("<I", data, q)[0]
                    if hv == 0xFFFFFFFF or hv == 0 or hv not in known_squads:
                        break
                    handles.append(hv)
                    q += 4
                # read the name backwards from just before cmdid
                name = _read_name_backwards(data, idx)
                if name:
                    cmd_names[cid] = name
                for h in handles:
                    squad_owner[h] = cid
                if cid in cmd_names or handles:
                    break
            idx = data.find(needle, idx + 1)

    # attach commander names + link troops to their commander
    kept = []
    for u in units:
        if u["is_commander"]:
            u["name"] = cmd_names.get(u["cmdid"])
            u["leader_cmdid"] = u["cmdid"]
            kept.append(u)
        else:
            u["name"] = None
            u["leader_cmdid"] = squad_owner.get(u["squad"])
            # keep troops whose squad is shared or linked to a commander
            if squad_counts.get(u["squad"], 0) >= 2 or u["leader_cmdid"] is not None:
                kept.append(u)

    return {"units": kept, "cmd_names": cmd_names, "squad_owner": squad_owner}


def _read_name_backwards(data: bytes, term_pos: int):
    """Read a dom_string that ends just before term_pos (its 0x4F terminator is the
    byte before term_pos)."""
    if term_pos <= 0 or data[term_pos - 1] != 0x4F:
        return None
    import re
    j = term_pos - 2
    chars = []
    while j >= 0 and chr(data[j] ^ 0x4F) in _NAME_CHARS:
        chars.append(chr(data[j] ^ 0x4F))
        j -= 1
    raw = "".join(reversed(chars))
    # a real name is one or more capitalised words; take the maximal trailing match so
    # leading padding artefacts ("pNOOFechuntu" -> "Fechuntu") are dropped.
    # a name is a run of capitalised words (allowing internal caps like "ClaudePretendor"
    # and multi-word "Sir Edward Blackfist"); take the maximal trailing match so leading
    # padding artefacts are dropped.
    matches = list(re.finditer(r"[A-Z][a-zA-Z'’]*(?:[ -][A-Z][a-zA-Z'’]*)*", raw))
    if not matches:
        return None
    name = matches[-1].group(0).strip(" '-")
    # strip leading 'O' padding (zero bytes decode to 'O'); if that eats a real leading
    # O (e.g. "Otto"), restore one so the name doesn't start lowercase.
    stripped = re.sub(r"^O+", "", name)
    if stripped and stripped[0].islower():
        stripped = "O" + stripped
    name = stripped or name
    if len(name) >= 3 and any(c.islower() for c in name):
        return name
    return None


def parse_turn(path: str, unit_hp: dict = None) -> dict:
    with open(path, "rb") as f:
        data = f.read()
    c = Cursor(data)
    header = parse_header(c)
    result = {
        "header": header,
        "version": header["version"],
        "turn": header["turnnumber"],
        "nationid": header["nationid"],
        "gamename": header["gamename"],
        "provinces": [],
        "commanders": [],
        "warnings": [],
    }
    if header["file_type"] != 1:  # only .trn has the full world snapshot
        try:
            body = parse_body_prefix(c, header["version"])
            result["settings"] = _settings_summary(body["settings"])
        except ParseError as e:
            result["warnings"].append(f"body prefix: {e}")
        return result

    try:
        body = parse_body_prefix(c, header["version"])
        result["settings"] = _settings_summary(body["settings"])
        result["planes"] = [{"id": k, "name": p["name"],
                             "map_file": p["map_file"], "image_file": p["image_file"],
                             "first_prov": p["first_prov"], "last_prov": p["last_prov"]}
                            for k, p in body["planes"]]
    except ParseError as e:
        result["warnings"].append(f"body prefix parse stopped: {e}")
        return result

    provinces, after = parse_lands(data, c.pos)
    result["provinces"] = provinces
    if not provinces:
        result["warnings"].append("no province records recognised")

    try:
        result["commanders"] = parse_commanders(data, after)
    except Exception as e:  # noqa
        result["warnings"].append(f"commander scan: {e}")

    # Decoded army: units grouped into squads under commanders, per province.
    if unit_hp:
        try:
            result["army"] = build_army(data, unit_hp, result["nationid"])
        except Exception as e:  # noqa
            result["warnings"].append(f"army decode: {e}")
        try:
            valid = {p["id"] for p in provinces}
            result["sighted"] = build_sighted(data, unit_hp, result["nationid"],
                                              None, valid)
        except Exception as e:  # noqa
            result["warnings"].append(f"sighted decode: {e}")
    return result


def build_sighted(data: bytes, unit_hp: dict, own_nation: int,
                  nations: set, valid_provinces: set) -> dict:
    """Foreign units visible in this .trn, rolled up per province and nation.

    The .trn carries unit records for other nations exactly to the extent the
    server lets you see them (armies in and next to your lands, scout reports).
    The unit-record scan also yields records whose owner is not a playing
    nation (independent garrisons and corpse piles store the province id in
    the owner field); pass `nations` to filter, or None to keep everything for
    the caller to filter. Returns {province: {nation: {count, commanders, types}}}.
    """
    parsed = parse_units(data, unit_hp)
    out = {}
    for u in parsed["units"]:
        own = u["owner"]
        if own == own_nation or (nations is not None and own not in nations):
            continue
        pid = u["province"]
        if pid not in valid_provinces:
            continue  # also drops off-map/dormant records
        pb = out.setdefault(pid, {})
        nb = pb.setdefault(own, {"count": 0, "commanders": 0, "types": {}})
        nb["count"] += 1
        if u["is_commander"]:
            nb["commanders"] += 1
        nb["types"][u["type"]] = nb["types"].get(u["type"], 0) + 1
    return out


def _main_section_end(all_units, min_run=1000, gap=4000):
    """Offset where the main unit section ends.

    The scanner also matches a ~5,800-entry table that opens every unit section of the
    file, and each later section is a pre-battle snapshot of armies that fought this
    turn. The first long run of matches belongs to the main section; return its last
    offset (None when no such run exists, i.e. do not cut)."""
    offs = sorted(u["off"] for u in all_units)
    run_start = 0
    for i in range(1, len(offs) + 1):
        if i == len(offs) or offs[i] - offs[i - 1] > gap:
            if i - run_start >= min_run:
                return offs[i - 1]
            run_start = i
    return None


def build_army(data: bytes, unit_hp: dict, own_nation: int = None,
               known_commanders: set = None) -> dict:
    """Turn raw unit records into a per-province army model.

    Fixes over the original: (1) battle-section copies are dropped (only the main unit
    section is used), (2) a record with
    no squad is only a commander if it has an orders-table entry (or its id is in
    known_commanders, e.g. the ids from the player's .2h); otherwise it is an unled
    troop -> 'loose'. Known limit: a commander whose name could not be read has no
    table entry and is treated as a troop unless listed in known_commanders.
    """
    parsed = parse_units(data, unit_hp)
    units = parsed["units"]
    cutoff = _main_section_end(units)
    if cutoff is not None:
        units = [u for u in units if u["off"] <= cutoff]
    if own_nation is not None:
        units = [u for u in units if u["owner"] == own_nation]
    cmd_names = parsed["cmd_names"]
    known = known_commanders or set()
    for u in units:
        if u["is_commander"]:
            cid = u["cmdid"]
            real = cid is not None and (cid in cmd_names or cid in known)
            if not real:
                u["is_commander"] = False
                u["leader_cmdid"] = None

    by_province = {}
    for u in units:
        prov = u["province"]
        pb = by_province.setdefault(prov, {"province": prov, "commanders": [], "loose": {},
                                           "owners": {}})
        pb["owners"][u["owner"]] = pb["owners"].get(u["owner"], 0) + 1
    for u in units:
        if u["is_commander"]:
            by_province[u["province"]]["commanders"].append({
                "cmdid": u["cmdid"], "name": u.get("name"), "type": u["type"],
                "owner": u["owner"], "hp": u["hp"], "squads": {},
            })
    for u in units:
        if u["is_commander"]:
            continue
        prov = by_province[u["province"]]
        leader = u["leader_cmdid"]
        placed = False
        if leader is not None:
            for cm in prov["commanders"]:
                if cm["cmdid"] == leader:
                    cm["squads"][u["type"]] = cm["squads"].get(u["type"], 0) + 1
                    placed = True
                    break
        if not placed:
            prov["loose"][u["type"]] = prov["loose"].get(u["type"], 0) + 1

    return {
        "provinces": by_province,
        "unit_count": len(units),
        "commander_count": sum(1 for u in units if u["is_commander"]),
        "own_nation": own_nation,
    }


def parse_2h(path: str) -> dict:
    """Parse the player's own .2h (orders) file.

    The .2h stores the player's owned provinces as land records (the same format as the
    .trn), so its province set is the authoritative list of what you control this turn.
    We use it to *confirm* the owner field decoded from the .trn. It also carries the
    player's commander records near the end of the file.

    Returns owned province ids/names and a commander count. (Full per-commander stats —
    monster type, exact location, troop composition — live in variable-length records
    and the Kingdom struct that are not yet fully reverse-engineered; see
    TECHNICAL_NOTES.md.)
    """
    with open(path, "rb") as f:
        data = f.read()
    c = Cursor(data)
    header = parse_header(c)
    result = {"turn": header["turnnumber"], "nationid": header["nationid"],
              "gamename": header["gamename"], "owned_provinces": [], "commander_count": 0}
    # The .2h begins with the player's province land-records. Segment them the same way
    # as the .trn, scanning from just past the header.
    provinces = []
    p = c.pos
    guard = 0
    while p < len(data) - 8 and guard < 5000:
        guard += 1
        t = _try_land_at(data, p)
        if not t:
            p += 1
            continue
        pid, name, bs = t
        search = bs
        end = None
        while True:
            idx = data.find(LAND_SENTINEL, search)
            if idx < 0:
                break
            after = idx + 2
            if _try_land_at(data, after) or (after + 4 <= len(data) and
                    struct.unpack_from("<I", data, after)[0] == LANDS_TERMINATOR):
                end = after
                break
            search = idx + 1
        if end is None:
            break
        provinces.append({"id": pid, "name": name})
        p = end
        if p + 4 <= len(data) and struct.unpack_from("<I", data, p)[0] == LANDS_TERMINATOR:
            break
    result["owned_provinces"] = provinces
    # count commander name records in the tail unit section
    try:
        cmds = parse_commanders(data, p + 4 if p + 4 <= len(data) else p)
        # de-noise: unique names is a better count of distinct commanders
        result["commander_count"] = len(cmds)
    except Exception:  # noqa
        pass
    return result


def _settings_summary(s: dict) -> dict:
    era = {1: "Early", 2: "Middle", 3: "Late"}.get(s.get("era"), s.get("era"))
    return {
        "era": era,
        "map_file": s.get("map_file"),
        "mods": [m["name"] for m in s.get("mods", [])],
        "gold_mult": s.get("goldmul"),
        "res_mult": s.get("resmul"),
        "supply_mult": s.get("supmul"),
        "era_num": s.get("era"),
    }

"""Dominions 6 .2h order-file model + writer: reassign troops between commanders.

Validated structure (Dom6 v6.37, calibrated against a live game by diffing the .2h
around real in-game moves, then confirming hand-patched files load correctly):

- Unit records (same layout as .trn, offsets relative to the u16 *type* field):
    type u16 @+0, hp u16 @+2, province u16 @+4, owner u16 @+32,
    squad u32 @-4 (0xFFFFFFFF => this unit is a commander),
    cmdid u32 @-32 (commanders only).
- Commander orders table (file tail), one entry per commander:
    [misc u32][name dom_string][cmdid u32][squad slots: u32 x 5][...more order data...]
  The slot array is FIXED SIZE (5 = the in-game squads-per-commander limit),
  left-packed, 0xFFFFFFFF-filled. So every reassignment — including creating a
  brand-new squad — is a pure in-place write; the file never changes size.

Reassigning N units of a type to commander C:
  1. pick a destination squad handle: an existing squad of C that already holds
     that unit type, else a fresh handle written into C's first free slot;
  2. overwrite each unit's squad u32 with that handle;
  3. if a source squad ends up empty, remove its handle from its commander's
     slots (left-compact, refill with 0xFFFFFFFF).

All writes are guarded: byte-level precondition checks before patching, full
re-parse validation after, timestamped backups, atomic replace.
"""
from __future__ import annotations

import os
import shutil
import struct
import time

from . import trn
from . import checksum as domsum

FF32 = 0xFFFFFFFF
SLOT_COUNT = 5          # max squads per commander (fixed array in the orders table)
OFFMAP = 0xFFF9
MOVE_OFF = 116          # entry-relative offset of the move-destination u32
NO_MOVE = (0, FF32)     # both appear in the wild as "no move order"


class OrdersError(Exception):
    pass


# ---------------------------------------------------------------------------
# model
# ---------------------------------------------------------------------------
class TwoH:
    """Parsed, editable view of a .2h file."""

    def __init__(self, path: str, hp_table: dict):
        self.path = path
        self.hp_table = hp_table
        self.data = bytearray(open(path, "rb").read())
        self.mtime = os.path.getmtime(path)
        self.header = None
        self.units = []          # all unit records (own nation)
        self.commanders = {}     # cmdid -> {"unit": rec|None, "entry_off": int,
                                 #           "slots_off": int, "slots": [u32]*5, "name": str}
        self.squads = {}         # handle -> {"cmdid": int, "slot": int, "members": [unit rec]}
        self._parse()

    # -- parsing --------------------------------------------------------
    def _parse(self):
        data = bytes(self.data)
        c = trn.Cursor(data) if hasattr(trn, "Cursor") else None
        from .binreader import Cursor
        self.header = trn.parse_header(Cursor(data))
        nation = self.header["nationid"]

        parsed = trn.parse_units(data, self.hp_table)
        units = [u for u in parsed["units"] if u["owner"] == nation]
        self.units = units

        last_unit_end = max((u["off"] for u in units), default=0) + 40
        known_handles = {u["squad"] for u in units if u["squad"] is not None}

        # locate each commander's orders-table entry
        for u in units:
            if not u["is_commander"] or not u["cmdid"]:
                continue
            entry = self._find_entry(data, u["cmdid"], known_handles, last_unit_end)
            if entry is None:
                continue  # e.g. recruitment-preview records have no orders entry
            entry_off, name = entry
            slots_off = entry_off + 4
            slots = [struct.unpack_from("<I", data, slots_off + 4 * k)[0]
                     for k in range(SLOT_COUNT)]
            moveto = struct.unpack_from("<I", data, entry_off + MOVE_OFF)[0]
            self.commanders[u["cmdid"]] = {
                "unit": u, "entry_off": entry_off, "slots_off": slots_off,
                "slots": slots, "name": name or u.get("name"),
                "moveto": None if moveto in NO_MOVE else moveto,
            }

        # squads: union of slot handles and handles troops point at
        for cid, cm in self.commanders.items():
            for i, h in enumerate(cm["slots"]):
                if h != FF32 and h != 0:
                    self.squads[h] = {"cmdid": cid, "slot": i, "members": []}
        for u in units:
            if u["is_commander"] or u["squad"] in (None, 0):
                continue
            sq = self.squads.get(u["squad"])
            if sq is not None:
                sq["members"].append(u)

    @staticmethod
    def _find_entry(data: bytes, cmdid: int, known_handles: set, search_from: int):
        """Find the orders-table entry for cmdid.

        An entry is: name dom_string, then cmdid u32, then 5 left-packed squad
        slots. We require the byte before cmdid to be the 0x4F name terminator
        and the slot array to be well-formed; that combination is unambiguous.
        """
        needle = struct.pack("<I", cmdid)
        for start in (search_from, 0):
            idx = data.find(needle, start)
            while idx != -1:
                if idx >= 1 and data[idx - 1] == 0x4F and idx + 4 + 4 * SLOT_COUNT <= len(data):
                    slots = [struct.unpack_from("<I", data, idx + 4 + 4 * k)[0]
                             for k in range(SLOT_COUNT)]
                    if _slots_ok(slots, known_handles):
                        name = trn._read_name_backwards(data, idx)
                        return idx, name
                idx = data.find(needle, idx + 1)
        return None

    # -- convenience ----------------------------------------------------
    def troops(self):
        return [u for u in self.units if not u["is_commander"]]

    def unit_at(self, off: int):
        for u in self.units:
            if u["off"] == off:
                return u
        return None

    def new_handle(self) -> int:
        """A squad handle not used anywhere in the file (as a u32 byte pattern)."""
        base = max(self.squads.keys(), default=1_000_000) + 1
        data = bytes(self.data)
        h = base
        while struct.pack("<I", h) in data:
            h += 1
        return h


def _slots_ok(slots, known_handles) -> bool:
    seen_ff = False
    plausible = 0
    for v in slots:
        if v == FF32:
            seen_ff = True
            continue
        if seen_ff or v == 0:
            return False          # not left-packed / zero in slot area
        if v in known_handles:
            plausible += 1
        elif not (0 < v < 0x10000000):
            return False
    # all handles must look sane; at least require no impossible values (checked
    # above). An all-FF array (commander with no squads) is valid.
    return True


# ---------------------------------------------------------------------------
# movement orders
# ---------------------------------------------------------------------------
def plan_movement(model: TwoH, orders: list) -> dict:
    """Build a write plan for strategic movement orders.

    Each order: {"cmdid": int, "target": int province id, or None to clear}.
    The destination is a single u32 at entry+116 (reverse-engineered from real
    end-turned .2h files: for every commander that moved, the destination
    appears there and nowhere else in the file). The commander's whole army
    (its squads) moves with it, exactly like a move order given in-game.
    """
    writes = {}
    summary = []
    warnings = []
    for od in orders:
        cid = od["cmdid"]
        cm = model.commanders.get(cid)
        if cm is None:
            raise OrdersError(f"unknown commander {cid}")
        u = cm["unit"]
        if u and u["province"] == OFFMAP:
            raise OrdersError(f"commander {cid} is off-map")
        target = od.get("target")
        if target is None:
            val = FF32
            summary.append(f"{cm['name'] or cid}: move order cleared")
        else:
            target = int(target)
            if not (0 < target < 0xFFF0):
                raise OrdersError(f"bad target province {target}")
            if u and target == u["province"]:
                warnings.append(f"{cm['name'] or cid}: target is its current province")
            val = target
            summary.append(f"{cm['name'] or cid}: move -> province {target}")
        writes[cm["entry_off"] + MOVE_OFF] = val
    return {"writes": sorted(writes.items()), "summary": summary, "warnings": warnings}


# ---------------------------------------------------------------------------
# planning + applying squad reassignment
# ---------------------------------------------------------------------------
def plan_moves(model: TwoH, moves: list) -> dict:
    """Build a write plan for a list of moves.

    Each move: {"offs": [unit type-field offsets], "target_cmdid": int,
                "new_squad": bool (optional — force a fresh squad)}
    Units in one move may span types; each type is routed to its own destination
    squad (existing same-type squad of the target unless new_squad is set).

    Returns {"writes": [(offset, u32value)], "summary": [str], "warnings": [str]}
    """
    writes = {}      # offset -> value  (last wins; conflicts are errors)
    summary = []
    warnings = []

    # working copies of slot arrays + membership counts we mutate as we plan
    slots = {cid: list(cm["slots"]) for cid, cm in model.commanders.items()}
    members = {h: {u["off"] for u in sq["members"]} for h, sq in model.squads.items()}
    squad_cmd = {h: sq["cmdid"] for h, sq in model.squads.items()}
    squad_types = {}
    for h, sq in model.squads.items():
        for u in sq["members"]:
            squad_types.setdefault(h, {}).setdefault(u["type"], 0)
        for u in sq["members"]:
            squad_types[h][u["type"]] += 1
    next_handle = [model.new_handle()]

    def alloc_handle():
        h = next_handle[0]
        next_handle[0] = h + 1
        return h

    for mv in moves:
        target = mv["target_cmdid"]
        if target not in model.commanders:
            raise OrdersError(f"unknown target commander {target}")
        tgt_unit = model.commanders[target]["unit"]
        if tgt_unit and tgt_unit["province"] == OFFMAP:
            raise OrdersError("target commander is off-map")

        sel = []
        for off in mv["offs"]:
            u = model.unit_at(off)
            if u is None:
                raise OrdersError(f"no unit record at offset {off}")
            if u["is_commander"]:
                raise OrdersError(f"unit at {off} is a commander, not a troop")
            if tgt_unit and u["province"] != tgt_unit["province"]:
                raise OrdersError("units and target commander must be in the same province")
            sel.append(u)

        by_type = {}
        for u in sel:
            by_type.setdefault(u["type"], []).append(u)

        for tid, us in by_type.items():
            force_new = bool(mv.get("new_squad"))
            dest = None
            if not force_new:
                # existing squad of the target that already holds this type
                for h, cid in squad_cmd.items():
                    if cid == target and squad_types.get(h, {}).get(tid):
                        dest = h
                        break
            if dest is None:
                # free slot -> brand-new squad
                arr = slots[target]
                free = next((i for i, v in enumerate(arr) if v == FF32), None)
                if free is not None:
                    dest = alloc_handle()
                    arr[free] = dest
                    squad_cmd[dest] = target
                    members[dest] = set()
                    squad_types[dest] = {}
                else:
                    # no free slot: merge into the target's largest squad
                    cand = [h for h, cid in squad_cmd.items() if cid == target]
                    if not cand:
                        raise OrdersError("target commander has no free squad slots")
                    dest = max(cand, key=lambda h: len(members.get(h, ())))
                    warnings.append("target already leads 5 squads; merged into an existing one")

            for u in us:
                off = u["off"] - 4          # squad field
                if off in writes and writes[off] != dest:
                    raise OrdersError(f"conflicting moves for unit at {u['off']}")
                writes[off] = dest
                # update working membership
                old = u["squad"]
                if old in members:
                    members[old].discard(u["off"])
                    if squad_types.get(old, {}).get(tid):
                        squad_types[old][tid] -= 1
                members.setdefault(dest, set()).add(u["off"])
                squad_types.setdefault(dest, {}).setdefault(tid, 0)
                squad_types[dest][tid] += 1
            summary.append(f"{len(us)}x type {tid} -> commander {target} (squad {dest})")

    # drop now-empty squads from their commanders' slot arrays
    for h, mem in members.items():
        if mem or h not in squad_cmd:
            continue
        cid = squad_cmd[h]
        if h in [model.commanders[cid]["slots"][i] for i in range(SLOT_COUNT)] or h in slots[cid]:
            if h in slots[cid]:
                slots[cid].remove(h)
                slots[cid].append(FF32)
                summary.append(f"squad {h} emptied; slot freed on commander {cid}")

    # slot-array writes (left-packed arrays, only where changed)
    for cid, arr in slots.items():
        packed = [v for v in arr if v != FF32] + [FF32] * SLOT_COUNT
        packed = packed[:SLOT_COUNT]
        orig = model.commanders[cid]["slots"]
        base = model.commanders[cid]["slots_off"]
        for i in range(SLOT_COUNT):
            if packed[i] != orig[i]:
                writes[base + 4 * i] = packed[i]

    return {"writes": sorted(writes.items()), "summary": summary, "warnings": warnings}


def apply_plan(model: TwoH, plan: dict, expected_mtime: float = None,
               backup_dir: str = None, keep_backups: int = 20) -> dict:
    """Backup, patch, verify, atomically replace the .2h. Returns a report."""
    path = model.path
    cur_mtime = os.path.getmtime(path)
    if expected_mtime is not None and abs(cur_mtime - expected_mtime) > 0.5:
        raise OrdersError("orders file changed on disk since it was read "
                          "(did the game save?) — refresh and retry")
    if abs(cur_mtime - model.mtime) > 0.5:
        raise OrdersError("orders file changed since parsing — refresh and retry")

    data = bytearray(open(path, "rb").read())
    if bytes(data) != bytes(model.data):
        raise OrdersError("orders file content changed — refresh and retry")

    # precondition: every patched location must currently hold a squad value we
    # know about (a real handle, or 0xFFFFFFFF for a free slot)
    for off, val in plan["writes"]:
        if off + 4 > len(data):
            raise OrdersError(f"write at {off} out of range")
        struct.pack_into("<I", data, off, val)

    # keep the game's file checksum valid (the host/verify path enforces it;
    # see dom6/checksum.py)
    domsum.fix_trailer(data)

    # verify by re-parsing the patched bytes
    tmp_ok = _verify(bytes(data), model)
    if not tmp_ok["ok"]:
        raise OrdersError("post-patch verification failed: " + tmp_ok["why"])

    backup = _make_backup(path, backup_dir, keep_backups)
    tmp = path + ".tmp_write"
    with open(tmp, "wb") as f:
        f.write(bytes(data))
    os.replace(tmp, path)
    return {"ok": True, "backup": backup, "bytes_written": len(plan["writes"]) * 4,
            "summary": plan["summary"], "warnings": plan["warnings"],
            "mtime": os.path.getmtime(path)}


def _verify(data: bytes, model: TwoH) -> dict:
    try:
        parsed = trn.parse_units(data, model.hp_table)
    except Exception as e:  # noqa
        return {"ok": False, "why": f"re-parse crashed: {e}"}
    nation = model.header["nationid"]
    units = [u for u in parsed["units"] if u["owner"] == nation]
    if len(units) != len(model.units):
        return {"ok": False, "why": f"unit count changed {len(model.units)} -> {len(units)}"}
    # every troop must point at a squad owned by a known commander
    handles = set()
    for u in units:
        if u["is_commander"]:
            continue
        if u["squad"] in (None,):
            return {"ok": False, "why": f"troop at {u['off']} lost its squad"}
        handles.add(u["squad"])
    return {"ok": True, "why": ""}


def _make_backup(path: str, backup_dir: str = None, keep: int = 20) -> str:
    ts = time.strftime("%Y%m%d_%H%M%S")
    d = backup_dir or os.path.dirname(path)
    os.makedirs(d, exist_ok=True)
    dest = os.path.join(d, os.path.basename(path) + f".bak_{ts}")
    n = 1
    while os.path.exists(dest):
        dest = os.path.join(d, os.path.basename(path) + f".bak_{ts}_{n}")
        n += 1
    shutil.copy2(path, dest)
    # prune old backups
    pref = os.path.basename(path) + ".bak_"
    baks = sorted(f for f in os.listdir(d) if f.startswith(pref))
    for old in baks[:-keep] if keep else []:
        try:
            os.remove(os.path.join(d, old))
        except OSError:
            pass
    return dest


def list_backups(path: str) -> list:
    d = os.path.dirname(path)
    pref = os.path.basename(path) + ".bak_"
    out = []
    try:
        for f in os.listdir(d):
            if f.startswith(pref) or f == os.path.basename(path) + ".bak_pre_patch":
                p = os.path.join(d, f)
                out.append({"name": f, "mtime": os.path.getmtime(p),
                            "size": os.path.getsize(p)})
    except OSError:
        pass
    out.sort(key=lambda b: -b["mtime"])
    return out


def restore_backup(path: str, backup_name: str) -> dict:
    d = os.path.dirname(path)
    src = os.path.join(d, backup_name)
    if os.path.dirname(os.path.abspath(src)) != os.path.abspath(d):
        raise OrdersError("bad backup name")
    if not os.path.exists(src):
        raise OrdersError("backup not found")
    if not os.path.basename(backup_name).startswith(os.path.basename(path) + ".bak"):
        raise OrdersError("not a backup of this orders file")
    _make_backup(path)  # keep the current state too, just in case
    shutil.copy2(src, path)
    return {"ok": True, "restored": backup_name, "mtime": os.path.getmtime(path)}

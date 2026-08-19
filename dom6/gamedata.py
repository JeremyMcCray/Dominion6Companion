"""Load the dom6inspector unit-trait tables (BaseU.csv / BaseI.csv).

These TSVs are extracted from the game executable by the dom6inspector project
(GPL-3.0, https://github.com/larzm42/dom6inspector) and updated every patch. We load
only the capability columns the companion needs and expose them keyed by unit id.
Bundle the CSVs alongside the app and point DATA_DIR at them.
"""
from __future__ import annotations

import csv
import os

# capability columns we surface (name -> csv column)
CAP_COLUMNS = {
    "mapmove": "mapmove", "ap": "ap", "size": "size", "hp": "hp", "prot": "prot",
    "mr": "mr", "mor": "mor", "att": "att", "def": "def", "str": "str",
    "amphibian": "amphibian", "pooramphibian": "pooramphibian", "aquatic": "aquatic",
    "flying": "flying", "float": "float", "sailingshipsize": "sailingshipsize",
    "forestsurvival": "forestsurvival", "mountainsurvival": "mountainsurvival",
    "wastesurvival": "wastesurvival", "swampsurvival": "swampsurvival",
    "cavesurvival": "cavesurvival", "darkvision": "darkvision", "blind": "blind",
    "stealthy": "stealthy", "assassin": "assassin", "undead": "undead",
    "demon": "demon", "magicbeing": "magicbeing", "inanimate": "inanimate",
    "animal": "animal", "ethereal": "ethereal", "trample": "trample",
    "immortal": "immortal", "holy": "holy", "leader": "leader",
    "undeadleader": "undeadleader", "magicleader": "magicleader",
    "fireres": "fireres", "coldres": "coldres", "poisonres": "poisonres",
    "reinvigoration": "reinvigoration", "patrolbonus": "patrolbonus",
    "siegebonus": "siegebonus", "standard": "standard", "mountmnr": "mountmnr",
}
MAGIC_PATHS = ["F", "A", "W", "E", "S", "D", "N", "G", "B", "H"]


def _to_int(v):
    try:
        return int(v)
    except (ValueError, TypeError):
        return 0


class UnitDB:
    def __init__(self):
        self.units = {}   # id -> dict

    def get(self, uid):
        return self.units.get(int(uid))

    def name(self, uid):
        u = self.units.get(int(uid))
        return u["name"] if u else f"Unit #{uid}"

    def load_csv(self, path):
        if not os.path.exists(path):
            return
        with open(path, newline="", encoding="latin-1") as f:
            reader = csv.DictReader(f, delimiter="\t")
            for row in reader:
                uid = _to_int(row.get("id"))
                if not uid:
                    continue
                rec = {"id": uid, "name": (row.get("name") or "").strip() or f"Unit #{uid}"}
                caps = {}
                for key, col in CAP_COLUMNS.items():
                    val = row.get(col, "")
                    caps[key] = _to_int(val) if val not in ("", None) else 0
                rec["caps"] = caps
                paths = {}
                for p in MAGIC_PATHS:
                    lv = _to_int(row.get(p, 0))
                    if lv:
                        paths[p] = lv
                rec["paths"] = paths
                rec["is_commander"] = bool(caps.get("leader") or caps.get("undeadleader")
                                           or caps.get("magicleader"))
                self.units[uid] = rec

    def summary(self, uid):
        u = self.get(uid)
        if not u:
            return {"id": int(uid), "name": f"Unit #{uid}", "caps": {}, "paths": {}}
        return u


def load_unit_db(data_dir):
    db = UnitDB()
    db.load_csv(os.path.join(data_dir, "BaseU.csv"))
    return db


def hp_table(db):
    """{type_id: base_hp} — the signature the unit-record scanner needs."""
    return {uid: u["caps"].get("hp", 0) for uid, u in db.units.items()
            if u["caps"].get("hp", 0) > 0}


# strategic-movement tier from the raw mapmove field.
def strat_tier(mapmove: int) -> int:
    """Return how many province-steps this unit can attempt in one turn (a companion
    estimate; the game's exact rule also depends on roads and army composition)."""
    if mapmove <= 0:
        return 1
    if mapmove >= 30:
        return 3
    if mapmove >= 20:
        return 2
    return 1

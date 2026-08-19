"""Magic-site database (data/MagicSites.csv, from dom6inspector).

Used to resolve the site ids found in .trn land records (body offsets 0..15,
u16 ids — validated against a live game: throne ids there match the in-game
throne locations exactly).

Thrones are the sites with rarity 11/12/13 = throne level 1/2/3 (a throne's
ascension-point value equals its level for standard thrones).

Gem income columns are per game path: F A W E S D N G(lamour) B(lood).
"""
from __future__ import annotations

import csv
import os

GEM_PATHS = ["F", "A", "W", "E", "S", "D", "N", "G", "B"]


class SiteDB:
    def __init__(self, sites: dict):
        self.sites = sites  # id -> dict

    def get(self, sid):
        try:
            return self.sites.get(int(sid))
        except (TypeError, ValueError):
            return None

    def name(self, sid):
        s = self.get(sid)
        return s["name"] if s else f"Site #{sid}"

    def is_throne(self, sid):
        s = self.get(sid)
        return bool(s and s["throne_level"])


def load_site_db(data_dir: str) -> SiteDB:
    path = os.path.join(data_dir, "MagicSites.csv")
    sites = {}
    if not os.path.exists(path):
        return SiteDB(sites)
    with open(path, encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f, delimiter="\t"):
            try:
                sid = int(row["id"])
            except (KeyError, ValueError):
                continue
            rarity = _num(row.get("rarity"))
            gems = {}
            for p in GEM_PATHS:
                v = _num(row.get(p))
                if v:
                    gems[p] = v
            sites[sid] = {
                "id": sid,
                "name": (row.get("name") or f"Site #{sid}").strip(),
                "rarity": rarity,
                "throne_level": rarity - 10 if rarity in (11, 12, 13) else 0,
                "gems": gems,
                "gold": _num(row.get("gold")),
                "path": (row.get("path") or "").strip(),
            }
    return SiteDB(sites)


def _num(v):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return 0

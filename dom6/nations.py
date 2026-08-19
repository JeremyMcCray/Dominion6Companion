"""Nation id -> name lookup, from dom6inspector's nations.csv."""
from __future__ import annotations

import csv
import os


class NationDB:
    def __init__(self):
        self.by_id = {}

    def load(self, path):
        if not os.path.exists(path):
            return
        with open(path, newline="", encoding="latin-1") as f:
            for row in csv.DictReader(f, delimiter="\t"):
                try:
                    nid = int(row["id"])
                except (KeyError, ValueError, TypeError):
                    continue
                name = (row.get("name") or "").strip()
                epithet = (row.get("epithet") or "").strip()
                era = (row.get("era") or "").strip()
                # keep the first (usually canonical) entry per id
                if nid not in self.by_id and name:
                    self.by_id[nid] = {"id": nid, "name": name, "epithet": epithet, "era": era}

    def name(self, nid):
        if nid is None:
            return None
        n = self.by_id.get(int(nid))
        return n["name"] if n else f"Nation #{nid}"


def load_nation_db(data_dir):
    db = NationDB()
    db.load(os.path.join(data_dir, "nations.csv"))
    return db

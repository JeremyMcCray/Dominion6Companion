"""Parse Dominions 6 .map files: province adjacency, border specs, and terrain.

.map files are plain text and officially documented by Illwinter. We read #neighbour,
#neighbourspec (border type between two provinces) and #terrain (a bitmask per
province). Pixel positions live in the binary .d6m, so the companion lays provinces
out as a graph instead of on the painted image.
"""
from __future__ import annotations

import re

# terrain bitmask bits (from the Dom6 map manual)
TERRAIN_BITS = {
    "smallprov": 1, "largeprov": 2, "sea": 4, "freshwater": 8, "highland": 16,
    "swamp": 32, "waste": 64, "forest": 128, "farm": 256, "nostart": 512,
    "manysites": 1024, "deepsea": 2048, "cave": 4096, "mountains": 8388608,
    "bordermountain": 4194304, "gorge": 8192, "kelp": 268435456, "throne": 536870912,
}

# border-spec flag bits used on #neighbourspec (a.k.a. connection type)
BORDER_BITS = {
    "mountain": 1, "river": 2, "impassable": 4, "road": 8, "wall": 16,
    "cavewall": 32, "coast": 64, "special": 33, "riverspec": 36,
}


def terrain_names(mask: int):
    return [n for n, b in TERRAIN_BITS.items() if mask & b]


class GameMap:
    def __init__(self, name=""):
        self.name = name
        self.title = ""
        self.description = ""
        self.mapsize = None
        self.wrap = ""                # "", "h", "v", or "hv"
        self.neighbours = {}          # pid -> set(pid)
        self.borderspec = {}          # frozenset({a,b}) -> flag int
        self.terrain = {}             # pid -> mask
        self.provinces = set()

    def add_edge(self, a, b):
        self.neighbours.setdefault(a, set()).add(b)
        self.neighbours.setdefault(b, set()).add(a)
        self.provinces.add(a); self.provinces.add(b)

    def is_water(self, pid):
        m = self.terrain.get(pid, 0)
        return bool(m & (TERRAIN_BITS["sea"] | TERRAIN_BITS["deepsea"] | TERRAIN_BITS["freshwater"]))

    def to_dict(self):
        return {
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "mapsize": self.mapsize,
            "wrap": self.wrap,
            "provinces": sorted(self.provinces),
            "neighbours": {p: sorted(n) for p, n in self.neighbours.items()},
            "borderspec": {f"{min(k)}-{max(k)}": v for k, v in self.borderspec.items()},
            "terrain": {p: {"mask": m, "flags": terrain_names(m)} for p, m in self.terrain.items()},
        }


def parse_map(path: str) -> GameMap:
    gm = GameMap(name=path.split("/")[-1].split("\\")[-1])
    with open(path, "r", encoding="latin-1") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("--"):
                continue
            if line.startswith("#neighbourspec"):
                m = re.match(r"#neighbourspec\s+(\d+)\s+(\d+)\s+(\d+)", line)
                if m:
                    a, b, flag = int(m[1]), int(m[2]), int(m[3])
                    gm.add_edge(a, b)
                    gm.borderspec[frozenset((a, b))] = flag
            elif line.startswith("#neighbour"):
                m = re.match(r"#neighbour\s+(\d+)\s+(\d+)", line)
                if m:
                    gm.add_edge(int(m[1]), int(m[2]))
            elif line.startswith("#terrain"):
                m = re.match(r"#terrain\s+(\d+)\s+(-?\d+)", line)
                if m:
                    pid = int(m[1]); mask = int(m[2]) & 0xFFFFFFFF
                    gm.terrain[pid] = mask
                    gm.provinces.add(pid)
            elif line.startswith("#dom2title") or line.startswith("#maptitle"):
                gm.title = line.split(" ", 1)[1] if " " in line else ""
            elif line.startswith("#description"):
                gm.description = line.split(" ", 1)[1].strip('"') if " " in line else ""
            elif line.startswith("#wraparound"):
                gm.wrap = "hv"
            elif line.startswith("#hwraparound"):
                gm.wrap = (gm.wrap + "h") if "h" not in gm.wrap else gm.wrap
            elif line.startswith("#vwraparound"):
                gm.wrap = (gm.wrap + "v") if "v" not in gm.wrap else gm.wrap
            elif line.startswith("#mapsize"):
                m = re.match(r"#mapsize\s+(\d+)\s+(\d+)", line)
                if m:
                    gm.mapsize = [int(m[1]), int(m[2])]
    return gm

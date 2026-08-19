"""Movement-reach computation over the province graph.

Given a unit's capability traits and the parsed map, compute which provinces it can
reach this turn. This is a companion estimate: it respects the hard rules (water needs
amphibious/aquatic/flying/sailing; impassable borders block non-flyers) and the strat
move tier, and flags terrain that would slow a unit. The game's exact resolution also
depends on army composition and events, so treat the shading as guidance.
"""
from __future__ import annotations

from collections import deque

from .mapfile import TERRAIN_BITS, BORDER_BITS
from .gamedata import strat_tier


def _can_enter(caps, gmap, pid):
    m = gmap.terrain.get(pid, 0)
    is_water = bool(m & (TERRAIN_BITS["sea"] | TERRAIN_BITS["deepsea"] | TERRAIN_BITS["freshwater"]))
    if is_water:
        return bool(caps.get("amphibian") or caps.get("aquatic") or caps.get("flying")
                    or caps.get("float") or caps.get("sailingshipsize"))
    return True  # any land-capable unit can enter land


def _border_blocked(caps, gmap, a, b):
    flag = gmap.borderspec.get(frozenset((a, b)), 0)
    if not flag:
        return False
    if caps.get("flying"):
        return False  # flyers ignore mountain/river/wall borders
    if flag & BORDER_BITS["impassable"]:
        return True
    return False


def reachable(gmap, caps, start_pid, max_moves=None):
    """BFS out from start_pid. Returns dict pid -> steps (1..tier)."""
    if max_moves is None:
        max_moves = strat_tier(caps.get("mapmove", 0))
    result = {}
    if start_pid not in gmap.neighbours and start_pid not in gmap.provinces:
        return result
    q = deque([(start_pid, 0)])
    seen = {start_pid}
    while q:
        pid, dist = q.popleft()
        if dist >= max_moves:
            continue
        for nb in gmap.neighbours.get(pid, ()):
            if nb in seen:
                continue
            if not _can_enter(caps, gmap, nb):
                continue
            if _border_blocked(caps, gmap, pid, nb):
                continue
            seen.add(nb)
            result[nb] = dist + 1
            q.append((nb, dist + 1))
    return result


def reach_report(gmap, unit_summary, start_pid):
    caps = unit_summary.get("caps", {})
    tier = strat_tier(caps.get("mapmove", 0))
    reach = reachable(gmap, caps, start_pid, tier)
    return {
        "unit": unit_summary.get("name"),
        "unit_id": unit_summary.get("id"),
        "start": start_pid,
        "strat_moves": tier,
        "mapmove": caps.get("mapmove", 0),
        "flying": bool(caps.get("flying")),
        "amphibious": bool(caps.get("amphibian") or caps.get("aquatic")),
        "reachable": [{"province": p, "steps": s} for p, s in sorted(reach.items())],
        "reachable_count": len(reach),
    }

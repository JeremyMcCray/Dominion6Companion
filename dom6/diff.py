"""Turn-over-turn diffing for the events digest.

Each parsed turn is archived as a JSON snapshot. Comparing turn N to N-1 gives a single
digest: provinces gained/lost, ownership flips, new event-log lines, and commander
roster changes. This is the file-watching companion's answer to Dominions' click-through
turn popups — one screen, with totals.
"""
from __future__ import annotations

import json
import os


def snapshot_path(snap_dir, game, turn):
    safe = "".join(c for c in game if c.isalnum() or c in "-_") or "game"
    return os.path.join(snap_dir, f"{safe}__turn{turn:03d}.json")


def save_snapshot(snap_dir, parsed):
    os.makedirs(snap_dir, exist_ok=True)
    path = snapshot_path(snap_dir, parsed.get("gamename", "game"), parsed.get("turn", 0))
    slim = {
        "turn": parsed.get("turn"),
        "gamename": parsed.get("gamename"),
        "nationid": parsed.get("nationid"),
        "provinces": [
            {"id": p["id"], "name": p["name"], "owner": p.get("owner"),
             "description": p.get("description", "")}
            for p in parsed.get("provinces", [])
        ],
        "commanders": [c["name"] for c in parsed.get("commanders", [])],
    }
    with open(path, "w") as f:
        json.dump(slim, f)
    return path


def load_snapshot(snap_dir, game, turn):
    path = snapshot_path(snap_dir, game, turn)
    if os.path.exists(path):
        with open(path) as f:
            return json.load(f)
    return None


def _last_event_line(desc):
    if not desc:
        return ""
    # descriptions are chronological; the last non-empty paragraph is the newest event
    parts = [p.strip() for p in desc.replace("\r", "\n").split("\n") if p.strip()]
    return parts[-1] if parts else ""


def diff_turns(prev, curr, nation_id=None):
    """Return a structured digest of what changed from prev -> curr."""
    if not prev:
        return {"first_turn": True, "turn": curr.get("turn")}

    pmap = {p["id"]: p for p in prev.get("provinces", [])}
    cmap = {p["id"]: p for p in curr.get("provinces", [])}
    nation = nation_id if nation_id is not None else curr.get("nationid")

    gained, lost, flipped, new_events = [], [], [], []
    for pid, cp in cmap.items():
        pp = pmap.get(pid)
        co, po = cp.get("owner"), (pp.get("owner") if pp else None)
        if co != po:
            entry = {"id": pid, "name": cp["name"], "from": po, "to": co}
            if co == nation and po != nation:
                gained.append(entry)
            elif po == nation and co != nation:
                lost.append(entry)
            else:
                flipped.append(entry)
        # new event-log line (the newest paragraph differs)
        if pp is not None:
            last_c = _last_event_line(cp.get("description", ""))
            last_p = _last_event_line(pp.get("description", ""))
            if last_c and last_c != last_p:
                new_events.append({"id": pid, "name": cp["name"], "event": last_c})

    prev_cmd = set(prev.get("commanders", []))
    curr_cmd = set(curr.get("commanders", []))
    cmd_gained = sorted(curr_cmd - prev_cmd)
    cmd_lost = sorted(prev_cmd - curr_cmd)

    return {
        "first_turn": False,
        "turn": curr.get("turn"),
        "prev_turn": prev.get("turn"),
        "provinces_gained": gained,
        "provinces_lost": lost,
        "provinces_flipped": flipped,
        "new_events": new_events,
        "commanders_gained": cmd_gained,
        "commanders_lost": cmd_lost,
        "totals": {
            "gained": len(gained), "lost": len(lost), "flipped": len(flipped),
            "events": len(new_events),
            "commanders_delta": len(curr_cmd) - len(prev_cmd),
        },
    }


def list_snapshots(snap_dir, game=None):
    if not os.path.isdir(snap_dir):
        return []
    out = []
    for fn in sorted(os.listdir(snap_dir)):
        if fn.endswith(".json"):
            try:
                with open(os.path.join(snap_dir, fn)) as f:
                    d = json.load(f)
                if game is None or d.get("gamename") == game:
                    out.append({"turn": d.get("turn"), "gamename": d.get("gamename")})
            except Exception:
                pass
    return sorted(out, key=lambda x: (x.get("gamename") or "", x.get("turn") or 0))

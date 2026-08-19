#!/usr/bin/env python3
"""Dominions 6 Companion — local web app.

Watches your Dominions 6 savedgames folder, parses the current .trn each turn, and
serves a browser UI with three views:

  1. Army & Roster  — your provinces, commander roster, and a unit-capability browser
                       with trait filters (water-crossing, mountain, darkvision, ...).
  2. Movement       — pick a unit type and a province; see reachable provinces shaded
                       on a graph of the map, respecting terrain and traits.
  3. Turn Digest    — one screen of what changed since last turn: provinces gained/lost,
                       new events, commander changes. No click-through.

  4. Army Editor    — reassign troops between commanders with one click (writes your
                       .2h orders file with backups; also served compact at /overlay).

Views 1–3 are read-only. The Army Editor writes ONLY the .2h orders file — never
the .trn — and keeps timestamped backups next to it.

Run:  python server.py            (auto-detects %APPDATA%\\Dominions6\\savedgames)
      python server.py --saves "C:\\path\\to\\savedgames" --game srvgame_peej10
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import subprocess

from dom6 import trn as trnmod
from dom6 import mapfile as mapmod
from dom6 import diff as diffmod
from dom6 import orders as ordersmod
from dom6 import d6m as d6mmod
from dom6.gamedata import load_unit_db, strat_tier, hp_table
from dom6.nations import load_nation_db
from dom6.sites import load_site_db
from dom6.movement import reach_report, reachable
from dom6.sprites import SpriteService

DATA_DIR = os.path.join(HERE, "data")
SNAP_DIR = os.path.join(HERE, "snapshots")
MAP_CACHE_DIR = os.path.join(DATA_DIR, "map_cache")


def default_saves_dir():
    appdata = os.environ.get("APPDATA")
    if appdata:
        p = os.path.join(appdata, "Dominions6", "savedgames")
        if os.path.isdir(p):
            return p
    # Linux/Mac fallbacks
    for p in [os.path.expanduser("~/.local/share/dominions6/savedgames"),
              os.path.expanduser("~/.dominions6/savedgames")]:
        if os.path.isdir(p):
            return p
    return None


class Companion:
    """Holds parsed state and re-parses when the watched file changes."""

    def __init__(self, saves_dir, game=None, extra_maps=None):
        self.saves_dir = saves_dir
        self.game = game
        self.extra_maps = extra_maps or []
        self.unit_db = load_unit_db(DATA_DIR)
        self.hp_table = hp_table(self.unit_db)
        self.nation_db = load_nation_db(DATA_DIR)
        self.site_db = load_site_db(DATA_DIR)
        self.sprites = SpriteService(
            name_to_id={u["name"].lower(): uid for uid, u in self.unit_db.units.items()},
            cache_dir=os.path.join(DATA_DIR, "sprite_cache"),
            mount_ids={u["caps"]["mountmnr"] for u in self.unit_db.units.values()
                       if u["caps"].get("mountmnr")})
        self.lock = threading.Lock()
        self.state = {"loaded": False, "message": "No turn parsed yet."}
        self.maps = {}
        self._mtime = None
        self._path = None

    # -- file discovery -------------------------------------------------
    def _find_trn(self):
        if not self.saves_dir or not os.path.isdir(self.saves_dir):
            return None
        pats = []
        if self.game:
            pats.append(os.path.join(self.saves_dir, self.game, "*.trn"))
            pats.append(os.path.join(self.saves_dir, f"{self.game}*.trn"))
        pats.append(os.path.join(self.saves_dir, "**", "*.trn"))
        pats.append(os.path.join(self.saves_dir, "*.trn"))
        found = []
        for pat in pats:
            found.extend(glob.glob(pat, recursive=True))
            if found:
                break
        if not found:
            return None
        # newest .trn wins
        return max(found, key=os.path.getmtime)

    def _find_2h(self, trn_path, game, turn):
        """Find the player's .2h for the same game (used to confirm ownership)."""
        d = os.path.dirname(trn_path)
        # the game names both files after your nation (mid_ermor.trn ↔ mid_ermor.2h),
        # so the same-stem sibling is authoritative when it exists
        stem = os.path.splitext(trn_path)[0] + ".2h"
        if os.path.exists(stem):
            return stem
        cands = glob.glob(os.path.join(d, "*.2h"))
        if self.saves_dir:
            cands += glob.glob(os.path.join(self.saves_dir, "**", "*.2h"), recursive=True)
        # newest .2h in the same folder is the best guess for the current game
        cands = [c for c in cands if os.path.exists(c)]
        if not cands:
            return None
        same_dir = [c for c in cands if os.path.dirname(c) == d]
        pool = same_dir or cands
        return max(pool, key=os.path.getmtime)

    def _find_map(self, map_name, trn_path):
        """Locate a .map by name near the save, or use bundled/extra maps."""
        candidates = []
        if trn_path:
            d = os.path.dirname(trn_path)
            candidates += [os.path.join(d, map_name),
                           os.path.join(d, "..", map_name)]
        if self.saves_dir:
            candidates += glob.glob(os.path.join(self.saves_dir, "**", map_name), recursive=True)
        candidates += self.extra_maps
        candidates += glob.glob(os.path.join(self.saves_dir or ".", "**", "*.map"), recursive=True) if self.saves_dir else []
        for c in candidates:
            if c and os.path.exists(c) and os.path.basename(c) == map_name:
                return c
        # fall back to any provided extra map
        for c in self.extra_maps:
            if os.path.exists(c):
                return c
        return None

    # -- parsing --------------------------------------------------------
    def refresh(self, force=False):
        path = self._find_trn()
        if not path:
            with self.lock:
                self.state = {"loaded": False,
                              "message": f"No .trn found under {self.saves_dir!r}."}
            return
        mtime = os.path.getmtime(path)
        if not force and path == self._path and mtime == self._mtime:
            return
        self._path, self._mtime = path, mtime
        parsed = trnmod.parse_turn(path, unit_hp=self.hp_table)

        # let the sprite service serve the same sprite-mod images the game uses
        try:
            self.sprites.set_enabled_mods((parsed.get("settings") or {}).get("mods"))
        except Exception as e:  # noqa - sprites are cosmetic, never block a refresh
            print("sprite mod scan:", e)

        # attach map(s)
        map_name = (parsed.get("settings") or {}).get("map_file") or ""
        gmap = None
        if map_name:
            mp = self._find_map(map_name, path)
            if mp:
                gmap = mapmod.parse_map(mp)
        if gmap is None and self.extra_maps:
            gmap = mapmod.parse_map(self.extra_maps[0])

        # cross-check ownership against the player's own .2h, if present alongside.
        owned_confirmed = None
        twoh = self._find_2h(path, parsed.get("gamename"), parsed.get("turn"))
        if twoh:
            try:
                own = trnmod.parse_2h(twoh)
                owned_confirmed = {p["id"] for p in own.get("owned_provinces", [])}
            except Exception as e:  # noqa
                parsed.setdefault("warnings", []).append(f".2h cross-check: {e}")

        # enrich provinces with nation names + terrain
        for p in parsed.get("provinces", []):
            if owned_confirmed is not None:
                p["owner_confirmed"] = p["id"] in owned_confirmed
                # the .2h is authoritative for the player's own provinces
                if p["id"] in owned_confirmed:
                    p["owner"] = parsed.get("nationid")
            p["owner_name"] = self.nation_db.name(p["owner"]) if p.get("owner") else None
            if gmap:
                t = gmap.terrain.get(p["id"])
                p["terrain"] = mapmod.terrain_names(t) if t is not None else []
                p["neighbours"] = sorted(gmap.neighbours.get(p["id"], []))
            p["sites_info"] = [
                {"id": s["id"], "name": s["name"],
                 "throne_level": s["throne_level"], "gems": s["gems"]}
                for s in (self.site_db.get(sid) for sid in p.get("sites", [])) if s]

        thrones = self._build_thrones(parsed)

        # nation resources (gold / gems) — decoded by dom6/kingdom.py once the
        # Kingdom-struct offsets are validated; absent module or failure = hidden
        resources = None
        try:
            from dom6 import kingdom as kingdommod
            with open(path, "rb") as f:
                resources = kingdommod.parse_kingdom(f.read(), parsed.get("nationid"))
        except ImportError:
            pass
        except Exception as e:  # noqa - resources are optional, never block a refresh
            parsed.setdefault("warnings", []).append(f"kingdom decode: {e}")

        # build the enriched army view (per province: commanders + squads + loose troops)
        army_view = self._build_army_view(parsed, gmap)

        # sighted foreign units (what the .trn lets us see of other nations).
        # Filter to nations that can actually be playing: same era as the game,
        # or already seen owning a province. Records whose "owner" is not a real
        # nation are indep garrisons / corpse piles (not decoded yet) — skip.
        era_num = str((parsed.get("settings") or {}).get("era_num") or "")
        owners_seen = {p.get("owner") for p in parsed.get("provinces", []) if p.get("owner")}

        def _is_participant(nid):
            if nid in owners_seen:
                return True
            info = self.nation_db.by_id.get(nid)
            return bool(info and str(info.get("era")) == era_num)

        sighted_view = {}
        for pid, bynat in (parsed.get("sighted") or {}).items():
            lst = []
            for nid, nb in sorted(bynat.items(), key=lambda kv: -kv[1]["count"]):
                if not _is_participant(nid):
                    continue
                types = sorted(nb["types"].items(), key=lambda kv: -kv[1])[:8]
                lst.append({"nation": nid, "nation_name": self.nation_db.name(nid),
                            "count": nb["count"], "commanders": nb["commanders"],
                            "types": [{"type": t, "count": n,
                                       "name": self.unit_db.name(t)} for t, n in types]})
            if lst:
                sighted_view[pid] = lst

        # archive + diff
        diffmod.save_snapshot(SNAP_DIR, parsed)
        prev = diffmod.load_snapshot(SNAP_DIR, parsed.get("gamename"),
                                     (parsed.get("turn") or 1) - 1)
        digest = diffmod.diff_turns(prev, _slim(parsed), parsed.get("nationid"))
        # resolve nation names in digest
        for key in ("provinces_gained", "provinces_lost", "provinces_flipped"):
            for e in digest.get(key, []):
                e["from_name"] = self.nation_db.name(e["from"]) if e.get("from") else "—"
                e["to_name"] = self.nation_db.name(e["to"]) if e.get("to") else "—"

        with self.lock:
            self.state = {
                "loaded": True,
                "path": path,
                "game_folder": os.path.basename(os.path.dirname(path)),
                "turn": parsed.get("turn"),
                "gamename": parsed.get("gamename"),
                "nationid": parsed.get("nationid"),
                "nation_name": self.nation_db.name(parsed.get("nationid")),
                "settings": parsed.get("settings"),
                "planes": parsed.get("planes", []),
                "provinces": parsed.get("provinces", []),
                "commanders": parsed.get("commanders", []),
                "warnings": parsed.get("warnings", []),
                "digest": digest,
                "map_loaded": gmap is not None,
                "map_name": map_name,
                "ownership_confirmed": owned_confirmed is not None,
                "army": army_view,
                "sighted": sighted_view,
                "thrones": thrones,
                "resources": resources,
                "snapshots": diffmod.list_snapshots(SNAP_DIR, parsed.get("gamename")),
            }
            if gmap:
                self.maps[map_name] = gmap
                self._current_map = gmap
            else:
                self._current_map = None
        # pre-render the real map images off the request path (no-op when cached)
        threading.Thread(target=self.warm_map_cache, daemon=True).start()

    def _build_thrones(self, parsed):
        """All thrones visible in the .trn (throne locations are public from turn 1).

        Claim status is best-effort: the province event log records claims
        ("... has claimed the Throne of ..."), so we surface the matching line.
        """
        import re
        out = []
        for p in parsed.get("provinces", []):
            for sid in p.get("sites", []):
                s = self.site_db.get(sid)
                if not s or not s["throne_level"]:
                    continue
                desc = p.get("description") or ""
                claim = None
                m = re.search(r"([^.!]*\bclaimed[^.!]*[.!]?)", desc)
                if m:
                    claim = m.group(1).strip()
                out.append({
                    "province": p["id"], "prov_name": p["name"],
                    "site": sid, "name": s["name"], "level": s["throne_level"],
                    "owner": p.get("owner"),
                    "owner_name": self.nation_db.name(p["owner"]) if p.get("owner") else None,
                    "claim_note": claim,
                })
        out.sort(key=lambda t: (-t["level"], t["name"]))
        return out

    def _build_army_view(self, parsed, gmap):
        army = parsed.get("army")
        if not army:
            return None
        own = parsed.get("nationid")
        prov_names = {p["id"]: p["name"] for p in parsed.get("provinces", [])}
        valid_provs = set(prov_names) | {0xFFF9}
        owned_ids = {p["id"] for p in parsed.get("provinces", []) if p.get("owner") == own}

        def unit_card(tid, count):
            u = self.unit_db.get(tid)
            name = u["name"] if u else f"Unit #{tid}"
            caps = (u or {}).get("caps", {})
            badges = _cap_badges(caps)
            return {"type": tid, "name": name, "count": count, "badges": badges,
                    "mapmove": caps.get("mapmove", 0)}

        provinces = []
        for pid, pb in army["provinces"].items():
            if pid not in valid_provs:
                continue  # drop mis-parsed province ids
            # keep only the player's own units — the .trn also carries other nations'
            # dormant gods and fogged records that aren't a trustworthy enemy view.
            commanders = []
            for cm in pb["commanders"]:
                if cm["owner"] != own:
                    continue
                squads = [unit_card(t, c) for t, c in
                          sorted(cm["squads"].items(), key=lambda kv: -kv[1])]
                total = sum(s["count"] for s in squads)
                commanders.append({
                    "cmdid": cm.get("cmdid"),
                    "name": cm.get("name"),
                    "type": cm["type"],
                    "type_name": self.unit_db.name(cm["type"]),
                    "squads": squads,
                    "troop_total": total,
                    "badges": _cap_badges((self.unit_db.get(cm["type"]) or {}).get("caps", {})),
                })
            loose = [unit_card(t, c) for t, c in
                     sorted(pb["loose"].items(), key=lambda kv: -kv[1])]
            unit_total = pb["owners"].get(own, 0)
            # drop noise: a province with only a lone loose troop and no commander that
            # isn't one you own is almost always a single mis-matched record.
            owns_here = pid in owned_ids
            if not commanders:
                if not owns_here and unit_total <= 1:
                    continue
            if not commanders and not loose:
                continue
            roll = _capability_rollup(self.unit_db, pb, loose)
            off = pid == 0xFFF9
            provinces.append({
                "province": pid,
                "name": "Dormant / off-map" if off else prov_names.get(pid, f"Prov {pid}"),
                "off_map": off,
                "commanders": commanders,
                "loose": loose,
                "unit_total": unit_total,
                "capabilities": roll,
            })
        provinces.sort(key=lambda x: (x["off_map"], -x["unit_total"]))
        my_units = sum(p["unit_total"] for p in provinces)
        return {"provinces": provinces, "unit_count": my_units,
                "commander_count": sum(len(p["commanders"]) for p in provinces)}

    def get_state(self):
        with self.lock:
            return self.state

    # -- game selection -------------------------------------------------
    def list_games(self):
        """Save folders that contain a .trn, for the game-picker dropdown."""
        games = []
        if self.saves_dir and os.path.isdir(self.saves_dir):
            for name in os.listdir(self.saves_dir):
                d = os.path.join(self.saves_dir, name)
                if not os.path.isdir(d):
                    continue
                trns = glob.glob(os.path.join(d, "*.trn"))
                if not trns:
                    continue
                newest = max(trns, key=os.path.getmtime)
                games.append({
                    "name": name,
                    "nation_file": os.path.splitext(os.path.basename(newest))[0],
                    "mtime": os.path.getmtime(newest),
                })
        games.sort(key=lambda g: -g["mtime"])
        with self.lock:
            loaded_path = self.state.get("path") if self.state.get("loaded") else None
        return {
            "games": games,
            "selected": self.game,
            "loaded": os.path.basename(os.path.dirname(loaded_path)) if loaded_path else None,
        }

    def set_game(self, name):
        """Focus a save folder by name; empty/None = auto (newest .trn anywhere)."""
        name = (name or "").strip()
        if name:
            # folder names only — no path components
            if name != os.path.basename(name) or name in (".", ".."):
                return {"error": "invalid game name"}
            d = os.path.join(self.saves_dir or "", name)
            if not os.path.isdir(d) or not glob.glob(os.path.join(d, "*.trn")):
                return {"error": f"no save folder with a .trn named {name!r}"}
        self.game = name or None
        self._path = self._mtime = None  # force rediscovery of the newest .trn
        self.refresh(force=True)
        out = self.list_games()
        out["ok"] = True
        return out

    # -- army editor (writes to the .2h orders file) --------------------
    def _current_2h(self):
        trn_path = self._find_trn()
        if not trn_path:
            return None
        return self._find_2h(trn_path, None, None)

    def game_running(self):
        """Best-effort check whether Dominions 6 is running (cached 5s)."""
        now = time.time()
        if getattr(self, "_gr_at", 0) > now - 5:
            return self._gr
        running = False
        try:
            if os.name == "nt":
                out = subprocess.run(["tasklist", "/FO", "CSV"], capture_output=True,
                                     text=True, timeout=5).stdout.lower()
            else:
                out = subprocess.run(["ps", "-A"], capture_output=True,
                                     text=True, timeout=5).stdout.lower()
            running = ("dom6" in out) or ("dominions6" in out) or ("dominions 6" in out)
        except Exception:  # noqa
            running = False
        self._gr, self._gr_at = running, now
        return running

    def _turn_sync(self, twoh_path, twoh_turn):
        """Compare the .2h turn against the .trn turn of the same game.

        In online (network) games the client downloads the new .trn on connect but
        leaves last turn's .2h on disk until you open your nation's turn once — so a
        mismatch means edits would be silently discarded when the game writes the
        fresh orders file. Returns (trn_turn, stale) — stale is None if unknown.
        """
        with self.lock:
            if not self.state.get("loaded"):
                return None, None
            trn_turn = self.state.get("turn")
            trn_path = self.state.get("path")
        if trn_turn is None or not trn_path:
            return None, None
        if os.path.dirname(os.path.abspath(trn_path)) != \
           os.path.dirname(os.path.abspath(twoh_path)):
            return trn_turn, None  # different game folder — can't compare
        return trn_turn, (twoh_turn != trn_turn)

    def editor_state(self):
        """Army-editor model built from the .2h (the file the game actually reads)."""
        self.refresh()
        twoh = self._current_2h()
        if not twoh:
            return {"loaded": False, "message": "No .2h orders file found next to the .trn."}
        try:
            m = ordersmod.TwoH(twoh, self.hp_table)
        except Exception as e:  # noqa
            return {"loaded": False, "message": f"Could not parse orders file: {e}"}
        trn_turn, stale_turn = self._turn_sync(twoh, m.header["turnnumber"])
        with self.lock:
            prov_names = {p["id"]: p["name"] for p in self.state.get("provinces", [])}

        def group(members):
            by = {}
            for u in members:
                g = by.setdefault(u["type"], {"type": u["type"], "offs": [], "count": 0})
                g["offs"].append(u["off"])
                g["count"] += 1
            out = []
            for g in by.values():
                du = self.unit_db.get(g["type"])
                caps = (du or {}).get("caps", {})
                g["name"] = du["name"] if du else f"Unit #{g['type']}"
                g["badges"] = _cap_badges(caps)
                g["mapmove"] = caps.get("mapmove", 0)
                out.append(g)
            out.sort(key=lambda g: -g["count"])
            return out

        def prov_bucket(provs, pid):
            off = pid == ordersmod.OFFMAP
            return provs.setdefault(pid, {
                "province": pid, "off_map": off,
                "name": "Dormant / off-map" if off else prov_names.get(pid, f"Prov {pid}"),
                "commanders": [], "_unassigned": []})

        provs = {}
        for cid, cm in m.commanders.items():
            u = cm["unit"]
            pv = prov_bucket(provs, u["province"])
            du = self.unit_db.get(u["type"])
            caps = (du or {}).get("caps", {})
            squads = [{"handle": h, "slot": sq["slot"], "groups": group(sq["members"]),
                       "total": len(sq["members"])}
                      for h, sq in m.squads.items() if sq["cmdid"] == cid]
            squads.sort(key=lambda s: s["slot"])
            pv["commanders"].append({
                "cmdid": cid,
                "name": cm["name"] or (du["name"] if du else f"#{cid}"),
                "moveto": cm.get("moveto"),
                "type": u["type"], "type_name": self.unit_db.name(u["type"]),
                "hp": u["hp"], "badges": _cap_badges(caps),
                "leadership": {"normal": caps.get("leader") or 0,
                               "undead": caps.get("undeadleader") or 0,
                               "magic": caps.get("magicleader") or 0},
                "squads": squads,
                "total": sum(s["total"] for s in squads),
                "free_slots": sum(1 for v in cm["slots"] if v == ordersmod.FF32),
            })
        for u in m.troops():
            if u["squad"] in (None, 0) or u["squad"] not in m.squads:
                prov_bucket(provs, u["province"])["_unassigned"].append(u)
        for pv in provs.values():
            pv["unassigned"] = group(pv.pop("_unassigned"))
            pv["commanders"].sort(key=lambda c2: -c2["total"])
        plist = sorted(provs.values(),
                       key=lambda p: (p["off_map"],
                                      -sum(c2["total"] for c2 in p["commanders"])))
        return {
            "loaded": True, "path": twoh, "mtime": m.mtime,
            "trn_turn": trn_turn, "stale_turn": bool(stale_turn),
            "turn": m.header["turnnumber"], "nationid": m.header["nationid"],
            "nation_name": self.nation_db.name(m.header["nationid"]),
            "gamename": m.header["gamename"],
            "provinces": plist,
            "game_running": self.game_running(),
            "backups": ordersmod.list_backups(twoh)[:12],
        }

    def _apply_orders(self, payload, planner):
        """Shared guard + plan + apply path for all .2h order writes."""
        self.refresh()
        twoh = self._current_2h()
        if not twoh:
            return {"error": "no .2h orders file found"}
        try:
            m = ordersmod.TwoH(twoh, self.hp_table)
        except Exception as e:  # noqa
            return {"error": f"could not parse orders file: {e}"}
        trn_turn, stale_turn = self._turn_sync(twoh, m.header["turnnumber"])
        if stale_turn:
            return {"error": f"orders file is from turn {m.header['turnnumber']} but the "
                             f"game is on turn {trn_turn} — the game would discard these "
                             f"edits. Open your nation's turn in Dominions once (it writes "
                             f"the new turn's orders file), then come back here.",
                    "stale": True, "stale_turn": True}
        based = payload.get("based_mtime")
        if based is not None and abs(m.mtime - float(based)) > 0.5:
            return {"error": "orders file changed on disk since the editor loaded "
                             "(did the game save?) — refresh and retry", "stale": True}
        try:
            plan = planner(m)
            rep = ordersmod.apply_plan(m, plan,
                                       expected_mtime=float(based) if based is not None else None)
        except ordersmod.OrdersError as e:
            return {"error": str(e)}
        rep["game_running"] = self.game_running()
        return rep

    def reassign(self, payload):
        return self._apply_orders(
            payload, lambda m: ordersmod.plan_moves(m, payload.get("moves", [])))

    def set_movement(self, payload):
        return self._apply_orders(
            payload, lambda m: ordersmod.plan_movement(m, payload.get("orders", [])))

    def restore(self, payload):
        twoh = self._current_2h()
        if not twoh:
            return {"error": "no .2h orders file found"}
        try:
            return ordersmod.restore_backup(twoh, payload.get("backup", ""))
        except ordersmod.OrdersError as e:
            return {"error": str(e)}

    # -- feature endpoints ---------------------------------------------
    def unit_search(self, q, filters):
        q = (q or "").lower().strip()
        out = []
        for uid, u in self.unit_db.units.items():
            if q and q not in u["name"].lower() and q != str(uid):
                continue
            caps = u["caps"]
            if filters and not all(caps.get(f) for f in filters):
                continue
            out.append(_unit_card(u))
            if len(out) >= 300:
                break
        out.sort(key=lambda x: x["name"])
        return {"count": len(out), "units": out, "filters": filters}

    def unit_detail(self, uid):
        u = self.unit_db.get(uid)
        return _unit_card(u) if u else None

    def movement(self, uid, start):
        u = self.unit_db.get(uid)
        gmap = getattr(self, "_current_map", None)
        if not u:
            return {"error": "unknown unit id"}
        if not gmap:
            return {"error": "no map loaded"}
        rep = reach_report(gmap, u, int(start))
        # attach province names from current state
        with self.lock:
            names = {p["id"]: p["name"] for p in self.state.get("provinces", [])}
        for r in rep["reachable"]:
            r["name"] = names.get(r["province"], f"Prov {r['province']}")
        rep["start_name"] = names.get(int(start), f"Prov {start}")
        return rep

    def map_graph(self):
        gmap = getattr(self, "_current_map", None)
        if not gmap:
            return {"error": "no map loaded"}
        with self.lock:
            owners = {p["id"]: p.get("owner") for p in self.state.get("provinces", [])}
            names = {p["id"]: p["name"] for p in self.state.get("provinces", [])}
        d = gmap.to_dict()
        d["owners"] = owners
        d["names"] = names
        d["nation_names"] = {str(nid): self.nation_db.name(nid)
                             for nid in set(v for v in owners.values() if v)}
        return d

    # -- real map rendering (.d6m) --------------------------------------
    def _find_plane_file(self, fname):
        """Locate a plane's .map or .d6m file by basename (savedgames first)."""
        if not fname:
            return None
        with self.lock:
            trn_path = self.state.get("path")
        dirs = []
        if trn_path:
            dirs.append(os.path.dirname(trn_path))
        appdata = os.environ.get("APPDATA")
        if appdata:
            dirs.append(os.path.join(appdata, "Dominions6", "maps"))
        for d in dirs:
            p = os.path.join(d, fname)
            if os.path.exists(p):
                return p
        if self.saves_dir and os.path.isdir(self.saves_dir):
            hits = glob.glob(os.path.join(self.saves_dir, "**", fname), recursive=True)
            if hits:
                return hits[0]
        return None

    def _plane_style(self, plane_id):
        return "under" if plane_id else "surface"

    def map_meta(self):
        """Per-plane real-map metadata: sizes, wrap, anchors keyed by GLOBAL ids."""
        with self.lock:
            planes = list(self.state.get("planes") or [])
            loaded = self.state.get("loaded")
        if not loaded:
            return {"error": "no turn loaded"}
        out = []
        for pl in planes:
            d6m_path = self._find_plane_file(pl.get("image_file"))
            if not d6m_path or not d6m_path.lower().endswith(".d6m"):
                continue  # e.g. the Void uses nexus.tga — no real map to render
            try:
                info = self._d6m_info(d6m_path)
            except Exception as e:  # noqa
                print("d6m parse:", pl.get("image_file"), e)
                continue
            wrap = ""
            mp = self._find_plane_file(pl.get("map_file"))
            if mp:
                try:
                    wrap = mapmod.parse_map(mp).wrap
                except Exception:  # noqa
                    pass
            first = pl.get("first_prov") or 1
            v = str(os.stat(d6m_path).st_mtime_ns)
            out.append({
                "plane": pl["id"], "name": pl["name"],
                "width": info["width"], "height": info["height"],
                "first_prov": first, "last_prov": pl.get("last_prov"),
                "wrap": wrap,
                "anchors": {str(first + i): [a[0], a[1]]
                            for i, a in enumerate(info["anchors"])},
                "terrain_mask": {str(first + i): a[2]
                                 for i, a in enumerate(info["anchors"])},
                "terrain_img": f"/api/mapimage?plane={pl['id']}&kind=terrain&v={v}",
                "ids_img": f"/api/mapimage?plane={pl['id']}&kind=ids&v={v}",
            })
        return {"planes": out}

    def _d6m_info(self, path):
        """Header + anchors for a .d6m, cached by (path, mtime)."""
        key = (path, os.path.getmtime(path))
        cache = getattr(self, "_d6m_cache", None)
        if cache is None:
            cache = self._d6m_cache = {}
        if key not in cache:
            m = d6mmod.D6M(path)
            cache.clear()  # keep at most a handful; maps are per-game
            cache[key] = {"width": m.width, "height": m.height, "anchors": m.anchors}
        return cache[key]

    def map_image_path(self, plane_id, kind):
        """Cached render of a plane's terrain/ids PNG; returns a file path."""
        if kind not in ("terrain", "ids"):
            return None
        with self.lock:
            planes = list(self.state.get("planes") or [])
        pl = next((p for p in planes if p["id"] == plane_id), None)
        if not pl:
            return None
        d6m_path = self._find_plane_file(pl.get("image_file"))
        if not d6m_path or not d6m_path.lower().endswith(".d6m"):
            return None
        lock = getattr(self, "_render_lock", None)
        if lock is None:
            lock = self._render_lock = threading.Lock()
        with lock:
            return d6mmod.cached_render(d6m_path, MAP_CACHE_DIR, kind,
                                        style=self._plane_style(plane_id))

    def warm_map_cache(self):
        """Pre-render all planes' map PNGs in the background (idempotent)."""
        with self.lock:
            planes = [p["id"] for p in (self.state.get("planes") or [])]
        for pid in planes:
            for kind in ("terrain", "ids"):
                try:
                    self.map_image_path(pid, kind)
                except Exception as e:  # noqa
                    print("map render:", e)


def _slim(parsed):
    return {
        "turn": parsed.get("turn"), "gamename": parsed.get("gamename"),
        "nationid": parsed.get("nationid"),
        "provinces": [{"id": p["id"], "name": p["name"], "owner": p.get("owner"),
                       "description": p.get("description", "")}
                      for p in parsed.get("provinces", [])],
        "commanders": [c["name"] for c in parsed.get("commanders", [])],
    }


_ROLLUP_CAPS = [("amphibian", "amphibian"), ("flying", "flying"),
                ("mountainsurvival", "mountain"), ("forestsurvival", "forest"),
                ("darkvision", "darkvision"), ("undead", "undead"),
                ("holy", "sacred"), ("stealthy", "stealthy")]


def _cap_badges(caps):
    out = []
    for key, label in [("amphibian", "amphibian"), ("aquatic", "aquatic"),
                       ("flying", "flying"), ("mountainsurvival", "mountain survival"),
                       ("forestsurvival", "forest survival"), ("darkvision", "darkvision"),
                       ("stealthy", "stealthy"), ("undead", "undead"), ("demon", "demon"),
                       ("ethereal", "ethereal"), ("trample", "trample"),
                       ("immortal", "immortal"), ("holy", "sacred")]:
        if caps.get(key):
            out.append(label)
    return out


def _capability_rollup(db, pb, loose):
    """Count troops in this province sharing each capability (e.g. 23/40 amphibian)."""
    total = 0
    counts = {label: 0 for _, label in _ROLLUP_CAPS}
    def add(tid, n):
        nonlocal total
        u = db.get(tid)
        caps = (u or {}).get("caps", {})
        total += n
        for key, label in _ROLLUP_CAPS:
            if caps.get(key):
                counts[label] += n
    for cm in pb["commanders"]:
        for t, c in cm["squads"].items():
            add(t, c)
    for t, c in pb["loose"].items():
        add(t, c)
    return {"total": total, "counts": {k: v for k, v in counts.items() if v}}


def _unit_card(u):
    caps = u["caps"]
    badges = []
    for key, label in [("amphibian", "amphibian"), ("aquatic", "aquatic"),
                       ("pooramphibian", "poor amphibian"), ("flying", "flying"),
                       ("mountainsurvival", "mountain survival"),
                       ("forestsurvival", "forest survival"),
                       ("swampsurvival", "swamp survival"),
                       ("wastesurvival", "waste survival"),
                       ("cavesurvival", "cave survival"),
                       ("darkvision", "darkvision"), ("blind", "blind"),
                       ("stealthy", "stealthy"), ("assassin", "assassin"),
                       ("undead", "undead"), ("demon", "demon"),
                       ("magicbeing", "magic being"), ("inanimate", "inanimate"),
                       ("ethereal", "ethereal"), ("trample", "trample"),
                       ("immortal", "immortal"), ("holy", "sacred"),
                       ("standard", "standard")]:
        if caps.get(key):
            badges.append(label)
    return {
        "id": u["id"], "name": u["name"],
        "is_commander": u.get("is_commander", False),
        "mapmove": caps.get("mapmove", 0),
        "strat_moves": strat_tier(caps.get("mapmove", 0)),
        "hp": caps.get("hp"), "prot": caps.get("prot"), "mr": caps.get("mr"),
        "mor": caps.get("mor"), "size": caps.get("size"),
        "att": caps.get("att"), "def": caps.get("def"),
        "leader": caps.get("leader"), "undeadleader": caps.get("undeadleader"),
        "magicleader": caps.get("magicleader"),
        "paths": u.get("paths", {}),
        "badges": badges,
    }


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    companion: Companion = None

    def log_message(self, *a):
        pass

    def _send(self, obj, code=200, ctype="application/json"):
        if ctype == "application/json":
            body = json.dumps(obj).encode("utf-8")
        else:
            body = obj if isinstance(obj, bytes) else obj.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        c = self.companion
        try:
            if u.path in ("/", "/index.html"):
                with open(os.path.join(HERE, "static", "index.html"), "rb") as f:
                    return self._send(f.read(), ctype="text/html; charset=utf-8")
            if u.path == "/overlay":
                with open(os.path.join(HERE, "static", "overlay.html"), "rb") as f:
                    return self._send(f.read(), ctype="text/html; charset=utf-8")
            if u.path == "/api/editor":
                return self._send(c.editor_state())
            if u.path == "/api/backups":
                twoh = c._current_2h()
                return self._send({"backups": ordersmod.list_backups(twoh) if twoh else []})
            if u.path == "/api/games":
                return self._send(c.list_games())
            if u.path == "/api/state":
                c.refresh()
                return self._send(c.get_state())
            if u.path == "/api/refresh":
                c.refresh(force=True)
                return self._send(c.get_state())
            if u.path == "/api/units":
                filters = [x for x in q.get("filters", [""])[0].split(",") if x]
                return self._send(c.unit_search(q.get("q", [""])[0], filters))
            if u.path == "/api/unit":
                return self._send(c.unit_detail(q.get("id", ["0"])[0]) or {"error": "not found"})
            if u.path == "/api/movement":
                return self._send(c.movement(q.get("id", ["0"])[0], q.get("start", ["1"])[0]))
            if u.path == "/api/map":
                return self._send(c.map_graph())
            if u.path == "/api/mapmeta":
                return self._send(c.map_meta())
            if u.path == "/api/mapimage":
                plane = int(q.get("plane", ["0"])[0])
                kind = q.get("kind", ["terrain"])[0]
                path = c.map_image_path(plane, kind)
                if not path:
                    return self._send({"error": "no map image for that plane"}, 404)
                with open(path, "rb") as f:
                    png = f.read()
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(png)))
                # the URL carries a ?v=mtime cache-buster, so cache hard
                self.send_header("Cache-Control", "public, max-age=604800, immutable")
                self.end_headers()
                self.wfile.write(png)
                return
            if u.path == "/api/sprite":
                png = c.sprites.sprite_png(q.get("id", [""])[0])
                if not png:
                    return self._send({"error": "no sprite"}, 404)
                self.send_response(200)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(png)))
                # sprites only change on a game patch / mod update
                self.send_header("Cache-Control", "public, max-age=86400")
                self.end_headers()
                self.wfile.write(png)
                return
            return self._send({"error": "not found"}, 404)
        except BrokenPipeError:
            pass
        except Exception as e:  # noqa
            import traceback
            traceback.print_exc()
            return self._send({"error": str(e)}, 500)

    def do_POST(self):
        u = urlparse(self.path)
        c = self.companion
        try:
            ln = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(ln) or b"{}") if ln else {}
            if u.path == "/api/reassign":
                return self._send(c.reassign(body))
            if u.path == "/api/setmove":
                return self._send(c.set_movement(body))
            if u.path == "/api/restore":
                return self._send(c.restore(body))
            if u.path == "/api/setgame":
                return self._send(c.set_game(body.get("game")))
            return self._send({"error": "not found"}, 404)
        except BrokenPipeError:
            pass
        except Exception as e:  # noqa
            import traceback
            traceback.print_exc()
            return self._send({"error": str(e)}, 500)


def watch_loop(companion, interval=2.0):
    while True:
        try:
            companion.refresh()
        except Exception as e:  # noqa
            print("watch error:", e)
        time.sleep(interval)


def main():
    ap = argparse.ArgumentParser(description="Dominions 6 Companion")
    ap.add_argument("--saves", default=None, help="path to Dominions6 savedgames folder")
    ap.add_argument("--game", default=None, help="game/folder name to focus on")
    ap.add_argument("--map", action="append", default=[], help="extra .map file(s)")
    ap.add_argument("--trn", default=None, help="parse a single .trn file directly")
    ap.add_argument("--port", type=int, default=8770)
    args = ap.parse_args()

    saves = args.saves or default_saves_dir()
    extra_maps = list(args.map)

    if args.trn:
        # single-file mode: point saves at the file's directory
        saves = os.path.dirname(os.path.abspath(args.trn)) or "."
        if not extra_maps:
            extra_maps = glob.glob(os.path.join(saves, "*.map"))

    if not saves:
        print("No savedgames folder found. Pass --saves or --trn.")
        print(r'  e.g. python server.py --saves "%APPDATA%\Dominions6\savedgames"')
        # still start so the UI shows guidance
        saves = "."

    companion = Companion(saves, game=args.game, extra_maps=extra_maps)
    companion.refresh(force=True)
    Handler.companion = companion

    t = threading.Thread(target=watch_loop, args=(companion,), daemon=True)
    t.start()

    srv = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    url = f"http://127.0.0.1:{args.port}/"
    print("=" * 60)
    print("  Dominions 6 Companion running")
    print(f"  Open:   {url}")
    print(f"  Saves:  {saves}")
    if companion.get_state().get("loaded"):
        st = companion.get_state()
        print(f"  Loaded: {st['nation_name']} — turn {st['turn']} — {st['gamename']}")
    print("  Press Ctrl+C to stop.")
    print("=" * 60)
    try:
        import webbrowser
        webbrowser.open(url)
    except Exception:
        pass
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()

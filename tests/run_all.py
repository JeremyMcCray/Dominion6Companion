#!/usr/bin/env python3
"""Companion test suite — plain asserts, no framework.

Run:  python tests/run_all.py            (fast checks, ~seconds)
      python tests/run_all.py --render   (also exercises the slow map renderer)

Read-only against the user's real save files (per CLAUDE.md rule 5: never write
to or host a real game). Tests skip politely when a fixture game is missing.
"""
import os
import sys
import glob

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

PASS = FAIL = SKIP = 0


def check(name, fn):
    global PASS, FAIL, SKIP
    try:
        r = fn()
        if r == "skip":
            SKIP += 1
            print(f"  SKIP  {name}")
        else:
            PASS += 1
            print(f"  ok    {name}")
    except Exception as e:  # noqa
        FAIL += 1
        print(f"  FAIL  {name}: {e}")


def find_game():
    """Newest real .trn under savedgames (read-only use)."""
    appdata = os.environ.get("APPDATA", "")
    saves = os.path.join(appdata, "Dominions6", "savedgames")
    hits = glob.glob(os.path.join(saves, "**", "*.trn"), recursive=True)
    return max(hits, key=os.path.getmtime) if hits else None


TRN = find_game()
DATA = os.path.join(ROOT, "data")


def t_sites_db():
    from dom6.sites import load_site_db
    db = load_site_db(DATA)
    assert len(db.sites) > 1000, f"only {len(db.sites)} sites loaded"
    thrones = [s for s in db.sites.values() if s["throne_level"]]
    assert len(thrones) >= 60, f"only {len(thrones)} thrones"
    assert db.is_throne(1332), "The Throne of the Second Age should be a throne"
    assert not db.is_throne(24), "site 24 must not be a throne"


def t_parse_trn():
    if not TRN:
        return "skip"
    from dom6 import trn
    from dom6.gamedata import load_unit_db, hp_table
    p = trn.parse_turn(TRN, unit_hp=hp_table(load_unit_db(DATA)))
    assert p["turn"] and p["turn"] > 0
    assert len(p["provinces"]) > 10, "few provinces"
    assert p.get("army") and p["army"]["unit_count"] > 0, "no army decoded"


def t_thrones_state():
    if not TRN:
        return "skip"
    import server
    c = server.Companion(os.path.dirname(os.path.dirname(TRN)),
                         game=os.path.basename(os.path.dirname(TRN)))
    c.refresh(force=True)
    st = c.get_state()
    assert st["loaded"], st.get("message")
    assert "thrones" in st and "resources" in st
    for t in st["thrones"]:
        assert 1 <= t["level"] <= 3
        assert t["prov_name"]
    # sites resolved onto provinces
    assert any(p.get("sites_info") for p in st["provinces"]), "no sites_info"


def t_game_picker():
    """/api/games listing + set_game guardrails (read-only: never writes saves)."""
    if not TRN:
        return "skip"
    import server
    saves = os.path.dirname(os.path.dirname(TRN))
    folder = os.path.basename(os.path.dirname(TRN))
    c = server.Companion(saves, game=folder)
    c.refresh(force=True)
    g = c.list_games()
    assert g["games"], "no games listed"
    assert any(x["name"] == folder for x in g["games"]), f"{folder} missing from listing"
    assert g["selected"] == folder and g["loaded"] == folder
    # bad names are rejected without touching state
    assert "error" in c.set_game("no_such_game_xyz")
    assert "error" in c.set_game("..")
    assert "error" in c.set_game(os.path.join("a", "b"))
    # switching to a real folder re-parses that game's newest .trn
    r = c.set_game(folder)
    assert r.get("ok") and r["selected"] == folder
    st = c.get_state()
    assert st["loaded"] and st["game_folder"] == folder
    # auto mode (empty) falls back to newest .trn anywhere
    r = c.set_game("")
    assert r.get("ok") and r["selected"] is None
    assert c.get_state()["loaded"]


def t_orders_parse():
    if not TRN:
        return "skip"
    twoh = os.path.splitext(TRN)[0] + ".2h"
    if not os.path.exists(twoh):
        return "skip"
    from dom6 import orders
    from dom6.gamedata import load_unit_db, hp_table
    m = orders.TwoH(twoh, hp_table(load_unit_db(DATA)))
    assert m.commanders, "no commanders in orders file"
    for cm in m.commanders.values():
        mv = cm.get("moveto")
        assert mv is None or 0 < mv < 0xFFF0, f"bad moveto {mv}"


def t_checksum():
    if not TRN:
        return "skip"
    twoh = os.path.splitext(TRN)[0] + ".2h"
    if not os.path.exists(twoh):
        return "skip"
    from dom6 import checksum
    data = bytearray(open(twoh, "rb").read())
    import struct
    stored = struct.unpack_from("<H", data, len(data) - 2)[0]
    calc = checksum.domsum(bytes(data[:-2])) & 0xFFFF
    assert stored == calc, f"trailer {stored:#x} != computed {calc:#x}"


def t_kingdom():
    try:
        from dom6 import kingdom
    except ImportError:
        return "skip"
    if not TRN:
        return "skip"
    from dom6 import trn
    nid = trn.parse_header(__import__("dom6.binreader", fromlist=["Cursor"]).Cursor(
        open(TRN, "rb").read()))["nationid"]
    r = kingdom.parse_kingdom(open(TRN, "rb").read(), nid)
    if r is None:
        return "skip"
    if r.get("gold") is not None:
        assert 0 <= r["gold"] <= 1_000_000, f"implausible gold {r['gold']}"
    for p, v in (r.get("gems") or {}).items():
        assert 0 <= v <= 5000, f"implausible {p} gems: {v}"


def t_d6m_headers():
    if not TRN:
        return "skip"
    from dom6 import d6m
    d6ms = glob.glob(os.path.join(os.path.dirname(TRN), "*.d6m"))
    if not d6ms:
        return "skip"
    for path in d6ms:
        m = d6m.D6M(path)
        expect = 0x22 + m.nprov * 12 + m.width * m.height * 4 + 4
        assert expect == len(m.data), f"{os.path.basename(path)} size mismatch"


def t_render():
    if "--render" not in sys.argv:
        return "skip"
    if not TRN:
        return "skip"
    from dom6 import d6m
    d6ms = sorted(glob.glob(os.path.join(os.path.dirname(TRN), "*.d6m")),
                  key=os.path.getsize)
    if not d6ms:
        return "skip"
    m = d6m.D6M(d6ms[0])
    png = d6m.render_terrain(m, "surface")
    assert png[:8] == b"\x89PNG\r\n\x1a\n" and len(png) > 100_000
    png2 = d6m.render_ids(m)
    assert png2[:8] == b"\x89PNG\r\n\x1a\n"


if __name__ == "__main__":
    print(f"fixture .trn: {TRN or '(none found — most checks skip)'}")
    check("magic-site DB loads, thrones flagged", t_sites_db)
    check(".trn parses: provinces + army", t_parse_trn)
    check("state build: thrones/resources/sites_info", t_thrones_state)
    check("game picker: listing + set_game guards", t_game_picker)
    check(".2h parses: commanders + move orders", t_orders_parse)
    check(".2h checksum trailer verifies", t_checksum)
    check("kingdom decode plausible (if shipped)", t_kingdom)
    check(".d6m headers reconcile byte-exact", t_d6m_headers)
    check("map renders PNG (--render)", t_render)
    print(f"\n{PASS} passed, {FAIL} failed, {SKIP} skipped")
    sys.exit(1 if FAIL else 0)

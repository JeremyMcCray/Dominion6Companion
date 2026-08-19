"""Tests for dom6.kingdom (gold treasury + gem inventory decoder).

Plain python, no pytest: run  `python tests/test_kingdom.py`  from the repo root
(or anywhere - paths are absolute-ized from this file's location).

Fixtures: tests/fixtures/mid_ind_t02..t06.trn are five consecutive turns of the
disposable local game "claudetest" (nation 67 Ind), hosted headless during the
reverse-engineering session. Ind's capital (prov 38) holds the sites Sublime
Palace / The Great Mirror / The Onyx Court / Fountain of Youth, whose combined
income is exactly F+1, W+1, E+1, S+2 gems per turn - the ground truth the gem
decode was validated against.

Also runs plausibility checks against the user's live game peej13 (mid_ermor.trn)
when present; skipped silently if missing.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from dom6.kingdom import parse_kingdom_file, iter_kingdoms  # noqa: E402

FIXTURES = os.path.join(HERE, "fixtures")
GEM_INCOME = {"F": 1, "A": 0, "W": 1, "E": 1, "S": 2, "D": 0, "N": 0, "B": 0}


def test_claudetest_series():
    files = [os.path.join(FIXTURES, f"mid_ind_t{t:02d}.trn") for t in range(2, 7)]
    missing = [f for f in files if not os.path.exists(f)]
    if missing:
        print(f"SKIP claudetest series (missing fixtures: {missing})")
        return
    results = []
    for f in files:
        r = parse_kingdom_file(f, 67)
        assert r is not None, f"kingdom record not found in {f}"
        assert r["gold"] is not None, f"gold not decoded in {f}"
        assert r["gems"] is not None, f"gems not decoded in {f}"
        assert r["capital"] == 38, f"capital wrong in {f}: {r['capital']}"
        assert r["kingdom_type"] == 1, f"kingdom_type wrong in {f}: {r['kingdom_type']}"
        results.append(r)
        print(os.path.basename(f), "->", r)

    # gold treasury accumulates every turn (income > upkeep in this idle game)
    golds = [r["gold"] for r in results]
    assert golds == sorted(golds) and len(set(golds)) == len(golds), \
        f"gold not strictly increasing: {golds}"
    assert all(200 < golds[i + 1] - golds[i] < 900 for i in range(len(golds) - 1)), \
        f"gold deltas implausible: {golds}"

    # gem inventory grows by EXACTLY the capital-site income each turn
    for a, b in zip(results, results[1:]):
        for path, inc in GEM_INCOME.items():
            got = b["gems"][path] - a["gems"][path]
            assert got == inc, (
                f"gem delta mismatch for {path}: expected {inc}, got {got} "
                f"({a['gems']} -> {b['gems']})")
    print("OK: gold strictly increasing, gem deltas == known site income "
          f"({'/'.join(k + str(v) for k, v in GEM_INCOME.items() if v)}) "
          "across all 4 turn pairs")


def test_all_nations_in_fixture():
    f = os.path.join(FIXTURES, "mid_ind_t06.trn")
    if not os.path.exists(f):
        print("SKIP all-nations check (fixture missing)")
        return
    data = open(f, "rb").read()
    kingdoms = list(iter_kingdoms(data))
    nids = [nid for nid, _, _ in kingdoms]
    assert nids == [0, 1, 2, 3, 4, 53, 55, 62, 63, 67, 88], f"unexpected kingdom walk: {nids}"
    print(f"OK: kingdom walk found all {len(nids)} records: {nids}")


def test_peej13_plausibility():
    path = os.path.join(os.environ.get("APPDATA", ""), "Dominions6", "savedgames",
                        "peej13", "mid_ermor.trn")
    if not os.path.exists(path):
        print("SKIP peej13 (file not present)")
        return
    r = parse_kingdom_file(path)  # nation defaults to the file's own (54 = Ermor)
    print("peej13/mid_ermor.trn ->", r)
    assert r is not None, "peej13 kingdom record not found"
    assert r["gold"] is not None and 0 <= r["gold"] <= 100_000, f"gold implausible: {r['gold']}"
    assert r["gems"] is not None, "gems not decoded for peej13"
    assert set(r["gems"]) == set("FAWESDNB")
    assert all(0 <= v <= 500 for v in r["gems"].values()), f"gems implausible: {r['gems']}"
    assert r["kingdom_type"] == 1, f"expected human player, got {r['kingdom_type']}"
    print("OK: peej13 values plausible")


if __name__ == "__main__":
    test_claudetest_series()
    test_all_nations_in_fixture()
    test_peej13_plausibility()
    print("\nALL TESTS PASSED")

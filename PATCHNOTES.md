# Patch notes

Newest first. Every change lands here (see CLAUDE.md golden rules).

## 2026-08-18 — Pick your game from inside the app

- New dropdown in the header lists every save folder that has a turn file,
  newest first. Pick one to switch the whole app (map, armies, editor, digest)
  to that game — no more restarting the server with `--game`.
- "Auto (newest save)" keeps the old behaviour: whichever game got a new turn
  most recently is the one shown. A ● marks the game currently loaded.
- Switching only changes what the app *reads*; as always, edits only ever
  touch the selected game's own .2h orders file.

## 2026-08-18 — Game-screen parity: real terrain art, thrones, orders, treasury

**Map looks like the game now**
- The map renderer draws terrain features the way the game does: clumped trees
  across land (dense in true forest provinces), snow-capped mountain ranges,
  highland/elevation ridges, swamp reeds, waste rocks, kelp under water, farm
  field plots, wave dashes at sea.
- Rivers and freshwater provinces now render bright shallow blue (they were
  near-black deep-sea color), with light foam rims where sea meets land.
- Crisper province borders (dark pen line + soft shoulder), greener lowlands.
- First view after this update re-renders the map once (cache version bump).

**Thrones of Ascension**
- Throne locations are decoded from the turn file (validated against the live
  game — they're public information from turn 1) with name and level (★–★★★).
- ♛ markers on the map at throne provinces, colored by owner (gold = yours).
- New ♛ Thrones panel on the Map tab: every known throne with level, province,
  owner; click a row to fly to it (switches planes automatically). The header
  shows your held/total throne count with ascension points held.
- Province panel and province table now list each province's known magic sites
  with their gem income.

**Your forces — game-style army rows**
- Click a commander in the map's province panel (or on the Army & Roster tab)
  to expand their army: each squad shows its units *lined up as actual sprites*,
  like the in-game army setup rows, with the type count alongside.
- `#prov=53` style deep links open a province panel directly.

**Commander orders**
- Every commander row shows its current strategic order ("move → Wolfen Plain")
  in the map panel, the Army & Roster commander table (new Order column), and
  per-province cards. Orders come straight from your .2h — including ones given
  in-game. (Only movement orders are decoded so far.)

**Treasury / gems in the header (like the game's top bar)**
- New header bar: gold treasury and per-path gem counts (F A W E S D N B),
  decoded from a newly reverse-engineered Kingdom struct in the turn file.
- Validated by hosting a disposable local game 4 turns and matching every
  gold/gem delta against known capital-site income, plus cross-checks on 7 real
  games (see TECHNICAL_NOTES.md). Research points are NOT decoded yet — nothing
  unvalidated is shown.

**LLM-driven development setup**
- New `CLAUDE.md` with golden rules (patch notes every change, test before
  done, never ship unvalidated binary offsets, .2h-only writes, real games are
  read-only, stdlib only).
- New test suite: `python tests/run_all.py` (add `--render` for the slow map
  render check) — validates parsers, thrones, checksum, orders and the state
  build against the real save files on this machine.

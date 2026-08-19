# Dominions 6 Companion

A companion app for Dominions 6. It watches your `savedgames` folder, parses
the current turn file, and serves a browser dashboard with five views:

0. **🗺 Map** — the real game map, rendered from the game's own `.d6m` map data
   (heightfield + pixel-perfect province shapes), with the game's terrain art
   look: clumped trees, snow-capped mountain ranges, ridges, swamp/waste/kelp
   marks, farm plots, light-blue rivers, coastline foam and sea waves. Pan/zoom
   like in the game, with ownership tint per nation, fog of war on unscouted
   provinces, your army counts badged on every stack, hover tooltips, and
   click-to-inspect (owner, terrain, magic sites, your forces, neighbours,
   province history). Click a commander to expand their army as game-style rows
   of lined-up unit sprites. Pick a unit and see its movement reach shaded
   directly on the map. Separate tabs per plane (surface / underworld). Renders
   are cached in `data/map_cache/` (first render of a new map takes a few
   seconds — much longer without numpy installed, but still only once per map).
   On top of that:
   - **♛ Thrones** — every known throne with level, province and owner, as ♛
     markers on the map and a jump-to list; header shows your throne tally.
   - **Header bar** — gold treasury and per-path gem counts decoded from the
     turn file, like the game's top bar.
   - **Commander orders** — each commander row shows its current strategic
     order (move destination), read from your `.2h`.
   - **Sighted enemy forces** — red ⚔ badges and per-province breakdowns of the
     foreign units your `.trn` can see (adjacent armies, scout reports), with
     nation, counts, and unit types. Single-unit sightings are marked
     unconfirmed (some are parser noise).
   - **Movement orders** — click one of your provinces, hit *move* on a
     commander (or *move all*), then click the destination on the map. Orders
     are written straight into your `.2h` (with backup + checksum), and every
     pending move — including ones you gave in-game — is drawn as a gold arrow.
1. **Army & Roster** — the provinces you hold, your commander roster, and a searchable
   unit-capability browser with trait filters (amphibian, flying, mountain survival,
   darkvision, undead, sacred, …) over the full Dom6 unit database.
2. **Movement** — pick a unit type and a starting province and see which provinces it
   can reach this turn, shaded on a map graph. Respects terrain (water needs
   amphibious/flying), impassable borders, and the unit's strategic move.
3. **Turn Digest** — one screen of what changed since last turn: provinces gained/lost,
   ownership flips, the newest event per province, and commander roster changes. No
   click-through.
4. **⚔ Army Editor** — actually affects the game: grab all (or N) of a unit type,
   filter by name/traits, and move units onto a commander with a single click. It
   writes your `.2h` orders file directly (with automatic backups + undo). Also runs
   as a compact always-on-top overlay window via `run_overlay.bat`.

Views 1–3 are read-only. The Army Editor is the only thing that writes, and it only
ever touches your `.2h` orders file — never the `.trn`, never other players' files.

## Army Editor / Overlay

- **`run_overlay.bat`** starts the server if needed and opens the editor as a small
  app window pinned always-on-top, so it floats over the game if you play windowed
  or borderless-windowed. The same editor is also a tab in the main dashboard.
- **Grab units three ways:** click a type chip at the top ("Soldier Priest ×12") to
  select every one in the province; click a squad row to select that group (then trim
  with the "take N of M" box); or narrow first with the name filter / trait chips
  (sacred, undead, flying, …) so the chips only grab what's visible.
- **Move with one click:** with units selected, click any commander's header. Same-type
  units merge into that commander's matching squad; otherwise a new squad is created
  (tick "as new squad" to force a fresh squad). Squads that end up empty are cleaned up.
- **Safety:** every write makes a timestamped backup next to the `.2h` (kept: last 20).
  The ↩ Undo button restores any backup. Writes are verified by re-parsing before the
  file is replaced, and refused if the file changed on disk (e.g. the game just saved).
- **Dominions must reload the turn to see changes.** If the game is open (the editor
  shows a "game running" badge), make your edits, then in the game go back to the map
  / reload the turn. And the reverse: if you rearrange armies in-game and it saves,
  the editor auto-refreshes to match. Avoid editing the same province in both at once.
- Works for multiplayer: the `.2h` you upload/host is exactly what the editor edited.
  Reassigning troops is a normal legal order — the same thing you'd do by hand in the
  army setup screen, minus the click torture.

## Online (network / server) games — start-of-turn workflow

Direct-connect games keep local copies of your files in `savedgames\<game>\`, so the
editor works on them too — but the **order of operations matters**. When a new turn
arrives, connecting only downloads the new `.trn`; the `.2h` on disk is still **last
turn's** until you open your nation's turn once. Editing before that means the game
overwrites your work with a fresh orders file. The editor detects this (it compares
the `.2h` turn number to the `.trn` turn number), shows a warning banner, and refuses
to write until the files are in sync.

The reliable flow at the start of each turn:

1. Connect to the game and **enter your nation's turn once**, then leave the turn
   (back to the lobby / main menu is safest). This makes the client write the current
   turn's `.2h` locally — the editor's warning banner disappears.
2. Do all your army management in the editor / overlay.
3. Re-enter your turn in Dominions — it reads the edited `.2h` from disk. Check the
   army setup screen once to confirm the squads look right.
4. Play the rest of the turn as normal and end turn; the client uploads the same
   orders file the editor edited.

Avoid editing while you are sitting inside your turn in-game: the game keeps orders
in memory and will overwrite the file when it saves.

## Requirements

- **Python 3.8+** (no third-party packages needed — standard library only).
  Optional: **numpy** makes the one-time map render fast (seconds instead of minutes).
- Dominions 6 on the same machine (for automatic turn watching), or any `.trn` file.

## Quick start (Windows)

Double-click **`run.bat`**. It launches the server, which auto-detects
`%APPDATA%\Dominions6\savedgames`, and opens the dashboard in your browser.

Or from a terminal:

```
python server.py
```

By default the app follows whichever game most recently got a new turn. Use the
**game dropdown in the header** to switch to any other save at runtime, or pin
one from the command line / point at a custom saves folder:

```
python server.py --game srvgame_peej10
python server.py --saves "D:\Games\Dominions6\savedgames"
```

To just open a single turn file (no watching):

```
python server.py --trn "path\to\mid_ermor.trn" --map "path\to\yourmap.map"
```

Then open http://127.0.0.1:8770/ (it opens automatically).

## How it works

- **Turn files** (`.trn`) are lightly obfuscated binary. The parser (`dom6/trn.py`)
  reads the header (nation, turn, game, mods, era), the province records (id, name,
  owner, terrain, and the province event-log history), and the commander roster from
  the unit-records section.
- **Maps** (`.map`) are plain text; `dom6/mapfile.py` reads province adjacency,
  border types, terrain, and wraparound flags.
- **Map images** (`.d6m`) are a reverse-engineered binary: an elevation field plus a
  per-pixel province-id field (see `TECHNICAL_NOTES.md`). `dom6/d6m.py` renders these
  into the shaded terrain PNG the Map view shows, plus a lossless province-id PNG
  that gives the browser pixel-exact hover/click/tinting. The `.trn`'s plane table
  maps each plane's local province ids to global ids (surface / underworld / Void).
- **Unit data** comes from the bundled `data/BaseU.csv`, extracted from the game by the
  [dom6inspector](https://github.com/larzm42/dom6inspector) project (GPL-3.0) and
  updated every patch. Replace `data/BaseU.csv` and `data/nations.csv` after a game
  patch to stay current.
- **Turn history** is archived as JSON under `snapshots/` so the digest can diff turn N
  against N−1. This means the digest fills in from the second turn you open onward.
- **Unit sprites** (`/api/sprite?id=N`) are pulled straight from the game so they match
  what you see in-game: enabled sprite mods win (the .dm files of the mods your current
  game runs are parsed for `#spr1` claims, images loaded from the Workshop/mods folder),
  then the base game's `data/monster.trs` archive is decoded (Illwinter's TCSF/RGB565
  format; format knowledge from the trsmodder / dominions-tools projects, GPL-3.0).
  Bare mounts have no own art in the archive, so their vanilla sprites are fetched once
  from dom6inspector and kept in `data/sprite_cache/`.

## What's solid vs. best-effort

Solid and validated against a real game: game meta, the province roster with owners and
terrain, the map graph and movement computation, the unit-capability database, the
commander roster (names), and the turn-over-turn diff.

Province **ownership is validated**: when your `.2h` is present in the same folder, the
app cross-checks it against the `.trn` (your `.2h` holds exactly the provinces you own).
In the sample game all 16 match, and confirmed provinces get a ✓. Provinces shown as
*independent / unknown* are either genuinely independent or under fog of war.

**Army decode — solved and validated.** Each unit (commander and troop) is decoded from
the turn file: monster type, current hp, province, owner, and the squad→commander
linkage. The **Army by province** view groups your troops as type×count under the
commander leading them, with capability rollups (e.g. "24/24 sacred") and trait filters.
This was validated against a fresh turn-2 game with a known army — every unit, count,
commander name, and squad matched the game exactly (see `TECHNICAL_NOTES.md`). The view
is filtered to your own nation, since the `.trn`'s records for other nations are fogged
and not a trustworthy enemy view. Per-unit items, experience, and afflictions aren't
decoded yet (not needed for the army view).

## Layout

```
server.py            # local web server + file watcher + REST API (incl. write API)
data/map_cache/      # cached .d6m map renders (auto-created, safe to delete)
run_overlay.bat      # launch the Army Editor as an always-on-top overlay window
overlay.ps1          # (used by run_overlay.bat: starts server, opens+pins window)
static/index.html    # single-file dashboard UI
static/overlay.html  # compact Army Editor UI (also embedded as a dashboard tab)
dom6/
  binreader.py       # binary cursor + Dominions primitives
  trn.py             # .trn / .2h parser
  orders.py          # .2h model + writer: squads, movement orders, backups
  checksum.py        # the game's file checksum (edited files stay host-valid)
  mapfile.py         # .map parser (adjacency, terrain, wraparound)
  d6m.py             # .d6m parser + terrain/province-id PNG renderer
  gamedata.py        # unit-trait DB loader (BaseU.csv)
  nations.py         # nation id -> name
  movement.py        # reachability BFS
  sprites.py         # unit sprite service (mod .dm images + monster.trs decode)
  diff.py            # turn snapshot + digest
data/                # bundled dom6inspector CSVs (swap after patches)
snapshots/           # archived per-turn JSON (auto-created)
```

## Development

This project is developed LLM-first: see `CLAUDE.md` for the golden rules
(every change gets a `PATCHNOTES.md` entry, tests run before done, no guessed
binary offsets). Test suite: `python tests/run_all.py` (add `--render` to
exercise the map renderer).

## Credits

Turn-file structure knowledge started from
[serde_dom5](https://github.com/blitzserver/serde_dom5) and was extended by direct
reverse-engineering for Dom6. Unit data from
[dom6inspector](https://github.com/larzm42/dom6inspector) (GPL-3.0). Dominions 6 by
Illwinter Game Design.

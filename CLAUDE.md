# Dominions 6 Companion — development guide

Local web app: `server.py` (stdlib-only HTTP server + file watcher) serves `static/index.html`
(single-file dashboard) and `static/overlay.html` (army editor). Binary parsing lives in
`dom6/` (see `TECHNICAL_NOTES.md` for the reverse-engineered .trn/.2h/.d6m formats — read it
before touching any parser). Unit/site/nation data comes from bundled dom6inspector CSVs in
`data/`.

Run: `python server.py` (auto-detects `%APPDATA%\Dominions6\savedgames`), UI at
http://127.0.0.1:8770/. Focus one game: `python server.py --game peej13`.

## Golden rules (LLM-driven development)

1. **Every change gets a patch note.** Append an entry to `PATCHNOTES.md` (newest first,
   dated, grouped by feature/fix) in the same session as the change. The user reads this to
   know what changed — write it for them, not for developers.
2. **Test before you declare done.** Run `python tests/run_all.py` after any change to
   `dom6/` or `server.py`. It must pass against the real save files on this machine. Add a
   test when you add a decoder or endpoint. UI changes: load the page and verify with a
   headless screenshot (`msedge --headless --screenshot=out.png http://127.0.0.1:8770/`)
   or by curling the affected `/api/*` endpoints.
3. **Never ship guessed binary offsets.** A new .trn/.2h/.d6m field must be validated
   against ground truth (a controlled local game, or values the user confirms in-game)
   before the UI shows it as fact. Document every validated field in `TECHNICAL_NOTES.md`;
   mark best-effort decodes as such in the UI. When unsure, show nothing rather than
   wrong numbers.
4. **Writes go through `dom6/orders.py` only.** The app writes ONLY `.2h` orders files,
   always via `apply_plan` (precondition checks → patch → checksum fix → re-parse verify →
   timestamped backup → atomic replace). Never write a `.trn`, `ftherlnd`, or another
   player's file. Never bypass the turn-sync staleness guard.
5. **Real games are read-only.** The user's live games (`peej*`, `seejpam1`, and anything
   they name) must never be hosted, advanced, or written to by tests or experiments.
   For controlled experiments use the disposable `claudetest` game (back it up first,
   restore after).
6. **Stdlib only.** No third-party runtime deps; `numpy` is an optional fast path with a
   pure-python fallback that must stay working. The UI is a single HTML file, no build step.
7. **Map render changes bump `RENDER_VERSION`** in `dom6/d6m.py`, or users keep stale
   cached PNGs from `data/map_cache/`.
8. **Keep docs truthful.** If behaviour changes, update `README.md` in the same change.
   `TECHNICAL_NOTES.md` is append/refine — never delete validated findings.

## Where things live

- Parser knowledge & validated offsets: `TECHNICAL_NOTES.md`
- User-facing changelog: `PATCHNOTES.md`
- Tests: `tests/run_all.py` (plain python asserts, no framework)
- Live saves: `%APPDATA%\Dominions6\savedgames\<game>\` — newest `.trn` wins
- Snapshots for turn diffs: `snapshots/*.json` (auto-written every parse)
- Map render cache: `data/map_cache/` (safe to delete)

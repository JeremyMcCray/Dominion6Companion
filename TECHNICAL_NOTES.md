# Dominions 6 turn-file reverse-engineering notes

Working notes on the Dom6 (v6.37) `.trn` / `.2h` binary format, from decoding your
real `srvgame_peej10` turn-38 files. This captures what's solved, what's partially
mapped, and where the frontier is — so the decode can continue without re-deriving it.

All multi-byte integers are little-endian, fixed width. Strings use the two Illwinter
obfuscations: **dom_string** (each byte XOR `0x4F`, terminated by a `0x4F` byte) and
**dom_secret** (rolling XOR starting at `0x78`, for passwords). Note a consequence that
bites string scanners: a zero padding byte and a literal `O` both encode to the same
byte, because `0x00 ^ 0x4F == 0x4F == 'O'`.

## File layout (both .trn and .2h)

```
Header (fixed):  magic[6] "..DOM", cdkey u32, version u32, turn i32, file_type u32,
                 unk u32, nationid i32, status i32, unk1 u32,
                 gamename dom_string, password dom_secret, master_password dom_secret,
                 turnkey u32, sentinel u32
GameSettings:    v637 layout (era, multipliers, mods[], map_file, dom colors, …),
                 terminated by i16 sentinel 0x1501 (5377)
Calendar:        terminated (i32,(i32,i32)) map, sentinel i32 0x205B
Planes:          terminated (i32, Plane) map; Plane ends with i16 5530
unk u16, unk u16
LandVec:         province records back-to-back, terminated by u32 0xFFFFFFFF
Kingdom(s):      nation id i32, then Kingdom struct (magic i16 0x3102) …
Unit records:    commander records near the end of the file (see below)
```

`file_type`: `1` = `.trn` (world snapshot you can see), `0`/`2` = `.2h` (your orders +
your own provinces).

**Network (direct-connect) games** cache both files locally in `savedgames\<folder>\`
(the `.trn`'s gamename carries a `srvgame_` prefix; the `.2h`'s does not). Observed
from real server games: connecting downloads the new turn's `.trn` immediately, but
the on-disk `.2h` stays at the **previous turn's** number until you open your nation's
turn once — only then does the client write the current turn's orders file. So the
`.2h` turnnumber vs `.trn` turnnumber comparison is the reliable "safe to edit" signal;
the app refuses writes while they differ. The `.2h` contains **only your own** provinces as land records —
which makes its province set the authoritative list of what you control. This app uses
that to *confirm* the `.trn` owner field (they match exactly).

## Land / province records — SOLVED enough to use

Each record: `u32 province_id`, then the province **name written twice** as dom_strings,
then a body ending with the i16 sentinel `0x021A`. The double-name is a reliable anchor;
the body is segmented by finding the next `0x021A` whose following bytes are a valid next
record (or the `0xFFFFFFFF` terminator) — this backtracking handles `0x021A` bytes that
occur inside the body.

Body fields confirmed against the real game:

| Offset (from body start) | Field | Notes |
|---|---|---|
| 0..15 | `sites[8]` u16 | magic-site ids; mostly 0 |
| 34 | `owner` u16 | **validated**: exactly the 16 provinces in the `.2h` = owner 54 (Ermor) |
| 36 | `fortowner` u16 | equals owner when self-held |
| (tail) | event-log dom_string | province history: "X was conquered by Y", omens, feuds |
| tail | `(i16 nation, i16 val)…` `-1` terminated | per-nation dominion/candle-ish data; not fully pinned |

Owner values seen: 54 = Ermor (you), 55 = Sceleria. Nation ids verified against
dom6inspector `nations.csv`. Provinces with owner 0/`0xFFFF` are independent or fogged.

The individual **garrison stack is NOT stored in the land record** — the tail has no
unit list. Troops live in the Kingdom struct / unit array instead.

## Unit records — SOLVED and validated

Every placed unit (commander **and** troop) is its own fixed record. They are found by
a signature: a u16 monster-type id whose DB base-hp matches the u16 two bytes later,
with a sane owner nation id. Offsets are relative to the **type** field:

| Offset from type | Field | Notes |
|---|---|---|
| +0 | `type` u16 | monster id → dom6inspector name/traits |
| +2 | `hp` u16 | current hp (== base hp when fresh) — the validation anchor |
| +4 | `province` u16 | province the unit stands in; `0xFFF9` = off-map (dormant god) |
| +32 | `owner` u16 | nation id |
| −4 | `squad` u32 | squad handle; `0xFFFFFFFF` ⇒ this unit is a **commander** |
| −32 | `cmdid` u32 | a commander's own id (troops carry their squad handle at −4 instead) |

The file tail holds a **commander orders table**, one entry per commander:
`[misc u32] name(dom_string) [cmdid u32] [squad handle u32]… 0xFFFFFFFF`. Reading the
name backward from the `cmdid` (anchored by the following known squad handle) gives the
commander's name; the squad-handle list maps each squad to its commanding officer.

**Linking it together:** each troop's `squad` handle → orders table → `cmdid` → the
commander record with that id. This reconstructs "commander X leads N of type T in
province P".

Validated against a fresh **turn-2 Ind** game with a known army:

```
Ind (province 38):
  Galafes  [Bishop General]  →  12× Soldier Priest,  12× Archer Priest
  Asma     [Abbot Sage]      →  (no troops)
  + recruitment previews: 1× each of Archer Priest, Soldier Priest, Baculite, Mirror Guard
Dormant / off-map (0xFFF9):
  ClaudePretendor [Elephant Idol]   (the dormant pretender)
```

Every unit type, count, commander name, province, and the two-squad structure matched
the game exactly. The app builds this into the **Army by province** view (grouped
type×count under each commander, capability rollups like "24/24 sacred", trait filters).

Notes / caveats:
- The scan is filtered to your own nation (`owner == nationid`). The `.trn` also carries
  other nations' dormant gods and fogged records; those are not a trustworthy enemy view,
  so they're excluded rather than shown as fact.
- `hp` at +2 is *current* hp; the signature accepts `hp ≤ 3× base` so wounded units still
  match. A more exact decode could read max-hp separately.
- Item slots and per-unit experience/afflictions live further in the record and are not
  decoded yet — not needed for the army view.

## Commander orders table + WRITE support — SOLVED and validated in-game

Calibrated by diffing the `.2h` around real in-game moves, then confirming that
hand-patched files load and take effect in the game (two rounds: merge into an
existing squad, and creating a brand-new squad).

Each commander's orders-table entry (in both `.trn` and `.2h`) is:

```
[misc u32] [name dom_string] [cmdid u32] [squad slots: u32 x 5] [more order data…]
```

The squad-slot array is **fixed size 5** (the in-game squads-per-commander limit),
left-packed, `0xFFFFFFFF`-filled. Consequences that make writing safe:

- Reassigning a troop = overwrite its `squad` u32 (at type−4) with the destination
  handle. **In-place, 4 bytes.** Validated in-game.
- Creating a new squad = write a fresh handle into the commander's first free slot
  and point troops at it. **Also in-place — the file never changes size.** Validated
  in-game with an arbitrary unused handle (the game accepts any unique value; it
  renumbers on its own next save).
- A squad handle appears in exactly two kinds of places: troop records and the
  owner's slot array. There is no separate per-squad record to maintain.
- No content checksum guards the `.2h`: the `turnkey` header field changes between
  the game's own saves but edited files load fine with the old value.
- Emptied squads: we left-compact the slot array (remove handle, refill with FF),
  mirroring the game's own left-packed layout.

`dom6/orders.py` implements this: parse (`TwoH`), plan (`plan_moves` — merge into a
same-type squad, else free slot, else merge into the largest squad), and apply
(`apply_plan` — precondition checks, re-parse verification, timestamped backup,
atomic replace, mtime staleness guard). Entry location is anchored by requiring the
`0x4F` name terminator immediately before the cmdid plus a well-formed slot array.

## .d6m map images — SOLVED (rendering + pixel→province)

The binary `.d6m` referenced by the `.map`'s `#imagefile` is not a painted image — it
is a **heightfield plus a province-id field** the game renders terrain from at
runtime. Layout (little-endian), reverse-engineered and validated across four games:

```
0x00  u32 magic 0x000DB775, u32 version (3), u32 width, u32 height
0x10  10 unknown bytes (zero), u32 count1 (unknown), u32 nprov
0x22  nprov × 12-byte records, record i = province local-id i+1:
        u16 x, u16 y     — the province's anchor (where the game draws name/flag)
        u32 terrain mask — matches the .map's #terrain line exactly
        u32 unknown
....  elevation plane: width*height i16 (negative = depth, positive = height;
        -32000 = sentinel for painted linear features: roads on land, trenches at sea)
....  province plane: width*height u16 — local province id per pixel (1..nprov)
tail  4 unknown bytes
```

Validation anchors: header sizes reconcile byte-exactly against file size for every
sample (`34 + nprov*12 + w*h*4 + 4`); the province plane contains exactly ids
1..nprov; reading the id plane at each anchor (x, y) returns that record's own
province; anchor terrain masks equal the `.map` `#terrain` values including the
high `0x800000` mountains bit.

The **plane records in the .trn body** are decoded too: each is
`name, map_file, image_file, u8, first_prov i32, last_prov i32, u32` — so plane N's
local ids map to global ids as `global = local + first_prov − 1` (e.g. surface
1–74, underworld 75–121, the Void 122). The Void uses `nexus.tga` (no .d6m).

`dom6/d6m.py` parses this and renders two PNGs per plane (cached in
`data/map_cache/`, numpy fast path + pure-stdlib fallback): a shaded hypsometric
terrain map (elevation ramps, per-province terrain tinting, hillshade, roads,
baked province borders; cave-rock treatment on the underworld plane) and a
lossless id map (`id = R + 256·G`) that the browser reads once to get
pixel-perfect hover/click/tint for every province. The Map tab draws these on a
pan/zoom canvas with ownership tint, fog of war, anchors as label positions,
army-count badges, and movement-reach shading.

## File checksum ("domsum") — SOLVED (reverse-engineered from the binary)

Every `.2h` and `.trn` ends with a u16 trailer: a table-driven rolling sum of all
preceding bytes. The game's host and `--verify` paths enforce it (the "corrupted
file" dialog); the interactive client is tolerant and re-finalizes on end turn —
which is why earlier editor writes worked in the client despite breaking it.

    acc = 0
    for b in data[:-2]:
        acc = (acc + TABLE[(acc + b) & 0xFF]) & 0xFFFFFFFF
    trailer u16 == acc & 0xFFFF

`TABLE` is 256 u32 constants in Dominions6.exe (found by disassembling the
--verify routine; bundled as `data/domsum_table.bin`). `dom6/checksum.py`
implements it and `orders.apply_plan` now re-fixes the trailer after every
write, so edited files pass the game's own verification. `ftherlnd` does not
carry the trailer. The `.chk` files written by `--verify` print `compnbr` from
header offset 0x22 — that field is NOT the checksum (identity/client number).

Header note: the header's `status` i32 (offset 0x1e) is 1 while a turn is in
progress and 0 once the turn has been ended/submitted.

## Movement orders — decoded (server .2h), pending final in-game confirmation

The commander orders-table entry holds the strategic move destination as a
single u32 at **entry offset +116** (from the cmdid field): across every
end-turned online .2h paired with the following turn's .trn, each commander
that moved has exactly its destination there, and the destination value occurs
NOWHERE else in the file. 0 and 0xFFFFFFFF both mean "no move order"; the field
is sticky (keeps the last destination after arrival). `orders.plan_movement`
writes it; the Map tab draws every pending move as an arrow — including orders
given in-game, which lets the user verify the decode against their own turns.

Caveat learned by hosting experiments (`Dominions6.exe -g <game>` hosts a local
game headless): **local** games execute movement from internal `ftherlnd` state,
not the `.2h` (squad layout IS read from the .2h, movement is not), so
companion-set moves only apply to network games — the actual use case — where
the server hosts from the uploaded .2h.

## Sighted foreign units — decoded with filtering

The .trn carries other nations' unit records to the extent the server lets you
see them. `trn.build_sighted` rolls them up per province/nation; the server
filters to plausible participants (same era as the game, or already seen owning
a province). Records whose owner field equals the province id are independent
garrisons and/or corpse piles — not yet decoded reliably, so they're excluded.
Isolated 1-unit "sightings" of repeated types (Serpent Lord etc.) appear to be
hall-of-fame/reference noise and are shown de-emphasized pending validation.

## The old commander-name scan (superseded)

An earlier heuristic read commander names by scanning for `0x4F`-terminated strings in
the tail. It still runs as a fallback, but the unit-record decode above supersedes it
(it also avoids the old bug where other nations' pretender names leaked into the roster).

## Kingdom struct — not decoded

Begins right after the `LandVec` terminator: `i32 nation_id`, then magic i16 `0x3102`,
then large fixed arrays (long `0xFF` runs = slot tables, likely indexed by unit slot or
province). serde_dom5 defines a dom5-era Kingdom with many `unk` fields; the Dom6 layout
differs. This is the most likely home of the authoritative per-unit ownership/troop
tables.

## Validated results this app relies on

- Header, settings, era, mods, map name, planes — exact.
- Province roster (id, name, event-log history) — exact, 113 provinces in the sample.
- **Province ownership — validated** by `.2h` ↔ `.trn` cross-check (16/16 match).
- Commander roster (names + count) — reliable.
- Map graph + movement, unit-trait DB — from plain-text `.map` and dom6inspector CSVs.

## Kingdom struct — gold & gems (SOLVED and validated)

Decoded by hosting the disposable local game `claudetest` (nation 67 Ind) four
extra turns headless (`Dominions6.exe -g --nosteam claudetest`), diffing the
five consecutive `.trn` files, and cross-checking the layout against six real
online games plus serde_dom5's dom5 `Kingdom` definition. `dom6/kingdom.py`
implements it; `tests/test_kingdom.py` re-runs the validation (fixtures in
`tests/fixtures/mid_ind_t02..t06.trn`).

**The kingdom vector**: right after the LandVec `0xFFFFFFFF` terminator, one
record per nation (incl. pseudo-nations 0–4), back-to-back, terminated by
another u32 `0xFFFFFFFF`. Records are ~3.9 KB but **variable-length**
(3874..3973 observed). Every record ends with the u16 sentinel `0x2286`; the
end is located like land records — take the sentinel whose following bytes
start a valid next record (`i32 0..500` + magic `0x3102`) or the terminator.

Offsets relative to the record's first byte (the nation-id i32):

| Offset | Field | Status |
|---|---|---|
| +0 | nation id i32 | anchor |
| +4 | magic u16 `0x3102` | anchor |
| +6 | **gold treasury i32** | validated: accumulated income−upkeep exactly per hosted turn pair; plausible in all 9 real files |
| +10 | u16 unknown | constant per nation; NOT research |
| +12 | nation id again i32 | |
| +18 | **capital province u16** | matched the known capital in every sample |
| +20 | nation id again u16 | |
| +22 | kingdom type i16 | 1=human, 2=AI, 3=pseudo (serde_dom5 `KingdomType`; −1/−2 defeated) |
| … | undecoded arrays + big `0xFF` slot tables | filled with data in long games — NOT usable as anchors |

**Record tail** (matches the end of serde_dom5's Kingdom: `unk14: [i32;10]`,
three var-arrays, magic `0x2286`):

```
[i32 × 10]   first 8 = GEM INVENTORY, path order F A W E S D N B
             i32[8] = small varying value (not research; unknown), i32[9] = 0
[var-array × 3]  each: u8 field_size (1..8), i8 len (i16 follows if len<0),
             then len*field_size record bytes. Usually empty (bytes 01 00);
             player nations often carry a ~55–80 byte per-nation byte table
             in the first one.
u16 0x2286   end sentinel
```

The gem array is found by a **reverse fit**: the unique offset `q` such that
three well-formed var-arrays parsed from `q+40` end exactly at the sentinel.
This fit was unique for every record of every sampled game (35+ records across
7 games, v636 and v637). Naive anchors fail: "end−48" only holds when all three
var-arrays are empty, and the "14 bytes after the last long 0xFF run" heuristic
breaks in long games whose slot tables have filled up.

Validation anchors:
- Ind's capital sites (Sublime Palace, Great Mirror, Onyx Court, Fountain of
  Youth) yield exactly F1 W1 E1 S2 gems/turn — the decoded array grew by
  exactly that across all four hosted turn pairs, all other paths staying 0.
- The user's own record diffed between `.2h` (previous turn) and `.trn`
  (current) changes **only** gold and gem slots.
- All real-game inventories decode to 0..200 per path; gold 0..10k.

**Not decoded / open**: research points are NOT in this struct (no field
accumulates like research across turns; the test mage was idle and other
nations' research isn't in the .trn). The i32 right after the gems (slot 8 of
the 10-i32 block) varies (0..100, not monotonic) — meaning unknown. The three
1000-byte u16 arrays mid-struct (offsets ~+958/+1958/+2958, likely serde_dom5's
`unk12` triple of 500 i16s) tick +1 per turn per nation — per-province
counters, not decoded. The `.2h` contains a copy of the player's own kingdom
record (identical layout and size; only gold/gems differ, holding the previous
turn's values), locatable by the same nation-id+magic signature.

## Throne / magic-site decode — validated

The land record's `sites[8]` u16 ids (body offsets 0..15) hold real magic-site
ids resolvable via dom6inspector's `MagicSites.csv` (bundled in `data/`).
Thrones are the sites with rarity 11/12/13 = throne level 1/2/3. Validated on a
live game (peej13 turn 9): all 13 decoded thrones matched the in-game throne
locations, including fogged provinces — throne locations are public from turn 1,
and the .trn carries their site ids even for unscouted provinces. `dom6/sites.py`
loads the DB; the server surfaces per-province `sites_info` (name, throne level,
gem income) and a `thrones` list (level, province, owner, best-effort claim note
grepped from the province event log).

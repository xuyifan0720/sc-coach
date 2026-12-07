# sc_analyzer — Design

Implementation notes for the local replay tools. For a shorter introduction, start with the [overview](overview.md).

## 1. Goal

SC2 Coach reads local StarCraft II replays and supplies evidence for coaching through Codex and Claude Code.

## 2. Design principles

1. **Facts in code, knowledge in text, judgment in the model.**
   - Code (parsers, metrics, tools) computes facts deterministically, with no LLM calls.
   - Markdown guides (skills) hold SC2 knowledge: benchmarks, matchup advice, how to read a situation.
   - The client decides what matters in the game and explains it.
2. **The core is independent of the client.** Tool logic is plain Python. A shared MCP server exposes it to Codex and Claude Code.
3. **Raw replays are the source of truth.** Everything derived (metrics, tables) is versioned and can be rebuilt from raw replays.

## 3. Architecture

```
Codex and Claude Code
        │
        ▼
MCP server ── exposes the tool registry (name, description, schema, function)
        │
        ▼
Replay parsing, analysis, build search, and SQLite index
        │
        ▼
Local replay files and StarCraft II (for game-backed tools)

Coaching skill ── guides the client's use of replay data
```

### 3.1 Package layout

```
src/sc_analyzer/
  replay/       # sc2reader → ParsedReplay (our own types) + ReplayCache; no AI, no storage
  analysis/     # focused queries used by tools (build order, fights, ...)
  tools/        # registry of tool specs wrapping analysis/ functions
  mcp_server.py # serves the tool registry and coaching instructions over stdio
  index/        # replay index: SQLite tables of facts per game, for questions across games (§4.7)
tests/        # synthetic test inputs
```

## 4. Core components

### 4.1 Replay parsing (`replay/`)

**Implemented (2026-11-01):**

- `ReplayCache.get(path) -> ParsedReplay`. Parsing uses **sc2reader** (a community library with its own decoder, verified on Python 3.12 and 3.14 against build 98310). `replay/sc2reader_loader.py` is the only module that imports it; everything is converted to our own types in `replay/model.py` (`ParsedReplay`, `UnitRecord`, `StatsSample`, `UpgradeRecord`), so tools never touch sc2reader objects and the library can be swapped.
- **Units are stored as lifespans** (started / finished / died + type history), so "state at time T" is a filter, not a replay of events. Measured on a 40-min game: parse 0.5s once, snapshot at any time ~1 ms. No checkpoints needed. Average parse over 41 real replays: 0.08s.
- Unit categories come from our own table (`replay/unit_kinds.py`); sc2reader's army/worker/building flags are inconsistent across builds. Unknown names count as "other" and are shown, not dropped.
- Sentry hallucinations are flagged (sc2reader's selection flag, or "killed by own Sentry") and excluded from army and losses. Cosmetic "upgrades" (sprays, dances, skins) are filtered by name.
- `ReplayCache`: keyed by (path, modified time, size). A repeat call is a stat call (0.02 ms) and never reads the file; a changed file is parsed again and its old entry dropped. LRU (default 8), thread-safe, loader injected for tests. Built in `bootstrap.py`. `replay_id` (SHA-256 of the contents, computed once at parse time, ~1 ms) is kept as the game's identity for storing results later, not used for caching.
- **What replays contain:** a replay stores player inputs; the engine re-simulates the game to show it. Exact data: unit lifespans, birth/death positions, killer, morphs, structure placement, upgrades, per-player stats every ~7s. Positions of units are only recorded at birth/death and, every ~10.7s, for units that dealt or took damage. HP, energy, vision and positions of idle/moving units are not recorded. Re-simulating through Blizzard's SC2 API would give full state, but the API doesn't start on macOS (engine exits code 1 silently, tested 2026-11-01); a Windows machine or Wine on Linux would be needed.
- The s2protocol-based `read_replay_info` (below) stays as a fast header-only reader for listing many replays.

**s2protocol notes (header-only reader):**

- **Protocol loading:** `s2protocol.versions` imports the `imp` module, which was removed in Python 3.12 (still true on GitHub master as of 2026-10-08). We don't import `s2protocol.versions`; our own loader loads `versions/protocol<build>.py` with `importlib`. If no file matches a replay's build, it falls back to the newest protocol, since recent patches haven't changed the replay format. This also avoids forking s2protocol just to bump versions.
- Sections decode **lazily** (`cached_property`): header/details/initData and tracker events right away, game events only if a tool needs them.
- Measured on a 42-min game (build 98310): tracker events 9k / ~6 MB / 0.3s; game events 29k / ~27 MB / 0.5s (as Python dicts). Memory is not a concern for an in-process cache.
- After decoding, events can become tables (Polars or pandas) to make analysis code simpler; memory is no longer the reason.
- Player names contain HTML entities and `<sp/>` for the clan-tag space (e.g. `&lt;TAG&gt;<sp/>Name`); clean them when parsing.
- `ParsedReplay` exposes: players (handle, race, result, MMR if present, human or computer), map, game length, game version, when it was played (UTC), game type (`1v1`, `2v2`, `FFA`, counted from the players in the game), category (`Ladder` = matchmaking including co-op, `Private`, `Public`), and event tables.
- Replay ID = SHA-256 of the file. Same file → same ID, so it's never counted twice.

### 4.2 Metrics

The replay index stores per-game statistics, timings, builds, fights, and other rebuildable facts.

### 4.3 Analysis + tools (`analysis/`, `tools/`)

- Analysis functions answer focused questions and return **small JSON-able dicts**, never raw event dumps.
- The tool registry is defined once: `ToolSpec(name, description, input_schema, fn)`. The MCP server uses this registry for tool discovery and calls.
- Tools address replays by a short ID (`r1`) returned from `load_replay`. That saves tokens and avoids mistyped paths.
- An in-process `ReplayCache` (bounded LRU) keeps parsed replays in memory during a session.

Implemented tools (`tools/replay_tools.py`, methods on `ReplayTools` sharing one `ReplayCache`; they take the replay path for now):

| Tool | Returns |
|---|---|
| `get_replay_players(path)` | map, game length, version, players (name, clan, race, result) |
| `get_game_snapshot(path, time)` | per player at "m:ss": supply, bank, income, workers, army value, finished army, structures (finished / in progress), upgrades, units lost |
| `list_replays(folder?, limit?, offset?, mine_only?, only_1v1?)` | newest replays first: path, played, map, length, matchup, players. Header-only reader, ~1 ms per file. Default folders: every SC2 account's `Replays/Multiplayer`. Lists 1v1 games between two people unless `only_1v1` is false (two players in the header, both human; unlike the index it can't tell a mod with other races apart) |
| `query_replays(baseline?, matchup?, result?, category?, patch?, since?, until?, last_games?, map?, opponent?, min_length?, max_length?, values?, group_by?, sort?, descending?, limit?)` | facts across the indexed games (§4.7): a summary of the matching games, and either one row per group or the list of games with their paths. Only offered when `ReplayTools` is given an `Indexer` |
| `get_unit_positions(path, time, player?, kind?, unit_type?, detail?)` | estimated positions: groups (units, center, spread, radius, confidence, evidence, evidence_offset_s) and `unknown` (last_seen); or one entry per unit |

| `get_engagements(path, min_value?=1000, start?, end?, limit?=20)` | fights: start/end, peak (busiest 5s), center/spread, kind (army fight / one-sided / base attack), trade, per player units lost, army/structure value lost, army value before/after, involved units; summary with losses outside listed fights |
| `get_build_order(path, player?=me or all, start?, end?=start+10:00, include_workers?=false)` | per player: steps as one line each (`2:59 28/46 Marine x2`: time, supply, item, count; a few tokens per step) and milestones (town halls started, first gas, first army unit, workers at 4/6/8/10 min). Structures at construction start, units and morphs (Orbital, Lair, Baneling, ...) when finished (no train-start time in replays), upgrades at completion; repeats within 2s folded; mode switches (depot lowered, WarpGate, sieged) and creep tumors aren't steps |
| `get_harassment(path, player?, min_workers?=3, start?, end?)` | worker-loss events near the victim's bases: victim/attacker, workers lost, killed by, attackers killed in response, nearest town hall, workers before/after; summary of workers lost |
| `compare_builds(target, folder?, race?, opponent_race?, players?, limit?=5, pool?)` | the builds most like `target`'s, most alike first: similarity (full sequence, tech path, spending), what only one of the two has and what was made earlier or later; the median similarity of everything compared; what was left out and why (another patch, ended before 6:00). Searches every replay in `folder` with its subfolders (default: the user's StarCraft II folders) for builds of `race` against `opponent_race` (default: the target's matchup) by `players` (names or handles; default: anyone). With `pool`, up to 10 replay paths, those arguments are ignored and each listed replay that isn't compared is explained. The comparison is `sc_analyzer.builds`; the tool (`tools/compare_tool.py`) takes your build from the target, and gets builds from the replay index (`builds` table, §4.7), reading a replay file only when the index doesn't have it (about 0.1 s each, kept in memory) |
| `search_builds(terms, race, opponent_race, folder?, players?, until?, limit?=5)` | the builds that have what some keywords describe, best first, for when there's no replay to match: each term is an item and which one (`BlinkTech`, `Gateway 4`, `Probe 20` counting the starting workers, `Nexus 1` the first expansion). TF-IDF over the build up to `until`, by default fitted to the terms: the 75th percentile of when the builds that have each term made it (within 10:00), the latest term's, rounded up to the next 30 s, so "1 gate expand" is searched over about 2:00 and a Carrier build over 10:00; a slower build in an opening loses the late item: a term counts once for each 10 s prefix of the build it is in, so earlier counts more (divided by the largest count of that term among the builds); IDF makes rare terms weigh more; the i-th term weighs 1/i, so the order of the terms says what matters most. Score 0 to 1 (1: every term, each as early as any build made it), when each term was made, the tech path. A term no build has is reported with the items the builds do have, so a misspelled name can be fixed. Searches folders like `compare_builds` and shares its reader. `sc_analyzer.builds.search` |

**Losses, engagements, harassment (`analysis/losses.py`, `engagements.py`, `harassment.py`, 2026-11-01).** A loss = a unit killed by the enemy (no-killer deaths are morphs; own-player deaths are MULEs/grenades expiring and hallucinations). Value = minerals + gas from sc2reader's cost data; summed per game it matches Blizzard's own `resources_lost` (median 1.01, p10–p90 0.94–1.06 over 82 player-games). Deaths are grouped by time and place (linked if within a gap and distance; chains form one event, so moving fights stay one): engagements use army and structure deaths, 10s / 15 units, kept if ≥ 1000 value; harassment uses one player's worker deaths, 20s / 15 units, ≥ 3 workers, and only within 25 of the victim's town hall (workers dying far from home were pulled into an attack). Grouping by time *and* place was chosen over a loss-per-time-bin spike detector because simultaneous fights in different places stay separate and there's no bin size to tune; the busiest 5s inside a fight is reported as its `peak`.

**Position estimates (`analysis/positions.py`, v1, 2026-11-01).** Evidence per unit: created, died, combat samples (tracker), builder worker at structure start (Build command + selection matched to the structure), killer within its reach of the victim, Terran landing point. Each estimate uses the nearest evidence before or after the moment; radius = evidence radius + top speed × time gap; structures that never lifted are exact. Groups: greedy, compact (every pair ≤ 8 apart), within one confidence level. Evidence is collected while parsing (sc2reader plugin) and indexed per unit on first use, cached with the replay (~1 ms).
Accuracy (hiding each combat sample, 30 replays, 19.6k samples): claimed radius held 96–98% at every level; median error high 0.0, medium 2.2, low 6.0, unknown 13.6 map units. 76% of hidden samples land in "unknown" (this test is pessimistic: it removes the nearest evidence). Tried and dropped: Blink target points (held only 74%), interpolating between evidence (median gap 43s, no gain). Next: move commands with speed (dead reckoning), camera, pathing.

Planned tool set:

| Tool | Returns |
|---|---|
| `load_replay(path)` | replay id + one-line summary |
| `get_match_summary(id)` | players, races, result, length, and the most notable issues found (e.g. "supply blocked 95s", "lost 60% of army at 7:40") |
| `get_build_order(id, player, until_s)` | timed list of structures/units/upgrades |
| `get_economy(id, player)` | workers, bases, income, unspent resources over time |
| `get_supply_blocks(id, player)` | when and how long |
| `get_engagements(id, time_range?)` | fights with army value traded |

`get_match_summary` drives the focus: the issues it lists map to the guides in §5.

### 4.4 Coaching instructions

Codex and Claude Code manage the conversation. The MCP server sends guidance on setting up replay folders, identifying the player, and grounding coaching in replay data.

### 4.5 MCP server (`mcp_server.py`)

Both plugins launch `sc-analyzer-mcp`. The entry point serves the registered tools over stdio. `bootstrap.build_mcp_server()` wires replay configuration and tools into the server. See the [client setup guide](clients.md) for plugin installation and direct MCP registration.

- **Prompts.** `review` (one game; optional `replay`, `focus`) and `recent` (patterns over the last N games) appear as slash commands in Claude Code.
- **Cache.** `ReplayCache` keeps parsed replays between questions in the client session.
- **stdout is the protocol.** `stdio_server` points file descriptor 1 at stderr while serving, and we also redirect Python's `sys.stdout` (otherwise buffered prints are flushed onto the wire at exit). The redirect must come *after* `stdio_server` claims stdout, or the protocol itself goes to stderr. The tools are built inside that context, so library output at startup is safe too. A subprocess test checks this.
- **Errors** are returned as `is_error` results with the message, so Claude can react, not as protocol errors.
- **Plugins.** Both manifests start the MCP server with `uv run --locked --no-dev` using the shared `uv.lock` and keep the environment in the client's plugin data directory. Claude Code runs the screenshot-read hook through uv independently of the MCP process.
- **Output size.** Claude Code warns above ~10k tokens per tool result and cuts off at 25k. Worst cases measured on 40 replays (deliberately extreme arguments): full 40-minute build order with workers ~22k, 50 fights with no minimum ~11k; defaults stay at a few thousand.

### 4.6 Looking at replays (`viewer/` on macOS, `capture/` on Windows)

Replay data says what happened; it can't show where most units stood (positions are unknown ~76% of the time), formations, or spells (storms aren't in the data at all). `view_replay` drives the real StarCraft II to take screenshots of chosen moments.

- **One call, many moments.** Watching is slow and data is cheap, so Claude finds moments with the data tools first (fights, harassment, timings, map positions) and asks for all of them at once: `view_replay(path, moments=[{time, center?, note?}])`, at most 20. Moments are visited in one forward pass.
- **Files, not inline images.** The tool returns paths (screenshot + 2x minimap per moment) and Claude opens what it needs, minimaps first. This avoids the MCP result size cap and lets screenshots be reused: a moment with a `center` is keyed by replay + time + position and never shot twice. Moments that map to the same file (the same second, centers that round alike) are shot once and share it, with the camera position it was taken at. On the Mac, a shot that won't be reused (no `center`, an unread clock, more than 2 s off) gets file names of its own, so a later call can't replace a picture an earlier result returned.
- **Counts with every moment.** Each moment carries every player's units and structures from `take_snapshot` (tracker events, so exact, and the same on both platforms; neither viewer reads them from the game). Totals (units, army, Overlords/Overseers, workers, structures, structures under construction) plus per-type counts, supply and `stats_as_of`. They're taken at the frame shown, not the time asked for: on Windows the exact rendered loop, on the Mac the clock read off the screenshot. If the clock can't be read (or SC2 is still loading or seeking, when the clock shows the target), the moment is marked `clock_read: false` and the counts are at the time asked for. `counts_at` is that loop as `m:ss.ss`, rounded down so `get_game_snapshot` at it gives the same counts (and the rest: bank, income, upgrades, losses). Workers and supply come from the stats sample (usually up to ~7 s old, `null` before the first one). Units still training aren't in tracker events until they're done, so they aren't counted; warp-ins and morphs would be, but a partial "in production" field would mislead. As in `get_game_snapshot`, a unit that changed owner counts for its final owner, and unknown (new) unit types count as army. Size: over 30 KB the per-type counts are dropped and totals kept, with a note. Measured on 2,357 local 1v1 replays with 20 moments in the last 5 minutes (the worst case): 38% were trimmed, and no result was over 30 KB.
- **Play-through first.** The first time SC2 reaches a point it fast-forwards at ~8x (about 7 s per game minute). While doing so it saves checkpoints, and later jumps restore the nearest one ("Loading") and fast-forward from there: up to ~20 s instead of minutes. So on opening a replay the viewer sends it to the end once, and calls return `status: "fast-forwarding"` with `ready_in_s` until that's done. Measured: about 25-30 s per moment after that (jump, play to the exact second, camera, capture).
- **Opening.** `open <replay>` hands it to the running SC2 through the registered handler (SC2Switcher; ~5-12 s, no login). `open -a SC2.app <replay>` doesn't work: SC2 started by Battle.net ignores it, and with SC2 closed it starts nothing. So on macOS SC2 needs to be running already, and the viewer doesn't start it: started from a replay file it stops at SC2's login screen, which "keep me logged in" doesn't seem to skip. If SC2 isn't running it asks the user to start it from Battle.net; if it shows the login screen, to log in. A replay already on screen isn't reloaded.
- **Which replay, switching.** SC2 keeps the loaded replay's file open, so `lsof` on SC2 says exactly which replay it shows (no screenshot needed, works with SC2 in the background). SC2 ignores `open` while a replay is showing, so the viewer first quits it: F10, then a click on the "Quit Replay" button found by text recognition (never a blind click; the replay menu has no "exit SC2"). The file closes before the menus are back, and a replay opened in between is dropped, so the viewer waits for the menus and re-sends `open` once if nothing loads within 25 s. Right after a replay loads, SC2 ignores timeline clicks for a few seconds, so the play-through click is repeated (up to 3 times, 4 s apart) until SC2 reacts. Measured: quitting ~5 s, switching replays ~18 s. `replay_viewer_status` and `close_replay` expose the same to Claude.
- **Seeking.** Click the timeline (lands within a few seconds), wait while SC2 shows "Loading" or "Seeking", play forward to the exact second while reading the clock, pause. Moments up to 45 s ahead are reached by playing. SC2 quirks found the hard way: while loading, the clock shows the *target*; a key press during a seek cancels it; a click on the slider's handle does nothing (so a nearby target needs a step away first); and an unchanged clock must not be taken as an arrival. The clock and screen states are read with macOS text recognition (Vision) from the panel region, not by sending images to Claude; it sometimes reads the ">" as "›". A screenshot whose clock is more than 2 s off isn't kept for reuse.
- **Camera.** Click the minimap. Map -> minimap uses the map's camera bounds from the map file in Battle.net's cache (`/Users/Shared/Blizzard/Battle.net/Cache/<ab>/<cd>/<hash>.s2ma`, found by the replay's map hash).
- **Layout.** Positions measured at 1920x1200 and scaled from the bottom corners for other window sizes (only 1920x1200 verified).
- **Safety.** Keys and clicks go to the frontmost app, so they're sent only after checking SC2 is in front (a stray Cmd+Q once quit the editor). The front app is asked fresh each time (`lsappinfo front`): NSWorkspace's answer went stale in the long-running MCP server and kept saying VS Code after SC2 came forward. If activating SC2 is ignored, `open -a` on its bundle is tried. One SC2, so one viewer call at a time. SC2 isn't killed (a force-quit seemed to cost the saved login).
- **Code.** `layout.py` and `panel.py` are pure (tested); `macos.py` is the only OS code (pyobjc: Quartz, Vision, AppKit); `replay_viewer.py` holds the steps against an `Sc2Screen` protocol, tested with a simulated SC2 (`tests/fake_sc2.py`). Only added on a Mac with SC2 installed.
- **Windows.** `capture/engine_viewer.py` gives the same `view()` through the SC2 API's rendered interface: `render.py` plays the replay in one forward pass, moves the observer camera, and saves `render_data` (game view and minimap). No clock reading, seeking or clicks, and every shot is reusable because the game is deterministic. A moment without a `center` looks at the densest army group (the unit with the most army units within 8 map units, averaged with them). The API ignores the requested width (1280x720 gives 772x720; the image is capped by the desktop size) and doesn't draw the replay's player colors, so the tool omits `color`. Zoom is the camera move's `distance` (`SpatialCameraSetup.width` only affects feature layers): 34 is SC2's own camera, the default is 45 (about 1.3x wider, units still readable) and `wide` is 60 (a whole base); at 80 the view tilts and shows the map's black edge. Render time doesn't depend on distance. The distance is saved with each shot, so shots from another distance are rendered again; so is the rendered loop, for the counts. Its screenshots get a shadow lift (`v + 1.6·v·(1−v)²`) and 25% more saturation, chosen over gamma curves that grey out the units.

### 4.7 Replay index (`index/`)

For questions across games ("my third base timing in PvZ this month"). A SQLite file at `index.INDEX_DB` in the cache folder. Everything in it can be rebuilt from the replays. Status: the tables, the store, the conversion from a parsed replay (`extract.py`), the sync that fills it (`sync.py`) and the `query_replays` tool (`query.py`, `tools/query_tool.py`) are built.

- **What's indexed:** 1v1 games between two human players, ladder and custom. Never co-op, games against the AI, team games, arcade maps or mods with other races (`skip_reason` in `extract.py`).
- **Shape:** plain facts at the finest useful grain, aggregated at query time. Matchup and time window are filters, not separate tables.

| Table | One row per | Holds |
|---|---|---|
| `games` | game | replay id (file hash), file path, when played (UTC), map, length, version, category, `baseline` (1: from a baseline folder) |
| `game_players` | player in a game | name, clan, handle, race, result, MMR |
| `timings` | milestone per player | what (`base_3`, `first_gas`, `Stargate`, ...) and the game time; a long table, so a new milestone needs no schema change |
| `minute_stats` | player per game minute | workers, supply, army value, bank, income, resources lost and killed |
| `units_made` | player, game minute, unit type | how many finished in that minute, workers included |
| `fights` | fight, numbered in time order within the game | start, end, kind (army fight / one-sided / base attack) |
| `fight_sides` | player in a fight (two per fight) | army and structure value lost, army value before and after |
| `harassment` | harassment event, numbered within the game | the victim (`pid`), start, end, workers lost, workers before and after |
| `builds` | player in a game | the player's whole build as a JSON list of steps (item, kind, cost, game loop, count), workers included. Read by `compare_builds`, not by SQL |
| `skipped_files` | file with nothing to index | why (not 1v1, unreadable, copy of another file), so it isn't read again |
| `my_handles` | the user's handle | who "you" is; refreshed from the profile, so it never needs a rebuild |

- **Milestone names in `timings`:** `base_2`, `base_3`, ... (the Nth town hall was started; cancelled ones don't count, rebuilt ones and extra Hatcheries do), `first_gas`, `first_army` (first army unit finished), a structure's name (the first one was started), `OrbitalCommand` / `Lair` / `Hive` and the like (the first one finished morphing), a unit's name (the first one finished; not workers), an upgrade's name (research finished).
- **`minute_stats`** takes the game's own stats sample at each whole minute (samples come about every 7 s). Supply cap stops at 200, as the game shows it.
- **`units_made`:** `minute` is the game minute the unit finished in (6 is 5:00 to 5:59), so `minute <= 6` is "made by 6:00", which lines up with `minute_stats` at minute 6. A morph counts as the unit it becomes (a Baneling is a Zergling made and a Baneling made); structure morphs aren't units.
- **Fights and harassment** are what `get_engagements` and `get_harassment` list by default (fights with at least 1000 value lost; 3 or more workers killed near the victim's town hall). A fight belongs to both players, so it has its own row and each player's losses are a `fight_sides` row; "who came out ahead" compares the two sides. `harassment` stores the victim; the attacker is the other player. The two aren't linked by a key: workers that die in a big fight at a base show up in both, related only by time within the game. Which unit types died in a fight isn't stored (`get_engagements` has it per game).
- **`builds` (2026-11-14, version 4):** what `sc_analyzer.builds` compares (`analysis.build_parser.build_steps`: every structure, unit, worker and upgrade that wasn't cancelled, with its kind and resource cost), so `compare_builds` can search a folder of hundreds of games without parsing them again (0.1 s per replay). One row per player holding the steps as JSON text, not a row per step: nothing queries the steps in SQL (`timings` and `units_made` are for that), and one row is one read. The whole game is stored, about 4 KB per player, so the compared window (the first 6:00 today) can change without a rebuild; a change to the cost tables needs one. `index/builds.py` writes and reads them; a file skipped as a copy of an indexed replay gets that replay's builds.
- **Baseline games (2026-11-14):** replays to compare the user's games with, such as pro games they downloaded. They live outside StarCraft II's folders, in the folders the config file names (`[baseline] folders = [...]` in `~/.config/sc_analyzer/config.toml`, read by `baseline_replay_dirs`), and are searched with their subfolders because replay packs unpack into nested folders. They go into the same tables with `games.baseline = 1`, set from the folder the file is in. One marker was chosen over separate tables or a second index file: the facts are the same, so the same values work on both. If a replay is in both kinds of folder, the copy indexed first is the one kept.
- **How the tables relate:** everything hangs off `games` by `game_id` and is deleted with it (`fight_sides` through `fights`). A per-player row carries `pid`, which with `game_id` names a `game_players` row; that is how a query knows which side is "you".
- **`my_games` view:** each game from the user's side with the opponent alongside and `matchup` (your race first). Other tables join it with `USING (game_id, pid)`. For looking at the file by hand; `query_replays` writes the same join itself, because "you" can be another player there.
- **Keys:** tables refer to a game by a small integer `game_id`; the 64-character replay id is stored once. Each table's primary key starts with the game, so a game's rows sit together. Secondary indexes: `games(played_at)`, `game_players(handle)`, `timings(what)`.
- **Duplication kept on purpose:** names and maps are stored as text per game. Rows are never updated, so nothing can drift, and readable values keep the queries simple.
- The cache filename and SQLite's `user_version` both include `INDEX_VERSION`. Installs on different schema versions build and use independent files. Opening or writing to an explicitly selected file with a different schema raises `IndexVersionError`.
- **Sharing:** every call opens its own connection and the file is in WAL mode, so tool threads, the indexer and several sc_analyzer processes can use it at once. Queries run on a read-only connection.
- **Sync (`Indexer`):** a pass lists the replay folders and compares each file's size and modified time with the index. New and changed files are parsed, newest first, so recent games are available early in the first build; games whose file is gone are removed. A file that can't be read as a replay, isn't indexed (`skip_reason`) or breaks the parser is recorded in `skipped_files` with the reason and not read again until it changes.
- **When it runs:** `Indexer.refresh(wait_s)` starts a pass in a background thread unless one is running, waits up to `wait_s`, and returns an `IndexStatus` (games, skipped files, pending files, whether indexing is under way, last error). The MCP server calls it at start; `query_replays` calls it before each query and waits up to 3 s, so a game just played is included and a long first build never blocks. `scripts/build_index.py` runs one pass with progress.
- **One pass at a time:** a lock file next to the index (`flock`, released when the process ends) keeps several sessions from parsing the same files; the others see `busy` and read what the first one writes. No lock on Windows: the work may be done twice, with the same result.
- **Asking (`query_replays`):** Claude doesn't write SQL. It names which games (filters), what to measure in each (`values`) and how to split them (`group_by`), all from fixed sets, and `index/query.py` builds one statement with bound parameters; an unknown name is an error that lists the valid ones. This was chosen over a tool that takes a SQL `SELECT` (2026-11-12): less open-ended, but nothing Claude sends is run as SQL and a wrong name can't quietly give an empty answer.
  - *Filters:* matchup (your race first), result, category (ladder by default), patch (`5.0.16`: the game version without its build number, so the hotfix builds of one balance patch count together; each game row shows it), since/until (a local date or days back, `30d`), last N games, map (part of the name), opponent (name or handle), game length. `me` picks another player's side, as in the other tools.
  - *Baseline:* `baseline: true` reads only the baseline games, and "you" is every player unless `me` names one: each game gives two rows, one per side, so "pro Zerg in ZvT" is `matchup: ZvT`. The category default is then `all`, since tournament games are custom games. Without `baseline` nothing changes: the user's games are found by their handles, so baseline games stay out of them, and `me: <name>` finds that player's games in either kind.
  - *Values:* `timing:<milestone>`, `<stat>@<minute>` (a `minute_stats` column), `made:<unit>` and `made:<unit>@<minute>` (0 when none were made; none when the game ended before that minute), `fights_won` / `fights_lost` (won: you lost less value in it than the opponent), `fight_value_lost`, `harassed`, `harass_workers_lost`, `first_harassed`, `mmr`; `opponent.` in front for the opponent's. About the game as a whole: `length`, `fights`, `first_fight`. Each is a lookup by primary key per game. A milestone or unit that no indexed game has is an error with close spellings.
  - *Result:* the query returns one row per game and Python does the rest: `summary` over all matches (games, wins, losses, and per value the average, median and how many games have it), then either `groups` (same per group; by matchup, map, month, week, patch, result, opponent race or opponent) or `games` (newest first or by a value, with `path` for the other tools), cut at `limit` with the number left out. Medians are there because a few very late timings pull an average far off. Months and weeks are in the user's time zone.
  - *`index`* in every result: games indexed, files pending, whether indexing is under way, so Claude can say when an answer may be incomplete.
  - Not possible yet: a filter on a measured value ("win rate when my third base is before 4:00").
- **Measured** on the real folder (2026-11-14, version 2 with units, fights and harassment): 2,645 files, full build 287 s (266 s before those tables), 2,295 games indexed and 350 skipped (team games, co-op, arcade, vs AI, Brood War mod), 18.8 MB (9.5 MB before); 162k `units_made` rows, 11.7k fights, 8.5k harassment events; a pass with nothing new 14 ms; a `query_replays` call 20-45 ms including the folder check.
- **Measured at larger sizes** (2026-11-14, copies of the real index grown 10 and 50 times): 22,950 games are 184 MB and 114,750 games are 953 MB. A query reading 10 values from every game takes 51 ms / 418 ms / 2.2 s at 1 / 10 / 50 times; one for the last 20 PvZ games 14 / 18 / 77 ms. Listing the 2,645 files takes 8 ms. The build is the slow part (0.11 s per replay on one core); parsing in several processes would be the first fix.
- **Measured** with 2,600 synthetic games: 5.5 MB, 0.5 ms to add a game, 2-3 ms per query, no errors with four writers at once.

## 5. Knowledge (progressive disclosure)

The Codex package ships its coaching skill under `codex-plugin/skills/`. The shared server instructions cover tool usage for both clients.

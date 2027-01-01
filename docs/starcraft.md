# Working with StarCraft II itself

The game-backed tools use your local StarCraft II installation, and they differ by platform because of what the game allows. On Windows, `process_replay` runs a replay through StarCraft II's own engine and records every unit's exact state through the whole game, and `view_replay` renders moments with the same engine. On macOS the engine can't be run as a program, so `view_replay` can only drive the running game and take screenshots; unit positions there are estimates from the replay file. The file-based analysis tools work with replay files alone, everywhere.

## Looking at replays in StarCraft II (macOS: screenshots only)

`view_replay` opens a replay in StarCraft II, jumps to the requested moments and saves screenshots under `~/Library/Caches/sc_analyzer/shots/`. It needs:

- StarCraft II installed and **already running, logged in**, started from Battle.net. The viewer doesn't start it: SC2 started from a replay file stops at the login screen.
- **Screen Recording** and **Accessibility** permission for the app running the MCP server. Check **System Settings → Privacy & Security** on the Mac.

The tool returns local screenshot paths, and with each moment every player's unit and structure counts at the time shown, from the replay file. The Claude Code plugin has a hook for opening them. For a standalone Claude Code MCP registration, the equivalent read permission in `~/.claude/settings.json` is `"permissions": {"allow": ["Read(~/Library/Caches/sc_analyzer/**)"]}`.

SC2 takes over the screen, keyboard and mouse while it works. The first look at a replay plays it through once (about 7 s per game minute); after that every moment is quick. Asking for another replay quits the one showing (menu > Quit Replay) and opens the new one. `replay_viewer_status` says what SC2 shows (replay, menus, login, a desync), its build and the permissions, and `close_replay` quits the replay and says what SC2 did then.

**Replays from an older build.** A replay plays only in the version of SC2 that recorded it, and SC2 keeps one per build in `Versions/Base<build>`. Opening an older replay makes SC2 swap itself for that version (it may ask first). The older version exits when its replay is quit, and the current one may come back at its login screen, so leaving that replay can cost a login. The viewer allows up to 90 seconds for the switch and reports what it saw. A retry during the handoff waits for the pending replay without sending it again, and allows 20 seconds for SC2 to leave its menus or come back as the other version. If it then is still at its menus, the viewer says so, and the next call sends the replay again. Possible outcomes include SC2 at its login screen, SC2 gone (start it from Battle.net), or still starting. Before opening a different replay, `replay_viewer_status` with that replay's `path` gives a `warning` when this may happen, for the agent to relay, or a `target.error` when that replay can't be read. Group the moments from one replay into as few calls as possible.

**When the viewer can't finish a step.** The viewer doesn't recognize the prompt to load an older version, and StarCraft II can ignore a click on Quit Replay. The tool then says what's left to do. If Claude has computer use on that Mac, it does that one step itself and calls the tool again. Otherwise it asks you. It never logs in for you or quits StarCraft II.

**"Replay Desync!"** A modified or damaged replay can desync. SC2 stops playing it and shows that dialog. `view_replay` reports it as an error instead of waiting, and never dismisses it while the same replay is asked for. Viewing another replay or `close_replay` clicks that dialog's own Quit Replay button, only when it can be read for certain. A busy clock that doesn't move for 45 s across calls is reported as stuck playback too.

## Recording and rendering replays (Windows)

On Windows with StarCraft II installed, `process_replay` runs a replay through the game's own engine (`src/sc_analyzer/capture/render.py`, in its own environment). The first call on a game records the whole game: every unit of both players, about every 0.7 s of game time (position, HP, shields, energy, build progress, cloaked and burrowed state, cargo), with fog of war off. After that, `get_unit_positions` answers from the recording (exact, marked `source: recording`) and `get_unit_paths` shows how units moved, at any time in the game, without starting StarCraft II again. Replay files themselves record positions only now and then (see the [design notes](design.md)).

`view_replay` renders the moments it's given, in a separate engine run that doesn't need the recording: a screenshot and a 2x minimap each, plus every unit's state in that exact frame (`units_file`, and `army_groups` per player in the answer), under `AppData\Local\sc_analyzer\Cache\shots\`. Record first, then pick the moments from exact positions. Screenshots need a visible window, so this run plays the game visibly from the start to the latest new moment: up to a few minutes for moments late in a long game. Recordings are under `...\Cache\recordings\` (about 2 MB per 8 minutes of game; the oldest go beyond 2 GB). It needs no login, and nothing is clicked or read off the screen.

Both run in the background, one at a time; recording runs in a StarCraft II window that minimizes itself once the replay has loaded (minimized, the game skips most of its drawing). Until a run is done the tool answers `processing` with an estimate (or `busy` while the other kind of run works), and Claude calls again. On a test machine without a graphics card an 8-minute game took about 1 minute to record, and a 27-minute game 3 minutes. Only 1v1 games are processed.

- **Engine.** The engine uses PySC2, which needs Python 3.12. uv runs it in its own environment, from the pinned `requirements.txt` next to it. The first run downloads that environment.
- **Game build.** The replay's game build must be installed: Battle.net keeps one `Versions\BaseNNNNN` folder per patch it has downloaded.
- **Maps.** Missing map and mod files are downloaded from Blizzard's depot first, because the API runs offline. With a custom Battle.net cache, save its location through setup or set `SC2_BATTLENET_CACHE` to the directory already used by the game.
- **Location.** Ask either client to set up SC2 Coach and give it your StarCraft II installation folder if it isn't detected. You can also set `SC2PATH`.
- **Camera.** It goes to a moment's `center`, or without one to the biggest group of army units (workers and buildings if there's no army yet). The response gives the position used.
- **Images.** The game view without its interface, about 30 map units across: a little wider than the game's own camera. A moment marked `wide` is shot from farther out (about 40 across, a whole base) with smaller units. Screenshots are brightened, because many maps render dark. Every player has an `id` (the `owner` in the unit data). In ladder games the images draw player 1 blue and player 2 red, the reverse of the colors the replay records, and the response gives each player that `color`. Other games get no `color`: custom games are drawn in other colors that haven't been studied enough to state.
- **Reuse.** The game is deterministic, so every recording and every shot is saved and reused, with or without a `center`.

## Reports

For a page the user will open or share, `export_images` copies the screenshots and minimaps `view_replay` returned into a folder the agent picks (Claude Code: its scratchpad, then published with the page; Codex: its workspace, next to an HTML file). The copies are JPEGs named `<replay>_<name>.jpg`: screenshots at most 1600 px wide (about 300 KB instead of a Mac screenshot's 3 MB), minimaps at their own size (about 60 KB), so 20 moments come to about 7.5 MB. The originals stay in the cache, which is trimmed, so reports use the copies. Only images in a replay's folder of the shots cache are copied.

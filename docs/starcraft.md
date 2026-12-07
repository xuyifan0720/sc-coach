# Working with StarCraft II itself

The game-backed tools use your local StarCraft II installation. `view_replay` takes screenshots on macOS and Windows. `capture_replay` records unit states on Windows. The file-based analysis tools work with replay files alone.

## Looking at replays in StarCraft II (macOS)

`view_replay` opens a replay in StarCraft II, jumps to the requested moments and saves screenshots under `~/Library/Caches/sc_analyzer/shots/`. It needs:

- StarCraft II installed and **already running, logged in**, started from Battle.net. The viewer doesn't start it: SC2 started from a replay file stops at the login screen.
- **Screen Recording** and **Accessibility** permission for the app running the MCP server. Check **System Settings → Privacy & Security** on the Mac.

The tool returns local screenshot paths, and with each moment every player's unit and structure counts at the time shown, from the replay file. The Claude Code plugin has a hook for opening them. For a standalone Claude Code MCP registration, the equivalent read permission in `~/.claude/settings.json` is `"permissions": {"allow": ["Read(~/Library/Caches/sc_analyzer/**)"]}`.

SC2 takes over the screen, keyboard and mouse while it works. The first look at a replay plays it through once (about 7 s per game minute); after that every moment is quick. Asking for another replay quits the one showing (menu > Quit Replay) and opens the new one; SC2 itself keeps running. `replay_viewer_status` says which replay is open, and `close_replay` quits it.

## Recording unit states (Windows)

On Windows with StarCraft II installed, `capture_replay` records every unit's exact state through a whole replay. StarCraft II re-simulates the game through its API, and the position, HP, shields, energy and build progress of each unit of both players are saved every 5 s of game time, with fog of war off and cloaked and burrowed units included. Replay files themselves record positions only now and then (see the [design notes](design.md)).

The tool writes a JSON-lines file under `AppData\Local\sc_analyzer\Cache\captures\` and returns its path with a summary. It doesn't return the data itself. Each replay is captured once. An 8-minute replay took several minutes in testing. StarCraft II runs in its own window.

- **Engine.** The engine (`src/sc_analyzer/capture/engine.py`) uses PySC2, which needs Python 3.12. uv runs it in its own environment, from the pinned `requirements.txt` next to it. The first capture downloads that environment.
- **Game build.** The replay's game build must be installed: Battle.net keeps one `Versions\BaseNNNNN` folder per patch it has downloaded.
- **Maps.** Missing map and mod files are downloaded from Blizzard's depot first, because the API runs offline. With a custom Battle.net cache, save its location through setup or set `SC2_BATTLENET_CACHE` to the directory already used by the game.
- **Location.** Ask either client to set up SC2 Coach and give it your StarCraft II installation folder if it isn't detected. You can also set `SC2PATH`.

## Looking at replays in StarCraft II (Windows)

On Windows, `view_replay` has the same interface as on macOS, but StarCraft II renders each moment through its API instead of being driven on screen. Each call starts the replay's own engine in a window (`src/sc_analyzer/capture/render.py`, in the capture environment), plays the replay from the start to the last moment asked for, and saves a screenshot and a 2x minimap per moment under `AppData\Local\sc_analyzer\Cache\shots\`. It has the same requirements as `capture_replay`, needs no login, and nothing is clicked or read off the screen.

- **Camera.** It goes to a moment's `center`, or without one to the biggest group of army units (workers and buildings if there's no army yet). The response gives the position used.
- **Images.** The game view without its interface, about 30 map units across: a little wider than the game's own camera. A moment marked `wide` is shot from farther out (about 40 across, a whole base) with smaller units. Screenshots are brightened, because many maps render dark. The images don't use the replay's player colors, so the response leaves out `color`.
- **Reuse.** The game is deterministic, so every shot is saved and reused, with or without a `center`.

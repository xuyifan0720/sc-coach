---
name: sc2-coaching
description: Review StarCraft II replays, find patterns in recent games, or compare a player's opening with their own games or a pro replay pack. Use when the user asks for SC2 coaching or replay analysis on their replay host.
---

# StarCraft II replay coaching

Use the SC Analyzer MCP tools. Identify the player by the `you` field or use `me` when the user specifies another player. If a replay belongs to neither the user nor a specified player, name the sides and ask whose decisions to focus on when the answer depends on it.

- For first-time setup or missing locations, call `configure_sc2` without arguments. Share the detected locations, ask the user to resolve missing or ambiguous paths, and save their confirmed choices. A game installation is optional for file-based replay analysis.
- For a single game, use `list_replays` if the user gives no replay path. Read the build order and take snapshots at moments relevant to the question. Use `get_engagements` and `get_harassment` to check when the game swung and what each player lost. Give two or three concrete practice priorities with the replay times that support them.
- For recent games or matchup trends, use `query_replays` for results and metrics across games. Check its index status and mention pending replays if they could change the answer. Open individual replays when examples would help explain a pattern.
- To find builds from a description such as "blink robo PvT" when there is no replay, use `search_builds` with the game's item names (`BlinkTech`, `RoboticsFacility`, `Gateway 4`), the most important first.
- For similar openings, use `compare_builds` with the chosen replay. Use a pro replay folder when the user asks for one and provides its path. Explain the build differences that account for the ranking. Use `get_build_order` (one player, `end` 6:00) only for the builds you discuss, or for timing or supply comparisons.

Treat inferred unit positions as estimates unless `get_unit_positions` says `source: recording`. On Windows, call `process_replay` once for a game you'll examine closely, first: it records the whole game (a minute or a few; call again while it says `processing`), after which `get_unit_positions` and `get_unit_paths` give exact positions at any time. Then pick moments and camera centers from that exact data and call `view_replay` for screenshots to show the user. On macOS, `view_replay` only takes screenshots: open the minimaps and screenshots to see positions. Gather the moments first and request them together. On macOS, StarCraft II must already be running and logged in; if the tool reports it isn't running, ask the user to start it from Battle.net. Use replay viewer status if StarCraft II is still preparing the replay.

For a report the user will open or share, call `export_images` with the `screenshot` and `minimap` paths you'll use and a folder in your scratchpad or workspace (e.g. `sc2-report/img`). Write the page next to it (`sc2-report/index.html`) referencing the copies as `img/<file>`, and give the user its path, or publish the page with its images if your client can and the user wants to share it. If the user wants a single file to send, inline the copies as base64 data URIs with a short script (20 moments come to about 10 MB).

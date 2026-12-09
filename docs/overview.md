# How SC2 Coach works

sc_analyzer is an AI coach for StarCraft II. It reads a player's replays and gives concrete advice backed by what happened in their games: where they fell behind, how their builds compare with their other games or with pro games, and what changed across a month of play.

Claude Code and Codex use local replay tools over [MCP](https://modelcontextprotocol.io/) to coach the player.

## How the work is split

**Facts in code, knowledge in text, judgment in the model.**

- **Code** computes facts, deterministically and with no LLM calls: build orders, snapshots of economy and army at any moment, fights, harassment, unit positions, build similarity, statistics across games. The same question about the same replay always gets the same answer.
- **Text** holds StarCraft II knowledge and how to use the tools: the tool descriptions, and the coaching skill bundled with the plugins.
- **The model** decides what matters in this game, asks the tools for evidence, and explains it.

Tools return small, structured answers ("the 7:40 fight: you lost 2,400 in army, they lost 600") rather than raw events, so a whole game fits in a conversation.

## Where the facts come from

| Source | Speed | What it gives | Used by |
|---|---|---|---|
| **The replay file** | ~0.1 s per game | Build orders, unit lifespans, deaths and killers, per-player stats every ~7 s, occasional positions | Almost every tool |
| **The replay index** | Well under a second for thousands of games | Facts per game, extracted once from the replay files into SQLite | `query_replays`, `compare_builds`, `search_builds` |
| **StarCraft II itself** | Minutes per game | Windows: a recording of every unit's exact state, and rendered moments; macOS: screenshots only | `process_replay`, `get_unit_paths`, `view_replay` (Windows); `view_replay` (macOS) |

Replay files are the source of truth: everything derived from them is versioned and can be rebuilt. They don't record everything, though. Units that aren't fighting have no recorded position, so positions are [estimated with a stated radius](fights.md#unit-positions). Running the game itself gives the full picture but is slow, so the tools steer the model to find moments with the cheap tools first and look at them in one go.

## The parts

```
replay files ──> replay/ (parse into our own types) ──┬──> analysis/  fights, harassment, positions, snapshots, build orders
                                                      ├──> builds/    build similarity and search
                                                      └──> index/     SQLite facts per game, refreshed in the background
                                                                │
                              tools/ (one registry of tool specs) ┴──> mcp_server.py ──> Claude Code, Codex

StarCraft II ──> viewer/ (macOS: drives the game on screen)    ──> view_replay
             └─> capture/ (Windows: runs the replay through the SC2 API) ──> process_replay ──> recording/, view_replay
```

- Only `replay/` knows about the parsing library ([sc2reader](https://github.com/ggtracker/sc2reader)). Everything else uses the project's own types, so the library could be swapped.
- Tool logic is plain Python. Codex and Claude Code get the same tools through the MCP server.
- Players are identified by Battle.net handle, not name: names and clan tags change and differ between regions.

## Where to read more

- [Matching and searching builds](builds.md)
- [Fights, harassment and unit positions](fights.md)
- [Replay analysis](analysis.md): the index, pro replay packs
- [Working with StarCraft II itself](starcraft.md)
- [Design notes](design.md): the full record of decisions and measurements

# Development

Python 3.12 is the package minimum. Use Python 3.14 for routine development with `uv sync --locked --python 3.14`. The plugin checks cover CPython 3.12 through 3.15 on Linux, macOS, and Windows.

See the [design notes](design.md) for how the parser, index, and MCP server fit together.

## Commands

```bash
uv run pytest                                       # unit tests (no model calls)
uv run python scripts/build_index.py                # build or update the replay index, with progress
```

The checked-in tests use synthetic inputs. To also run a replay through both packaged MCP servers, set `SC2_TEST_REPLAY` to the absolute path of a local replay before running `tests/test_plugin.py`. Personal replays and their recorded identities stay out of Git.

## Layout

```
src/sc_analyzer/
  replay/      parsing (sc2reader -> our own ParsedReplay), cache, unit tables, replay folders
  analysis/    snapshot, positions, engagements, harassment (no LLM code)
  builds/      build sequence views, similarity scoring, keyword search, and tech trees
  index/       the replay index: tables, extraction from a parsed replay, sync with the folders, queries
  tools/       replay analysis, index queries, build comparison and search, and the ToolSpec registry
  profile.py   which player is you (Battle.net handles)
  paths.py     shared cache and screenshot paths
  bootstrap.py wires the replay cache, profile, and tools into the MCP server
  mcp_server.py serves the tools to Codex and Claude Code over MCP (stdio)
  viewer/      drives StarCraft II on macOS for view_replay (screenshots of moments)
  capture/     process_replay and view_replay on Windows: record, and render, a replay through the SC2 API (engine scripts run in their own Python 3.12 environment)
  recording/   reading those recordings back: every unit's state at any loop
skills/        the coaching skill, shared by both plugins
codex-plugin/  Codex plugin manifest and MCP launcher
scripts/       development commands and the Codex plugin packager
tests/         unit and packaged-plugin tests
docs/          design notes and the guides linked from the README
```

## Python API

Applications can import these functions from the `sc-analyzer` distribution.

- `bootstrap.build_replay_tools()` loads local replay settings and exposes a `ReplayTools.search_tool`.
- `SearchTool.search_builds()` returns ranked builds. `SearchTool.palette()` lists the terms available for a search.
- `replay.library.baseline_replay_dirs()` resolves configured replay packs. Use `replay.library.REPLAY_SUFFIX` for replay file selection.
- `profile.ReplayConfigError` reports invalid configuration. `paths.CACHE_DIR` identifies the platform-specific cache.

Pin a tested revision when consuming these APIs and run integration tests when updating the pin.

# SC2 Coach

SC2 Coach adds StarCraft II replay analysis and build comparisons to an existing Codex installation. It also supports users who already have Claude Code. [What it is and how it's built](docs/overview.md).

## Setup

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and make sure Codex or Claude Code can find it on `PATH`. Restart your client after installing uv. SC2 Coach requires Python 3.12 or newer. uv can reuse a compatible interpreter or download one, then install the locked dependencies on first launch.

Replay-file analysis can run without StarCraft II. The game-backed tools have separate [macOS and Windows requirements](docs/starcraft.md). The first exact-coordinate capture installs its own Python 3.12 environment and capture dependencies.

For source development, run `uv sync --locked`. [Developer instructions](docs/development.md) cover testing.

## Install

[Install SC2 Coach in Codex or Claude Code](docs/clients.md). The guide covers installing from a checkout or release package, first-launch problems, and direct MCP registration.

After installing, ask **“Set up SC2 Coach.”** Codex or Claude Code checks standard locations for your replays and StarCraft II, then asks you to confirm the folders or provide a custom path. You can analyze replay files without installing the game.

## What you can ask

- **Review one game.** Ask “Review my last game and show where I fell behind.” The tools can find the replay, read the build order, take economy and army snapshots, and [identify engagements and harassment](docs/fights.md).
- **Find patterns across games.** Ask “What was my win rate by matchup this month?” or “When do I usually take my third base in PvZ?” `query_replays` reads the replay index. It defaults to ladder games. Use `category: "all"` to include custom games.
- **Find similar openings.** Ask “Which of my PvT openings were most like my last game?” `compare_builds` filters a folder by the target player's matchup before loading build orders. For a PvT target, it takes the Protoss build from eligible Protoss–Terran replays regardless of player order. Pass `race` and `opponent_race` to choose a different matchup.
- **Compare with the pros.** Ask “How does my third base timing in PvZ compare with the pros?” or “Find pro PvT games with Blink and Robo” after adding pro replay packs.
- **Look at the game.** Ask your client to show a fight: `view_replay` takes screenshots in StarCraft II on macOS and Windows.

Build comparisons use up to the first six minutes and match compatible patches. They report similarity separately for the full build sequence, the tech path, and the mix of resources spent. Use `get_build_order` to compare clock timings or supply. [Matching and searching builds](docs/builds.md) explains how builds are scored.

## More

- [Overview](docs/overview.md): what the project is, how the work is split between code and the model, and its parts.
- [Matching and searching builds](docs/builds.md): how `compare_builds` scores similar builds and how `search_builds` ranks builds for a description.
- [Fights, harassment and unit positions](docs/fights.md): how fights and harassment are found in a replay, and how unit positions are estimated between the few recorded ones.
- [Replay analysis](docs/analysis.md): the replay index and pro replay packs.
- [Working with StarCraft II itself](docs/starcraft.md): `view_replay` on macOS and Windows, and `capture_replay` (exact unit states, Windows).
- [Development](docs/development.md): commands, test fixtures, and the code layout.
- [Design notes](docs/design.md): how and why things are built the way they are.

## License

The original project code is available under the [MIT License](LICENSE). Third-party dependencies and StarCraft II content have their own terms.

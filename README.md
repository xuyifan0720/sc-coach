# SC2 Coach

SC2 Coach adds StarCraft II replay analysis and build comparisons to an existing Codex installation. It also supports users who already have Claude Code. [What it is and how it's built](https://github.com/xuyifan0720/sc-coach/blob/main/docs/overview.md).

## Install

Install uv on the computer that has your replays, and make sure your existing Codex or Claude Code installation can find it on `PATH`. Restart the client after installing uv. On first launch, uv finds or downloads a compatible Python 3.12 or newer and installs the locked dependencies. [Install uv](https://docs.astral.sh/uv/getting-started/installation/)

### Codex

With Git available on `PATH`, add the SC2 Coach marketplace and install the plugin.

```sh
codex plugin marketplace add xuyifan0720/sc-coach --ref codex-marketplace
codex plugin add sc-coach@sc-analyzer
```

The [client guide](https://github.com/xuyifan0720/sc-coach/blob/main/docs/clients.md#install-in-codex) also covers installation from a release ZIP or a local checkout.

### Claude Code

```sh
claude plugin marketplace add xuyifan0720/sc-coach
claude plugin install sc-coach@sc-analyzer
```

Open a new chat with SC2 Coach enabled and ask **“Set up SC2 Coach.”** Confirm the replay folders and any StarCraft II installation it finds. [Client setup and migration guide](https://github.com/xuyifan0720/sc-coach/blob/main/docs/clients.md)

Replay-file analysis uses local replay files. macOS screenshots use an installed, running StarCraft II client with Screen Recording and Accessibility permissions. Windows screenshots and exact-coordinate capture require the game build used by the replay. The first game-backed request on Windows installs the separate Python 3.12 capture environment. [Game-backed tools](https://github.com/xuyifan0720/sc-coach/blob/main/docs/starcraft.md)

## What you can ask

- **Review one game.** Ask “Review my last game and show where I fell behind.” The tools can find the replay, read the build order, take economy and army snapshots, and [identify engagements and harassment](https://github.com/xuyifan0720/sc-coach/blob/main/docs/fights.md).
- **Find patterns across games.** Ask “What was my win rate by matchup this month?” or “When do I usually take my third base in PvZ?” `query_replays` reads the replay index. It defaults to ladder games. Use `category: "all"` to include custom games.
- **Find similar openings.** Ask “Which of my PvT openings were most like my last game?” `compare_builds` filters a folder by the target player's matchup before loading build orders. For a PvT target, it takes the Protoss build from eligible Protoss–Terran replays regardless of player order. Pass `race` and `opponent_race` to choose a different matchup.
- **Compare with the pros.** Ask “How does my third base timing in PvZ compare with the pros?” or “Find pro PvT games with Blink and Robo” after adding pro replay packs.
- **Look at the game.** Ask your client to show a fight: `view_replay` takes screenshots in StarCraft II on macOS and Windows.

Build comparisons use up to the first six minutes and match compatible patches. They report similarity separately for the full build sequence, the tech path, and the mix of resources spent. Use `get_build_order` to compare clock timings or supply. [Matching and searching builds](https://github.com/xuyifan0720/sc-coach/blob/main/docs/builds.md) explains how builds are scored.

## More

- [Overview](https://github.com/xuyifan0720/sc-coach/blob/main/docs/overview.md): what the project is, how the work is split between code and the model, and its parts.
- [Matching and searching builds](https://github.com/xuyifan0720/sc-coach/blob/main/docs/builds.md): how `compare_builds` scores similar builds and how `search_builds` ranks builds for a description.
- [Fights, harassment and unit positions](https://github.com/xuyifan0720/sc-coach/blob/main/docs/fights.md): how fights and harassment are found in a replay, and how unit positions are estimated between the few recorded ones.
- [Replay analysis](https://github.com/xuyifan0720/sc-coach/blob/main/docs/analysis.md): the replay index and pro replay packs.
- [Working with StarCraft II itself](https://github.com/xuyifan0720/sc-coach/blob/main/docs/starcraft.md): `process_replay` on Windows (records every unit's exact state), `view_replay` (renders moments on Windows; screenshots only on macOS), and `export_images` (small copies of the screenshots for a report page).
- [Development](https://github.com/xuyifan0720/sc-coach/blob/main/docs/development.md): commands, test fixtures, and the code layout.
- [Design notes](https://github.com/xuyifan0720/sc-coach/blob/main/docs/design.md): how and why things are built the way they are.

## Development

Run `uv sync --locked` from a source checkout. The development guide covers tests, packaging, and the shared Python API. [Developer instructions](https://github.com/xuyifan0720/sc-coach/blob/main/docs/development.md)

## License

The original project code is available under the [MIT License](LICENSE). Third-party dependencies and StarCraft II content have their own terms.

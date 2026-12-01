# Using SC2 Coach from Codex and Claude Code

## First-time setup

Ask either client **“Set up SC2 Coach.”** It calls `configure_sc2` to check the computer running the plugin. This works from a phone too when your session runs on the computer that has the replays.

- Confirm the detected locations or provide the full paths to your folders. Replay folders should directly contain `.SC2Replay` files. You can save more than one.
- The StarCraft II installation is optional for file-based analysis. Set it to enable the game-backed tools where supported. If Battle.net uses a custom map cache, setup can save that existing directory too.
- Confirmed locations are stored in `~/.config/sc_analyzer/locations.json` and shared by both clients. The bundled defaults are empty. Existing player, pro replay, and patch settings still live in `config.toml`. Ask either client to update the locations if you move the game or replays.

## Install in Codex

This guide assumes you already have Codex installed. SC2 Coach adds its MCP server and coaching skill to that installation. Install [uv](https://docs.astral.sh/uv/getting-started/installation/) on the computer that holds the replays. Check that `uv --version` works and restart Codex so it sees the updated `PATH`.

Extract the release ZIP and add the extracted `codex-marketplace` directory. [Download the current release](https://github.com/xuyifan0720/sc-coach/releases/latest/download/sc-coach-codex-marketplace.zip)

```text
codex plugin marketplace add "<path to codex-marketplace>"
codex plugin add sc-coach@sc-analyzer
```

From a source checkout, build that directory first. These commands work in PowerShell and Unix shells.

```text
uv run --no-project --python ">=3.12" python scripts/package_codex_plugin.py
codex plugin marketplace add ./dist/codex-marketplace
codex plugin add sc-coach@sc-analyzer
```

Open a new Codex chat with **SC2 Coach** enabled. On first launch, uv finds or downloads a compatible Python (3.12 or newer) and installs the locked dependencies in the plugin's data directory. To reduce first-launch downloads, you can prepare an interpreter with `uv python install 3.12`. To explicitly select a version, set `UV_PYTHON` (for example, to `3.12` or `3.14`) in the environment that starts the client. The exact-coordinate capture worker selects Python 3.12 independently. When updating from source, rebuild the marketplace and install the plugin again.

## Use from Claude Code (plugin)

Install uv and restart Claude Code so it sees the updated `PATH`. Run the following commands in your shell.

```sh
claude plugin marketplace add xuyifan0720/sc-coach
claude plugin install sc-coach@sc-analyzer
```

For a fixed release, use `xuyifan0720/sc-coach#v0.1.0` as the marketplace source. For a local source checkout, pass its path to `claude plugin marketplace add`. Run `claude plugin validate .` in that checkout to check the manifest.

Claude Code uses a separate data directory for its environment and shares replay settings with Codex. Its screenshot hook allows PNGs under the plugin's screenshot cache. Open a new chat with SC2 Coach enabled and ask **“Set up SC2 Coach”** or **“Review my last game.”**

Without the plugin, register just the tools:

```text
claude mcp add sc-analyzer --scope user -- uv run --project "<path to the checkout>" --locked --no-dev sc-analyzer-mcp
```

If you switch to the full plugin later, remove this registration with `claude mcp remove sc-analyzer -s user` to avoid duplicate tools.


## Switch an existing SC2 Coach installation

If you installed from an earlier checkout, replace the marketplace source. Both plugin IDs and the saved SC2 Coach replay locations use the same names after the switch.

For Codex, build the new marketplace or extract the release ZIP, then run:

```text
codex plugin marketplace remove sc-analyzer
codex plugin marketplace add "<path to the new codex-marketplace>"
codex plugin add sc-coach@sc-analyzer
```

For Claude Code, replace the old marketplace source with the published GitHub repo.

```text
claude plugin marketplace remove sc-analyzer
claude plugin marketplace add xuyifan0720/sc-coach
claude plugin install sc-coach@sc-analyzer
```

Running `configure_sc2` in a new chat should show your saved replay folders.

## Package a release

From the repository root, run `uv run --no-project --python ">=3.12" python scripts/package_codex_plugin.py --archive`. The Codex release file is `dist/sc-coach-codex-marketplace.zip`. The Claude marketplace comes from the source repository. Release both from the same revision, and update the version in both manifests and `pyproject.toml` together.

Check the release notes for the source commit SHA and use the accompanying SHA-256 file to verify the downloaded ZIP. The archive includes the analyzer and lockfile. Replay files, Battle.net content, private settings, and local caches stay on the user's computer.

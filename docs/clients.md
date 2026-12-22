# Using SC2 Coach from Codex and Claude Code

## First-time setup

Ask either client **“Set up SC2 Coach.”** It calls `configure_sc2` to check the computer running the plugin. This works from a phone too when your session runs on the computer that has the replays.

- Confirm the detected locations or provide the full paths to your folders. Replay folders should directly contain `.SC2Replay` files. You can save more than one.
- The StarCraft II installation is optional for file-based analysis. Set it to enable the game-backed tools where supported. If Battle.net uses a custom map cache, setup can save that existing directory too.
- Confirmed locations are stored in `~/.config/sc_analyzer/locations.json` and shared by both clients. The bundled defaults are empty. Existing player, pro replay, and patch settings still live in `config.toml`. Ask either client to update the locations if you move the game or replays.

## Install in Codex

This guide assumes you already have Codex installed. SC2 Coach adds its MCP server and coaching skill to that installation. Install [uv](https://docs.astral.sh/uv/getting-started/installation/) on the computer that holds the replays. Check that `uv --version` works and restart Codex so it sees the updated `PATH`.

With Git on `PATH`, add the marketplace hosted on GitHub and install the plugin. These commands work in PowerShell and Unix shells.

```text
codex plugin marketplace add xuyifan0720/sc-coach --ref codex-marketplace
codex plugin add sc-coach@sc-analyzer
```

To install from a file, [download the release ZIP](https://github.com/xuyifan0720/sc-coach/releases/latest/download/sc-coach-codex-marketplace.zip), extract it, and pass the path to the extracted `codex-marketplace` directory to `codex plugin marketplace add`. Then run the same `codex plugin add` command.

From a source checkout, build the marketplace directory first.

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

For a fixed release, use `xuyifan0720/sc-coach#v0.2.1` as the marketplace source. For a local source checkout, pass its path to `claude plugin marketplace add`. Run `claude plugin validate .` in that checkout to check the manifest.

The plugin adds the MCP server, the coaching skill (`/sc-coach:sc2-coaching`, which Claude also loads by itself for coaching questions) and a screenshot hook. Claude Code uses a separate data directory for its environment and shares replay settings with Codex. The hook allows PNGs under the plugin's screenshot cache. Open a new chat with SC2 Coach enabled and ask **“Set up SC2 Coach”** or **“Review my last game.”**

Without the plugin, register just the tools (no coaching skill or screenshot hook):

```text
claude mcp add sc-analyzer --scope user -- uv run --project "<path to the checkout>" --locked --no-dev sc-analyzer-mcp
```

If you switch to the full plugin later, remove this registration with `claude mcp remove sc-analyzer -s user` to avoid duplicate tools.


## Switch an existing SC2 Coach installation

If you installed from an earlier checkout, replace the marketplace source. Both plugin IDs and the saved SC2 Coach replay locations use the same names after the switch.

For Codex, replace your local or ZIP-based marketplace source with the GitHub source.

```text
codex plugin marketplace remove sc-analyzer
codex plugin marketplace add xuyifan0720/sc-coach --ref codex-marketplace
codex plugin add sc-coach@sc-analyzer
```

For Claude Code, replace the old marketplace source with the published GitHub repo.

```text
claude plugin marketplace remove sc-analyzer
claude plugin marketplace add xuyifan0720/sc-coach
claude plugin install sc-coach@sc-analyzer
```

Running `configure_sc2` in a new chat should show your saved replay folders.

## Publish a release

Release both clients from the same source revision. For each new version, update both plugin manifests and `pyproject.toml` together and refresh the lockfile. Check that CI passes on the release revision and tag it `v<version>`.

- **Claude Code** reads `.claude-plugin/marketplace.json` from the repository's default branch. Push the tested source revision to `main` and publish its tag. The tag supports the fixed-version install above.
- **Codex** reads the generated catalog and plugin from the `codex-marketplace` branch. From a clean checkout of the same source revision, run `uv run --no-project --python ">=3.12" python scripts/package_codex_plugin.py --archive`. Commit the contents of `dist/codex-marketplace/`, including `.agents/plugins/marketplace.json` and `sc-coach/`, at the branch root. Record the source commit SHA in the branch commit message. Update the existing distribution branch with a normal commit on later releases. Verify the GitHub install commands in a fresh profile after pushing.
- **GitHub Release** provides a file download. Attach `dist/sc-coach-codex-marketplace.zip` and its `SHA256SUMS` to the source tag. Include the full source commit SHA in the release notes and verify that the uploaded archive downloads with the expected checksum.

Publish the package and source together so the default installs discover the same version. The generated package contains the analyzer and lockfile. Replay files, Battle.net content, private settings, and local caches stay on the user's computer.

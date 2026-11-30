# Replay analysis

What the tools read and where it's kept. For example questions, see the [README](../README.md#what-you-can-ask).

## Replay index

The index stores results, players, build orders, timings, minute-by-minute stats, units made, fights, and harassment for standard human 1v1 replays. The MCP server builds it in the background, newest first, and refreshes it for new or changed files. The first build took about five minutes for 2,600 replays. Query results report how many files are still pending.

On macOS the current cache is `~/Library/Caches/sc_analyzer/index-v5.sqlite`. Each schema version builds its own file from the replays, so older installs can keep using their existing cache. Codex and Claude Code installations on the same schema version share the cache.

## Pro replay packs

Put downloaded replays in a folder outside StarCraft II's replay folders and add it to `~/.config/sc_analyzer/config.toml`.

```toml
[baseline]
folders = ["~/Documents/SC2 pro replays"]
```

The index scans subfolders too. For aggregate comparisons, ask “How does my third base timing in PvZ compare with the pros?” `query_replays` has a `baseline` option for the configured packs. To find specific pro games with a similar opening, point `compare_builds` at the pack folder. Without a game of your own, describe the build instead (“Find pro PvT games with Blink and Robo”): `search_builds` ranks the builds that have those items, earliest and rarest first ([how builds are matched and searched](builds.md)).

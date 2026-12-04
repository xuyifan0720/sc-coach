"""The MCP server, through a real MCP client. No model calls."""

import json
import sys
from pathlib import Path

import pytest
from mcp import Client, StdioServerParameters

from sc_analyzer.mcp_server import MCP_INSTRUCTIONS, create_server
from sc_analyzer.profile import PlayerProfile
from sc_analyzer.replay import ReplayCache
from sc_analyzer.tools import ReplayTools
from sc_analyzer.tools.registry import ToolSpec

ME = PlayerProfile(frozenset({"1-S2-1-1111111"}))


@pytest.fixture
def server():
    return create_server(ReplayTools(ReplayCache(), profile=ME).specs(), instructions=MCP_INSTRUCTIONS)


def payload(result):
    assert not result.is_error, result.content[0].text
    return json.loads(result.content[0].text)


async def test_lists_every_tool_with_its_schema(server):
    async with Client(server) as client:
        tools = {t.name: t for t in (await client.list_tools()).tools}
        assert client.instructions == MCP_INSTRUCTIONS
    assert set(tools) == {
        "list_replays", "get_replay_players", "get_game_snapshot", "get_unit_positions",
        "get_engagements", "get_harassment", "get_build_order", "compare_builds", "search_builds",
    }
    assert "me" in tools["get_build_order"].input_schema["properties"]


async def test_tool_errors_go_back_to_the_model():
    def boom(args):
        raise ValueError("bad replay")

    server = create_server([ToolSpec("boom", "fails", {"type": "object", "properties": {}}, boom)], "")
    async with Client(server) as client:
        failed = await client.call_tool("boom", {})
        unknown = await client.call_tool("nope", {})
    assert failed.is_error and failed.content[0].text == "ValueError: bad replay"
    assert unknown.is_error and "Unknown tool" in unknown.content[0].text


async def test_coach_prompts(server):
    async with Client(server) as client:
        names = [p.name for p in (await client.list_prompts()).prompts]
        latest = await client.get_prompt("review", {})
        focused = await client.get_prompt("review", {"replay": "/r/game.SC2Replay", "focus": "defending drops"})
    assert names == ["review", "recent"]
    assert "most recent game" in latest.messages[0].content.text
    text = focused.messages[0].content.text
    assert "/r/game.SC2Replay" in text and "defending drops" in text


# Starts the real entry point with a fresh home (no replay folders, no config),
# and makes startup print something, as a noisy library might.
_NOISY_MAIN = """
import sc_analyzer.bootstrap as bootstrap
build = bootstrap.build_replay_tools
def noisy(*args, **kwargs):
    print("stray output")
    return build(*args, **kwargs)
bootstrap.build_replay_tools = noisy
from sc_analyzer.mcp_server import main
main()
"""


async def test_runs_as_a_stdio_process(tmp_path, caplog):
    params = StdioServerParameters(command=sys.executable, args=["-c", _NOISY_MAIN], env={"HOME": str(tmp_path)})
    async with Client(params, read_timeout_seconds=30) as client:  # fail, don't hang
        tools = (await client.list_tools()).tools
        listed = payload(await client.call_tool("list_replays", {"folder": str(tmp_path)}))
    assert {"list_replays", "get_build_order", "query_replays"} <= {t.name for t in tools}  # + view_replay on a Mac with SC2
    assert listed["replays"] == []
    assert not [r for r in caplog.records if "Failed to parse" in r.getMessage()]


async def test_configures_custom_locations_in_the_current_session(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    accounts = home / "Library/Application Support/Blizzard/StarCraft II/Accounts"
    detected = accounts / "991" / "1-S2-1-42" / "Replays/Multiplayer"
    detected.mkdir(parents=True)
    custom = tmp_path / "My replays"
    custom.mkdir()
    (custom / "custom.SC2Replay").write_bytes(b"invalid replay for folder selection test")
    install = tmp_path / "Games/StarCraft II"
    executable = install / "Versions/Base98310" / ("SC2.app/Contents/MacOS/SC2" if sys.platform == "darwin"
                                                   else "SC2_x64.exe")
    executable.parent.mkdir(parents=True)
    executable.touch()
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "sc_analyzer.mcp_server"],
        env={"HOME": str(home), "USERPROFILE": str(home), "XDG_CACHE_HOME": str(home / ".cache"),
             "LOCALAPPDATA": str(home / "AppData/Local")},
    )

    async with Client(params, read_timeout_seconds=30) as client:
        status = payload(await client.call_tool("configure_sc2", {}))
        assert str(detected.resolve()) in status["detected"]["replay_folders"]
        config = Path(status["config_path"])
        assert config.is_relative_to(home.resolve())
        assert not config.exists()
        changes = {"replay_folders": [str(custom)]}
        if sys.platform in {"darwin", "win32"}:
            changes["sc2_install"] = str(install)

        saved = payload(await client.call_tool("configure_sc2", changes))
        assert saved["saved"]
        assert saved["effective"]["replay_folders"] == [str(custom.resolve())]
        listed = payload(await client.call_tool("list_replays", {"mine_only": False}))
        assert [item["path"] for item in listed["replays"]] == [str((custom / "custom.SC2Replay").resolve())]
        if "sc2_install" in changes:
            assert saved["effective"]["sc2_install"] == str(install.resolve())
            assert "view_replay" in {tool.name for tool in (await client.list_tools()).tools}

        rejected = await client.call_tool("configure_sc2", {"replay_folders": [str(tmp_path / "missing")]})
        assert rejected.is_error
        assert json.loads(config.read_text(encoding="utf-8"))["replay_folders"] == [str(custom.resolve())]

    async with Client(params, read_timeout_seconds=30) as client:
        status = payload(await client.call_tool("configure_sc2", {}))
        assert status["configured"]["replay_folders"] == [str(custom.resolve())]

        cache_dir = tmp_path / "Game cache"
        cache_dir.mkdir()
        status = payload(await client.call_tool("configure_sc2", {"battle_net_cache": str(cache_dir)}))
        assert status["effective"]["battle_net_caches"] == [str(cache_dir.resolve())]
        assert status["configured"]["replay_folders"] == [str(custom.resolve())]


async def test_bad_analysis_config_keeps_setup_and_replay_tools_available(tmp_path):
    config = tmp_path / ".config" / "sc_analyzer" / "config.toml"
    config.parent.mkdir(parents=True)
    config.write_text("[baseline\n", encoding="utf-8")
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "sc_analyzer.mcp_server"],
        env={"HOME": str(tmp_path), "USERPROFILE": str(tmp_path), "XDG_CACHE_HOME": str(tmp_path / ".cache"),
             "LOCALAPPDATA": str(tmp_path / "AppData/Local")},
    )
    async with Client(params, read_timeout_seconds=30) as client:
        status = payload(await client.call_tool("configure_sc2", {}))
        assert str(config.resolve()) in status["analysis_config_error"]
        names = {tool.name for tool in (await client.list_tools()).tools}
        assert "query_replays" not in names
        assert "list_replays" in names
        assert config.read_text(encoding="utf-8") == "[baseline\n"

        config.write_text("[baseline]\nfolders = []\n", encoding="utf-8")
        assert "query_replays" in {tool.name for tool in (await client.list_tools()).tools}

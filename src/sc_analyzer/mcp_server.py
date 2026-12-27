"""MCP server that gives Claude Code (or any MCP client) the replay tools.

Run `uv run sc-analyzer-mcp` (or `python -m sc_analyzer.mcp_server`). It
speaks MCP over stdin/stdout, so logs go to stderr. The process lives as long as
the client's session, so parsed replays stay cached between questions.
"""

from __future__ import annotations

import json
import logging
import sys
from contextlib import redirect_stdout
from dataclasses import dataclass
from importlib.metadata import version
from typing import Any, Callable, Sequence

import anyio
import mcp_types as types
from mcp.server.lowlevel import NotificationOptions, Server
from mcp.server.stdio import stdio_server

from sc_analyzer.tools.registry import ToolSpec

SERVER_NAME = "sc-analyzer"

MCP_INSTRUCTIONS = """\
Tools that read the user's StarCraft II replays, for coaching them. \
`list_replays` finds their recent games (newest first), so they rarely need to
give you a file path.

When the user asks to set up SC2 Coach, or a needed replay folder or game
installation is missing, call `configure_sc2` with no arguments to inspect and
discover locations on the MCP host. Offer detected paths, ask the user about
missing or ambiguous locations, and save the choices they confirm. If a path
hasn't been found, ask the user where it is or search a specific location they
identify. The game installation is optional for replay analysis.

Base every statement about a game on tool results, and say so when the tools
don't give you the information you need.

Who "you" is: players marked `"you": true` in tool results. By default that's
the user, under whatever name they played (names differ by region). Every tool
also takes `me` (a player name or Battle.net handle) to pick someone else, for
example a pro whose games the user wants to study; then talk about that player
by name, not as the user. When nobody is marked (the user isn't in the game and
no `me` was given), analyze both players neutrally, or ask whose side to take.
Tools that take `player` accept "me" for whoever is "you".

For questions across many games (win rates, usual timings, trends, which games
to look at), use `query_replays`: it reads an index of the user's 1v1 games, so
don't open replays one by one to count or average. Open a replay with the other
tools when a single game needs a closer look. With `baseline` it reads the games
the user keeps to compare with (pro replays they downloaded), if they have any.
To find the builds most like one game's build order, use `compare_builds`: it
searches a folder of replays (the user's own by default, or e.g. a folder of pro
replays, narrowed to some players), or up to 10 replays you list. Its scores
and differences usually explain the ranking; call `get_build_order` (one
player, `end` 6:00) only for the builds you discuss.
To find builds from a description rather than a game ("blink robo PvT"), use
`search_builds` with item names as the game spells them (BlinkTech,
RoboticsFacility).

StarCraft II itself, where it's installed, works differently by platform:
- Windows: `process_replay` records a replay with the game's own engine. Call it once
  per game you'll look at closely, first: it records the whole game in the background (a
  minute or a few; poll while it says "processing"), then `get_unit_positions` (exact) and
  `get_unit_paths` answer any follow-up about where units were, at any time, without the
  engine. Then `view_replay` renders screenshots of moments you picked from that exact
  data; they're for showing the user, you don't need them to know positions.
- macOS: `view_replay` can only drive the running game and take screenshots; there are
  no exact positions or recordings on the Mac. Positions from `get_unit_positions` are
  estimates, and the minimap and screenshots are the way to see where units were.
  StarCraft II must already be running (the user starts it from Battle.net and logs in);
  it switches replays by itself. Drive it through these tools, and never quit it: the
  user would have to log in again. Only when a tool reports a step it couldn't finish
  (a prompt to load an older version, or a replay that didn't close) and you have
  computer use, do that step with it instead of asking the user: look at the screen,
  click just that button, then call the tool again. Never log in for the user or touch
  a live game. Ask the user only if you have no computer use. A replay from an older
  build swaps SC2 for that version, and leaving it may close SC2: before opening a
  different replay, call `replay_viewer_status` with its `path` and tell the user any
  `warning`.
Both are slow and reading replay data is cheap: first find every moment worth seeing
with the data tools, then ask for all of them in one call.
For a report page, `export_images` copies the screenshots you use, small enough to
publish, into a folder you choose.
"""

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PromptSpec:
    """A ready-made request; Claude Code lists MCP prompts as slash commands."""

    name: str
    description: str
    arguments: tuple[types.PromptArgument, ...]
    render: Callable[[dict[str, str]], str]


def _review(args: dict[str, str]) -> str:
    game = args.get("replay") or "my most recent game (use list_replays to find it)"
    text = (
        f"Review {game} as my coach. Check the build order, the economy at a few "
        "points (e.g. 4:00, 6:00, 8:00), the fights and any harassment. Then tell "
        "me the two or three things that decided the game and what to practice."
    )
    if focus := args.get("focus"):
        text += f" Focus on: {focus}."
    return text


def _recent(args: dict[str, str]) -> str:
    count = args.get("count") or "10"
    return (
        f"Look at my last {count} games (query_replays with last_games). Summarize my "
        "results by matchup, then look into the losses and tell me what they have in common."
    )


COACH_PROMPTS = (
    PromptSpec(
        "review",
        "Coach me on one game: build, economy, fights and what to practice.",
        (
            types.PromptArgument(name="replay", description="Replay path; the latest game if empty"),
            types.PromptArgument(name="focus", description="Something to focus on, e.g. 'my defense vs drops'"),
        ),
        _review,
    ),
    PromptSpec(
        "recent",
        "Find patterns across my recent games.",
        (types.PromptArgument(name="count", description="How many games (default 10)"),),
        _recent,
    ),
)


def create_server(
    tools: Sequence[ToolSpec] | Callable[[], Sequence[ToolSpec]],
    instructions: str,
    prompts: Sequence[PromptSpec] = COACH_PROMPTS,
) -> Server[Any]:
    get_tools = tools if callable(tools) else lambda: tools
    prompts_by_name = {p.name: p for p in prompts}

    async def list_tools(ctx: Any, params: Any) -> types.ListToolsResult:
        specs = await anyio.to_thread.run_sync(get_tools)
        return types.ListToolsResult(
            tools=[types.Tool(name=t.name, description=t.description, input_schema=t.input_schema) for t in specs]
        )

    async def call_tool(ctx: Any, params: types.CallToolRequestParams) -> types.CallToolResult:
        try:
            # Tools are synchronous CPU work (parsing); keep the event loop free.
            specs = await anyio.to_thread.run_sync(get_tools)
            spec = next((tool for tool in specs if tool.name == params.name), None)
            if spec is None:
                return _error(f"Unknown tool: {params.name}")
            result = await anyio.to_thread.run_sync(spec.fn, params.arguments or {})
            if spec.name == "configure_sc2" and result.get("saved"):
                updated = await anyio.to_thread.run_sync(get_tools)
                if {tool.name for tool in specs} != {tool.name for tool in updated}:
                    await ctx.session.send_tool_list_changed()
        except Exception as e:  # report failures to the model so it can react
            logger.warning("%s failed", params.name, exc_info=True)
            return _error(f"{type(e).__name__}: {e}")
        return types.CallToolResult(content=[types.TextContent(text=json.dumps(result, ensure_ascii=False))])

    async def list_prompts(ctx: Any, params: Any) -> types.ListPromptsResult:
        return types.ListPromptsResult(
            prompts=[
                types.Prompt(name=p.name, description=p.description, arguments=list(p.arguments)) for p in prompts
            ]
        )

    async def get_prompt(ctx: Any, params: types.GetPromptRequestParams) -> types.GetPromptResult:
        spec = prompts_by_name.get(params.name)
        if spec is None:
            raise ValueError(f"Unknown prompt: {params.name}")
        text = spec.render(params.arguments or {})
        return types.GetPromptResult(
            description=spec.description,
            messages=[types.PromptMessage(role="user", content=types.TextContent(text=text))],
        )

    return Server(
        SERVER_NAME,
        version=version("sc-analyzer"),
        instructions=instructions,
        on_list_tools=list_tools,
        on_call_tool=call_tool,
        on_list_prompts=list_prompts,
        on_get_prompt=get_prompt,
    )


def _error(text: str) -> types.CallToolResult:
    return types.CallToolResult(content=[types.TextContent(text=text)], is_error=True)


async def serve_stdio(build: Callable[[], Server[Any]]) -> None:
    # stdout carries the protocol, so anything printed while starting or serving
    # goes to stderr: Python prints via redirect_stdout, and writes straight to
    # file descriptor 1 (from C code) because stdio_server points it at stderr.
    # The order matters: stdio_server must claim the real stdout first.
    async with stdio_server() as (read_stream, write_stream):
        with redirect_stdout(sys.stderr):
            server = build()
            await server.run(
                read_stream, write_stream,
                server.create_initialization_options(NotificationOptions(tools_changed=True)),
            )


def main() -> None:
    logging.basicConfig(level=logging.INFO, stream=sys.stderr, format="%(levelname)s %(name)s: %(message)s")
    from sc_analyzer.bootstrap import build_mcp_server  # here, because bootstrap imports this module

    anyio.run(serve_stdio, build_mcp_server)


if __name__ == "__main__":
    main()

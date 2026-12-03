"""Tool definitions that the MCP server exposes to its clients."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

JsonDict = dict[str, Any]


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_schema: JsonDict  # JSON Schema for the arguments object
    fn: Callable[[JsonDict], JsonDict]  # takes the arguments, returns a JSON-able result

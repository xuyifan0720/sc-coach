"""Read basic information from a .SC2Replay file."""

from __future__ import annotations

import html
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

import mpyq

from sc_analyzer.replay.gametime import LOOPS_PER_SECOND
from sc_analyzer.replay.protocol import get_protocol, latest_build, load_protocol, resolve_build

RESULTS = {0: "Undecided", 1: "Win", 2: "Loss", 3: "Tie"}
_HUMAN = 2  # m_control of a person; 3 is a computer player


class InvalidReplayError(ValueError):
    """The file isn't a readable SC2 replay (corrupt, truncated or another MPQ file)."""


@dataclass(frozen=True)
class PlayerInfo:
    name: str
    race: str
    result: str
    handle: str  # Battle.net handle, e.g. "1-S2-1-1111111"
    is_human: bool = True  # False for a computer player


@dataclass(frozen=True)
class ReplayInfo:
    map_name: str
    game_version: str  # e.g. "5.0.17.98310"
    base_build: int
    protocol_build: int  # differs from base_build when we fell back to a newer protocol
    duration_seconds: float
    players: tuple[PlayerInfo, ...]


def clean_player_name(raw: bytes | str) -> str:
    """Turn a stored name like '&lt;TAG&gt;<sp/>Player' into '<TAG> Player'."""
    text = raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else raw
    return html.unescape(text.replace("<sp/>", " "))


def read_replay_info(path: str | Path) -> ReplayInfo:
    """Read map, version, length and players. Doesn't decode the event streams."""
    with open(path, "rb") as f:
        archive = _open_archive(f, path)

        # The header format is the same in every build, so any protocol can read it.
        header = load_protocol(latest_build()).decode_replay_header(_read_header(archive, path))
        version = header["m_version"]
        base_build = version["m_baseBuild"]

        protocol = get_protocol(base_build)
        details = protocol.decode_replay_details(_read_section(archive, "replay.details", path))

    players = tuple(
        PlayerInfo(
            name=clean_player_name(p["m_name"]),
            race=p["m_race"].decode("utf-8", errors="replace"),
            result=RESULTS.get(p["m_result"], f"Unknown({p['m_result']})"),
            handle=_handle(p["m_toon"]),
            is_human=p["m_control"] == _HUMAN,
        )
        for p in details["m_playerList"]
    )
    return ReplayInfo(
        map_name=details["m_title"].decode("utf-8", errors="replace"),
        game_version=f"{version['m_major']}.{version['m_minor']}.{version['m_revision']}.{version['m_build']}",
        base_build=base_build,
        protocol_build=resolve_build(base_build),
        duration_seconds=round(header["m_elapsedGameLoops"] / LOOPS_PER_SECOND, 1),
        players=players,
    )


def _open_archive(f: BinaryIO, path: str | Path) -> mpyq.MPQArchive:
    try:
        return mpyq.MPQArchive(f)
    except (ValueError, AttributeError, struct.error) as e:
        # mpyq raises ValueError for a non-MPQ file and AttributeError for a broken one.
        raise InvalidReplayError(f"{path}: not a readable replay archive ({e})") from e


def _read_header(archive: mpyq.MPQArchive, path: str | Path) -> bytes:
    """The replay header stored in the MPQ user-data block."""
    user_data = archive.header.get("user_data_header")
    if not user_data or not isinstance(user_data.get("content"), bytes):
        raise InvalidReplayError(f"{path}: no replay header (not an SC2 replay?)")
    return user_data["content"]


def _read_section(archive: mpyq.MPQArchive, name: str, path: str | Path) -> bytes:
    """Read one file from the replay archive. mpyq returns None when it's missing."""
    data = archive.read_file(name)
    if data is None:
        raise InvalidReplayError(f"{path}: missing '{name}' (corrupt or not an SC2 replay?)")
    return data


def _handle(toon: dict) -> str:
    program = toon["m_programId"].decode("utf-8", errors="replace").strip("\x00") or "S2"
    return f"{toon['m_region']}-{program}-{toon['m_realm']}-{toon['m_id']}"

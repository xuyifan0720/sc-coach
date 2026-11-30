import pytest

from sc_analyzer.replay import read_replay_info
from sc_analyzer.replay.parser import InvalidReplayError, _read_header, _read_section, clean_player_name


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (b"&lt;TAG&gt;<sp/>Joueur\xc3\x89lan", "<TAG> JoueurÉlan"),
        (b"NoClanTag", "NoClanTag"),
        ("&amp;Name", "&Name"),
    ],
)
def test_clean_player_name(raw, expected):
    assert clean_player_name(raw) == expected


def test_read_replay_info_missing_file(tmp_path):
    with pytest.raises(FileNotFoundError):
        read_replay_info(tmp_path / "nope.SC2Replay")


@pytest.mark.parametrize(
    "content",
    [b"", b"not a replay" * 20, b"MPQ\x1a" + b"\x00" * 60],
    ids=["empty", "garbage", "broken-mpq"],
)
def test_read_replay_info_invalid_file(tmp_path, content):
    path = tmp_path / "bad.SC2Replay"
    path.write_bytes(content)
    with pytest.raises(InvalidReplayError):
        read_replay_info(path)


class _FakeArchive:
    """Stands in for mpyq.MPQArchive with chosen header/sections."""

    def __init__(self, header, sections):
        self.header = header
        self._sections = sections

    def read_file(self, name):
        return self._sections.get(name)


def test_read_section_missing_raises():
    with pytest.raises(InvalidReplayError, match="replay.details"):
        _read_section(_FakeArchive({}, {}), "replay.details", "x.SC2Replay")


def test_read_header_missing_raises():
    with pytest.raises(InvalidReplayError, match="no replay header"):
        _read_header(_FakeArchive({}, {}), "x.SC2Replay")

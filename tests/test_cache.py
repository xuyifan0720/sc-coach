import os
from pathlib import Path

import pytest

from sc_analyzer.replay import ParsedReplay, ReplayCache


class FakeLoader:
    """Records calls and returns a minimal ParsedReplay instead of parsing."""

    def __init__(self):
        self.calls: list[bytes] = []

    def __call__(self, data: bytes, replay_id: str, name: str) -> ParsedReplay:
        self.calls.append(data)
        return ParsedReplay(replay_id, name, "1.0", 1, 0, (), ())


def write(tmp_path, name, content):
    path = tmp_path / name
    path.write_bytes(content)
    return path


def test_second_get_reuses_parsed_replay(tmp_path):
    loader = FakeLoader()
    cache = ReplayCache(loader=loader)
    path = write(tmp_path, "a.SC2Replay", b"one")

    assert cache.get(path) is cache.get(path)
    assert len(loader.calls) == 1


def test_changed_file_is_parsed_again(tmp_path):
    loader = FakeLoader()
    cache = ReplayCache(loader=loader)
    path = write(tmp_path, "a.SC2Replay", b"v1")
    os.utime(path, (1_000, 1_000))
    cache.get(path)
    path.write_bytes(b"v2")  # same size
    os.utime(path, (2_000, 2_000))
    cache.get(path)

    assert loader.calls == [b"v1", b"v2"]
    assert len(cache) == 1  # the old version was dropped


def test_known_path_is_not_read_again(tmp_path, monkeypatch):
    cache = ReplayCache(loader=FakeLoader())
    path = write(tmp_path, "a.SC2Replay", b"one")
    reads = []
    real_read = Path.read_bytes
    monkeypatch.setattr(Path, "read_bytes", lambda self: reads.append(self) or real_read(self))

    first = cache.get(path)
    assert cache.get(path) is first
    assert cache.get(str(path)) is first
    assert len(reads) == 1


def test_least_recently_used_is_evicted(tmp_path):
    loader = FakeLoader()
    cache = ReplayCache(max_entries=2, loader=loader)
    a, b, c = (write(tmp_path, f"{n}.SC2Replay", n.encode()) for n in "abc")
    cache.get(a)
    cache.get(b)
    cache.get(a)  # a is now more recent than b
    cache.get(c)  # evicts b

    assert len(cache) == 2
    cache.get(a)
    assert len(loader.calls) == 3  # a was still cached
    cache.get(b)
    assert len(loader.calls) == 4  # b had to be parsed again


def test_missing_file(tmp_path):
    with pytest.raises(FileNotFoundError):
        ReplayCache(loader=FakeLoader()).get(tmp_path / "nope.SC2Replay")


def test_max_entries_must_be_positive():
    with pytest.raises(ValueError):
        ReplayCache(max_entries=0)

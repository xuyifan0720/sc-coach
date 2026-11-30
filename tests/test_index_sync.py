import logging
import os
import threading
from datetime import UTC, datetime

import pytest

from sc_analyzer.index import Indexer, IndexStatus, ReplayIndex, SyncReport
from sc_analyzer.index.sync import _file_lock
from sc_analyzer.replay import InvalidReplayError, ParsedReplay, ReplayPlayer
from sc_analyzer.replay.gametime import seconds_to_loop

ME = "1-S2-1-1111111"


class FakeLoader:
    """Returns a small game instead of parsing. The file's first word picks what it is."""

    def __init__(self):
        self.names: list[str] = []
        self.gate: threading.Event | None = None  # when set up, every parse waits for it

    def __call__(self, data: bytes, replay_id: str, name: str) -> ParsedReplay:
        self.names.append(name)
        if self.gate is not None:
            self.gate.wait(10)
        kind = data.decode().split()[0]
        if kind == "garbage":
            raise InvalidReplayError(f"{name}: not a readable SC2 replay")
        if kind == "crash":
            raise RuntimeError("parser bug")
        players = (
            ReplayPlayer(1, "Me", "", "Protoss", "Win", ME, mmr=4600),
            ReplayPlayer(2, "Them", "", "Zerg", "Loss", "1-S2-1-2222222"),
        )
        return ParsedReplay(
            replay_id, "Blackrock LE", "5.0.17.98310", 98310, seconds_to_loop(300), players, (),
            played_at=datetime(2026, 11, 1, 20, 30, tzinfo=UTC),
            game_type="3v3" if kind == "coop" else "1v1",
            category="Ladder",
        )


@pytest.fixture
def folder(tmp_path):
    folder = tmp_path / "Replays"
    folder.mkdir()
    return folder


@pytest.fixture
def loader():
    return FakeLoader()


@pytest.fixture
def indexer(tmp_path, folder, loader):
    return Indexer(ReplayIndex(tmp_path / "index.sqlite"), [folder], loader)


def write(folder, name: str, content: str, mtime: int = 1_000):
    path = folder / f"{name}.SC2Replay"
    path.write_text(content)
    os.utime(path, (mtime, mtime))
    return path


def skipped(indexer) -> dict[str, str]:
    rows = indexer.index.query("SELECT path, reason FROM skipped_files")
    return {os.path.basename(r["path"]).removesuffix(".SC2Replay"): r["reason"] for r in rows}


def test_first_pass_indexes_games_and_records_the_rest(indexer, folder):
    write(folder, "a", "game a")
    write(folder, "b", "game b")
    write(folder, "mission", "coop")
    write(folder, "broken", "garbage")
    (folder / "notes.txt").write_text("not a replay file")

    assert indexer.sync() == SyncReport(added=2, skipped=2)
    assert indexer.index.game_count() == 2
    assert skipped(indexer) == {"mission": "not a 1v1 game (3v3)", "broken": "not a readable replay"}


def test_second_pass_parses_nothing(indexer, folder, loader):
    write(folder, "a", "game a")
    write(folder, "mission", "coop")
    indexer.sync()
    loader.names.clear()

    assert indexer.sync() == SyncReport()
    assert loader.names == []


def test_only_a_new_file_is_parsed(indexer, folder, loader):
    write(folder, "a", "game a")
    indexer.sync()
    loader.names.clear()
    write(folder, "b", "game b")

    assert indexer.sync() == SyncReport(added=1)
    assert loader.names == ["b.SC2Replay"]


def test_changed_file_is_parsed_again(indexer, folder):
    write(folder, "a", "coop")
    indexer.sync()
    write(folder, "a", "game", mtime=2_000)  # same size, newer

    assert indexer.sync() == SyncReport(added=1)
    assert indexer.index.game_count() == 1
    assert skipped(indexer) == {}


def test_deleted_file_takes_its_game_along(indexer, folder):
    path = write(folder, "a", "game a")
    write(folder, "b", "game b")
    indexer.sync()
    path.unlink()

    assert indexer.sync() == SyncReport(removed=1)
    assert [os.path.basename(r["path"]) for r in indexer.index.query("SELECT path FROM games")] == ["b.SC2Replay"]


def test_copy_of_a_replay_is_counted_once(indexer, folder):
    write(folder, "a", "game a", mtime=2_000)
    write(folder, "a (2)", "game a", mtime=1_000)

    assert indexer.sync() == SyncReport(added=1, skipped=1)
    assert skipped(indexer) == {"a (2)": f"copy of {folder / 'a.SC2Replay'}"}


def test_newest_files_first(indexer, folder, loader):
    write(folder, "old", "game old", mtime=1_000)
    write(folder, "new", "game new", mtime=3_000)
    write(folder, "mid", "game mid", mtime=2_000)
    indexer.sync()

    assert loader.names == ["new.SC2Replay", "mid.SC2Replay", "old.SC2Replay"]


def test_file_that_breaks_the_parser_does_not_stop_the_pass(indexer, folder, caplog):
    write(folder, "odd", "crash", mtime=2_000)
    write(folder, "a", "game a", mtime=1_000)

    with caplog.at_level(logging.WARNING):
        assert indexer.sync() == SyncReport(added=1, skipped=1)
    assert skipped(indexer) == {"odd": "couldn't be indexed (RuntimeError: parser bug)"}
    assert "odd.SC2Replay" in caplog.text


def test_unreadable_file_is_left_for_the_next_pass(indexer, folder):
    path = write(folder, "a", "game a")
    path.chmod(0)
    if os.access(path, os.R_OK):
        pytest.skip("this user can read any file")

    assert indexer.sync() == SyncReport()
    assert indexer.status() == IndexStatus(games=0, skipped=0, pending=1, indexing=False)
    path.chmod(0o644)
    assert indexer.sync() == SyncReport(added=1)


def test_progress_is_reported_per_file(indexer, folder):
    for name in "abc":
        write(folder, name, f"game {name}")
    seen = []
    indexer.sync(lambda done, total: seen.append((done, total)))

    assert seen == [(1, 3), (2, 3), (3, 3)]


def test_missing_folder_is_no_error(tmp_path, loader):
    indexer = Indexer(ReplayIndex(tmp_path / "index.sqlite"), [tmp_path / "nowhere"], loader)

    assert indexer.sync() == SyncReport()
    assert indexer.status() == IndexStatus(games=0, skipped=0, pending=0, indexing=False)


def test_baseline_folders_are_searched_with_subfolders_and_their_games_marked(tmp_path, folder, loader):
    pros = tmp_path / "pros"
    final = pros / "IEM" / "final"
    final.mkdir(parents=True)
    (folder / "old").mkdir()
    write(folder, "mine", "game mine")
    write(folder / "old", "moved", "game moved")  # the replay folders' subfolders aren't searched
    write(pros, "loose", "game loose")
    write(final, "map1", "game map1")
    indexer = Indexer(ReplayIndex(tmp_path / "index.sqlite"), [folder], loader, baseline_dirs=[pros, tmp_path / "nowhere"])

    assert indexer.sync() == SyncReport(added=3)
    rows = indexer.index.query("SELECT path, baseline FROM games")
    assert {os.path.basename(r["path"]): r["baseline"] for r in rows} == {
        "mine.SC2Replay": 0, "loose.SC2Replay": 1, "map1.SC2Replay": 1,
    }
    assert indexer.sync() == SyncReport()  # all known now


def test_pass_does_nothing_while_another_session_indexes(indexer, folder, loader):
    pytest.importorskip("fcntl")
    write(folder, "a", "game a")

    with _file_lock(indexer.index.path.with_name("index.sqlite.lock")) as held:
        assert held
        assert indexer.sync() == SyncReport(busy=True)
        status = indexer.refresh(wait_s=10)
        assert (status.pending, status.indexing) == (1, True)
    assert loader.names == []
    assert indexer.sync() == SyncReport(added=1)  # the other session is done


# --- in the background ------------------------------------------------------------


def test_refresh_brings_in_new_games(indexer, folder):
    write(folder, "a", "game a")
    write(folder, "mission", "coop")

    assert indexer.refresh(wait_s=10) == IndexStatus(games=1, skipped=1, pending=0, indexing=False)
    write(folder, "b", "game b")
    assert indexer.refresh(wait_s=10) == IndexStatus(games=2, skipped=1, pending=0, indexing=False)


def test_refresh_does_not_wait_for_a_long_build(indexer, folder, loader):
    for name in "abc":
        write(folder, name, f"game {name}")
    loader.gate = threading.Event()

    during = indexer.refresh(wait_s=0.05)
    again = indexer.refresh()  # joins the pass that's running, starts no second one
    loader.gate.set()
    after = indexer.refresh(wait_s=10)

    assert during == again == IndexStatus(games=0, skipped=0, pending=3, indexing=True)
    assert after == IndexStatus(games=3, skipped=0, pending=0, indexing=False)
    assert len(loader.names) == 3


def test_failed_background_pass_is_reported(indexer, folder, monkeypatch, caplog):
    write(folder, "a", "game a")

    def fail(file, game, baseline):
        raise OSError("disk full")

    monkeypatch.setattr(indexer.index, "add_game", fail)
    with caplog.at_level(logging.ERROR):
        status = indexer.refresh(wait_s=10)
    assert status == IndexStatus(games=0, skipped=0, pending=1, indexing=False, error="OSError: disk full")

    monkeypatch.undo()
    assert indexer.refresh(wait_s=10) == IndexStatus(games=1, skipped=0, pending=0, indexing=False)

import pytest

from sc_analyzer.profile import PlayerProfile, handles_from_replay_dirs, load_profile


def account_dirs(tmp_path, *handles):
    accounts = tmp_path / "Accounts" / "100000001"
    dirs = []
    for h in handles:
        d = accounts / h / "Replays" / "Multiplayer"
        d.mkdir(parents=True)
        dirs.append(d)
    return dirs


def test_handles_from_replay_dirs(tmp_path):
    dirs = account_dirs(tmp_path, "2-S2-1-4444444", "1-S2-1-1111111", "not-a-handle")
    assert handles_from_replay_dirs(dirs) == ["1-S2-1-1111111", "2-S2-1-4444444"]


def test_first_run_detects_handles_and_writes_config(tmp_path):
    config = tmp_path / "config" / "config.toml"
    dirs = account_dirs(tmp_path, "1-S2-1-1111111", "98-S2-1-12345")

    profile = load_profile(dirs, config_path=config)

    assert profile == PlayerProfile(frozenset({"1-S2-1-1111111", "98-S2-1-12345"}))
    assert config.is_file()
    # The written file is what later runs read back.
    assert load_profile([], config_path=config) == profile


def test_config_wins_over_folders(tmp_path):
    config = tmp_path / "config.toml"
    config.write_text('[player]\nhandles = ["1-S2-1-1111111"]\n')
    dirs = account_dirs(tmp_path, "1-S2-1-1111111", "2-S2-1-111")  # e.g. a friend's account

    assert load_profile(dirs, config_path=config).handles == {"1-S2-1-1111111"}


def test_bad_handle_in_config(tmp_path):
    config = tmp_path / "config.toml"
    config.write_text('[player]\nhandles = ["JoueurÉlan"]\n', encoding="utf-8")
    with pytest.raises(ValueError, match="JoueurÉlan"):
        load_profile([], config_path=config)


def test_no_config_and_no_folders(tmp_path):
    config = tmp_path / "config.toml"
    assert load_profile([], config_path=config) == PlayerProfile()
    assert not config.exists()


def test_is_me():
    profile = PlayerProfile(frozenset({"1-S2-1-1111111"}))
    assert profile.is_me("1-S2-1-1111111")
    assert not profile.is_me("1-S2-1-2222222")

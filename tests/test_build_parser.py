import pytest

from sc_analyzer.analysis.build_parser import same_patches


def test_same_patches_come_from_the_config(tmp_path):
    config = tmp_path / "config.toml"
    assert same_patches(config) == []  # no config file

    config.write_text('[player]\nhandles = ["1-S2-1-1111111"]\n')
    assert same_patches(config) == []  # nothing set

    config.write_text('[patches]\nsame = [["5.0.15", "5.0.17"], ["5.0.12", "5.0.13", "5.0.15"]]\n')
    assert same_patches(config) == [["5.0.15", "5.0.17"], ["5.0.12", "5.0.13", "5.0.15"]]  # as written


@pytest.mark.parametrize("same", ['["5.0.15", "5.0.17"]', '"5.0.15"', '[["5.0.15", 5]]', '[["5.0"]]', '[["5.0.17.98310"]]'])
def test_bad_same_patches_in_config(tmp_path, same):
    config = tmp_path / "config.toml"
    config.write_text(f"[patches]\nsame = {same}\n")
    with pytest.raises(ValueError, match="list of lists of patches"):
        same_patches(config)

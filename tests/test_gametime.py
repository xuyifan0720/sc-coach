import pytest

from sc_analyzer.replay.gametime import format_clock, parse_clock, seconds_to_loop


@pytest.mark.parametrize(
    ("value", "seconds"),
    [("4:30", 270), ("0:05", 5), ("270", 270), (" 12:00 ", 720), (270, 270), (4.5, 4.5), ("90.5", 90.5)],
)
def test_parse_clock(value, seconds):
    assert parse_clock(value) == seconds


@pytest.mark.parametrize("value", ["4:75", "abc", "4:30:00", "", "-5", -5, True])
def test_parse_clock_rejects_bad_values(value):
    with pytest.raises(ValueError):
        parse_clock(value)


def test_format_clock_round_trips():
    assert format_clock(seconds_to_loop(270)) == "4:30"
    assert format_clock(0) == "0:00"
    assert format_clock(8229) == "6:07"

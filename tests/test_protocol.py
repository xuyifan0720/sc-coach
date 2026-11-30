import subprocess
import sys

import pytest

from sc_analyzer.replay import protocol


def test_available_builds_are_sorted_integers():
    builds = protocol.available_builds()
    assert len(builds) > 0
    assert all(isinstance(b, int) for b in builds)
    assert list(builds) == sorted(builds)


def test_latest_build_is_numeric_max_not_alphabetical():
    # s2protocol's own latest() sorts file names as strings, which would put
    # "protocol100000.py" before "protocol98310.py". We sort numbers.
    assert protocol.latest_build() == max(protocol.available_builds())


def test_resolve_build_exact_match():
    assert protocol.resolve_build(98310) == 98310


def test_resolve_build_unknown_falls_back_to_latest():
    unknown = protocol.latest_build() + 1
    assert protocol.resolve_build(unknown) == protocol.latest_build()


def test_fallback_warning_is_logged_once_per_build(caplog):
    unknown = protocol.latest_build() + 2
    for _ in range(3):
        protocol.resolve_build(unknown)
    assert sum("falling back" in r.message for r in caplog.records) == 1


def test_load_protocol_has_decoder_functions():
    decoder = protocol.load_protocol(98310)
    assert callable(decoder.decode_replay_header)
    assert callable(decoder.decode_replay_details)
    assert callable(decoder.decode_replay_tracker_events)


def test_load_protocol_is_cached():
    assert protocol.load_protocol(98310) is protocol.load_protocol(98310)


def test_load_protocol_rejects_missing_build():
    with pytest.raises(ValueError):
        protocol.load_protocol(1)


def test_get_protocol_works_for_unknown_build():
    assert protocol.get_protocol(protocol.latest_build() + 1) is protocol.load_protocol(protocol.latest_build())


def test_does_not_import_broken_versions_package():
    # Run in a fresh interpreter so other tests can't affect sys.modules.
    code = (
        "import sys; from sc_analyzer.replay import protocol; "
        "protocol.get_protocol(98310); "
        "assert 's2protocol.versions' not in sys.modules"
    )
    subprocess.run([sys.executable, "-c", code], check=True)

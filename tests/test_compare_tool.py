"""compare_builds and search_builds, on made-up games (and on the real replay file through the index)."""

import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import pytest

from sc_analyzer.analysis.build_parser import GameBuilds, PlayerBuild
from sc_analyzer.index import FileStamp, ReplayIndex
from sc_analyzer.profile import PlayerProfile, matches_player
from sc_analyzer.tools.compare_tool import CompareTool, IndexBuildsReader, SearchTool
from tests.index_games import add_game
from tests.test_builds import build

ME = "1-S2-1-1111111"
PACIFIC = timezone(timedelta(hours=-8))
STARGATE = ("Pylon", "Gateway", "Nexus", "CyberneticsCore", "Stargate")
TWILIGHT = ("Pylon", "Gateway", "CyberneticsCore", "TwilightCouncil", "BlinkTech")
SERRAL, CLEM, MARU = ("Serral", "2-S2-1-4444444"), ("Clem", "2-S2-1-5555555"), ("Maru", "2-S2-1-6666666")


def game(
    name: str,
    items: tuple[str, ...] = STARGATE,
    *,
    patch: str = "5.0.17",
    length: float = 600,
    result: str = "Win",
    races: tuple[str, str] = ("Protoss", "Zerg"),
    players: tuple[tuple[str, str], tuple[str, str]] = (("Me", ME), ("Them", "1-S2-1-2222222")),  # name, handle
    their_items: tuple[str, ...] = ("Pylon",),
) -> GameBuilds:
    """A 1v1 game: the first player made `items`, the second `their_items`."""
    sides = []
    for i, (who, made) in enumerate(zip(players, (items, their_items))):
        b = replace(
            build(*made, result=result if i == 0 else "Loss", patch=patch),
            replay=name, player=who[1], race=races[i], opponent_race=races[1 - i],
        )
        sides.append(PlayerBuild(who[0], "", who[1], b))
    return GameBuilds(name.ljust(64, "0"), "Blackrock LE", length, datetime(2026, 11, 1, 20, 30, tzinfo=UTC), patch, tuple(sides))


def team_game(name: str) -> GameBuilds:
    g = game(name)
    return replace(g, players=g.players + g.players[:1])


class Games:
    """Made-up games as replay files in a folder: `name` is the file `<name>.SC2Replay` in it.

    Stands in for the reader, so the files are empty.
    """

    def __init__(self, folder: Path, *games: GameBuilds, same_patches=(), replay_dirs=(), **more: GameBuilds) -> None:
        self.folder = folder
        self.games: dict[str, GameBuilds] = {}
        for name, g in {**{g.players[0].build.replay: g for g in games}, **more}.items():
            file = Path(self.path(name))
            file.parent.mkdir(parents=True, exist_ok=True)
            file.touch()
            self.games[str(file)] = g
        self.read_calls: list[tuple[list[str], bool]] = []
        profile = PlayerProfile(frozenset({ME}))

        def is_you(me, clan, name, handle):
            return matches_player(me, clan, name, handle) if me else profile.is_me(handle)

        self.tool = CompareTool(is_you, replay_dirs, same_patches=same_patches, reader=self, tz=PACIFIC)
        self.search_tool = SearchTool(self.tool)

    def path(self, name: str) -> str:
        return str(self.folder / f"{name}.SC2Replay")

    def read(self, paths, skipped_too=False):
        self.read_calls.append((list(paths), skipped_too))
        return {p: self.games.get(p, "can't be read (FileNotFoundError)") for p in paths}

    def compare(self, target: str = "target", pool: list[str] | None = None, **args):
        """`target` and `pool` by game name; without `pool` and `folder`, the folder of the games."""
        if pool is not None:
            args["pool"] = [self.path(name) for name in pool]
        if not pool and "folder" not in args:
            args["folder"] = str(self.folder)
        return self.tool.compare_builds({"target": self.path(target), **{k: v for k, v in args.items() if v is not None}})

    def search(self, *terms: str, race: str = "Protoss", opponent_race: str = "Zerg", **args):
        """Without `folder`, the folder of the games."""
        args.setdefault("folder", str(self.folder))
        return self.search_tool.search_builds({"terms": list(terms), "race": race, "opponent_race": opponent_race, **args})

    def names(self, result) -> list[str]:
        return [str(Path(m["path"]).relative_to(self.folder)).removesuffix(".SC2Replay") for m in result["matches"]]

    def left_out(self, result) -> dict[str, list[str]]:
        return {
            r["reason"]: [str(Path(p).relative_to(self.folder)).removesuffix(".SC2Replay") for p in r["paths"]]
            for r in result.get("left_out", [])
        }


def test_ranks_the_builds_in_a_folder_most_alike_first(tmp_path):
    games = Games(
        tmp_path,
        game("target"),
        game("twilight", TWILIGHT, result="Loss"),
        game("same"),
        game("extra_pylon", ("Pylon", "Gateway", "Nexus", "CyberneticsCore", "Pylon", "Stargate")),
    )

    result = games.compare()

    assert games.names(result) == ["same", "extra_pylon", "twilight"]
    assert result["target"] == {
        "path": games.path("target"), "player": "Me", "you": True, "matchup": "PvZ", "result": "Win",
        "map": "Blackrock LE", "played_at": "2026-11-01 12:30", "patch": "5.0.17", "length": "10:00",
        "tech_path": ["Gateway", "Nexus", "CyberneticsCore", "Stargate"],
        "build": ["Pylon", "Gateway", "Nexus", "CyberneticsCore", "Stargate"],
    }
    same, extra, twilight = result["matches"]
    assert (same["similarity"], same["scores"]) == (1.0, {"full_sequence": 1.0, "tech_path": 1.0, "spending": 1.0})
    assert same["differences"] == {"tech_path": {}, "full_sequence": {}}
    assert extra["differences"] == {"tech_path": {}, "full_sequence": {"only_match": {"Pylon": 1}}}
    assert (twilight["result"], twilight["tech_path"]) == ("Loss", ["Gateway", "CyberneticsCore", "TwilightCouncil", "BlinkTech"])
    assert twilight["differences"]["tech_path"] == {
        "only_target": {"Nexus": 1, "Stargate": 1}, "only_match": {"TwilightCouncil": 1, "BlinkTech": 1},
    }
    assert 1.0 > extra["similarity"] > twilight["similarity"]
    assert result["pool"] == {
        "folder": str(tmp_path), "matchup": "PvZ", "replays": 4, "builds_compared": 3,
        "median_similarity": extra["similarity"],
    }
    assert "left_out" not in result and "note" not in result  # the target is in the folder: no need to say so
    assert games.read_calls[-1][1] is False  # a folder isn't worth reading the files the index left out


def test_moved_items_are_worded_from_the_match(tmp_path):
    games = Games(tmp_path, game("target"), game("core_first", ("Pylon", "Gateway", "CyberneticsCore", "Nexus", "Stargate")))

    (match,) = games.compare()["matches"]

    assert match["differences"]["tech_path"] == {"match_made": ["CyberneticsCore 1 earlier"]}


def test_limit(tmp_path):
    games = Games(tmp_path, game("target"), game("a"), game("b", TWILIGHT), game("c"))

    result = games.compare(limit=2)

    assert games.names(result) == ["a", "c"]
    assert result["pool"]["matches_not_shown"] == 1


def test_a_folder_is_searched_with_its_subfolders_for_the_targets_matchup(tmp_path):
    games = Games(
        tmp_path / "mine",
        game("target"),
        game("other", TWILIGHT),
        game("pvt", races=("Protoss", "Terran")),
        team_game("team"),
        game("old", patch="5.0.16"),
        game("short", length=200),
        other_copy=game("other", TWILIGHT),
        **{"2026/deep": game("deep")},
    )
    Path(games.path("not_read")).touch()
    (tmp_path / "mine" / "notes.txt").touch()

    result = games.compare()

    assert games.names(result) == [str(Path("2026") / "deep"), "other"]  # one of 'other' and its copy
    assert result["pool"]["replays"] == 9 and result["pool"]["builds_compared"] == 2
    # Only what the search asked for and couldn't compare. Not the PvT game, the team game or the unreadable file.
    assert games.left_out(result) == {"another patch than the target's (5.0.17)": ["old"], "ended before 6:00": ["short"]}


def test_race_and_opponent_race_choose_the_matchup(tmp_path):
    games = Games(
        tmp_path,
        game("target"),
        game("pvz"),
        game("pvt", races=("Protoss", "Terran")),
        game("zvp", ("Pylon",), races=("Zerg", "Protoss"), their_items=TWILIGHT),
    )

    assert games.names(games.compare()) == ["pvz", "zvp"]  # the Protoss in the ZvP game played PvZ
    against_terran = games.compare(opponent_race="terran")
    assert games.names(against_terran) == ["pvt"] and against_terran["pool"]["matchup"] == "PvT"
    as_zerg = games.compare(race="Z", opponent_race="P")
    assert [(m["player"], m["matchup"]) for m in as_zerg["matches"]] == [("Them", "ZvP"), ("Me", "ZvP")]  # not the target's game
    with pytest.raises(ValueError, match="race must be Protoss, Terran or Zerg, not 'Random'"):
        games.compare(race="Random")
    with pytest.raises(ValueError, match="opponent_race must be"):
        games.compare(opponent_race="PvZ")


def test_players_narrow_the_folder_to_their_builds(tmp_path):
    games = Games(
        tmp_path,
        game("target"),
        game("mine"),
        game("serral_p", players=(SERRAL, CLEM)),
        game("clem_p", TWILIGHT, players=(CLEM, SERRAL)),
        game("maru_p", players=(MARU, SERRAL)),
        game("clem_pvt", players=(CLEM, MARU), races=("Protoss", "Terran")),
    )

    one = games.compare(players=["clem"])
    two = games.compare(players=["Maru", CLEM[1]])  # by name or handle

    assert games.names(one) == ["clem_p"] and one["matches"][0]["player"] == "Clem"
    assert one["pool"] == {
        "folder": str(tmp_path), "matchup": "PvZ", "replays": 6, "players": ["clem"], "builds_compared": 1,
        "median_similarity": one["matches"][0]["similarity"],
    }
    assert games.names(two) == ["maru_p", "clem_p"]
    assert games.names(games.compare(players=["Serral"])) == ["serral_p"]  # not the games Serral played as Zerg
    assert games.names(games.compare(players=[])) == ["maru_p", "mine", "serral_p", "clem_p"]  # everyone
    with pytest.raises(ValueError, match=re.escape(f"No replay in {tmp_path} has a player 'Reynor'")):
        games.compare(players=["Clem", "Reynor"])
    with pytest.raises(ValueError, match="players must be a list"):
        games.compare(players="Clem")


def test_without_a_folder_the_users_replay_folders_are_searched(tmp_path):
    games = Games(tmp_path, game("target"), game("a"), replay_dirs=[tmp_path], **{"sub/deeper": game("deeper")})

    result = games.tool.compare_builds({"target": games.path("target")})

    assert games.names(result) == ["a"]  # StarCraft II keeps its replays in the folder itself
    assert result["pool"]["folder"] == "the user's StarCraft II replay folders"
    nowhere = Games(tmp_path, game("target"))
    with pytest.raises(ValueError, match="No StarCraft II replay folder was found.*`folder` or `pool`"):
        nowhere.tool.compare_builds({"target": nowhere.path("target")})
    with pytest.raises(ValueError, match="Folder not found: .*missing"):
        games.compare(folder=str(tmp_path / "missing"))


def test_a_pool_lists_the_replays_and_the_other_arguments_are_ignored(tmp_path):
    games = Games(tmp_path, game("target"), game("a"), game("b", TWILIGHT), game("c"), game("pvt", races=("Protoss", "Terran")))

    result = games.compare(
        pool=["b", "a"], folder=str(tmp_path / "missing"), race="Zerg", opponent_race="Terran", players=["Nobody"],
    )

    assert games.names(result) == ["a", "b"]
    assert result["pool"] == {"replays": 2, "builds_compared": 2, "median_similarity": result["pool"]["median_similarity"]}
    assert games.read_calls[-1] == ([games.path("b"), games.path("a")], True)  # the listed files are read whatever they hold
    assert games.names(games.compare(pool=[], players=["Me"])) == ["a", "c", "b"]  # an empty pool is no pool


def test_each_listed_replay_that_is_not_compared_is_explained(tmp_path):
    games = Games(
        tmp_path,
        game("target"),
        game("ok"),
        game("pvt", races=("Protoss", "Terran")),
        game("old", patch="5.0.16"),
        game("short", length=200),
        team_game("team"),
        again=game("target"),  # the same game under another path
        ok_copy=game("ok"),
    )

    result = games.compare(pool=["ok", "target", "again", "pvt", "old", "short", "team", "gone", "ok_copy", "ok"])

    assert games.names(result) == ["ok"]
    assert result["pool"] == {"replays": 9, "builds_compared": 1, "median_similarity": 1.0}  # 'ok' was listed twice
    assert games.left_out(result) == {
        "the target itself": ["target", "again"],
        "not a PvZ game": ["pvt"],
        "another patch than the target's (5.0.17)": ["old"],
        "ended before 6:00": ["short"],
        "not a 1v1 game": ["team"],
        "can't be read (FileNotFoundError)": ["gone"],
        "a copy of another replay in the pool": ["ok_copy"],
    }
    assert all(r["replays"] == len(r["paths"]) for r in result["left_out"])


def test_a_pool_takes_ten_replays(tmp_path):
    games = Games(tmp_path, game("target"), *(game(f"g{i}") for i in range(11)))

    assert len(games.compare(pool=[f"g{i}" for i in range(10)], limit=20)["matches"]) == 10
    with pytest.raises(ValueError, match="pool has 11 replays; the most is 10. For more, search a `folder`"):
        games.compare(pool=[f"g{i}" for i in range(11)])
    with pytest.raises(ValueError, match="pool must be a list"):
        games.tool.compare_builds({"target": games.path("target"), "pool": games.path("g1")})


def test_many_left_out_replays_are_counted_not_listed(tmp_path):
    games = Games(tmp_path, game("target"), *(game(f"old{i}", patch="5.0.16") for i in range(8)))

    result = games.compare()

    (left,) = result["left_out"]
    assert (left["replays"], len(left["paths"])) == (8, 5)
    assert result["matches"] == [] and result["pool"]["builds_compared"] == 0
    assert "median_similarity" not in result["pool"]


def test_patches_the_config_joins_are_compared(tmp_path):
    made = (game("target"), game("on_15", patch="5.0.15"), game("on_16", patch="5.0.16"))

    apart = Games(tmp_path, *made)
    joined = Games(tmp_path, *made, same_patches=[["5.0.15", "5.0.17"]])

    assert apart.names(apart.compare()) == []
    result = joined.compare()
    assert joined.names(result) == ["on_15"] and result["matches"][0]["patch"] == "5.0.15"


def test_a_mirror_takes_your_build_or_both_players(tmp_path):
    mirror = dict(races=("Protoss", "Protoss"))
    games = Games(
        tmp_path,
        game("target", **mirror),
        game("mine", their_items=STARGATE, **mirror),
        game("pros", TWILIGHT, players=(CLEM, MARU), their_items=STARGATE, **mirror),
    )

    result = games.compare()

    assert [(m["player"], m["similarity"] == 1.0) for m in result["matches"]] == [
        ("Me", True),  # not Them, who made the same
        ("Maru", True),
        ("Clem", False),
    ]
    assert result["pool"]["replays"] == 3 and result["pool"]["builds_compared"] == 3
    assert [m["player"] for m in games.compare(players=["Them", "Clem"])["matches"]] == ["Them", "Clem"]


def test_me_says_whose_build_to_match(tmp_path):
    games = Games(tmp_path, game("pro", TWILIGHT, players=(CLEM, SERRAL)), game("mine", TWILIGHT), game("other"))

    result = games.compare("pro", me="Clem")

    assert (result["target"]["player"], result["target"]["you"]) == ("Clem", True)
    assert games.names(result) == ["mine", "other"]
    assert result["matches"][0]["you"] is False  # 'you' is Clem in this call
    with pytest.raises(ValueError, match="Nobody is marked as you in the target replay. Pass `me`.*Clem .2-S2-1-5555555."):
        games.compare("pro")
    with pytest.raises(ValueError, match="`me` is 'Maru', but no such player is in the target replay"):
        games.compare("pro", me="Maru")


def test_a_short_target_compares_how_the_builds_start(tmp_path):
    games = Games(
        tmp_path,
        game("target", ("Pylon", "Gateway", "Nexus"), length=25),  # a step every 10 s: three by 0:25
        game("long"),
        game("shorter", length=20),
    )

    result = games.compare()

    assert games.names(result) == ["long"] and result["matches"][0]["similarity"] == 1.0  # its Stargate came after 0:25
    assert result["compared"] == "the first 0:25 of each build" and "ended at 0:25" in result["note"]
    assert games.left_out(result) == {"ended before 0:25": ["shorter"]}


@pytest.mark.parametrize(
    ("args", "message"),
    [
        ({"target": None}, "target must be"),
        ({"target": ["target"]}, "target must be"),
        ({"limit": 0}, "limit must be 1-20"),
        ({"window": "8:00"}, "Unknown argument 'window'; the arguments are target, folder, race, opponent_race, players, limit, pool, me"),
    ],
)
def test_bad_arguments(tmp_path, args, message):
    games = Games(tmp_path, game("target"), game("a"))
    with pytest.raises(ValueError, match=message):
        games.tool.compare_builds({"target": games.path("target"), "folder": str(tmp_path)} | args)


def test_a_target_that_cannot_be_used_is_an_error(tmp_path):
    games = Games(tmp_path, game("a"), team_game("team"))

    with pytest.raises(ValueError, match="Can't use .*nowhere.SC2Replay as the target: it can't be read .FileNotFoundError."):
        games.compare("nowhere")
    with pytest.raises(ValueError, match="1v1 games; the target has 3 players"):
        games.compare("team")
    assert games.read_calls[0] == ([games.path("nowhere")], True)  # the target's file is read whatever it holds


# --- where the builds come from ---


class Files:
    """Stands in for the file reader: says which files it was asked to read."""

    def __init__(self) -> None:
        self.asked: list[str] = []

    def read(self, paths, skipped_too=False):
        self.asked += paths
        return {p: f"read from {p}" for p in paths}


def test_index_reader_reads_only_the_files_the_index_does_not_have(tmp_path):
    index = ReplayIndex(tmp_path / "index.sqlite")
    indexed = add_game(index, "a", "2026-11-01 20:30")
    index.skip_file(FileStamp("/replays/coop.SC2Replay", 1, 1), "not a 1v1 game (3v3)")
    files = Files()
    reader = IndexBuildsReader(index, files)
    paths = ["/replays/new.SC2Replay", indexed, "/replays/coop.SC2Replay"]

    games = reader.read(paths)

    assert list(games) == paths and files.asked == ["/replays/new.SC2Replay"]
    assert games[indexed].players[0].name == "Me"
    assert games["/replays/coop.SC2Replay"] == "not a 1v1 game (3v3)"
    assert games["/replays/new.SC2Replay"] == "read from /replays/new.SC2Replay"
    thorough = reader.read(paths, skipped_too=True)
    assert thorough["/replays/coop.SC2Replay"] == "read from /replays/coop.SC2Replay"
    assert thorough[indexed].players[0].name == "Me"  # still from the index


def test_index_reader_falls_back_to_the_files_when_the_index_cannot_be_read(tmp_path):
    index = ReplayIndex(tmp_path / "index.sqlite")
    indexed = add_game(index, "a", "2026-11-01 20:30")
    (tmp_path / "index.sqlite").write_bytes(b"not a database any more")
    files = Files()

    assert IndexBuildsReader(index, files).read([indexed]) == {indexed: f"read from {indexed}"}


def test_search_ranks_the_builds_that_have_the_terms(tmp_path):
    games = Games(
        tmp_path,
        game("stargate"),
        game("twilight", TWILIGHT, result="Loss"),
        game("late_twilight", ("Pylon", "Gateway", "CyberneticsCore", "Nexus", "Forge", "TwilightCouncil")),
        game("pvt", TWILIGHT, races=("Protoss", "Terran")),
    )

    result = games.search("TwilightCouncil", "BlinkTech")

    assert games.names(result) == ["twilight", "late_twilight"]
    twilight, late = result["matches"]
    assert twilight == {
        "path": games.path("twilight"), "player": "Me", "you": True, "matchup": "PvZ", "result": "Loss",
        "map": "Blackrock LE", "played_at": "2026-11-01 12:30", "patch": "5.0.17", "length": "10:00",
        "score": 1.0, "made": {"TwilightCouncil": "0:30", "BlinkTech": "0:40"},
        "tech_path": ["Gateway", "CyberneticsCore", "TwilightCouncil", "BlinkTech"],
    }
    assert late["made"] == {"TwilightCouncil": "0:50", "BlinkTech": None} and late["score"] < 1
    assert result["terms"] == [{"term": "TwilightCouncil", "builds_with": 2}, {"term": "BlinkTech", "builds_with": 1}]
    assert result["searched"] == "the first 1:00 of each build"  # fitted: TwilightCouncil by 0:50
    assert result["pool"] == {
        "folder": str(tmp_path), "matchup": "PvZ", "replays": 4, "builds_searched": 3, "builds_with_a_term": 2,
    }
    assert "not_in_any_build" not in result and "left_out" not in result


def test_search_names_items_as_the_game_does_and_says_what_no_build_has(tmp_path):
    games = Games(tmp_path, game("stargate"), game("twilight", TWILIGHT))

    result = games.search("twilight council", "Gateway 2", "Carrier")

    assert [t["term"] for t in result["terms"]] == ["TwilightCouncil", "Gateway 2", "Carrier"]
    assert result["not_in_any_build"] == ["Gateway 2", "Carrier"]
    assert result["items_in_these_builds"] == [
        "BlinkTech", "CyberneticsCore", "Gateway", "Nexus", "Pylon", "Stargate", "TwilightCouncil",
    ]
    assert games.names(result) == ["twilight"]


def test_search_filters_and_limit(tmp_path):
    games = Games(
        tmp_path,
        game("mine", TWILIGHT),
        game("serral", TWILIGHT, players=(SERRAL, ("Them", "1-S2-1-2222222"))),
        game("clem", TWILIGHT, players=(CLEM, ("Them", "1-S2-1-2222222"))),
        game("short", TWILIGHT, length=100),
    )

    assert games.names(games.search("BlinkTech", players=["Serral", "Clem"])) == ["clem", "serral"]  # equal: by path
    limited = games.search("BlinkTech", limit=1)
    assert len(limited["matches"]) == 1 and limited["pool"]["matches_not_shown"] == 3  # a short game still counts
    assert games.search("BlinkTech", until="0:35")["matches"] == []
    assert games.search("BlinkTech", race="Terran")["matches"] == []
    with pytest.raises(ValueError, match="race and opponent_race"):
        games.search_tool.search_builds({"terms": ["BlinkTech"], "folder": str(tmp_path)})
    with pytest.raises(ValueError, match="Unknown argument 'target'"):
        games.search("BlinkTech", target=games.path("mine"))
    with pytest.raises(ValueError, match="terms must be"):
        games.search()


def test_palette_lists_what_the_pools_builds_made(tmp_path):
    games = Games(
        tmp_path,
        game("stargate"),
        game("two_gates", ("Pylon", "Gateway", "Gateway", "CyberneticsCore")),
        game("pvt", TWILIGHT, races=("Protoss", "Terran")),
    )
    args = {"race": "Protoss", "opponent_race": "Zerg", "folder": str(tmp_path)}

    palette = games.search_tool.palette(args)
    early = games.search_tool.palette(args | {"until": "0:15"})

    assert {i["item"]: (i["builds_with"], i["first"], i["most"]) for i in palette["items"]} == {
        "Pylon": (2, 1, 1), "Gateway": (2, 1, 2), "Nexus": (1, 1, 1), "CyberneticsCore": (2, 1, 1), "Stargate": (1, 1, 1),
    }
    assert palette["pool"] == {"folder": str(tmp_path), "matchup": "PvZ", "replays": 3, "builds": 2}
    assert [(i["item"], i["most"]) for i in early["items"]] == [("Pylon", 1), ("Gateway", 1)]  # the 2nd at 0:20
    with pytest.raises(ValueError, match="Unknown argument 'terms'"):
        games.search_tool.palette(args | {"terms": ["Gateway"]})

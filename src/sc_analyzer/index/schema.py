"""The replay index's tables.

One row per fact, at the finest grain that's useful; questions like "my third base
timing in PvZ this month" are answered by filtering and aggregating in SQL. Only
1v1 games between two human players are indexed.

Rows are written once per replay and never updated, and the whole file can be
rebuilt from the replays.
"""

from sc_analyzer.paths import CACHE_DIR

# Bump when the tables or what's extracted into them change. Each version gets
# its own file so installed clients on different versions can run side by side.
INDEX_VERSION = 5
INDEX_DB = CACHE_DIR / f"index-v{INDEX_VERSION}.sqlite"

SCHEMA = (
    """
    CREATE TABLE games (
        game_id        INTEGER PRIMARY KEY,
        replay_id      TEXT NOT NULL UNIQUE,  -- sha256 of the file: the same game is never indexed twice
        path           TEXT NOT NULL UNIQUE,  -- the replay file, for the other tools
        file_size      INTEGER NOT NULL,
        file_mtime_ns  INTEGER NOT NULL,
        played_at      TEXT NOT NULL,         -- when the game ended, UTC, 'YYYY-MM-DD HH:MM:SS'
        map            TEXT NOT NULL,
        length_seconds INTEGER NOT NULL,      -- game time
        game_version   TEXT NOT NULL,
        category       TEXT NOT NULL,         -- 'Ladder', or 'Private' for a custom game
        baseline       INTEGER NOT NULL       -- 1: from a baseline folder (games to compare the user's with,
                                              -- e.g. pros'); 0: from StarCraft II's replay folders
    ) STRICT
    """,
    "CREATE INDEX games_played_at ON games (played_at)",
    """
    CREATE TABLE game_players (
        game_id INTEGER NOT NULL REFERENCES games ON DELETE CASCADE,
        pid     INTEGER NOT NULL,  -- player id in the replay, 1 or 2
        name    TEXT NOT NULL,     -- as they were called in this game; `handle` is who they are
        clan    TEXT NOT NULL,
        handle  TEXT NOT NULL,     -- Battle.net handle, e.g. '1-S2-1-1111111'
        race    TEXT NOT NULL,     -- 'Protoss', 'Terran' or 'Zerg'
        result  TEXT NOT NULL,     -- 'Win', 'Loss', 'Tie' or 'Undecided'
        mmr     INTEGER,           -- going into the game; NULL when the replay has none
        PRIMARY KEY (game_id, pid)
    ) STRICT, WITHOUT ROWID
    """,
    "CREATE INDEX game_players_handle ON game_players (handle)",
    """
    CREATE TABLE timings (
        game_id INTEGER NOT NULL REFERENCES games ON DELETE CASCADE,
        pid     INTEGER NOT NULL,
        what    TEXT NOT NULL,     -- a milestone, e.g. 'base_2', 'first_gas', 'Stargate', 'Oracle' (see extract.py)
        seconds INTEGER NOT NULL,  -- game time it happened
        PRIMARY KEY (game_id, pid, what)
    ) STRICT, WITHOUT ROWID
    """,
    "CREATE INDEX timings_what ON timings (what)",
    """
    CREATE TABLE minute_stats (
        game_id          INTEGER NOT NULL REFERENCES games ON DELETE CASCADE,
        pid              INTEGER NOT NULL,
        minute           INTEGER NOT NULL,  -- the stats at this game minute: 1 is 1:00
        workers          INTEGER NOT NULL,
        supply_used      REAL NOT NULL,
        supply_cap       INTEGER NOT NULL,
        army_value       INTEGER NOT NULL,  -- minerals + gas of the current army
        minerals         INTEGER NOT NULL,  -- unspent
        vespene          INTEGER NOT NULL,
        mineral_income   INTEGER NOT NULL,  -- per minute
        vespene_income   INTEGER NOT NULL,
        resources_lost   INTEGER NOT NULL,  -- minerals + gas lost so far
        resources_killed INTEGER NOT NULL,
        PRIMARY KEY (game_id, pid, minute)
    ) STRICT, WITHOUT ROWID
    """,
    """
    CREATE TABLE units_made (
        game_id INTEGER NOT NULL REFERENCES games ON DELETE CASCADE,
        pid     INTEGER NOT NULL,
        minute  INTEGER NOT NULL,  -- the game minute they finished in: 6 is 5:00 to 5:59, so `minute <= 6` is "by 6:00"
        unit    TEXT NOT NULL,     -- unit type, workers included, e.g. 'Stalker', 'Probe'
        count   INTEGER NOT NULL,
        PRIMARY KEY (game_id, pid, minute, unit)
    ) STRICT, WITHOUT ROWID
    """,
    "CREATE INDEX units_made_unit ON units_made (unit)",
    # A fight belongs to both players; what each lost in it is in fight_sides.
    """
    CREATE TABLE fights (
        game_id       INTEGER NOT NULL REFERENCES games ON DELETE CASCADE,
        fight         INTEGER NOT NULL,  -- 1, 2, ... in time order within the game
        start_seconds INTEGER NOT NULL,
        end_seconds   INTEGER NOT NULL,
        kind          TEXT NOT NULL,     -- 'army fight', 'one-sided' or 'base attack'
        PRIMARY KEY (game_id, fight)
    ) STRICT, WITHOUT ROWID
    """,
    """
    CREATE TABLE fight_sides (
        game_id              INTEGER NOT NULL,
        fight                INTEGER NOT NULL,
        pid                  INTEGER NOT NULL,
        army_value_lost      INTEGER NOT NULL,  -- minerals + gas
        structure_value_lost INTEGER NOT NULL,
        army_value_before    INTEGER,           -- from the game's stats around the fight; NULL when there are none
        army_value_after     INTEGER,
        PRIMARY KEY (game_id, fight, pid),
        FOREIGN KEY (game_id, fight) REFERENCES fights ON DELETE CASCADE
    ) STRICT, WITHOUT ROWID
    """,
    # Workers killed near the victim's bases. Not linked to fights: workers that die in a
    # big fight at a base are in both, related only by the time within the game.
    """
    CREATE TABLE harassment (
        game_id        INTEGER NOT NULL REFERENCES games ON DELETE CASCADE,
        event          INTEGER NOT NULL,  -- 1, 2, ... in time order within the game
        pid            INTEGER NOT NULL,  -- who lost the workers; the attacker is the other player
        start_seconds  INTEGER NOT NULL,
        end_seconds    INTEGER NOT NULL,
        workers_lost   INTEGER NOT NULL,
        workers_before INTEGER,           -- from the game's stats; NULL when there are none
        workers_after  INTEGER,
        PRIMARY KEY (game_id, event)
    ) STRICT, WITHOUT ROWID
    """,
    # Each player's whole build, for comparing builds (sc_analyzer.builds) without reading the
    # replay again. Read in Python, not in SQL: for when something was built, see `timings`.
    """
    CREATE TABLE builds (
        game_id INTEGER NOT NULL REFERENCES games ON DELETE CASCADE,
        pid     INTEGER NOT NULL,
        steps   TEXT NOT NULL,  -- JSON list, in game order, of [item, kind, cost (minerals + gas), game loop
                                -- (22.4 a second), count]; workers included, cancelled steps not
        PRIMARY KEY (game_id, pid)
    ) STRICT
    """,
    # Replay files that hold no game to index, so they aren't read again on every run.
    """
    CREATE TABLE skipped_files (
        path          TEXT PRIMARY KEY,
        file_size     INTEGER NOT NULL,
        file_mtime_ns INTEGER NOT NULL,
        reason        TEXT NOT NULL
    ) STRICT, WITHOUT ROWID
    """,
    # The user's Battle.net handles, refreshed from their profile: who "you" is in my_games.
    "CREATE TABLE my_handles (handle TEXT PRIMARY KEY) STRICT, WITHOUT ROWID",
    # The user's games from their side: one row per game, with the opponent alongside.
    # Join other tables with USING (game_id, pid) for the user's rows, or on
    # opponent_pid for the opponent's.
    """
    CREATE VIEW my_games AS
    SELECT g.game_id, g.path, g.played_at, g.map, g.length_seconds, g.category, g.game_version,
           substr(me.race, 1, 1) || 'v' || substr(opp.race, 1, 1) AS matchup,  -- your race first
           me.pid, me.name, me.race, me.result, me.mmr,
           opp.pid AS opponent_pid, opp.name AS opponent_name, opp.clan AS opponent_clan,
           opp.handle AS opponent_handle, opp.race AS opponent_race, opp.mmr AS opponent_mmr
    FROM games g
    JOIN game_players me ON me.game_id = g.game_id AND me.handle IN (SELECT handle FROM my_handles)
    JOIN game_players opp ON opp.game_id = g.game_id AND opp.pid != me.pid
    """,
)

"""The ladder's formats (Duel, FFA), a custom game's own start, and the formats of 2020 that old games and old
configs still name."""
import json
import logging
from types import SimpleNamespace

import pytest

from codecraft import config as C
from codecraft.config import Config
from codecraft.db import DB

RATING = {"initial": 1200, "prior_sd": 350, "version_sd": 200}
LEAGUES = {"count": 2, "settled_games": 2, "margin": 40, "min_size": 1}
ROUND1 = {"fog_of_war": False, "melee_base": True, "ranged_base": True, "turret": True}


def test_the_formats_and_the_options_of_a_game():
    assert C.SEATS == {"Duel": 2, "FFA": 4}
    ladder = dict(C.GAME_OPTIONS)
    assert ladder == {"fog_of_war": True, "melee_base": False, "ranged_base": False, "turret": False}
    for same in (None, {}, ladder, json.dumps(ladder), "", {"fog_of_war": True}):
        assert C.game_options(same) is None, same                  # the ladder's game has no options to store
    assert C.game_options({"turret": True}) == {**ladder, "turret": True}
    assert C.game_options('{"fog_of_war": false}') == {**ladder, "fog_of_war": False}
    for bad in ({"walls": True}, {"turret": 1}, {"fog_of_war": "no"}, [True]):
        with pytest.raises(ValueError):
            C.game_options(bad)
    assert C.resolve_format("Duel") == ("Duel", None) and C.resolve_format(" FFA ", {"turret": True})[1]["turret"]
    assert C.resolve_format("Finals") == ("Duel", None) and C.resolve_format("Round2", ladder) == ("FFA", None)
    assert C.resolve_format("Round1") == ("FFA", ROUND1)
    for bad in (("Round1", {"turret": True}), ("Round9", None), ("", None), ("duel", None)):
        with pytest.raises(ValueError):
            C.resolve_format(*bad)
    assert C.options_text(None) == "" and C.options_text(ROUND1) == "no fog of war, melee base, ranged base, turret"
    assert C.format_label("Duel") == "1v1" and C.format_label("FFA", {"ranged_base": True}) == "4 players · ranged base"
    assert C.format_label("Round1") == "Round 1" and C.format_label("Finals") == "Finals"
    assert C.stored_options("Round1", None) == ROUND1 and C.stored_options("Finals", None) == ladder
    assert C.stored_options("FFA", json.dumps({**ladder, "turret": True})) == {**ladder, "turret": True}
    assert C.game_names("Duel") == ["Duel", "Finals"] and C.game_names("FFA") == ["FFA", "Round2"]
    points = {"Duel": [2, 0], "FFA": [8, 4, 2, 1]}
    assert [C.points_table(points, f) for f in ("Duel", "Finals", "FFA", "Round1", "Round2")] == \
        [[2, 0], [2, 0], [8, 4, 2, 1], [8, 4, 2, 1], [8, 4, 2, 1]]


def test_a_config_of_before_names_the_formats_of_2020(tmp_path, caplog):
    assert Config.load(tmp_path)["formats"] == {"Duel": 1, "FFA": 1}
    assert Config.load(tmp_path)["points"] == {"Duel": [2, 0], "FFA": [8, 4, 2, 1]}
    (tmp_path / "config.yaml").write_text("formats: {Round1: 1, Round2: 3, Finals: 2}\n"
                                          "points: {Round1: [9, 4, 2, 1], Round2: [9, 5, 2, 1], Finals: [3, 0]}\n")
    with caplog.at_level(logging.WARNING, logger="codecraft.config"):
        cfg = Config.load(tmp_path)
    assert cfg["formats"] == {"Duel": 2, "FFA": 3} and cfg["points"] == {"Duel": [3, 0], "FFA": [9, 5, 2, 1]}
    assert "Round1 is no longer a format of the ladder" in caplog.text
    (tmp_path / "config.yaml").write_text("formats: {Finals: 5, Duel: 0}\n")       # today's name has the say
    assert Config.load(tmp_path)["formats"] == {"Duel": 0, "FFA": 1}


def strategy(name, builtin=None):
    return SimpleNamespace(name=name, title=name, language="python" if not builtin else None, gpu=False,
                           builtin=builtin, enabled=True)


def play(db, fmt, seats, **game):
    """One game: seats are (strategy, score)."""
    gid = db.create_game(fmt, 1, **game)
    return gid, db.finish_game(gid, "finished", None, 1.0, 1, [
        dict(slot=i, strategy=n, image=f"img/{n}", score=sc, crashed=n == "c" and sc == 0, comment=None, cpu_sec=None)
        for i, (n, sc) in enumerate(seats)], RATING, [8, 4, 2, 1] if len(seats) > 2 else [2, 0], leagues_cfg=LEAGUES)


def ladder_db(tmp_path) -> DB:
    db = DB(tmp_path / "t.db")
    for n in "abcd":
        db.upsert_strategy(strategy(n), 1200)
        db.set_image(n, f"img/{n}", n)
    return db


def test_a_game_with_a_start_of_its_own_is_stored_and_never_rated(tmp_path):
    db = ladder_db(tmp_path)
    gid, rows = play(db, "Duel", [("a", 5), ("b", 1)], options={"turret": True})        # asked for as rated
    game = db.game(gid)[0]
    assert json.loads(game["options"]) == {**C.GAME_OPTIONS, "turret": True} and game["rated"] == 0
    assert rows[0]["rating_after"] is None and db.strategy("a")["games"] == 0 and db.strategy("a")["rating"] == 1200
    assert db.q("SELECT * FROM build_ratings WHERE games > 0") == []
    gid, rows = play(db, "Duel", [("a", 5), ("b", 1)], options=dict(C.GAME_OPTIONS))    # the ladder's game, spelled out
    assert db.game(gid)[0]["options"] is None and db.game(gid)[0]["rated"] == 1 and rows[0]["rating_after"] > 1200
    queued = db.queue_game("FFA", 3, None, [{"slot": 0, "strategy": "a"}], options={"fog_of_war": False})
    assert json.loads(db.next_queued_game()["options"])["fog_of_war"] is False and db.game(queued)[0]["rated"] == 0
    with pytest.raises(ValueError):
        db.create_game("Duel", 1, options={"walls": True})


def test_a_database_of_before_gets_the_options_column(tmp_path):
    import sqlite3
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.executescript("CREATE TABLE games (id INTEGER PRIMARY KEY AUTOINCREMENT, format TEXT NOT NULL, seed TEXT, "
                      "status TEXT NOT NULL, error TEXT, tag TEXT, created_at TEXT, finished_at TEXT, duration_sec REAL);"
                      "INSERT INTO games(format, seed, status) VALUES ('Round1', '42', 'finished');")
    old.commit()
    old.close()
    db = DB(path)
    row = db.game(1)[0]
    assert row["format"] == "Round1" and row["options"] is None and C.stored_options(row["format"], row["options"]) == ROUND1


def test_taking_round1_out_of_the_ladder(tmp_path):
    """The Round1 games of before the change of 2026-11-29 stay in the history and count for nothing: not for a
    rating, not for the statistics, not for the placement; the games of the ladder's game count as before."""
    db = ladder_db(tmp_path)
    for scores in ((1, 2, 3, 9), (1, 2, 3, 9), (2, 1, 3, 9)) * 2:             # Round1: d wins all, a is last
        play(db, "Round1", list(zip("abcd", scores)))
    fog = [play(db, "Round2", list(zip("abcd", (9, 5, 0, 1))))[0],             # the ladder's game: a wins, c crashes
           play(db, "Finals", [("a", 7), ("d", 2)])[0], play(db, "Duel", [("a", 7), ("d", 2)])[0],
           play(db, "FFA", list(zip("abcd", (9, 5, 3, 1))))[0]]
    custom = play(db, "Round1", list(zip("abcd", (5, 5, 5, 5))), kind="custom", rated=False)[0]
    before = {r["name"]: dict(r) for r in db.strategies()}
    assert before["d"]["rating"] > before["a"]["rating"] and before["a"]["games"] == 10 and before["d"]["wins"] == 6
    assert db.unrate_format("Round1", RATING) == 6
    db.update_leagues(LEAGUES, force=True)
    after = {r["name"]: dict(r) for r in db.strategies()}
    assert after["a"]["rating"] > after["b"]["rating"] > after["d"]["rating"]          # the fog games alone
    assert [(after[n]["games"], after[n]["wins"], after[n]["build_games"]) for n in "abcd"] == \
        [(4, 4, 4), (2, 0, 2), (2, 0, 2), (4, 0, 4)]
    assert after["a"]["points"] == 8 + 2 + 2 + 8 and after["c"]["crashes"] == 1 and after["c"]["place_sum"] == 4 + 3
    assert abs(sum(r["rating"] for r in after.values()) - 4 * 1200) < 1e-6
    assert db.q("SELECT COUNT(*) AS n FROM games WHERE rated=1")[0]["n"] == 4
    seats = db.q("SELECT g.id, g.format, g.rated, p.rating_before, p.rating_after, p.place, p.points FROM games g "
                 "JOIN game_players p ON p.game_id=g.id ORDER BY g.id, p.slot")
    for s in seats:
        if s["format"] == "Round1":                                 # in the history, with its result, without a rating
            assert s["rated"] == 0 and s["rating_before"] is None and s["rating_after"] is None and s["place"]
        else:
            assert s["id"] in fog and s["rated"] == 1 and s["rating_before"] is not None
    first = [s for s in seats if s["id"] == fog[0]]
    assert [s["rating_before"] for s in first] == [1200] * 4, "the history starts with the first game that counts"
    worker = {"sandbox_games_per_build": 5, "sandbox_interval_hours": 1, "sandbox_interval_max_hours": 24}
    state = db.sandbox_state(worker, "a", "img/a")
    assert state["games"] == 4 and state["placing"] == 1 and state["formats"] == {"Duel": 2, "FFA": 2, "Round1": 6}
    assert db.unrate_format("Round1", RATING) == 0 and db.game(custom)[0]["rated"] == 0
    assert {r["name"]: r["rating"] for r in db.strategies()} == {n: after[n]["rating"] for n in after}
    assert after["a"]["league"] == 0 and after["d"]["league"] == 1                     # the lines drawn anew

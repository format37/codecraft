"""The C++ engine (sim-cpp/) against the official one and against the Python engine.

- Against the official engine: every fixture, as tests/test_engine.py checks the Python engine.
- Against the Python engine, which it copies seed for seed (the same rules, the same draws from CPython's generator,
  in the same order): from the same config and seed, with the same players, the same bytes: the replay, results.json
  and the log lines. On every fixture (puppets over TCP included) with other seeds, on generated maps, on games of
  QuickStart bots and of the sparring bot (over TCP: its games use the whole rules), and from states of stored
  official games.

`make -C sim-cpp` builds the engine; these tests are skipped when that cannot be done (no compiler)."""
from __future__ import annotations

import json
import os
import random
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from codecraft_sim import mapgen
from codecraft_sim import replay as replay_io
from codecraft_sim.model import model_json, view_json
from codecraft_sim.view import player_view
from oracle import fixture, loadfrom
from oracle.puppet import Puppet

import sparring
from conftest import ROOT, SLOW, needs_corpus, replays
from test_engine import FIXTURES, NAMES, SIM, check_fixture_run, play_all, play_fixture

CPP = ROOT / "sim-cpp" / "build" / "codecraft-sim-cpp"


def built() -> bool:
    try:
        subprocess.run(["make", "-s", "-C", str(ROOT / "sim-cpp")], capture_output=True, timeout=600)
    except (OSError, subprocess.SubprocessError):
        pass
    return CPP.exists()


def make_version() -> str:
    """The version the Makefile builds into the engine: the hash of its source, as the server tags the engine image
    (server/tests/test_builder.py checks that the two agree)."""
    return subprocess.run(["make", "-s", "--no-print-directory", "-C", str(ROOT / "sim-cpp"), "version"],
                          capture_output=True, text=True).stdout.strip()


needs_cpp = pytest.mark.skipif(not built(), reason="the C++ engine is not built (make -C sim-cpp)")
pytestmark = needs_cpp
WORKERS = os.cpu_count() or 4


@pytest.fixture(scope="module")
def cpp_runs():
    return play_all(CPP)


@pytest.mark.parametrize("name", NAMES)
def test_fixture_on_the_cpp_engine(name, cpp_runs):
    check_fixture_run(next(f for f in FIXTURES if f["name"] == name), cpp_runs[name])


def outcome(run) -> tuple:
    return (run.returncode, run.results, fixture.notable_log(run.log),
            [fixture.snapshot(m, ev) for m, ev in zip(run.states, run.events)],
            {seat: [v.current_tick for v in p.views] for seat, p in run.puppets.items()})


def test_same_games_as_python_on_the_fixtures():
    """Every fixture with other seeds than its own, both engines: the same states tick by tick, results and log."""
    seeds = range(2, 11 if SLOW else 4)
    jobs = [(fx, seed) for fx in FIXTURES for seed in seeds]

    def differs(job):
        fx, seed = job
        a, b = outcome(play_fixture(fx, SIM, seed)), outcome(play_fixture(fx, CPP, seed))
        return None if a == b else f"{fx['name']} seed {seed}"

    with ThreadPoolExecutor(WORKERS) as pool:
        bad = [d for d in pool.map(differs, jobs) if d]
    assert not bad, bad


def engine_files(engine: Path, config: dict, out: Path, args: tuple[str, ...] = ()) -> tuple:
    out.mkdir(parents=True, exist_ok=True)
    (out / "config.json").write_text(json.dumps(config))
    r = subprocess.run([str(engine), "--config", str(out / "config.json"), "--batch-mode", "--save-results",
                        str(out / "results.json"), "--save-replay", str(out / "replay.dat"), "--log-level", "info",
                        *args], capture_output=True, text=True, timeout=1800)
    res = out / "results.json"
    return (r.returncode, r.stderr, (out / "replay.dat").read_bytes(), res.read_text() if res.exists() else None)


def same_files(configs: list[dict], tmp_path: Path, args: tuple[str, ...] = ()) -> list[str]:
    def differs(k):
        a = engine_files(SIM, configs[k], tmp_path / f"py{k}", args)
        b = engine_files(CPP, configs[k], tmp_path / f"cpp{k}", args)
        return None if a == b else json.dumps(configs[k])[:200]

    with ThreadPoolExecutor(WORKERS) as pool:
        return [d for d in pool.map(differs, range(len(configs))) if d]


ROUND1 = [["BuilderBase", {"x": 5, "y": 5}], ["BuilderUnit", {"x": 4, "y": 4}], ["MeleeBase", {"x": 5, "y": 15}],
          ["MeleeUnit", {"x": 4, "y": 14}], ["RangedBase", {"x": 15, "y": 5}], ["RangedUnit", {"x": 14, "y": 4}],
          ["Turret", {"x": 15, "y": 15}]]


def custom(seed: int, entities: list, seats: int, fog: bool, ticks: int, players: str = "QuickStart",
           size: int = 80, resource: int = 0) -> dict:
    return {"seed": seed, "game": {"Create": {"Custom": {
        "map_size": size, "initial_resource": resource, "passive_income": 0, "max_pathfind_nodes": 1000,
        "fog_of_war": fog, "max_tick_count": ticks, "starting_entities": entities}}}, "players": [players] * seats}


def test_same_maps(tmp_path):
    """The presets' maps (a Custom game of 0 ticks writes just the first state), odd and small sizes too."""
    configs = [custom(seed, ents, seats, False, 0, "Empty", size) for seed in range(1, 9)
               for ents, seats in ((ROUND1, 4), (ROUND1[:2], 4), (ROUND1[:2], 2)) for size in (80, 41)]
    assert same_files(configs, tmp_path) == []


def test_same_ladder_presets_and_options(tmp_path):
    """`Duel`, `FFA` and every `Options` game, any number of seats: the C++ engine starts from the state the Python
    one makes, and plays the bytes of the game it stands for (Finals, Round2, Round1); both refuse the same configs
    in the same words."""
    def run(engine, game, seats, name, seed=6):
        out = tmp_path / name
        out.mkdir()
        (out / "config.json").write_text(json.dumps({"seed": seed, "game": {"Create": game},
                                                     "players": ["Empty"] * seats}))
        r = subprocess.run([str(engine), "--config", str(out / "config.json"), "--batch-mode", "--save-replay",
                            str(out / "replay.dat"), "--log-level", "info"], capture_output=True, text=True, timeout=600)
        return r.returncode, r.stderr, out / "replay.dat"

    def key(m):
        return (m.fog_of_war, m.map_size, m.max_tick_count, m.max_pathfind_nodes,
                sorted((p.id, p.index, p.score, p.resource) for p in m.players.values()),
                sorted((e.id, e.player_id, e.entity_type, tuple(e.position), e.health, e.active)
                       for e in m.entities.values()))

    flags = [{"fog_of_war": fog, "melee_base": a, "ranged_base": b, "turret": c}
             for fog in (True, False) for a in (False, True) for b in (False, True) for c in (False, True)]

    def differs(k):
        seats = 1 + k % 4
        code, err, replay = run(CPP, {"Options": flags[k]}, seats, f"options{k}", seed=k)
        ours = mapgen.create(mapgen.options_from_flags(flags[k]), seats, random.Random(k))
        return None if code == 0 and key(replay_io.load(replay).initial) == key(ours) else f"{flags[k]}: {err}"

    with ThreadPoolExecutor(WORKERS) as pool:
        assert [d for d in pool.map(differs, range(len(flags))) if d] == []
    everything = {"Options": {"fog_of_war": False, "melee_base": True, "ranged_base": True, "turret": True}}
    for k, (game, seats, same) in enumerate((("Duel", 2, "Finals"), ("FFA", 4, "Round2"), ({"Options": {}}, 3, "Round2"),
                                             (everything, 4, "Round1"))):
        a, b = run(CPP, game, seats, f"new{k}"), run(CPP, same, seats, f"old{k}")
        assert a[:2] == b[:2] and a[0] == 0 and a[2].read_bytes() == b[2].read_bytes(), f"{game} is {same}"
    for k, (game, seats, why) in enumerate((
            ("Duel", 4, "Duel is a game of 2 players, this config seats 4"),
            ("FFA", 2, "FFA is a game of 4 players, this config seats 2"),
            ({"Options": {"fog": True}}, 2, "unknown option `fog`"),
            ({"Options": {"turret": 1}}, 2, "the option `turret` is true or false"),
            ({"Options": []}, 2, "`Options` is an object"),
            ("Round9", 2, "unknown variant `Round9`, expected one of Duel, FFA, Round1, Round2, Finals"))):
        a, b = run(SIM, game, seats, f"py-bad{k}"), run(CPP, game, seats, f"cpp-bad{k}")
        assert a[:2] == b[:2] and a[0] == 101 and f"Could not load config: {why}" in a[1], (a[1], b[1])


def test_same_quickstart_games(tmp_path):
    """Games of QuickStart bots, with and without fog of war, two and four seats; full presets with SIM_SLOW=1. The
    bots start with the money for their house (most of these maps leave its spot free): they build, repair, mine."""
    ticks = 300 if SLOW else 80
    configs = [custom(seed, ents, seats, fog, ticks, resource=100) for seed in (1, 2)
               for ents, seats, fog in ((ROUND1, 4, False), (ROUND1[:2], 4, True), (ROUND1[:2], 2, True))]
    if SLOW:
        configs += [{"seed": seed, "game": {"Create": fmt}, "players": ["QuickStart"] * seats}
                    for seed in (1, 2, 3) for fmt, seats in (("Round1", 4), ("Round2", 4), ("Finals", 2), ("Duel", 2),
                                                             ("FFA", 4))]
    assert same_files(configs, tmp_path) == []


def test_same_games_of_the_sparring_bot():
    """Games that use the whole rules, which the minimal QuickStart's do not (no army, no fight): the sparring bot
    over TCP in every seat, with and without fog of war, two and four seats, full presets with SIM_SLOW=1. The same
    states tick by tick, results and log."""
    ticks = 300 if SLOW else 80
    games = [(seed, mapgen.options_from_json(custom(seed, ents, seats, fog, ticks)["game"]["Create"]["Custom"]), seats)
             for seed in (1, 2)
             for ents, seats, fog in ((ROUND1, 4, False), (ROUND1[:2], 4, True), (ROUND1[:2], 2, True))]
    if SLOW:
        games += [(seed, mapgen.preset(fmt), seats)
                  for seed in (1, 2, 3) for fmt, seats in (("Round1", 4), ("Round2", 4), ("Finals", 2))]

    def differs(game):
        seed, options, seats = game
        model = mapgen.create(options, seats, random.Random(seed))
        a, b = (outcome(loadfrom.run(model, [Puppet(sparring.get_action) for _ in range(seats)], seed=seed,
                                     timeout=None, engine=engine, wall_timeout=3600)) for engine in (SIM, CPP))
        return None if a == b else f"seed {seed}, {seats} seats, fog {options.fog_of_war}"

    with ThreadPoolExecutor(WORKERS) as pool:
        bad = [d for d in pool.map(differs, games) if d]
    assert not bad, bad


def test_what_a_seat_is_told_of_the_others():
    """Over TCP, from both engines and under both sets of rules, with and without fog of war: every view a seat is
    sent is the specification's of that tick's state (view.player_view, `veiled` for the arena's rules)."""
    def wrong(game):
        engine, rules, fog, seats = game
        options = mapgen.options_from_json(custom(5, ROUND1[:2], seats, fog, 60)["game"]["Create"]["Custom"])
        model = mapgen.create(options, seats, random.Random(5))
        for k, p in enumerate(model.players.values()):
            p.score, p.resource = 990 + 1500 * k, 300 + k
        run = loadfrom.run(model, [Puppet(sparring.get_action) for _ in range(seats)], seed=5, timeout=None,
                           engine=engine, args=("--rules", rules))
        states = {s.current_tick: s for s in run.states}
        pid = {p.index: p.id for p in model.players.values()}
        views = [(pid[seat], v) for seat, p in run.puppets.items() for v in p.views]
        assert len(views) == 60 * seats, game
        return [(game, me, v.current_tick, v.players) for me, v in views
                if view_json(v) != view_json(player_view(states[v.current_tick], me, veiled=rules == "codecraft"))]

    games = [(engine, rules, fog, seats) for engine in (SIM, CPP) for rules in ("codecraft", "2020")
             for fog, seats in ((True, 4), (True, 2), (False, 2))]
    with ThreadPoolExecutor(WORKERS) as pool:
        bad = [w for found in pool.map(wrong, games) for w in found]
    assert not bad, bad[:3]


def test_same_games_under_both_rules(tmp_path):
    """The arena's rules (rules.FogMemory, the default) and `--rules 2020`: the wall the 2020 rules cannot get past
    (test_fog_memory.py), from several seeds, and QuickStart games under fog of war."""
    from test_fog_memory import wall
    m, _ = wall(150)
    (tmp_path / "wall.json").write_text(json.dumps(model_json(m)))
    configs = [{"seed": seed, "game": {"LoadFrom": str(tmp_path / "wall.json")},
                "players": [{"Empty": None}, {"Empty": None}]} for seed in (1, 2, 3)]
    configs += [custom(seed, ROUND1[:2], seats, True, 300 if SLOW else 120, resource=100)
                for seed in (1, 2) for seats in (2, 4)]
    for rules in ("codecraft", "2020"):
        assert same_files(configs, tmp_path / rules, ("--rules", rules)) == [], rules
    assert subprocess.run([str(CPP), "--rules", "1999"], capture_output=True).returncode == 2


@needs_corpus
def test_same_games_from_stored_states(tmp_path):
    """States of stored official games (the orders stored with them drive every entity), some ticks on."""
    every, ticks = (7, 15) if SLOW else (40, 6)
    configs = []
    for k, path in enumerate(replays()[::every]):
        for m in replay_io.load(path).states():
            if m.current_tick in (100, 400, 800) and len({e.player_id for e in m.entities.values()} - {None}) > 1:
                m = m.copy()
                m.max_tick_count = min(m.current_tick + ticks, 1000)
                state = tmp_path / f"state{k}_{m.current_tick}.json"
                state.write_text(json.dumps(model_json(m)))
                configs.append({"seed": m.current_tick, "game": {"LoadFrom": str(state)},
                                "players": [{"Empty": None}] * len(m.players)})
    assert configs
    assert same_files(configs, tmp_path) == []


def test_command_line_and_speed(tmp_path):
    """The C++ engine answers the official command line as the Python one does, and is much faster."""
    v = subprocess.run([str(CPP), "--version"], capture_output=True, text=True)
    version = make_version()
    assert v.returncode == 0 and v.stdout == f"codecraft-sim-cpp {version}\n" and len(version) == 12
    assert subprocess.run([str(CPP), "--batch-mode"], capture_output=True).returncode == 101
    import time
    t = time.time()
    rc, _, data, results = engine_files(CPP, {"seed": 3, "game": {"Create": "Round1"}, "players": ["QuickStart"] * 4},
                                        tmp_path / "speed")
    took = time.time() - t
    assert rc == 0 and replay_io.parse(data).tick_count == 1000 and json.loads(results)["seed"] == 3
    assert took < 30, f"a QuickStart Round1 game took {took:.1f} s"

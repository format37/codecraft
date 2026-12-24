# sim-cpp: our CodeCraft 2020 engine in C++

The C++ clone of the Python engine in [`../sim`](../sim/README.md), for the ladder: the same rules, command line,
config, log lines, `results.json`, replay format and TCP protocol as the official runner `aicup2020` 1.3.0, and
**exactly the games of the Python engine**: from the same config and seed, with the same players, it writes the
same replay and results.json, byte for byte. It draws from a copy of CPython's random generator (MT19937 seeded by
`init_by_array`, `random()`, `getrandbits`, `_randbelow`, `shuffle`, `choice`), makes the same draws in the same
order, and keeps the Python engine's orders of iteration (players, entities and orders by id; the property table in
its own order). The Python engine stays the executable spec: a change of the rules is made there first, then here.
Like it, it plays the arena's rules by default (under fog of war a path search remembers the resources and
buildings its player has seen, `FogMemory` in `src/rules.cpp`, and a player is told the others' score in whole
thousands and nothing of their resource, `player_view` in `src/view.cpp`) and the official ones exactly with
`--rules 2020`.

It is also **the local runner**: without `--batch-mode`, as the official runner opens its window, it shows the game
live in the browser, with the official GUI's debug interface for your strategy (below). Its viewer is the server's
too: a game page frames `/games/<id>/viewer`, `viewer/viewer.html` with the game's data in place of the runner's
`null` (`server/codecraft/web.py`), and the page plays the game's `replay.json`, the runner's own events. One viewer
for both: a change to it shows in the runner and on the site.

```
make                                   # build/codecraft-sim-cpp (g++, C++17, the standard library only)
build/codecraft-sim-cpp --config game.json --batch-mode --save-results results.json --save-replay replay.dat
build/codecraft-sim-cpp ... --batch-mode --save-timing timing.json   # what each TCP seat's answers took, per tick
build/codecraft-sim-cpp --version            # the version of its source, as the server tags the engine image
```

It builds on Linux and macOS (g++ or clang) and on Windows: in MSYS2's UCRT64 shell `make` gives
`build/codecraft-sim-cpp.exe` (the environment says `OS=Windows_NT`), one file linked statically; a cross compiler
does the same with `make OS=Windows_NT CXX=x86_64-w64-mingw32-g++-posix` (MinGW-w64 with posix threads). Everything
that differs between the systems, sockets (Winsock on Windows) and the browser, is in `src/net.cpp`, the one file
that sees their headers. The Windows binary plays the same games byte for byte (the sim tests pass with it under Wine).

The server builds the engine image from the Dockerfile and the files it copies (Makefile, src, viewer) and tags it
with their hash: `codecraft/sim-cpp:<version>`, the version that `--version`, `make version` and the viewer's help
show. Each game page on the server names the engine it was played on, so a local runner with the same version
plays the games of the server. The server builds a new version before its next game, with no tag to bump.

## The local runner

```
make -C sim-cpp
sim-cpp/build/codecraft-sim-cpp                        # a config screen in the browser: the game, the seats, the seed
sim-cpp/build/codecraft-sim-cpp --config batch1.json   # the official runner's config file, as it is
sim-cpp/build/codecraft-sim-cpp --config batch1.json --seed 42   # its games on seed 42, whatever the file says
sim-cpp/build/codecraft-sim-cpp --replay replay.dat    # watch a replay (ours, Ctrl-S, or the official runner's)
```

The config screen offers the ladder's game: **1v1** (`{"Create": "Duel"}`) or **4 players** (`"FFA"`), fog of war
and a builder base and one builder each; **custom** is that game with a start of your own choosing, for one to four
seats: fog of war or not, and a melee base, a ranged base (each with one unit of its kind) or a turret given to
every player (`{"Create": {"Options": {"fog_of_war": false, "turret": true}}}`; a key left out is as on the ladder).
A config file may still say `"Round1"`, `"Round2"`, `"Finals"` or `{"Custom": {...}}`, as the official runner's do.

The viewer opens at http://127.0.0.1:31000/ (`--viewer-port`; `--no-browser` does not open it). A TCP seat waits
for your strategy: start it as usual (the clients connect to 127.0.0.1:31001 with the token `0000000000000000`
unless told otherwise; a config's `"host": null` listens on 127.0.0.1 and `"token": null` takes any token, as in
the official runner). The game starts when every TCP seat is connected. **↻ Restart** ends the game at any moment
and starts it again with the same config, waiting for your strategy: the connected strategies get Finish (the
official clients end as after a game; one that does not answer, at a breakpoint, has its connection cut after
1.5 s), so you change your code, run it again, and play on without restarting the runner; with **same seed** the
new game has the same map and dice. "New game…" after a game opens the config screen.

**Auto-restart** (the **auto** box beside Restart, on by default; `--auto-restart off`): the game restarts by itself
when a TCP seat's strategy disconnects in a game, and when a strategy connects again after a game. Stop your
strategy or your debugger, run it again, and the game starts again with it, with no click in the viewer; "same
seed" holds for these restarts too. A seat cut off by the server's limits does not restart the game.

**The seed.** `--seed N` (0 to 2^64-1) is the seed of every game in place of the config's, in batch mode too; with
no `--config` the config screen offers it. The **seed** box beside Restart is the seed of every restart from then
on, ↻ or auto, without restarting the runner: the same map and dice each time while it holds a number (it wins
over "same seed", which it greys out); empty, the restarts take the config's seed again (`--seed`'s), else a new
one each game. The viewer keeps the box between visits and sends it to the runner with its other controls.

Players get it without building it: `.github/workflows/runner.yml` publishes every engine version of `master` as the
image `ghcr.io/format37/codecraft-runner:<version>` (and `:latest`; the same Dockerfile as the server's engine
image, linux/amd64 and arm64) and as binaries on the GitHub release `runner-<version>` (Linux x86_64 and arm64,
macOS universal, Windows x86_64), each of which has played the same game as the others, replay for replay, before the
release goes out (`.github/runner-game.sh`); the guide is https://codecraft.day/quickstart. In the image `CODECRAFT_RUNNER_CONTAINER=1`
stands for `--bind 0.0.0.0 --no-browser`, so `docker run -p 31000:31000 -p 31001-31004:31001-31004 -v "$PWD":/game
...` is the runner with the current folder's files; `--bind ADDR` is the address the viewer and the TCP seats
without a host listen on (127.0.0.1 by default). The viewer answers only requests whose Host is `127.0.0.1`,
`localhost` or `[::1]`, on any port (`docker -p` remaps it): a page from another site, even one whose DNS now points
at 127.0.0.1, gets 403.

**Server limits.** On the server a strategy has 1 s to answer a tick and 40 s of CPU time for the game
(`tick_timeout_sec` and `cpu_time_sec` in the server's `config.yaml`), and is cut off past them. The runner holds
TCP seats to the same numbers. By default it *only warns*: it waits as long as it takes, a breakpoint included, and
marks what the server would not have allowed. Switched to *cut off* (in the viewer's panel, or `--limits server`),
it cuts a strategy off as the server would: after a tick's time with no answer, or once its answers took the game's
time in all, with the reason in the seat's comment. Either way the panel shows each TCP seat's time to answer the tick shown,
its total, and when the server would stop it at the current pace. The runner counts the time to answer (the view
sent, the answer back, debug drawings included), which is close to a one-threaded strategy's CPU time; a strategy
with several threads uses more CPU than that, and the server's core may be slower than yours. `--tick-limit` and
`--game-limit` change the numbers.

In the viewer: **P** pauses and plays, **←/→** step a tick (→ at the newest tick plays one more), **Shift** for
ten, the slider and the speed (1 to 100 ticks a second, or as fast as the strategies answer) move through the game,
the wheel zooms, a right drag or Shift+drag moves the camera, **Home** fits the map, a click shows an entity (its
position also in its owner's frame, the one its strategy sees) and its stored order; **Ctrl-S** saves the replay
so far, **Ctrl-E** the state of the tick shown as a `LoadFrom` file (both into the runner's working directory).
In a game with fog of war the viewer shows everything, or with players ticked under **Fog of war of** in the panel,
what those players are shown (together, when several): the cells their entities see are clear, each player's sight
edged in its colour, and the rest lies under a light fog, with what stands there still visible. No player is ticked when
the viewer opens; **all players** ticks or clears them all at once.

**Charts** of the game sit in the corner under the panel, a line per player, their tabs on the right: score, resource
in store, population (dashes: its limit), builders, melee units, ranged units, and, counted from the attacks of
every tick, resource mined, damage dealt to the other players and taken from them (the health it took), units killed
and lost (buildings are not counted), and the **time to answer**: what each strategy took to answer each tick, from
the view sent to its orders back (debug messages included), on a scale from 0 to the server's limit for a tick
(dashes; each seat's own limit in its colour when an admin gave a strategy another), an answer over it running above
them, as a breakpoint's does; the built-in bot and empty seats have no line. They follow the tick shown: a line and a dot on every player's line mark it, its
values stand over the chart, and what comes after it (a replay, a look back in a live game) is drawn fainter. The
pointer on the chart reads the values of the tick under it. A click on the chart, or **C**, makes it big: a strip of
its own between the map and the bar, the map still in view above it, where a click or a drag goes to that tick as the
slider does; **C** or **Esc** makes it small again, and **–** leaves only its head. The viewer counts them itself from
the ticks (`statsEvents` in `viewer/viewer.html`), so they are there for a live game, a replay file and a game page
of the server alike. The time to answer is measured by the engine instead: the runner streams it live (the
`answers` events), and in batch mode `--save-timing FILE` writes it (`{"first_tick", "limit_ms": [per seat],
"ms": [per seat: [per tick], or null for a seat that is not TCP]}`), which the server keeps beside a game's replay as
`timing.json` for its page (games played before it have none). A replay file alone does not carry it.

The debug interface is the official GUI's (how the official runner answers it was probed on its binary:
`docs/private/engine-probes/step9`):

- `GetAction` comes with `debug_available` true, so the client passes your strategy its debug interface;
- what the strategy draws while answering a tick (`Log`, `Primitives` lines and triangles, `PlacedText`; world
  positions in its own frame, or none for the screen's bottom-left corner, plus a screen offset in pixels) belongs to
  that tick: it shows whenever that tick is on screen, history included; `Clear` clears that tick's drawings;
- `debug_update` is called while the game waits for the next tick (about 14 times a second, at least once between
  ticks) with the view of the tick on screen; what it draws goes to one persistent layer shown on every tick, which
  its `Clear` empties (the starter's `debug_update` clears only that layer);
- with autoflush off, drawings wait for `Flush`, then land on the tick they were sent for;
- `get_state()` returns the canvas size, the mouse in pixels (origin bottom-left) and in world coordinates (in the
  strategy's frame), the keys held (the official names: `A`, `Num1`, `Space`, `LShift`, `LCtrl`, `Left`, `F1`...),
  the camera (looking straight down) and the player's index.

The game in this mode is the batch mode's: from the same config and seed, the same replay and results (unless the
server limits cut a seat off: the batch mode, the server's, has the config's timeouts, and the server its CPU limit).

```
src/
  rng.hpp            CPython's random.Random, exactly
  json.*             configs, LoadFrom state files, results.json (as Python's json.dumps(indent=2))
  model.*            the game state and the property table (sim/codecraft_sim/model.py); LoadFrom files both ways
  trans.*            the binary encoding of the protocol (trans.py)
  replay.*           the replay writer (replay.py) and reader (--replay)
  pathfind.*         the A* of moves and hunts (pathfind.py)
  rules.*            one turn (rules.py)
  view.*             what a seat is sent, and the way back for its orders (view.py)
  mapgen.*           the presets and our maps (mapgen.py)
  quickstart.*       the built-in bot (quickstart.py)
  players.*          the seats: TCP clients (with the debug interface), Empty, QuickStart; the log (players.py)
  debug.*            the debug messages and DebugState
  engine.*           the game loop (engine.py), the GUI mode's loop
  live.*             the viewer's HTTP server: the page, the game as server-sent events, the viewer's input
  net.*              the system's side: TCP sockets (POSIX, or Winsock on Windows), the browser
  history.*          the game's states, tick by tick, for the viewer, its rewinding and Ctrl-E
  jsonout.hpp        compact JSON for the event stream
  main.cpp           the command line (cli.py)
viewer/viewer.html   the viewer (built into the binary); the server's game pages show their replays in it too
```

Tests (`sim/tests/test_cpp.py` and `test_live.py`, run with the Python tests from `sim/`): every fixture of the
official engine, as the Python engine is checked; the same bytes as the Python engine on every fixture with other
seeds (puppets over TCP included), on generated maps, on games of QuickStart bots and of the sparring bot (the old
QuickStart, over TCP: its games use the whole rules), and from states of the stored official games; and the GUI
mode: the batch mode's game, the debug interface through the official Python client's classes, the viewer's
controls, saves and config screen, replays of ours and of the official engine. `test_quickstart.py` checks that
the built-in bot plays the starter's game, byte for byte. `SIM_SLOW=1` adds full 1000-tick games of the three
presets and more seeds and states.

Speed: a game of four QuickStart bots takes about a second on one core (the Python engine: 13 to 30 s); memory
under 5 MB.

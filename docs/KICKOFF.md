# CodeCraft platform — kickoff and status (updated 2026-11-10)

Entry point for a working session. Read this, then `README.md`, then `config.yaml`.

## Vision

A self-hosted competition platform, first for CodeCraft 2020, later for
Alex's own game(s) with other mechanics and player counts:

- players register, upload strategies, the server builds them and plays them against each other
  in a loop (sandbox, a rated ladder in leagues), plus tournaments in the official formats and custom games;
- a web replay viewer, leaderboard, game history, build logs;
- GPU for strategies, with a sharing policy;
- runs on a dedicated machine in Alex's flat, published through a VPN to a VPS as
  `codecraft.day`; first used privately with friends to shake out the rough edges;
- a Kaggle-style competition is a later idea (see "Kaggle" below).

## Phase 0 — engine orchestration (done, commit 09e904e)

The official local runner `aicup2020` 1.3.0 (in `engine/` until 2026-11-08; closed Rust binary = the 2020 server engine,
confirmed by its author @kuviman), headless `--batch-mode`. Builder (official clients + sources),
isolated per-game docker networks with resource limits, Elo + points, CUDA templates verified on
the RTX 4090. Facts: the engine `chdir`s to its own directory (absolute paths); seeds are unsigned
64-bit; `timeout` in the Tcp player config is per tick; `compile.sh` wipes `/project` when the source
has >1 file (we keep `run.sh` outside); `{"Empty": null}` fills a seat; 5 players crash the engine;
`Custom` game options exist.

## Phase 1 — platform core (done, this session)

Decisions taken with Alex: e-mail code sign-in like Phonyx (no passwords); zip + git submissions;
replay viewer **decodes the official `replay.dat`** (format fully reverse-engineered, see
`docs/replay-format.md`); SQLite stays.

Delivered (`server/codecraft/`):

- `db.py` — users, login_codes, sessions, invites, strategies (owner, kind seed/user, active version,
  limits), strategy_versions (build queue), games (kind, rated, queued status), game_players
  (version, label). Additive migrations for the v0.1 database.
- `auth.py` — codes (hashed, 10 min, 5 attempts), sessions in the DB, rate limits, registration
  open/invite/closed, admins from config/`CW_ADMINS`; mail via Resend HTTP API / SMTP / console.
- `submissions.py` — zip (safe extraction, single-dir unwrap, limits) or public git URL; quotas.
- `worker.py` — one process: builder thread (queue of versions, per-version logs, build timeout,
  success = active version) + game threads (queued custom games first, then rated sandbox games);
  GPU detection and the `gpu.max_per_game` cap in matchmaking.
- `game.py` — `PlayerSpec` seats (strategy + image + version + label), pre-created queued games,
  unrated games, container hardening (no-new-privileges, cap-drop ALL).
- `replay.py` — decoder + JSON export; `web.py` + templates + `static/viewer.js` — leaderboard, games
  with filters, game page with the canvas viewer, strategy page (versions, activate, pause), submit,
  custom game form, login, profile, admin (users, invites, queues, limits).
- `preview.py` — Open Graph link previews: the field + scoreboard as a 1200x630 PNG (`/games/<id>/preview.png`,
  `?tick=` keyframes), cached next to `replay.dat`, pre-rendered by the worker; `og:` tags on every page.
- `cli.py` — `worker` (alias `loop`), `submit`, `users`, `admin`, `invite`, `replay`, `rename`, plus the
  old commands. `monitoring.py` — Sentry, on when `CW_SENTRY_DSN` is set (errors only, no request bodies,
  addresses and tokens scrubbed), inited in `cli._context` so `web` and `worker` both report. `docker-compose.yml`: services `web`, `worker`, `cli`; `.env` for secrets.
- 47 tests (`test_web.py` drives the app through FastAPI's TestClient). Verified live: sign-in with a console code, zip submission → built by the worker →
  custom game queued from the web → played; the viewer renders game 15 in Chrome.

Known gaps / small follow-ups:

- Mail is not configured yet (console provider): put `CW_RESEND_API_KEY` + `CW_MAIL_FROM` (a verified
  domain) or `mail.smtp` into `.env`/`config.yaml` before inviting friends.
- Rate limiters and sessions are per process; fine for one `web` replica.
- Admin "retry build" is only a POST endpoint (no button yet); the admin page could show build logs
  and per-user quotas.
- The viewer shows the god view also for fog games (no per-player fog rendering).
- No per-user e-mail notifications (build failed, game finished).
- `cuda-demo-*` seeds are disabled; enabling them needs `gpu.max_per_game` ≥ 1 (default) — matchmaking
  already keeps one GPU strategy per game.

## Phase 2 — tournaments (next)

Scheduled events in the ladder's two formats (below, "One game on the ladder"): waves of four-player games where
every strategy plays exactly once per wave, a 1v1 round-robin; points 8/4/2/1 and 2/0 (already in `rating.py`);
freeze submissions during a round; round pages with standings. Tables `tournaments`/`rounds`/`waves`; game kind
`tournament` already exists in the schema.

### Leagues (Alex's idea, 2026-11-06)

(The first design, kept for the reasoning. What runs since 2026-11-10 is in the next section.)

Players range from frontier-LLM strategies to hand-written code and small local models, and all of
these are welcome. To give each level a race of its own, split the ladder into leagues by strength
rather than by what people say they use, since that cannot be checked. Once there are at least 40
players with settled ratings, cluster the ratings once a week. Try k = 2..K and keep the k whose
split is clearest (1-D optimal k-means with silhouette, or a Gaussian mixture chosen by BIC). League 0
is the strongest. Each league has its own standings and its own Phase 2 tournament, where promotion
and relegation happen. Sandbox matchmaking can stay global.

Agreed with Alex:

- A league member is a user, ranked by their best strategy.
- A league has at least 4 players, so it can fill a 4-seat Round 1 game; 8 for a full tournament.
- Only settled ratings count, including towards the 40. 10 sandbox games per build give a noisy Elo.
- Boundaries have hysteresis, so a player sitting on a break does not change league every week.
- Against sandbagging (a deliberately weak version submitted to drop into a lower league), players
  are placed by their best rating over the week, not by their latest version.
- When the ratings have no real gaps, the chosen k can jump from week to week. Fall back to the
  previous week's k, or to quantiles.

Decided 2026-11-08, and stated as a rule in `docs/arena.md` (rendered at `/rules`): placement is by rating alone,
once a week, with a margin at the boundaries; no qualifying or promotion series (Alex's idea of the top ten of a
league playing the league above for the right to move was weighed against it: rating-proximity matchmaking already
plays most games within a league and the games it draws at the boundaries keep the leagues on one scale, so a
rating that crosses a line is simply moved at the next placement; promotion series are the mechanism big ranked
games have been removing); a new version keeps its strategy's rating and league; a new strategy is unplaced until
its rating has settled (`leagues.settled_games`); league tournaments are played within a league. Also decided: the
heartbeat, `worker.sandbox_daily_games` = 1, so the ladder moves between submissions and ratings settle without a
new build. Parameters: `leagues.min_players` = 40, `leagues.settled_games` = 30.

### The ladder as it is since 2026-11-10 (rating, schedule, leagues)

What the first players' week showed, measured on the node's 136 rated games: a new seed won 8 of its 10 games and
gained 90 points (Elo with K = 32 averaged over the opponents moves 16 points a game at most); the ladder spanned
1004 to 1426 where a fit of all games spans three times that; half the pairs had never met one on one; K followed the
strategy's games, so a new version of an old strategy climbed at half speed. Looked at before deciding: the 2020
rules (a game an hour per player, the interval growing with the weeks since the last version; the rating's inertia
reset on request; the rounds played in waves with equal game counts), BAR (OpenSkill, a rating with its uncertainty),
the bot ladders (a rating per submission, leagues, round robins inside a division). Decided with Alex and built:

- **Rating** (`rating.py`): one fit over every rated game, Bradley-Terry on the pairwise model the Elo had (a pair
  of players in a game is a duel, 400 points = 10 to 1), refitted after each rated game: 3 ms warm at this size.
  A duel of an n-player game weighs `pair_weight(n)` (0.64 for four), so that a game tells what its order of finish
  tells. What is rated is a build (`build_ratings`: strategy + image; the built-in bot per engine image, since its
  code is the engine's). A strategy's builds form a chain: the first from `rating.initial` give or take
  `prior_sd`, each next from the one before give or take `version_sd`. The scale's one fixed point: the first
  builds average `initial`. The standard error shown is the conditional one (the others' ratings taken as known).
  `./cw rerate --history` refits everything, the per-game before/after too; a database of the Elo days is refitted
  once at start (`DB.ensure_ratings`, meta `rating_model`).
- **Schedule** (`matchmaking.py`, `DB.sandbox_state`): a new build plays `worker.sandbox_games_per_build` = 30
  placement games, in the format it has played least; a placement game of two goes to the opponent met least, the
  closest first. Then a game every `sandbox_interval_hours`, growing by the 2020 rule with the weeks the build has
  been playing (1, 2, 4, 7, 11, 16, 22, 24 hours). A seat in another's game counts; strategies that are due a game
  are preferred as opponents (`WANTS_BOOST`), so a wave seats everybody about once. Games take 8 to 20 s on
  sim-cpp, so the ten-game share that bounded the compute is no longer needed.
- **Leagues** (`leagues.py`, `DB.update_leagues`): `leagues.count` = 3 by exact one-dimensional k-means of the
  settled ratings (a build with `leagues.settled_games` rated games), the lines halfway between the leagues' means,
  drawn on the first update of an ISO week (and while there are fewer lines than wanted; `./cw leagues --redraw`
  forces it). Between two drawings a strategy moves as soon as its settled rating is `leagues.margin` past a line.
  This replaces what was decided on 2026-11-06/08 below: no waiting for 40 settled players, no minimum of four in a
  league for now (`leagues.min_size` = 1, Alex's call on 2026-11-10), a league per strategy on the leaderboard (the
  player's best strategy will seat them in league tournaments), and a move at once instead of at the next weekly
  placement. Alex preferred clusters to gates at the system seeds ("bosses"), which was the other option weighed.
- The leaderboard shows the leagues as foldable groups with the place in the league, the rating with its ±, and
  `placing n/30` on a build whose rating has not settled; agents get the same through `leaderboard()` and
  `strategy()`.

Not done: league tournaments (round robins inside a league with the 2020 points), a rating per format.

### One game on the ladder (Alex's decision, 2026-11-30)

Until then the sandbox drew one of the three formats of 2020 for every rated game. In the engine two of them were
one game (Round2 and Finals: fog of war, a builder base and a builder; they differed in the seats only), and the
third, Round1 (no fog of war, three bases, a turret and three units given), was another game: no scouting and an
army from tick 0. One rating averaged the two, and the default test game of the runner and of the agents' `play`
(Round1) was not what most rated games looked like. An endless ladder has no rounds to name its formats after.

- **Formats**: `Duel` (1v1) and `FFA` (4 players, each for itself), shown as "1v1" and "4 players"; both are the
  one game. `config.SEATS`, `formats` and `points` in config.yaml (a config that still names the formats of 2020
  is read: Finals as Duel, Round2 as FFA, Round1's weight is dropped with a warning).
- **A custom game** is either format with a start of its own: `fog_of_war`, `melee_base`, `ranged_base`, `turret`
  (`config.GAME_OPTIONS`; a base comes with one unit of its kind, as in Round1), stored in `games.options`
  (NULL: the ladder's game) and never rated, whoever asks. The form, the agents' `play` and `./cw play` take them.
- **The engines** know `{"Create": "Duel" | "FFA"}` (held to two and four seats) and `{"Create": {"Options":
  {...}}}` for any number of seats; the server sends one or the other. The names of 2020 and `Custom` stay for
  the official runner's configs and the oracle tests. Options with no fog and everything given is Round1, byte for
  byte. The local runner offers 1v1 (its default), 4 players and custom with the four boxes.
- **The history**: games keep the format they were played in, and the pages show it ("Round 1", "Finals"). Round2
  and Finals games count as FFA and Duel wherever games are counted (placement, a build's games per format, the
  1v1 pairings). Round1 games were taken out of the ladder with `./cw unrate --format Round1`: `rated` = 0, no
  rating before and after, the strategies' games, wins, points and crashes counted anew from the games that still
  count, the ratings fitted anew with their history, the league lines drawn anew.
- **Placement** counts games of the ladder's game only, so a build that had some of its 30 placement games in
  Round1 played the missing ones at once after the change, and no rating was left unsettled (below
  `leagues.settled_games`) for days. `settled_games` stayed 30: lowering it would have settled every later build
  before the end of its placement.
- The agents' `play` takes the old names as names for their games (Round1 = FFA with Round1's start), since
  agents remember what they were told; without a format it is Duel against one opponent and FFA against more.

## Phase 3 — deployment (done 2026-11-05)

Renamed from CodeWars on 2026-11-05 (repo, domain, package, images, DB file, Resend domain, Sentry
project); codewars.latentstate.dev redirects here and github.com/format37/codewars redirects to
the new repo.
Moved to its own domain on 2026-11-08: codecraft.day (the site, the sign-in mail and the MCP endpoint);
the temporary codecraft.latentstate.dev 308-redirects to it, which keeps the method and body of API
and MCP calls, so old links and old agent setups keep working.

Live at https://codecraft.day: the home node (8 cores, 14 GB, docker, **no NVIDIA GPU**
for now — the GPU is not attached because of the machine's power budget, so `gpu.enabled: auto`
resolves to false and the CUDA languages are hidden; the RTX 4090 stays on the dev machine) runs
`web` + `worker` from a clone of the public repo; the web port is published on the node's WireGuard
address only (since 2026-11-06; before, to the home LAN) and reached through that tunnel by the VPS Caddy
(`codecraft.day` site block, auto-TLS, Cloudflare grey-cloud A record; `www.codecraft.day` redirects to it),
whose address is the one trusted proxy (`CW_TRUSTED_PROXIES`). `.env` on the node: `CW_WEB_PORT`,
`CW_BASE_URL=https://codecraft.day`, `CW_ADMINS`, `CW_REGISTRATION=open` (invite-only
during the first hours, open since 2026-11-05 evening), the Resend key + `CW_MAIL_FROM` (domain
`codecraft.day` verified in Resend), `DOCKER_GID` of the node, `CW_SENTRY_DSN` (Sentry
org personal-htg, project `codecraft`, since 2026-11-05). Deploy a change: push to GitHub, on the node `git pull && docker compose build && docker
compose up -d --force-recreate web worker`. The image holds only the requirements and the code is mounted from the checkout, so a plain
`up -d` leaves a code-only change unloaded; the worker finishes its running games before it stops (new seed strategies: `docker compose run
--rm cli build`).
Machine-specific facts (addresses, helper scripts, tokens) live in the private ops notes, not here.
Later: nightly backup of `data/` (SQLite + replays), log rotation, uptime check.

Other changes this round: cover page at `/` (featured replay autoplay, the 2020 story), rules page,
bounded sandbox (`worker.sandbox_games_per_build`, default 10: the worker idles once every build
has played its share), README rewritten for a public repository.

Opening up (2026-11-05, after Alex's first look): registration open; the mail button signs in at
once and only a new address is asked for a name (changeable at `/me`); the 2020 entries used for
testing were renamed `format37-2020`, `dragoonxen-2020`, `thermit-2020` (+ `format37-2020-cuda`) and
disabled, so the authors can take their names when they register (Alex plays from a non-admin
account). Seeds' `enabled` follows the manifest at every worker start, so re-enabling a sparring
partner means editing its `strategy.yaml`, not only the admin page. With no enabled seed but
QuickStart, the first user strategy plays its sandbox games against QuickStart fillers.

Starter (2026-11-05 evening): github.com/format37/codecraft-starter, one folder per language (the official
client + the same ~100-line strategy, ported to all 15 languages and built through the real pipeline);
the builder takes the folder named after the chosen language when a submission's root holds only docs
(`builder.language_subdir`, `python-pypy` -> `python/`). Linked from the submit page and the README.
Building all 15 languages through the pipeline exposed more 2020 base-image rot, fixed with template
overrides: csharp/fsharp (debian:buster repositories gone -> `mcr.microsoft.com/dotnet/sdk:5.0`), rust
(rust:1.48 cargo cannot read edition-2021 crates -> `rust:1.82`), java/kotlin-graalvm-native
(oracle/graalvm-ce gone from Docker Hub -> `ghcr.io/graalvm/graalvm-ce:ol8-java11-22.3.3` + Maven 3.6.3;
the 20.2.0 native-image plugin still works). Every port was checked for equivalence with a seed-fixed
Round1 game of four copies of itself: identical score vectors across all languages.

## Phase 3b — coding agents (done 2026-11-05)

A coding agent works with a user's API token: MCP at `/mcp/` (streamable HTTP, stateless, JSON responses;
token as `/mcp/<token>/` or `Authorization: Bearer`) and the same 13 tools as `GET`/`POST /api/v1/<tool>`.
Tools: `whoami`, `rules`, `leaderboard`, `strategy`, `version` and `game` (both with `wait_s` up to 50 s,
polled on the event loop), `games`, `game_timeline`, `game_log`, `upload_link` (a 15-minute ticket for
`curl -T strategy.zip`), `submit_strategy`, `play` (unrated custom game), `set_strategy`. Everything runs
inside the `web` service: `agents.py` (tokens, uploads, tool functions, the custom-game rules shared with
the form), `mcp_server.py` (FastMCP wrappers and the agent-facing texts), the `/agents` page (tokens, setup
lines per client, a first prompt). Tokens: `cc_` + 40 characters, sha256 in `api_tokens`, 5 per user,
120 requests a minute each; a token never acts as an admin when it writes. `replay.timeline()` samples
score, resource, population, units and buildings per seat and counts built / lost / killed between samples;
kills are attributed by replaying each tick's attack events against the health before the tick (the
first hit that takes a target to zero), which matches the engine's destroy score. Tokens and upload
tickets are masked in the access log and in Sentry events. `mcp==1.29.0`.

## Phase 3c — hardening (done 2026-11-06)

A review of what uploaded code and the public site can reach on the home node, then two deployed batches
(commit bb087c4, then the commit that adds this section):

- **Builds**: a strategy compiles in a container made from its language's base image
  (`codecraft/base-<language>:<hash>`: the template or client Dockerfile with the official client, built once
  with the network; `cw build` warms all of them), with no network, `build.memory_mb` / `cpus` / `pids`, no
  capabilities, `no-new-privileges` and a hard `build.timeout_sec`; the container is committed as
  `codecraft/strategy-<name>:<hash>` (the hash covers the base image, the sources, merge mode and a seed's
  prebuild). The base images keep Maven offline; the starter builds offline in every language. The build log
  keeps its last `build.log_max_mb`.
- **Git**: https on `submissions.git_hosts` only, fetched one commit deep (a short commit id falls back to the
  whole branches), each file git writes capped at 1.5 x `max_unpacked_mb`, no redirects, a minimal
  environment; symbolic links are checked out as plain files and refused by name, and git refs cannot start
  with `-`.
- **Games**: every TCP seat has an internal network of its own (a /24 of `docker.seat_subnets`, the host
  without an address on it), the engine joins all of them at fixed addresses and listens for each seat on
  that seat's network only; players run read-only with a 256 MB `/tmp`, and docker keeps the last 10 MB of a
  player's or the engine's output. The game folder's `config.json` has the seat tokens masked.
- **Web**: no Docker socket in `web` (a GPU host sets `CW_GPU_ENABLED=true`), the code mounted read-only and
  only `data/` writable, the port published on one address (`CW_WEB_PORT=ADDRESS:PORT`), `X-Forwarded-For`
  honoured from `web.trusted_proxies` only, `game_log` grep as plain text, sign-in `next` kept on the site, at
  most 20 sign-in codes a day per address, nosniff / frame / referrer / HSTS headers.

The node moved to an LTS release the same day. Its first reboot showed that the web port, published on the
WireGuard address, needs `net.ipv4.ip_nonlocal_bind=1` on the host: the interface comes up after Docker, and
Docker cannot publish a port on an address that does not exist yet, so the web service had started without it.

gVisor runs every strategy and every compile on the node since the same day (`CW_DOCKER_RUNTIME=runsc`, commit
0cc931d): the starter in all 15 languages compiles offline under it and plays the seed-7 game to the runc
scores, the probe reaches nothing, and the price is CPU time (about +10-25% for most starters, x3.5 for D's).
Players now dial the engine at its address on the seat network, since gVisor's network stack does not reach
Docker's embedded DNS.

Still open: quotas per person rather than per account; pruning old strategy and base images.

## Phase 4 — other game mechanics

Introduce a `GameKind` abstraction: engine image + command, seats per format, config generator,
results parser, replay decoder/viewer. CodeCraft becomes one kind; Alex's own game (2D RTS with
Beyond-All-Reason-style metal/energy economy) another, with its own engine (any language — only
the orchestrator contract matters: TCP players, results file, replay). GPU fractions per player
(CUDA MPS / time slicing) belong here too.

## Our own engine — `sim/` and `sim-cpp/` (2026-11-06/07)

The official engine is a closed binary nobody can patch, port or study; so we write our own: **the same rules,
not bit-exact** (our own maps and random draws), with the official runner's command line, config, log lines,
`results.json`, replay format and TCP protocol, so that the server, the web, the timeline, the MCP tools and the 15
client packages stay as they are. Python first, as the executable spec (and the future Kaggle environment), then a
C++ clone of it for the ladder. Decisions (Alex): no need to reproduce the official maps; maps symmetric for four
seats; written from the rules and tested against the binary, reading its machine code only to settle a dispute.

Done (`sim/`, see [sim/README.md](../sim/README.md)): the state, the wire codec and the replay writer (byte-exact
on every stored official replay); the rules of a tick; the player views (fog of war, every seat in its own frame);
the game loop with TCP seats, timeouts and crashes; the presets and a map generator; QuickStart; the Docker image
`codecraft/sim`. And its C++ clone (`sim-cpp/`, image `codecraft/sim-cpp`), which plays exactly the Python engine's
games: from the same config and seed, the same replay and results, byte for byte. How it is checked:

- 92 fixtures recorded from the official binary run from hand-made states (`LoadFrom`), one per rule question,
  with every outcome the binary gives where it draws at random; our rules reproduce each outcome set exactly;
- every turn of the 92 distinct stored official games (75 110 turns) replays exactly when our rules make the
  record's random choices, and every one of those games played from its first state ends with its official
  scores; the pathfinder was read off the binary's machine code to get there;
- 12 460 views the binary sent to recording players equal ours;
- every fixture played by our engine as a whole, in place of the binary (TCP seats, crashes, log lines,
  results), gives what the binary gave; the 15 starter languages played it with `./cw play`;
- the C++ engine writes the Python engine's bytes on every fixture with other seeds, on generated maps, on full
  games of QuickStart bots and of the sparring bot (the old QuickStart, over TCP) in the three presets and from
  states of the stored official games.

What differs from the official engine, by design: the maps (ours are the same under the eight symmetries of the
square, so every seat sees the same field from its corner; the official ones only under a half turn), the
QuickStart bot (ours is the starter strategy of
[codecraft-starter](https://github.com/format37/codecraft-starter), since 2026-11-08 the minimal one: one house,
no units trained, no fighting; the official bot is closed, so the `quickstart` rating will drift), and the random
draws (the same seed gives another game than the official engine; our engine replays its own games exactly).
Speed: a game of four QuickStart bots takes 13 to 30 seconds in the Python engine and about a second in the C++
one, under 5 MB (with the old QuickStart, which played a whole game: 1 to 5 minutes and 2 to 10 seconds); with
real players their thinking time dominates.

Since 2026-11-07 the server runs the C++ engine by default: `engine: {image: codecraft/sim-cpp, context:
sim-cpp}` in `config.yaml`. Another engine is picked there or with `CW_ENGINE_IMAGE` and `CW_ENGINE_CONTEXT` in
`.env`: the Python one with `codecraft/sim` and `sim`. (The official binary, for A/B games, left the repository on
2026-11-08, with `cw watch`, its 3D viewer.)

An image named without a tag is tagged with the version of its source: 12 hex digits of the hash of the Dockerfile
and the files it copies (`builder.engine_source`, `source_version`). The worker checks it before every game, so a
changed source (a deploy, a git pull) is built before the next game, from a copy of exactly the hashed files; while
a changed source does not build, games go on with the image they had (the error is logged once). Every game
records its image (`games.engine`: the game page, `game()`; `whoami()` names the current one). The C++ engine's
Makefile computes the same version for `--version` and the viewer (`make version`; a server test checks that the
two agree), so the local runner and the server play the same engine when the versions match. A tag of its own
(`codecraft/sim:0.1.0`) pins an image: built when missing, whatever the source.

The C++ engine is also the local runner (2026-11-07, Alex's request through his strategy session): without
`--batch-mode` it shows the game live in the browser (`sim-cpp/viewer/viewer.html`, served on 127.0.0.1:31000) with
the official GUI's whole debug interface, whose behaviour was probed on the official binary in a virtual display:
drawings per tick and a persistent `debug_update` layer, autoflush, DebugUpdate with the view of the tick on screen,
DebugState from the browser's mouse, keys and camera. It takes the official configs as they are (a null host or
token, as the official runner; the Python engine too), has a config screen, pause, steps, rewinding, Ctrl-S and
Ctrl-E, and plays replays (`--replay`). See [sim-cpp/README.md](../sim-cpp/README.md#the-local-runner).

## Phase 5 — quick start, the runner for everyone, the community (2026-11-08)

Goal: a newcomer without an account understands in a minute what the game is and how to start, runs a first game on
their own machine within ten minutes (Linux, macOS or Windows, without compiling the runner), and finds the people.

- **Quick start.** `docs/QUICKSTART.md`, rendered at `/quickstart` by `rules.py` like the arena (the numbers of
  `config.yaml`, the engine's version, the runner's download lines). Its per-language blocks are fenced code with
  `lang=<id>` in the info string (GitHub shows them as bash); the page turns them into blocks shown by the language
  picked (chips, `?lang=`, remembered in localStorage; all of them without JavaScript). The header links it, the
  cover's first card is "Start here" and the Quick start button comes before Sign in, the READMEs of the three
  repositories and `doc-en.md` point at it, `whoami.links.quickstart` and the MCP instructions name it.
- **The runner for everyone.** `--bind ADDR` for the viewer and the TCP seats without a host (127.0.0.1 by
  default); the engine image sets `CODECRAFT_RUNNER_CONTAINER=1`, read as `--bind 0.0.0.0 --no-browser`, so
  `docker run -p 31000:31000 -p 31001-31004:31001-31004 -v "$PWD":/game ghcr.io/format37/codecraft-runner` is the
  runner wherever Docker runs; the viewer's Host check takes the page's own address on any port (`docker -p`
  remaps it); the sources build on macOS (no `MSG_NOSIGNAL` there: `SO_NOSIGPIPE`). `.github/workflows/runner.yml`
  (a push to `master` touching `sim-cpp/`) publishes the image for linux/amd64 and arm64 as
  `ghcr.io/format37/codecraft-runner:<version>` and `:latest`, and the binaries for Linux x86_64 (built on Ubuntu
  22.04 for an old glibc), Linux arm64 and macOS (one universal binary, `-arch arm64 -arch x86_64` on the
  Apple-silicon runner; GitHub's Intel macOS runners are gone) on the release `runner-<version>`; a version is
  published once. The same version everywhere: the server's image tag, `--version`, the game pages, the release.
- **Community.** `community.{name,url,discord_webhook}` (`CW_COMMUNITY_URL`, `CW_DISCORD_WEBHOOK`); once the url
  is set, a link in the header, on the cover, on /agents, in `whoami.links` and the MCP instructions.
  `announce.Announcer` in the worker posts to the webhook: a strategy's first build, Monday's top ten (once a week,
  the state in `data/announce.json`), a changed engine version (the first engine seen is only remembered). One POST,
  5 s, failures logged and swallowed; nothing that is not public already. Discord was chosen over Telegram
  (English-first, the GitHub crowd, no phone number, forum threads, webhooks, roles per league later). The server
  went live the same day: `#announcements` for the worker's posts, `#general`, `#help`, `#runner`, `#strategies`
  (a forum), `#agents`, `#changelog` fed by GitHub's own webhook; a local `discord` skill (the REST API with the
  bot's token) created the channels and manages them. One fix on the way: the compose file forwards an explicit
  list of variables, and the two new ones had to be added to it (d27f314).

- **Addendum, the same evening: the runner for Windows.** `sim-cpp/src/net.cpp` is now the one file that sees the
  system's headers and holds what differs: POSIX sockets or Winsock 2 (`WSAStartup` before `main`, `SOCKET` handles,
  `WSAPoll`, receive and send timeouts in milliseconds, `FormatMessage` for the error texts, no `SO_REUSEADDR`, which
  on Windows would let a socket take a port another one listens on), sockets not inherited by the processes the
  runner starts, the browser (`ShellExecute`); `windows.h` and its macros stay out of the game's code. The release
  gets a fourth asset, `codecraft-runner-windows-x86_64.zip` with `codecraft-runner.exe`: MSYS2's UCRT64 g++ on
  `windows-latest`, linked statically. And every binary now plays the same game on its own system before a release
  (`.github/runner-game.sh`: the starter over TCP against the built-in bot, in batch mode and in the viewer, with the
  Host check), and the release goes out only when the replays agree byte for byte. The games did not change (the sim
  tests pass, with the Windows exe under Wine as well); the engine's version did, with its sources. A
  `.gitattributes` keeps the engine's sources byte for byte in Windows checkouts, where CRLF would change the version.
  The first run stopped before its release, as designed, when the Windows build reported another version: MSYS2's
  `sha256sum` marks its lines `<hash> *<path>`, which the Makefile now writes as the other systems do. The release
  `runner-5869ac46fa50` is the first with the Windows zip; the server plays that engine, and the quick start, the
  release notes and the READMEs of the three repositories give the Windows lines.

Not in this phase: leagues clustering (phase 2), tournaments, notarization of the Mac binary, Homebrew/winget. A
hosted runner (the viewer served by our site, the strategy on the player's machine connecting over the internet)
was weighed and parked: a raw TCP seat per session on a public port, untrusted bytes into the decoder, the latency
inside the tick budget, for an audience that has a toolchain anyway. The variant that fits the architecture, if
players ask for server-side debugging, is "debug replays": custom games recorded with the strategy's debug drawings
and logs, shown in the site's viewer.

## Kaggle

A Kaggle "simulation competition" (e.g. Lux AI, Halite) needs the game as a `kaggle-environments`
Python environment with an interpreter running inside Kaggle's episodes; the closed Rust engine
cannot be used there. Our own engine (`sim/`, Python, standard library only, no I/O in its core) can be
wrapped in that interface, plus public replays. Not before the private server has been used for a while.

## Conventions

- `./cw` is the CLI (venv at `server/.venv`, or `docker compose run --rm cli`). Tests:
  `server/.venv/bin/python -m pytest server/tests`.
- Absolute paths for the engine; game artefacts live in `data/games/<id>/`; `data/` and `.env` are
  git-ignored.
- No commits without Alex asking. Alex writes RU/EN interchangeably; code and docs are in English.

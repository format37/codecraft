"""Configuration: config.yaml deep-merged over built-in defaults, plus project paths."""
from __future__ import annotations

import copy
import json
import logging
import os
from pathlib import Path

import yaml

log = logging.getLogger(__name__)

DEFAULTS: dict = {
    "engine": {
        "image": "codecraft/sim-cpp",       # tagged with the version of its source (builder.engine_image)
        "context": "sim-cpp",
        "memory_mb": 512,
        "cpus": 1.0,
        "startup_timeout_sec": 30,
    },
    "limits": {
        "tick_timeout_sec": 1.0,
        "cpu_time_sec": 40,
        "memory_mb": 1024,
        "cpus": 1.0,
        "pids": 256,
        "accept_timeout_sec": 60,
        "game_wall_timeout_sec": None,
    },
    "formats": {"Duel": 1, "FFA": 1},      # the ladder's games (SEATS) and how often the sandbox plays each
    "points": {"Duel": [2, 0], "FFA": [8, 4, 2, 1]},
    "matchmaking": {"rating_sigma": 200, "include_builtin": True, "fill_with_builtin": True},
    "rating": {"initial": 1200, "prior_sd": 350, "version_sd": 200},   # one fit over every rated game (rating.py)
    "leagues": {"count": 3, "settled_games": 30, "margin": 40, "min_size": 1},   # leagues.py, docs/arena.md
    "gpu": {
        "enabled": "auto",          # true / false / auto (nvidia runtime visible to docker)
        "max_per_game": 1,          # how many GPU strategies may share one game (whole GPU each)
    },
    "worker": {
        "parallel_games": 1,
        "pause_sec": 5,
        "sandbox": True,            # play rated sandbox games when no custom game is queued
        "sandbox_games_per_build": 30,  # the placement games of a new build, played one after another (0 = none)
        "sandbox_interval_hours": 1,    # then a rated game once an interval, longer by the week (0 = no more games)
        "sandbox_interval_max_hours": 24,
        "builds": True,             # build submitted strategy versions
    },
    "build": {                      # the compile container of a strategy (no network; see builder.py)
        "memory_mb": 6144,          # GraalVM native-image is the hungry one
        "cpus": 4.0,
        "pids": 1024,
        "timeout_sec": 1200,        # hard wall clock; was worker.build_timeout_sec (still read as a fallback)
        "log_max_mb": 16,           # the compile container's log and the stored build log keep this much
    },
    "submissions": {
        "max_zip_mb": 20,
        "max_files": 2000,
        "max_unpacked_mb": 200,
        "languages": None,          # null = every template/ and client/ language; or a list of names
        "allow_git": True,
        "git_hosts": ["github.com", "gitlab.com", "bitbucket.org", "codeberg.org"],   # https only, no port
        "per_user_queued": 1,       # versions waiting/building at once
        "per_user_per_day": 20,
        "custom_games_queued": 3,   # custom games a user may have waiting at once
        "custom_games_per_day": 50,
    },
    "auth": {
        "registration": "open",     # open | invite | closed
        "admins": [],               # e-mails that get the admin role on sign-in
        "base_url": "http://localhost:8080",
        "cookie_secure": "auto",    # auto = true when base_url is https
        "session_ttl_days": 90,
        "code_ttl_minutes": 10,
        "code_attempts": 5,
    },
    "mail": {
        "provider": "auto",         # auto (resend if CW_RESEND_API_KEY, else smtp if host, else console)
        "from": "CodeCraft <onboarding@resend.dev>",
        "resend_api_key": None,     # or env CW_RESEND_API_KEY
        "smtp": {"host": None, "port": 587, "user": None, "password": None, "starttls": True},
    },
    "sentry": {"dsn": None, "environment": "production"},   # or env CW_SENTRY_DSN; unset = monitoring off
    "web": {
        "host": "0.0.0.0",
        "port": 8080,
        "title": "CodeCraft",
        "trusted_proxies": [],      # peers whose X-Forwarded-For/-Proto count (or env CW_TRUSTED_PROXIES); [] = none
    },
    "community": {              # where the players talk: a link in the header, on the cover, on /agents, in whoami
        "name": "Discord",
        "url": None,            # or env CW_COMMUNITY_URL; None = no link anywhere
        "discord_webhook": None,  # or env CW_DISCORD_WEBHOOK: the worker announces first builds, Monday's top ten,
    },                          # a new engine version there (worker.Announcer)
    "docker": {
        "prefix": "cw",
        "label": "codecraft.game",
        "seat_subnets": "10.200.0.0/16",   # one /24 per seat network (game.seat_subnet); must not be routed here
        "runtime": None,            # player and compile containers, e.g. runsc (gVisor; or env CW_DOCKER_RUNTIME);
                                    # None = the daemon's default
    },
    "hardening": {"no_new_privileges": True, "cap_drop_all": True},
    # One machine, or two roles (hub.py): the hub (the site, the database, the ladder) and executors (the machines
    # with Docker that build and play, asking the hub for work over HTTPS).
    "hub": {
        "url": None,                # an executor's hub, e.g. https://codecraft.day (or CW_HUB_URL); None = one machine
        "token": None,              # the shared secret of the hub and its executors (CW_HUB_TOKEN); unset = no hub API
        "lease_sec": 600,           # an executor silent this long loses its running games and builds to the queue
        "offline_sec": 120,         # the site says the game server is offline after this silence
        "replay_days": 30,          # the hub keeps a replay this many days, the executor for good (0 = keep forever);
                                    # an older one is fetched from its executor when somebody opens it
        "telegram_token": None,     # alerts to the operator (CW_TELEGRAM_TOKEN / CW_TELEGRAM_CHAT): GPU work waits
        "telegram_chat": None,      # and no machine with a GPU is online
        "gpu_alert_minutes": 10,    # ... for this long
    },
    "executor": {
        "name": None,               # how the hub knows this machine (or CW_EXECUTOR_NAME); default: the host name
        "heartbeat_sec": 15,
    },
}

# The ladder's game: fog of war, and a player starts with a builder base and one builder. Its formats are that game
# by the number of seats: Duel is one against one, FFA four players, each for itself.
SEATS = {"Duel": 2, "FFA": 4}
FORMAT_NAMES = {"Duel": "1v1", "FFA": "4 players", "Round1": "Round 1", "Round2": "Round 2", "Finals": "Finals"}
# A custom game may change the start (the engine's `Options`): no fog of war, and buildings given on top of the
# builder base, a base with one unit of its kind. The values here are the ladder's game.
GAME_OPTIONS = {"fog_of_war": True, "melee_base": False, "ranged_base": False, "turret": False}
OPTION_NAMES = {"fog_of_war": "fog of war", "melee_base": "melee base", "ranged_base": "ranged base",
                "turret": "turret"}
# The formats of 2020, which the games played before the change of 2026-11-29 carry: Round2 and Finals were the
# ladder's game (SAME_GAME), Round1 the game without fog of war and with everything given, four players.
ROUND1_OPTIONS = {"fog_of_war": False, "melee_base": True, "ranged_base": True, "turret": True}
OLD_FORMATS = {"Round1": ("FFA", ROUND1_OPTIONS), "Round2": ("FFA", None), "Finals": ("Duel", None)}
SAME_GAME = {"Round2": "FFA", "Finals": "Duel"}
MAX_TICKS = 1000
LIMIT_KEYS = {"tick_timeout_sec", "cpu_time_sec", "memory_mb", "cpus", "pids", "accept_timeout_sec"}


def _tri(value):
    """true / false / auto from a config or environment value."""
    if value in (True, False):
        return value
    v = str(value).strip().lower()
    if v in ("1", "true", "yes", "on"):
        return True
    if v in ("0", "false", "no", "off"):
        return False
    return "auto"


def game_options(raw) -> dict | None:
    """The options of a game as it is stored and played: every option of GAME_OPTIONS, or None when they make the
    ladder's game. `raw`: None, a dict naming some of them, or its JSON (a `games.options` cell). ValueError for an
    option there is none of, or one that is not true or false."""
    if isinstance(raw, str):
        raw = json.loads(raw) if raw.strip() else None
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError("the options of a game are an object")
    out = dict(GAME_OPTIONS)
    for key, value in raw.items():
        if key not in GAME_OPTIONS:
            raise ValueError(f"unknown option {key!r}; one of {', '.join(GAME_OPTIONS)}")
        if not isinstance(value, bool):
            raise ValueError(f"the option {key} is true or false")
        out[key] = value
    return None if out == GAME_OPTIONS else out


def resolve_format(fmt: str, options=None) -> tuple[str, dict | None]:
    """(format, options) of a game asked for by name: a format of SEATS with the options given, or a name of 2020,
    which says both (Round1: FFA without fog of war and with everything given; Round2: FFA; Finals: Duel).
    ValueError for another name."""
    fmt = (fmt or "").strip()
    if fmt in OLD_FORMATS:
        if game_options(options) is not None:
            raise ValueError(f"{fmt} is a format of 2020 with a start of its own: say Duel or FFA with the options")
        fmt, options = OLD_FORMATS[fmt]
    if fmt not in SEATS:
        raise ValueError(f"unknown format {fmt!r}; one of {', '.join(SEATS)}")
    return fmt, game_options(options)


def stored_options(fmt: str, raw) -> dict:
    """Every option of a stored game: its `options` cell, or what its format says (a Round1 game of 2020's formats
    has no cell: it was played without fog of war and with everything given)."""
    old = OLD_FORMATS.get(fmt, (None, None))[1]
    return dict(GAME_OPTIONS, **(game_options(raw) or old or {}))


def options_text(options: dict | None) -> str:
    """What a game's options change, in words: "no fog of war, melee base, turret"; "" for the ladder's game."""
    options = game_options(options) or GAME_OPTIONS
    return ", ".join(([] if options["fog_of_war"] else ["no fog of war"])
                     + [OPTION_NAMES[k] for k in ("melee_base", "ranged_base", "turret") if options[k]])


def format_label(fmt: str, options=None) -> str:
    """A game's format as the pages show it: "1v1", "4 players · no fog of war, turret", "Round 1"."""
    changed = options_text(options)
    return FORMAT_NAMES.get(fmt, fmt) + (f" · {changed}" if changed else "")


def points_table(points: dict, fmt: str) -> list[int]:
    """The tournament points per place of a format (config `points`); a format of 2020 has those of its seats."""
    return points[OLD_FORMATS.get(fmt, (fmt, None))[0]]


def game_names(fmt: str) -> list[str]:
    """The names the games of a ladder format carry in the database: its own, and the one of 2020."""
    return [fmt] + [old for old, new in SAME_GAME.items() if new == fmt]


def deep_merge(base: dict, override: dict) -> dict:
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(base.get(key), dict):
            deep_merge(base[key], value)
        else:
            base[key] = value
    return base


class Config:
    def __init__(self, data: dict, root: Path):
        self.data = data
        self.root = root

    @classmethod
    def load(cls, root: str | os.PathLike | None = None) -> "Config":
        root_path = Path(root or os.environ.get("CW_ROOT") or Path(__file__).resolve().parents[2])
        data = copy.deepcopy(DEFAULTS)
        cfg_file = root_path / "config.yaml"
        given = (yaml.safe_load(cfg_file.read_text()) or {}) if cfg_file.exists() else {}
        deep_merge(data, copy.deepcopy(given))
        if "loop" in data:  # v0.1 name of the worker section
            deep_merge(data["worker"], data.pop("loop"))
        legacy_timeout = data["worker"].pop("build_timeout_sec", None)   # before build.timeout_sec
        if legacy_timeout and "timeout_sec" not in (given.get("build") or {}):
            data["build"]["timeout_sec"] = legacy_timeout
        for section in ("formats", "points"):       # a config.yaml of before 2026-11-29 names the formats of 2020
            said = given.get(section) or {}
            for old, new in SAME_GAME.items():
                if old in said and new not in said:
                    data[section][new] = said[old]
            if section == "formats" and said.get("Round1"):
                log.warning("config.yaml, formats: Round1 is no longer a format of the ladder (it is a custom game: "
                            "four players, no fog of war, every building given); its weight is dropped")
            for old in OLD_FORMATS:
                data[section].pop(old, None)
        env = os.environ
        if env.get("CW_RESEND_API_KEY"):
            data["mail"]["resend_api_key"] = env["CW_RESEND_API_KEY"]
        if env.get("CW_MAIL_FROM"):
            data["mail"]["from"] = env["CW_MAIL_FROM"]
        if env.get("CW_BASE_URL"):
            data["auth"]["base_url"] = env["CW_BASE_URL"]
        if env.get("CW_ADMINS"):
            data["auth"]["admins"] = [a.strip() for a in env["CW_ADMINS"].split(",") if a.strip()]
        if env.get("CW_SMTP_PASSWORD"):
            data["mail"]["smtp"]["password"] = env["CW_SMTP_PASSWORD"]
        if env.get("CW_REGISTRATION"):
            data["auth"]["registration"] = env["CW_REGISTRATION"].strip().lower()
        if env.get("CW_GPU_ENABLED"):
            data["gpu"]["enabled"] = _tri(env["CW_GPU_ENABLED"])
        if env.get("CW_SENTRY_DSN", "").strip():
            data["sentry"]["dsn"] = env["CW_SENTRY_DSN"].strip()
        if env.get("CW_SENTRY_ENVIRONMENT", "").strip():
            data["sentry"]["environment"] = env["CW_SENTRY_ENVIRONMENT"].strip()
        if env.get("CW_TRUSTED_PROXIES", "").strip():
            data["web"]["trusted_proxies"] = env["CW_TRUSTED_PROXIES"]
        for key, var in (("prefix", "CW_DOCKER_PREFIX"), ("label", "CW_DOCKER_LABEL"), ("seat_subnets", "CW_SEAT_SUBNETS")):
            if env.get(var, "").strip():        # two workers on one Docker: each its own names, label and subnets
                data["docker"][key] = env[var].strip()
        if env.get("CW_DOCKER_RUNTIME", "").strip():
            data["docker"]["runtime"] = env["CW_DOCKER_RUNTIME"].strip()
        if env.get("CW_ENGINE_IMAGE", "").strip():
            data["engine"]["image"] = env["CW_ENGINE_IMAGE"].strip()
        if env.get("CW_ENGINE_CONTEXT", "").strip():
            data["engine"]["context"] = env["CW_ENGINE_CONTEXT"].strip()
        for key, var in (("url", "CW_HUB_URL"), ("token", "CW_HUB_TOKEN"), ("telegram_token", "CW_TELEGRAM_TOKEN"),
                         ("telegram_chat", "CW_TELEGRAM_CHAT")):
            if env.get(var, "").strip():
                data["hub"][key] = env[var].strip()
        if env.get("CW_EXECUTOR_NAME", "").strip():
            data["executor"]["name"] = env["CW_EXECUTOR_NAME"].strip()
        for key in ("sandbox", "builds"):       # true / false / gpu (only the work that needs a GPU)
            var = f"CW_WORKER_{key.upper()}"
            if env.get(var, "").strip():
                v = env[var].strip().lower()
                data["worker"][key] = "gpu" if v == "gpu" else _tri(v) is True
        if env.get("CW_PARALLEL_GAMES", "").strip():
            data["worker"]["parallel_games"] = int(env["CW_PARALLEL_GAMES"])
        if env.get("CW_COMMUNITY_URL", "").strip():
            data["community"]["url"] = env["CW_COMMUNITY_URL"].strip()
        if env.get("CW_DISCORD_WEBHOOK", "").strip():
            data["community"]["discord_webhook"] = env["CW_DISCORD_WEBHOOK"].strip()
        proxies = data["web"].get("trusted_proxies") or []
        if isinstance(proxies, str):
            proxies = proxies.split(",")
        data["web"]["trusted_proxies"] = [str(p).strip() for p in proxies if str(p).strip()]
        data["gpu"]["enabled"] = _tri(data["gpu"].get("enabled", "auto"))
        if str(data["auth"].get("cookie_secure", "auto")).lower() == "auto":
            data["auth"]["cookie_secure"] = str(data["auth"].get("base_url") or "").lower().startswith("https")
        return cls(data, root_path)

    # Roles -------------------------------------------------------------
    @property
    def remote(self) -> bool:
        """An executor of a hub elsewhere: no database here, the work comes over HTTPS (remote.py)."""
        return bool(self.data["hub"].get("url"))

    @property
    def executor_name(self) -> str:
        import socket

        return str(self.data["executor"].get("name") or socket.gethostname())

    # GPU ---------------------------------------------------------------
    def resolve_gpu(self, client) -> bool:
        """Decide once whether GPU strategies can run here: `gpu.enabled` true/false, or auto = the nvidia
        runtime is registered in docker. Remembered in `gpu.available` for the UI and submissions."""
        mode = self.data["gpu"].get("enabled", "auto")
        if mode in (True, False):
            ok = bool(mode)
        elif client is None:
            ok = False
        else:
            try:
                ok = "nvidia" in (client.info().get("Runtimes") or {})
            except Exception:  # noqa: BLE001
                ok = False
        self.data["gpu"]["available"] = ok
        return ok

    @property
    def gpu_ok(self) -> bool:
        """Resolved GPU availability; before resolve_gpu() an `auto` setting counts as available."""
        v = self.data["gpu"].get("available")
        if v is None:
            v = self.data["gpu"].get("enabled", "auto")
            return v is not False
        return bool(v)

    def __getitem__(self, key: str):
        return self.data[key]

    def get(self, *keys, default=None):
        node = self.data
        for key in keys:
            if not isinstance(node, dict) or key not in node:
                return default
            node = node[key]
        return node

    # Paths -------------------------------------------------------------
    @property
    def data_dir(self) -> Path:
        return self.root / "data"

    @property
    def games_dir(self) -> Path:
        return self.data_dir / "games"

    @property
    def build_dir(self) -> Path:
        return self.data_dir / "build"

    @property
    def submissions_dir(self) -> Path:
        return self.data_dir / "submissions"

    @property
    def uploads_dir(self) -> Path:
        """Strategy sources coding agents upload with curl before submitting (agents.Uploads)."""
        return self.data_dir / "uploads"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "codecraft.db"

    @property
    def strategies_dir(self) -> Path:
        return self.root / "strategies"

    @property
    def clients_dir(self) -> Path:
        return self.root / "clients"

    @property
    def templates_dir(self) -> Path:
        return self.root / "templates"

    @property
    def engine_dir(self) -> Path:
        return self.root / "engine"

    def ensure_dirs(self) -> None:
        for d in (self.data_dir, self.games_dir, self.build_dir, self.submissions_dir):
            d.mkdir(parents=True, exist_ok=True)
        self.uploads_dir.mkdir(parents=True, exist_ok=True, mode=0o700)

    def languages(self, gpu: bool | None = None) -> list[str]:
        """Languages a user may submit: templates/<lang> first, then official clients. The CUDA templates
        (`*-cuda`) only when the GPU is available (`gpu` overrides the resolved value)."""
        allowed = self.get("submissions", "languages")
        gpu = self.gpu_ok if gpu is None else gpu
        found: list[str] = []
        if self.templates_dir.exists():
            found += sorted(p.name for p in self.templates_dir.iterdir() if (p / "Dockerfile").is_file())
        if self.clients_dir.exists():
            for p in sorted(self.clients_dir.iterdir()):
                if (p / "Dockerfile").is_file() and p.name.lower() not in found:
                    found.append(p.name.lower())
        if allowed:
            found = [l for l in found if l in allowed]
        if not gpu:
            found = [l for l in found if not l.endswith("-cuda")]
        return found

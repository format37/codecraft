"""SQLite storage: users, sessions, strategies and their versions, games, per-seat results."""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import leagues as L
from . import rating as R
from .config import SAME_GAME, SEATS, game_options
from .matchmaking import interval_hours

# The names the ladder's game carries in `games.format`: its formats, and those of 2020 that were the same game
LADDER_GAMES = tuple(SEATS) + tuple(SAME_GAME)
LADDER_MARKS = ",".join("?" * len(LADDER_GAMES))

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    email         TEXT UNIQUE NOT NULL,
    name          TEXT,
    role          TEXT NOT NULL DEFAULT 'user',   -- user | admin
    disabled      INTEGER DEFAULT 0,
    created_at    TEXT,
    last_login_at TEXT
);
CREATE TABLE IF NOT EXISTS login_codes (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    email      TEXT NOT NULL,
    code_hash  TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    attempts   INTEGER DEFAULT 0,
    used_at    TEXT,
    created_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_login_codes_email ON login_codes(email, id);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id    INTEGER NOT NULL REFERENCES users(id),
    created_at TEXT,
    expires_at TEXT,
    user_agent TEXT,
    ip         TEXT
);
CREATE TABLE IF NOT EXISTS invites (
    code       TEXT PRIMARY KEY,
    created_by INTEGER,
    created_at TEXT,
    used_by    INTEGER,
    used_at    TEXT,
    note       TEXT
);
CREATE TABLE IF NOT EXISTS strategies (
    name        TEXT PRIMARY KEY,
    title       TEXT,
    language    TEXT,
    gpu         INTEGER DEFAULT 0,
    builtin     TEXT,
    image       TEXT,
    build_hash  TEXT,
    built_at    TEXT,
    enabled     INTEGER DEFAULT 1,
    rating      REAL,
    games       INTEGER DEFAULT 0,
    wins        INTEGER DEFAULT 0,
    crashes     INTEGER DEFAULT 0,
    points      INTEGER DEFAULT 0,
    place_sum   INTEGER DEFAULT 0,
    owner_id    INTEGER,
    kind        TEXT DEFAULT 'seed',    -- seed (strategies/*.yaml) | user (submitted through the web)
    active_version INTEGER,
    limits      TEXT,                   -- JSON overrides of config `limits` (admin-set)
    created_at  TEXT
);
CREATE TABLE IF NOT EXISTS strategy_versions (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    strategy    TEXT NOT NULL REFERENCES strategies(name),
    number      INTEGER NOT NULL,
    source_kind TEXT NOT NULL,          -- zip | git
    source      TEXT,                   -- zip: path relative to data/; git: repository url
    git_ref     TEXT,
    commit_hash TEXT,
    language    TEXT NOT NULL,
    gpu         INTEGER DEFAULT 0,
    merge       INTEGER DEFAULT 0,
    include     TEXT,
    note        TEXT,
    status      TEXT NOT NULL DEFAULT 'queued',   -- queued | building | ok | failed
    image       TEXT,
    build_hash  TEXT,
    error       TEXT,
    log_path    TEXT,
    created_by  INTEGER,
    created_at  TEXT,
    started_at  TEXT,
    finished_at TEXT,
    UNIQUE (strategy, number)
);
CREATE TABLE IF NOT EXISTS games (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    format       TEXT NOT NULL,
    seed         TEXT,              -- engine seeds are unsigned 64-bit, too big for SQLite INTEGER
    status       TEXT NOT NULL,     -- queued | running | finished | aborted | error
    error        TEXT,
    tag          TEXT,
    created_at   TEXT,
    finished_at  TEXT,
    duration_sec REAL,
    kind         TEXT DEFAULT 'sandbox',   -- sandbox | custom | tournament
    created_by   INTEGER,
    rated        INTEGER DEFAULT 1,
    started_at   TEXT,
    engine       TEXT,              -- the engine image it was played on, tagged with the version of its source
    options      TEXT               -- JSON: a custom game's own start (config.GAME_OPTIONS); NULL: the ladder's game
);
CREATE TABLE IF NOT EXISTS game_players (
    game_id       INTEGER NOT NULL REFERENCES games(id),
    slot          INTEGER NOT NULL,
    strategy      TEXT,
    image         TEXT,
    score         INTEGER,
    place         INTEGER,
    points        INTEGER,
    crashed       INTEGER,
    comment       TEXT,
    cpu_sec       REAL,
    rating_before REAL,
    rating_after  REAL,
    version_id    INTEGER,
    label         TEXT,             -- name shown for the seat, e.g. "format37 v3"
    PRIMARY KEY (game_id, slot)
);
CREATE INDEX IF NOT EXISTS idx_game_players_strategy ON game_players(strategy, game_id);
CREATE INDEX IF NOT EXISTS idx_games_status ON games(status, id);
CREATE TABLE IF NOT EXISTS api_tokens (            -- coding agents (MCP / REST), see agents.py
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id      INTEGER NOT NULL REFERENCES users(id),
    token_hash   TEXT UNIQUE NOT NULL,
    label        TEXT,
    created_at   TEXT,
    last_used_at TEXT,
    revoked_at   TEXT
);
CREATE INDEX IF NOT EXISTS idx_api_tokens_user ON api_tokens(user_id, id);
CREATE TABLE IF NOT EXISTS build_ratings (         -- what is rated is a build: a strategy's image (rating.fit)
    strategy   TEXT NOT NULL,
    image      TEXT NOT NULL DEFAULT '',            -- a built-in bot has none: the engine image it is part of
    rating     REAL NOT NULL,
    sd         REAL,                                -- one standard error of the rating
    games      INTEGER DEFAULT 0,                   -- rated games of this build
    first_game INTEGER,                             -- its first rated game: the order of a strategy's builds
    PRIMARY KEY (strategy, image)
);
CREATE TABLE IF NOT EXISTS executors (             -- the machines that build and play (hub.py): their last word
    name       TEXT PRIMARY KEY,
    gpu        INTEGER DEFAULT 0,
    engine     TEXT,                                -- the engine image its games run on
    info       TEXT,                                -- JSON: what it said in its last heartbeat
    first_seen TEXT,
    last_seen  TEXT
);
CREATE TABLE IF NOT EXISTS meta (                  -- single values: the rating model in use, the league lines
    key   TEXT PRIMARY KEY,
    value TEXT
);
"""

class LeaseLost(RuntimeError):
    """An executor reports on a game or a build that is no longer its own (it was silent too long and the hub gave
    the work back to the queue)."""


# A seat that needs a GPU, in a game `g`: the version it plays, or the strategy when no version is named
GPU_SEAT_SQL = ("SELECT 1 FROM game_players p LEFT JOIN strategy_versions v ON v.id=p.version_id "
                "LEFT JOIN strategies s ON s.name=p.strategy WHERE p.game_id=g.id AND COALESCE(v.gpu, s.gpu, 0)=1")

RATING_MODEL = "fit-1"      # meta 'rating_model': a database rated otherwise is refitted once (DB.ensure_ratings)

# Columns added after v0.1 (table -> column -> DDL type/default); applied to existing databases.
ADDED_COLUMNS = {
    "strategies": {"owner_id": "INTEGER", "kind": "TEXT DEFAULT 'seed'", "active_version": "INTEGER",
                   "limits": "TEXT", "created_at": "TEXT", "rating_sd": "REAL", "league": "INTEGER",
                   "build_games": "INTEGER DEFAULT 0"},
    "games": {"kind": "TEXT DEFAULT 'sandbox'", "created_by": "INTEGER", "rated": "INTEGER DEFAULT 1",
              "started_at": "TEXT", "engine": "TEXT", "options": "TEXT",
              "executor": "TEXT",       # the machine that plays (played) it; its replay stays there
              "restore_at": "TEXT"},    # someone asked for a replay the hub no longer keeps: the executor uploads it
    "strategy_versions": {"executor": "TEXT"},
    "game_players": {"version_id": "INTEGER", "label": "TEXT"},
}


LADDER_SQL = """SELECT s.*, u.name AS owner_name
    FROM strategies s LEFT JOIN users u ON u.id=s.owner_id
    WHERE s.enabled=1 AND (s.image IS NOT NULL OR s.builtin IS NOT NULL)
    ORDER BY s.rating DESC, s.games DESC, s.name"""


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def ts(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def since(hours: float) -> str:
    return ts(datetime.now(timezone.utc) - timedelta(hours=hours))


def hours_since(stamp: str) -> float:
    """Hours from a db timestamp (UTC) to now."""
    then = datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - then).total_seconds() / 3600


class DB:
    def __init__(self, path: Path | str):
        self.path = str(path)
        self.lock = threading.RLock()
        self.conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None, timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA busy_timeout=30000")
        self.conn.execute("PRAGMA foreign_keys=ON")
        self.conn.executescript(SCHEMA)
        self._migrate()

    def _migrate(self) -> None:
        cols = {r["name"]: (r["type"] or "").upper() for r in self.conn.execute("PRAGMA table_info(games)")}
        if cols.get("seed") == "INTEGER":  # v0.1.0 stored seeds as INTEGER and lost those >= 2**63
            with self.tx() as c:
                c.execute("ALTER TABLE games RENAME COLUMN seed TO seed_old")
                c.execute("ALTER TABLE games ADD COLUMN seed TEXT")
                c.execute("UPDATE games SET seed = CAST(seed_old AS TEXT)")
                c.execute("ALTER TABLE games DROP COLUMN seed_old")
        for table, columns in ADDED_COLUMNS.items():
            present = {r["name"] for r in self.conn.execute(f"PRAGMA table_info({table})")}
            for col, ddl in columns.items():
                if col not in present:
                    with self.tx() as c:
                        c.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")

    @contextmanager
    def tx(self):
        with self.lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                yield self.conn
                self.conn.execute("COMMIT")
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise

    def q(self, sql: str, *params) -> list[sqlite3.Row]:
        with self.lock:
            return self.conn.execute(sql, params).fetchall()

    def one(self, sql: str, *params) -> sqlite3.Row | None:
        rows = self.q(sql, *params)
        return rows[0] if rows else None

    # Users ---------------------------------------------------------------
    def user(self, user_id: int) -> sqlite3.Row | None:
        return self.one("SELECT * FROM users WHERE id=?", user_id)

    def user_by_email(self, email: str) -> sqlite3.Row | None:
        return self.one("SELECT * FROM users WHERE email=?", email)

    def users(self) -> list[sqlite3.Row]:
        return self.q("SELECT u.*, (SELECT COUNT(*) FROM strategies s WHERE s.owner_id=u.id) AS n_strategies "
                      "FROM users u ORDER BY id")

    def create_user(self, email: str, name: str | None, role: str = "user") -> sqlite3.Row:
        with self.tx() as c:
            c.execute("INSERT INTO users(email, name, role, created_at, last_login_at) VALUES (?, ?, ?, ?, ?)",
                      (email, name, role, now(), now()))
        return self.user_by_email(email)

    def touch_login(self, user_id: int, role: str | None = None) -> None:
        with self.tx() as c:
            c.execute("UPDATE users SET last_login_at=? WHERE id=?", (now(), user_id))
            if role:
                c.execute("UPDATE users SET role=? WHERE id=?", (role, user_id))

    def update_user(self, user_id: int, **fields) -> None:
        allowed = {"name", "role", "disabled"}
        bad = set(fields) - allowed
        if bad:
            raise ValueError(f"cannot update {sorted(bad)}")
        if not fields:
            return
        sets = ", ".join(f"{k}=?" for k in fields)
        with self.tx() as c:
            c.execute(f"UPDATE users SET {sets} WHERE id=?", (*fields.values(), user_id))

    # Login codes -----------------------------------------------------------
    def issue_code(self, email: str, code_hash: str, ttl_minutes: int) -> int:
        expires = ts(datetime.now(timezone.utc) + timedelta(minutes=ttl_minutes))
        with self.tx() as c:
            # one live code per address: a new request replaces the previous one
            c.execute("UPDATE login_codes SET used_at=? WHERE email=? AND used_at IS NULL", (now(), email))
            cur = c.execute("INSERT INTO login_codes(email, code_hash, expires_at, created_at) VALUES (?, ?, ?, ?)",
                            (email, code_hash, expires, now()))
            return int(cur.lastrowid)

    def check_code(self, email: str, code_hash: str, max_attempts: int, spend: bool = True) -> bool:
        """True when `code_hash` is the live code of `email`. A wrong answer counts against the code;
        after `max_attempts` wrong answers the code is dead."""
        with self.tx() as c:
            row = c.execute("SELECT * FROM login_codes WHERE email=? AND used_at IS NULL ORDER BY id DESC LIMIT 1",
                            (email,)).fetchone()
            if row is None or row["expires_at"] < now() or row["attempts"] >= max_attempts:
                return False
            if row["code_hash"] != code_hash:
                c.execute("UPDATE login_codes SET attempts=attempts+1 WHERE id=?", (row["id"],))
                return False
            if spend:
                c.execute("UPDATE login_codes SET used_at=? WHERE id=?", (now(), row["id"]))
            return True

    def codes_issued_recently(self, email: str, hours: float = 1) -> int:
        row = self.one("SELECT COUNT(*) AS n FROM login_codes WHERE email=? AND created_at>=?", email, since(hours))
        return int(row["n"]) if row else 0

    # Sessions --------------------------------------------------------------
    def create_session(self, token_hash: str, user_id: int, ttl_days: int, user_agent: str | None,
                       ip: str | None) -> str:
        expires = ts(datetime.now(timezone.utc) + timedelta(days=ttl_days))
        with self.tx() as c:
            c.execute("INSERT INTO sessions(token_hash, user_id, created_at, expires_at, user_agent, ip) "
                      "VALUES (?, ?, ?, ?, ?, ?)", (token_hash, user_id, now(), expires, user_agent, ip))
        return expires

    def session_user(self, token_hash: str) -> sqlite3.Row | None:
        return self.one("SELECT u.* FROM sessions s JOIN users u ON u.id=s.user_id "
                        "WHERE s.token_hash=? AND s.expires_at>? AND u.disabled=0", token_hash, now())

    def delete_session(self, token_hash: str) -> None:
        with self.tx() as c:
            c.execute("DELETE FROM sessions WHERE token_hash=?", (token_hash,))

    def delete_user_sessions(self, user_id: int) -> None:
        with self.tx() as c:
            c.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))

    # API tokens (coding agents) --------------------------------------------
    def create_api_token(self, user_id: int, token_hash: str, label: str | None, max_live: int) -> int | None:
        """A new live token, or None when the user already has `max_live` of them."""
        with self.tx() as c:
            live = c.execute("SELECT COUNT(*) FROM api_tokens WHERE user_id=? AND revoked_at IS NULL",
                             (user_id,)).fetchone()[0]
            if live >= max_live:
                return None
            cur = c.execute("INSERT INTO api_tokens(user_id, token_hash, label, created_at) VALUES (?, ?, ?, ?)",
                            (user_id, token_hash, label, now()))
            return int(cur.lastrowid)

    def api_tokens(self, user_id: int) -> list[sqlite3.Row]:
        """The user's live tokens, newest first."""
        return self.q("SELECT id, label, created_at, last_used_at FROM api_tokens "
                      "WHERE user_id=? AND revoked_at IS NULL ORDER BY id DESC", user_id)

    def revoke_api_token(self, user_id: int, token_id: int) -> bool:
        with self.tx() as c:
            cur = c.execute("UPDATE api_tokens SET revoked_at=? WHERE id=? AND user_id=? AND revoked_at IS NULL",
                            (now(), token_id, user_id))
            return cur.rowcount == 1

    def api_token_user(self, token_hash: str) -> sqlite3.Row | None:
        """The user behind a live token (a disabled user's tokens stop working with the user), plus the
        token's id and last use as `token_id` / `token_last_used`."""
        return self.one("SELECT u.*, t.id AS token_id, t.last_used_at AS token_last_used FROM api_tokens t "
                        "JOIN users u ON u.id=t.user_id WHERE t.token_hash=? AND t.revoked_at IS NULL "
                        "AND u.disabled=0", token_hash)

    def touch_api_token(self, token_id: int) -> None:
        with self.tx() as c:
            c.execute("UPDATE api_tokens SET last_used_at=? WHERE id=?", (now(), token_id))

    # Invites ---------------------------------------------------------------
    def create_invite(self, code: str, created_by: int | None, note: str | None) -> None:
        with self.tx() as c:
            c.execute("INSERT INTO invites(code, created_by, created_at, note) VALUES (?, ?, ?, ?)",
                      (code, created_by, now(), note))

    def invite(self, code: str) -> sqlite3.Row | None:
        return self.one("SELECT * FROM invites WHERE code=?", code)

    def use_invite(self, code: str, user_id: int) -> bool:
        with self.tx() as c:
            cur = c.execute("UPDATE invites SET used_by=?, used_at=? WHERE code=? AND used_by IS NULL",
                            (user_id, now(), code))
            return cur.rowcount == 1

    def invites(self) -> list[sqlite3.Row]:
        return self.q("SELECT i.*, u.email AS used_email FROM invites i LEFT JOIN users u ON u.id=i.used_by "
                      "ORDER BY i.created_at DESC")

    # Strategies ------------------------------------------------------------
    def upsert_strategy(self, s, initial_rating: float) -> None:
        """Seed strategies from strategies/*/strategy.yaml (kind 'seed')."""
        with self.tx() as c:
            c.execute(
                """INSERT INTO strategies(name, title, language, gpu, builtin, enabled, rating, kind, limits, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, 'seed', ?, ?)
                   ON CONFLICT(name) DO UPDATE SET title=excluded.title, language=excluded.language,
                       gpu=excluded.gpu, builtin=excluded.builtin, enabled=excluded.enabled, limits=excluded.limits""",
                (s.name, s.title, s.language, int(s.gpu), s.builtin, int(s.enabled), initial_rating,
                 json.dumps(getattr(s, "limits", None) or {}) if getattr(s, "limits", None) else None, now()),
            )

    def create_user_strategy(self, name: str, owner_id: int, title: str, language: str, gpu: bool,
                             initial_rating: float) -> None:
        with self.tx() as c:
            c.execute("""INSERT INTO strategies(name, title, language, gpu, enabled, rating, kind, owner_id, created_at)
                         VALUES (?, ?, ?, ?, 1, ?, 'user', ?, ?)""",
                      (name, title, language, int(gpu), initial_rating, owner_id, now()))

    def set_image(self, name: str, image: str, build_hash: str) -> None:
        with self.tx() as c:
            c.execute("UPDATE strategies SET image=?, build_hash=?, built_at=? WHERE name=?",
                      (image, build_hash, now(), name))

    def update_strategy(self, name: str, **fields) -> None:
        allowed = {"title", "enabled", "limits", "language", "gpu", "owner_id"}
        bad = set(fields) - allowed
        if bad:
            raise ValueError(f"cannot update {sorted(bad)}")
        if not fields:
            return
        sets = ", ".join(f"{k}=?" for k in fields)
        with self.tx() as c:
            c.execute(f"UPDATE strategies SET {sets} WHERE name=?", (*fields.values(), name))

    def activate_version(self, version_id: int) -> None:
        with self.tx() as c:
            v = c.execute("SELECT * FROM strategy_versions WHERE id=?", (version_id,)).fetchone()
            if v is None or v["status"] != "ok":
                raise ValueError("only a successfully built version can be activated")
            c.execute("UPDATE strategies SET image=?, build_hash=?, built_at=?, active_version=?, language=?, gpu=? "
                      "WHERE name=?", (v["image"], v["build_hash"], now(), v["id"], v["language"], v["gpu"],
                                       v["strategy"]))

    def strategies(self) -> list[sqlite3.Row]:
        return self.q("SELECT * FROM strategies ORDER BY rating DESC, games DESC, name")

    def rename_strategy(self, old: str, new: str) -> list[int]:
        """Rename a strategy everywhere: its row, its versions, the seats and labels of past games.
        Returns the ids of the games touched (their cached previews carry the old label). A row that
        already holds the new name is folded in when it is an unused seed (the usual case: the manifest
        was renamed and the seed sync created a fresh row before the rename)."""
        if old == new:
            return []
        if self.strategy(old) is None:
            raise ValueError(f"no strategy {old!r}")
        with self.tx() as c:
            c.execute("PRAGMA defer_foreign_keys=ON")
            taken = c.execute("SELECT kind, games, active_version, image FROM strategies WHERE name=?", (new,)).fetchone()
            if taken is not None:
                versions = c.execute("SELECT COUNT(*) FROM strategy_versions WHERE strategy=?", (new,)).fetchone()[0]
                seats = c.execute("SELECT COUNT(*) FROM game_players WHERE strategy=?", (new,)).fetchone()[0]
                if taken["kind"] != "seed" or taken["games"] or versions or seats or taken["image"]:
                    raise ValueError(f"{new!r} already exists and has history")
                c.execute("DELETE FROM strategies WHERE name=?", (new,))
            games = [r[0] for r in c.execute("SELECT DISTINCT game_id FROM game_players WHERE strategy=?", (old,))]
            c.execute("UPDATE strategies SET name=? WHERE name=?", (new, old))
            c.execute("UPDATE strategy_versions SET strategy=? WHERE strategy=?", (new, old))
            c.execute("DELETE FROM build_ratings WHERE strategy=?", (new,))
            c.execute("UPDATE build_ratings SET strategy=? WHERE strategy=?", (new, old))
            c.execute("UPDATE game_players SET label=? || substr(label, ?) WHERE strategy=? AND "
                      "(label=? OR label LIKE ?)", (new, len(old) + 1, old, old, old + "-v%"))
            c.execute("UPDATE game_players SET strategy=? WHERE strategy=?", (new, old))
        return games

    def strategy(self, name: str) -> sqlite3.Row | None:
        return self.one("SELECT s.*, u.name AS owner_name, u.email AS owner_email FROM strategies s "
                        "LEFT JOIN users u ON u.id=s.owner_id WHERE s.name=?", name)

    def user_strategies(self, owner_id: int) -> list[sqlite3.Row]:
        return self.q("SELECT * FROM strategies WHERE owner_id=? ORDER BY name", owner_id)

    def runnable_strategies(self) -> list[sqlite3.Row]:
        """Enabled strategies that can take a seat: built-in bots and those with a built image."""
        return self.q("SELECT * FROM strategies WHERE enabled=1 AND (builtin IS NOT NULL OR image IS NOT NULL) "
                      "ORDER BY name")

    def sandbox_games_of_build(self, name: str, image: str | None) -> int:
        """Sandbox games of the ladder's game the strategy played with this image (a new build starts from zero; a
        Round1 game of before the change of 2026-11-29 is not one)."""
        row = self.one("SELECT COUNT(*) AS n FROM game_players p JOIN games g ON g.id=p.game_id "
                       "WHERE p.strategy=? AND p.image IS ? AND g.kind='sandbox' AND g.status IN ('finished','aborted') "
                       f"AND g.format IN ({LADDER_MARKS})", name, image, *LADDER_GAMES)
        return int(row["n"]) if row else 0

    def sandbox_games_since(self, name: str, since: str) -> int:
        """Sandbox games (any seat, running or done) the strategy has been in since `since`, a db timestamp."""
        row = self.one("SELECT COUNT(*) AS n FROM game_players p JOIN games g ON g.id=p.game_id "
                       "WHERE p.strategy=? AND g.kind='sandbox' AND g.status IN ('running','finished','aborted') "
                       "AND g.created_at>=?", name, since)
        return int(row["n"]) if row else 0

    def sandbox_build_stats(self, name: str, image: str | None) -> dict:
        """The sandbox games of one build: `formats` {format: games, the running ones too; a game under a name of
        2020 under the format it is today, Round1 under its own name}, `first_at` the time of the first."""
        rows = self.q("SELECT g.format, COUNT(DISTINCT g.id) AS n, MIN(g.created_at) AS first_at "
                      "FROM game_players p JOIN games g ON g.id=p.game_id WHERE p.strategy=? AND p.image IS ? "
                      "AND g.kind='sandbox' AND g.status IN ('running','finished','aborted') GROUP BY g.format",
                      name, image)
        formats: dict[str, int] = {}
        for r in rows:
            fmt = SAME_GAME.get(r["format"], r["format"])
            formats[fmt] = formats.get(fmt, 0) + int(r["n"])
        return {"formats": formats, "first_at": min((r["first_at"] for r in rows if r["first_at"]), default=None)}

    def sandbox_state(self, worker_cfg: dict, name: str, image: str | None) -> dict:
        """Where one strategy stands in the sandbox's rhythm: `games` of the build that plays now, `placing` (the
        placement games it still has to play), `interval_hours` between its games once placed (None: no more games),
        `overdue` (hours past that interval; None while placing or without an interval), `formats` (its games per
        format) and `last_game_at`."""
        per_build = int(worker_cfg.get("sandbox_games_per_build") or 0)
        base = float(worker_cfg.get("sandbox_interval_hours") or 0)
        cap = float(worker_cfg.get("sandbox_interval_max_hours") or 24)
        games = self.sandbox_games_of_build(name, image)
        stats = self.sandbox_build_stats(name, image)
        placing = max(0, per_build - games)
        last = self.sandbox_last_game_at(name)
        interval = overdue = None
        if base > 0:
            weeks = int(hours_since(stats["first_at"]) // (24 * 7)) if stats["first_at"] else 0
            interval = interval_hours(base, max(base, cap), weeks)
            if not placing:
                overdue = hours_since(last) - interval if last else 0.0
        return {"games": games, "placing": placing, "interval_hours": interval, "overdue": overdue,
                "formats": stats["formats"], "last_game_at": last}

    def sandbox_states(self, worker_cfg: dict, builds: list) -> dict[str, dict]:
        """sandbox_state of several (name, image) builds at once: one call for an executor over the net."""
        return {name: self.sandbox_state(worker_cfg, name, image) for name, image in builds}

    def sandbox_last_game_at(self, name: str) -> str | None:
        """When the strategy's latest sandbox game was started (any seat, running or done)."""
        row = self.one("SELECT g.created_at FROM game_players p JOIN games g ON g.id=p.game_id WHERE p.strategy=? "
                       "AND g.kind='sandbox' AND g.status IN ('running','finished','aborted') "
                       "ORDER BY p.game_id DESC LIMIT 1", name)
        return row["created_at"] if row else None

    def sandbox_duels(self, name: str, image: str | None, formats: list[str]) -> dict[str, int]:
        """How often one build has met each strategy in the sandbox games of `formats` (the one-on-one ones)."""
        if not formats:
            return {}
        marks = ",".join("?" * len(formats))
        rows = self.q("SELECT o.strategy, COUNT(DISTINCT g.id) AS n FROM game_players p JOIN games g ON g.id=p.game_id "
                      "JOIN game_players o ON o.game_id=g.id AND o.slot<>p.slot WHERE p.strategy=? AND p.image IS ? "
                      f"AND g.kind='sandbox' AND g.format IN ({marks}) AND g.status IN ('running','finished','aborted') "
                      "AND o.strategy IS NOT NULL GROUP BY o.strategy", name, image, *formats)
        return {r["strategy"]: int(r["n"]) for r in rows}

    def reset_ratings(self, initial: float) -> None:
        with self.tx() as c:
            c.execute("UPDATE strategies SET rating=?, rating_sd=NULL, league=NULL, build_games=0, games=0, wins=0, "
                      "crashes=0, points=0, place_sum=0", (initial,))
            c.execute("DELETE FROM build_ratings")
            c.execute("DELETE FROM meta WHERE key='leagues'")
            c.execute("UPDATE games SET rated=0 WHERE rated=1")    # the fit reads every rated game: these no longer count

    # Ratings: one fit over every rated game (rating.fit) ---------------------
    def meta(self, key: str) -> str | None:
        row = self.one("SELECT value FROM meta WHERE key=?", key)
        return row["value"] if row else None

    @staticmethod
    def _set_meta(c, key: str, value: str) -> None:
        c.execute("INSERT INTO meta(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                  (key, value))

    @staticmethod
    def _rated_seats(c) -> list[sqlite3.Row]:
        """Every seat of every rated game, by game. `image` names the build in the seat: the strategy's image, or
        for a built-in bot the engine the game was played on (the bot is a part of the engine, and changes with it)."""
        return c.execute("SELECT p.game_id, p.slot, p.strategy, COALESCE(p.image, g.engine, '') AS image, p.place "
                         "FROM game_players p JOIN games g ON g.id=p.game_id "
                         "WHERE g.rated=1 AND g.status='finished' AND p.strategy IS NOT NULL "
                         "ORDER BY p.game_id, p.slot").fetchall()

    @staticmethod
    def _build_rating(c, strategy: str, image: str, initial: float) -> float:
        """What a build is rated before a game: its own rating, or for a build without games the rating its strategy
        stands at (the build before it), or the initial one."""
        row = c.execute("SELECT rating FROM build_ratings WHERE strategy=? AND image=?", (strategy, image)).fetchone()
        if row is None:
            row = c.execute("SELECT rating FROM strategies WHERE name=?", (strategy,)).fetchone()
        return float(row["rating"]) if row is not None and row["rating"] is not None else initial

    def _rerate(self, c, rating_cfg: dict) -> dict:
        """Fit every build to every rated game and store the result: build_ratings, and on each strategy the rating
        and standard error of the build that plays for it now. Returns the ratings by (strategy, image or '')."""
        duels: dict[tuple, list[float]] = {}
        builds: dict[tuple, list[int]] = {}         # build -> [first game, games]
        game, seats = None, []

        def close() -> None:
            for a, b, score, weight in R.game_duels(seats):
                entry = duels.setdefault((a, b) if a <= b else (b, a), [0.0, 0.0])
                entry[0] += score if a <= b else weight - score
                entry[1] += weight
            for key in {k for k, _ in seats}:
                builds.setdefault(key, [game, 0])[1] += 1

        for row in self._rated_seats(c):
            if row["game_id"] != game:
                if seats:
                    close()
                game, seats = row["game_id"], []
            seats.append(((row["strategy"], row["image"]), row["place"]))
        if seats:
            close()
        chains: dict[str, list[tuple]] = {}
        for key in sorted(builds, key=lambda k: builds[k][0]):
            chains.setdefault(key[0], []).append(key)
        active = {}                                 # the build that plays for a strategy now
        for s in c.execute("SELECT name, image, builtin FROM strategies").fetchall():
            if s["image"]:
                key = active[s["name"]] = (s["name"], s["image"])
                if key not in builds:               # it has not played yet: the last of its chain
                    chains.setdefault(s["name"], []).append(key)
            elif s["name"] in chains:               # a built-in bot, or no image at hand: the build that played last
                active[s["name"]] = chains[s["name"]][-1]
            elif s["builtin"]:
                active[s["name"]] = (s["name"], "")
                chains[s["name"]] = [active[s["name"]]]
        start = {(r["strategy"], r["image"]): r["rating"] for r in c.execute("SELECT * FROM build_ratings").fetchall()}
        ratings, sds = R.fit([(a, b, v[0], v[1]) for (a, b), v in duels.items()], chains.values(), rating_cfg, start)
        c.execute("DELETE FROM build_ratings")
        c.executemany("INSERT INTO build_ratings(strategy, image, rating, sd, games, first_game) VALUES (?, ?, ?, ?, ?, ?)",
                      [(k[0], k[1], ratings[k], sds[k], builds.get(k, [None, 0])[1], builds.get(k, [None, 0])[0])
                       for k in ratings])
        for name, key in active.items():
            c.execute("UPDATE strategies SET rating=?, rating_sd=?, build_games=? WHERE name=?",
                      (ratings[key], sds[key], builds.get(key, [None, 0])[1], name))
        return ratings

    def rerate(self, rating_cfg: dict, history: bool = False) -> int:
        """Fit the ratings anew from the games. With `history`, also what every rated game shows as the rating before
        and after it: the games are fitted again one after another, as they were played. Returns the builds rated."""
        initial = float(rating_cfg.get("initial", 1200))
        with self.tx() as c:
            if history:
                c.execute("DELETE FROM build_ratings")
                duels: dict[tuple, list[float]] = {}
                chains: dict[str, list[tuple]] = {}
                ratings: dict[tuple, float] = {}
                by_game: dict[int, list] = {}
                for row in self._rated_seats(c):
                    by_game.setdefault(row["game_id"], []).append(row)
                for game_id, rows in by_game.items():
                    seats = [((r["strategy"], r["image"]), r["place"]) for r in rows]
                    before = {}
                    for key, _ in seats:
                        chain = chains.setdefault(key[0], [])
                        if key not in chain:
                            chain.append(key)
                        before[key] = ratings.get(key, ratings[chain[-2]] if len(chain) > 1 else initial)
                    for a, b, score, weight in R.game_duels(seats):
                        entry = duels.setdefault((a, b) if a <= b else (b, a), [0.0, 0.0])
                        entry[0] += score if a <= b else weight - score
                        entry[1] += weight
                    ratings, _ = R.fit([(a, b, v[0], v[1]) for (a, b), v in duels.items()], chains.values(),
                                       rating_cfg, ratings)
                    for r in rows:
                        key = (r["strategy"], r["image"])
                        c.execute("UPDATE game_players SET rating_before=?, rating_after=? WHERE game_id=? AND slot=?",
                                  (before[key], ratings[key], game_id, r["slot"]))
                c.executemany("INSERT INTO build_ratings(strategy, image, rating) VALUES (?, ?, ?)",
                              [(k[0], k[1], v) for k, v in ratings.items()])       # where the last fit starts from
            fitted = self._rerate(c, rating_cfg)
            self._set_meta(c, "rating_model", RATING_MODEL)
        return len(fitted)

    def unrate_format(self, fmt: str, rating_cfg: dict) -> int:
        """Take the rated games of one format out of the ladder: they stay in the history and no longer count. The
        statistics of the strategies are counted anew from the games that still do, and the ratings fitted anew,
        with their history. Returns the games taken out."""
        with self.tx() as c:
            games = c.execute("UPDATE games SET rated=0 WHERE rated=1 AND format=?", (fmt,)).rowcount
            c.execute("UPDATE game_players SET rating_before=NULL, rating_after=NULL WHERE game_id IN "
                      "(SELECT id FROM games WHERE format=? AND rated=0)", (fmt,))
            c.execute("""UPDATE strategies SET (games, wins, crashes, points, place_sum) =
                         (SELECT COUNT(*), COALESCE(SUM(p.place=1), 0), COALESCE(SUM(COALESCE(p.crashed, 0)), 0),
                                 COALESCE(SUM(p.points), 0), COALESCE(SUM(p.place), 0)
                          FROM game_players p JOIN games g ON g.id=p.game_id
                          WHERE p.strategy=strategies.name AND g.rated=1 AND g.status='finished')""")
        self.rerate(rating_cfg, history=True)
        return games

    def ensure_ratings(self, rating_cfg: dict) -> bool:
        """A database whose ratings were kept another way (the Elo of the first versions) is fitted once, its
        history too. True when that was done."""
        if self.meta("rating_model") == RATING_MODEL:
            return False
        self.rerate(rating_cfg, history=True)
        return True

    # Leagues (leagues.py) ----------------------------------------------------
    def league_state(self) -> dict:
        """{lines: the lines between the leagues, the highest first; at: when they were drawn; week}."""
        try:
            state = json.loads(self.meta("leagues") or "{}")
        except ValueError:
            state = {}
        return {"lines": [float(x) for x in state.get("lines") or []], "at": state.get("at"), "week": state.get("week")}

    def update_leagues(self, leagues_cfg: dict, force: bool = False, at: datetime | None = None) -> dict:
        """Place the strategies in their leagues. The lines are drawn anew once a week (the first update of an ISO
        week, UTC), with `force`, and after every game while the ladder has fewer leagues than `leagues.count`; in
        between they stay, and a strategy moves when its settled rating is past a line by `leagues.margin`. A rating
        is settled when its build has played `leagues.settled_games` rated games: until then a strategy keeps the
        league it has, and a new one has none. Returns the league state."""
        count = max(1, int(leagues_cfg.get("count", 3)))
        settled_games = int(leagues_cfg.get("settled_games", 30))
        margin = float(leagues_cfg.get("margin", 40))
        min_size = int(leagues_cfg.get("min_size", 1))
        year, week, _ = (at or datetime.now(timezone.utc)).isocalendar()
        this_week = f"{year}-W{week:02d}"
        state = self.league_state()
        rows = self.leaderboard()
        settled = [r for r in rows if r["rating"] is not None and r["build_games"] >= settled_games]
        redraw = force or state["week"] != this_week or len(state["lines"]) < count - 1
        lines = L.lines([r["rating"] for r in settled], count, min_size) if redraw else state["lines"]
        moves = []
        for r in rows:
            if r["rating"] is not None and r["build_games"] >= settled_games:
                league = L.place(r["rating"], lines, r["league"], margin)
            elif r["league"] is not None and r["league"] > len(lines):
                league = len(lines)                 # a league that is no more: its strategies stand in the last one
            else:
                continue                            # still placing: the league it has, or none yet
            if league != r["league"]:
                moves.append((league, r["name"]))
        if not moves and lines == state["lines"] and state["week"] == this_week:
            return state
        state = {"lines": lines, "at": now() if redraw else state["at"], "week": this_week}
        with self.tx() as c:
            c.executemany("UPDATE strategies SET league=? WHERE name=?", moves)
            self._set_meta(c, "leagues", json.dumps(state))
        return state

    def leaderboard(self) -> list[sqlite3.Row]:
        """The ladder, best first. A row's `build_games` are the rated games of the build that plays now."""
        return self.q(LADDER_SQL)

    # Strategy versions -----------------------------------------------------
    def create_version(self, strategy: str, created_by: int | None, source_kind: str, source: str | None,
                       git_ref: str | None, language: str, gpu: bool, merge: bool, include: list[str] | None,
                       note: str | None) -> int:
        with self.tx() as c:
            row = c.execute("SELECT COALESCE(MAX(number), 0) AS n FROM strategy_versions WHERE strategy=?",
                            (strategy,)).fetchone()
            number = int(row["n"]) + 1
            cur = c.execute(
                """INSERT INTO strategy_versions(strategy, number, source_kind, source, git_ref, language, gpu, merge,
                   include, note, status, created_by, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'queued', ?, ?)""",
                (strategy, number, source_kind, source, git_ref, language, int(gpu), int(merge),
                 json.dumps(include) if include else None, note, created_by, now()))
            return int(cur.lastrowid)

    def version(self, version_id: int) -> sqlite3.Row | None:
        return self.one("SELECT * FROM strategy_versions WHERE id=?", version_id)

    def versions(self, strategy: str) -> list[sqlite3.Row]:
        return self.q("SELECT * FROM strategy_versions WHERE strategy=? ORDER BY number DESC", strategy)

    def version_by_image(self, strategy: str, image: str, before: str | None) -> sqlite3.Row | None:
        """The version a seat played when it was seated by name (no version_id): the newest one built into
        that image before the game (an unchanged build context reuses the image of an earlier version)."""
        return self.one("SELECT * FROM strategy_versions WHERE strategy=? AND image=? AND created_at<=? "
                        "ORDER BY id DESC LIMIT 1", strategy, image, before or "9999")

    def ok_versions(self, strategy: str) -> list[sqlite3.Row]:
        return self.q("SELECT * FROM strategy_versions WHERE strategy=? AND status='ok' ORDER BY number DESC", strategy)

    def next_queued_version(self, gpu: bool = True, gpu_only: bool = False) -> sqlite3.Row | None:
        """The oldest queued version a builder takes: a GPU version needs a machine with a GPU (`gpu`), and one
        that builds only those (`gpu_only`) takes no other."""
        return self.one("SELECT * FROM strategy_versions WHERE status='queued' AND (gpu=1 OR NOT ?) "
                        "AND (gpu=0 OR ?) ORDER BY id LIMIT 1", int(bool(gpu_only)), int(bool(gpu)))

    def build_queue(self) -> list[sqlite3.Row]:
        return self.q("SELECT * FROM strategy_versions WHERE status IN ('queued', 'building') ORDER BY id")

    def start_version(self, version_id: int, executor: str | None = None) -> bool:
        """Take a queued version for building; False when another builder took it first."""
        with self.tx() as c:
            cur = c.execute("UPDATE strategy_versions SET status='building', started_at=?, error=NULL, executor=? "
                            "WHERE id=? AND status='queued'", (now(), executor, version_id))
            return cur.rowcount == 1

    def finish_version(self, version_id: int, status: str, image: str | None = None, build_hash: str | None = None,
                       error: str | None = None, log_path: str | None = None, commit_hash: str | None = None,
                       executor: str | None = None) -> bool:
        """Record a build. With `executor`, only while that machine still holds it (a machine that was silent
        too long lost it to the queue, hub.Hub.expire): False and nothing changed otherwise."""
        with self.tx() as c:
            cur = c.execute("""UPDATE strategy_versions SET status=?, image=?, build_hash=?, error=?, log_path=?,
                         commit_hash=COALESCE(?, commit_hash), finished_at=? WHERE id=?"""
                            + (" AND status='building' AND executor=?" if executor else ""),
                            (status, image, build_hash, error, log_path, commit_hash, now(), version_id)
                            + ((executor,) if executor else ()))
            if cur.rowcount != 1:
                return False
        if status == "ok":
            self.activate_version(version_id)
        return True

    def abort_stale_builds(self, executor: str | None = None) -> int:
        """Builds left 'building' by a builder that stopped (restarted, switched off, silent too long): back in the
        queue, to be built again. `executor` limits it to that machine's builds (None: every build)."""
        with self.tx() as c:
            cur = c.execute("UPDATE strategy_versions SET status='queued', started_at=NULL, executor=NULL "
                            "WHERE status='building'" + (" AND executor=?" if executor else ""),
                            (executor,) if executor else ())
            return cur.rowcount

    def user_pending_versions(self, user_id: int) -> int:
        row = self.one("SELECT COUNT(*) AS n FROM strategy_versions WHERE created_by=? AND status IN ('queued','building')",
                       user_id)
        return int(row["n"]) if row else 0

    def user_versions_today(self, user_id: int) -> int:
        row = self.one("SELECT COUNT(*) AS n FROM strategy_versions WHERE created_by=? AND created_at>=?",
                       user_id, since(24))
        return int(row["n"]) if row else 0

    def user_pending_version_rows(self, user_id: int) -> list[sqlite3.Row]:
        return self.q("SELECT * FROM strategy_versions WHERE created_by=? AND status IN ('queued','building') "
                      "ORDER BY id", user_id)

    def versions_ahead(self, version_id: int) -> int:
        """Versions the builder takes before this one (it builds one at a time, oldest first)."""
        row = self.one("SELECT COUNT(*) AS n FROM strategy_versions WHERE status IN ('queued','building') AND id<?",
                       version_id)
        return int(row["n"]) if row else 0

    # Games -----------------------------------------------------------------
    def create_game(self, fmt: str, seed: int | None, tag: str | None = None, kind: str = "sandbox",
                    created_by: int | None = None, rated: bool = True, status: str = "running",
                    executor: str | None = None, options: dict | None = None) -> int:
        """`options`: a custom game's own start (config.game_options); such a game is never rated."""
        options = game_options(options)
        with self.tx() as c:
            cur = c.execute(
                "INSERT INTO games(format, seed, status, tag, created_at, kind, created_by, rated, started_at, executor, "
                "options) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (fmt, None if seed is None else str(seed), status, tag, now(), kind, created_by,
                 int(rated and options is None), now() if status == "running" else None, executor,
                 json.dumps(options) if options else None))
            return int(cur.lastrowid)

    def queue_game(self, fmt: str, seed: int | None, created_by: int | None, seats: list[dict], kind: str = "custom",
                   rated: bool = False, tag: str | None = None, options: dict | None = None) -> int:
        """A game to be played by the worker. `seats`: dicts with slot, strategy, version_id, image, label."""
        game_id = self.create_game(fmt, seed, tag or kind, kind, created_by, rated, status="queued", options=options)
        with self.tx() as c:
            for s in seats:
                c.execute("INSERT INTO game_players(game_id, slot, strategy, image, version_id, label) VALUES (?, ?, ?, ?, ?, ?)",
                          (game_id, s["slot"], s.get("strategy"), s.get("image"), s.get("version_id"), s.get("label")))
        return game_id

    def next_queued_game(self, gpu: bool = True, gpu_only: bool = False) -> sqlite3.Row | None:
        """The oldest queued game; without `gpu` the oldest with no GPU strategy in it, with `gpu_only` the oldest
        with one (a machine kept for the GPU)."""
        return self.one("SELECT * FROM games g WHERE status='queued' AND (? OR NOT EXISTS (" + GPU_SEAT_SQL + ")) "
                        "AND (NOT ? OR EXISTS (" + GPU_SEAT_SQL + ")) ORDER BY id LIMIT 1",
                        int(bool(gpu)), int(bool(gpu_only)))

    def gpu_waiting(self) -> dict:
        """Work only a machine with a GPU takes: queued GPU versions and queued games with a GPU seat."""
        versions = self.q("SELECT id, strategy, number, created_at FROM strategy_versions WHERE status='queued' "
                          "AND gpu=1 ORDER BY id")
        games = self.q("SELECT id, created_at FROM games g WHERE status='queued' AND EXISTS (" + GPU_SEAT_SQL + ") "
                       "ORDER BY id")
        return {"versions": [dict(v) for v in versions], "games": [dict(g) for g in games]}

    def set_game_engine(self, game_id: int, engine: str) -> None:
        with self.tx() as c:
            c.execute("UPDATE games SET engine=? WHERE id=?", (engine, game_id))

    def claim_game(self, game_id: int, executor: str | None = None) -> bool:
        with self.tx() as c:
            cur = c.execute("UPDATE games SET status='running', started_at=?, executor=? WHERE id=? AND status='queued'",
                            (now(), executor, game_id))
            return cur.rowcount == 1

    def game_queue(self) -> list[sqlite3.Row]:
        return self.q("SELECT * FROM games WHERE status IN ('queued', 'running') ORDER BY id")

    def user_pending_games(self, user_id: int) -> int:
        row = self.one("SELECT COUNT(*) AS n FROM games WHERE created_by=? AND status IN ('queued','running')", user_id)
        return int(row["n"]) if row else 0

    def user_games_today(self, user_id: int) -> int:
        row = self.one("SELECT COUNT(*) AS n FROM games WHERE created_by=? AND created_at>=?", user_id, since(24))
        return int(row["n"]) if row else 0

    def user_pending_game_rows(self, user_id: int) -> list[sqlite3.Row]:
        return self.q("SELECT * FROM games WHERE created_by=? AND status IN ('queued','running') ORDER BY id", user_id)

    def games_ahead(self, game_id: int) -> int:
        """Queued games the worker plays before this one (queued games go oldest first)."""
        row = self.one("SELECT COUNT(*) AS n FROM games WHERE status='queued' AND id<?", game_id)
        return int(row["n"]) if row else 0

    def finish_game(self, game_id: int, status: str, error: str | None, duration_sec: float, seed: int | None,
                    seats: list[dict], rating_cfg: dict, points_table: list[int], rated: bool = True,
                    leagues_cfg: dict | None = None, executor: str | None = None) -> list[dict]:
        """Store per-seat results and, for a finished rated game, the statistics and the ratings: every build is
        fitted again with this game among the others (and with `leagues_cfg` the leagues follow).
        `seats`: dicts with slot, strategy (None for an Empty seat), image, score, crashed, comment, cpu_sec,
        version_id, label. With `executor`, only while that machine holds the game (else LeaseLost)."""
        scores = [float(s.get("score") or 0) for s in seats]
        places = R.placements(scores)
        pts = R.points(places, points_table)
        initial = float(rating_cfg.get("initial", 1200))
        with self.tx() as c:
            game = c.execute("SELECT engine, status, executor, rated FROM games WHERE id=?", (game_id,)).fetchone()
            if executor and (game is None or game["status"] != "running" or game["executor"] != executor):
                raise LeaseLost(f"game {game_id} is no longer {executor}'s to finish")
            # the fit reads the games the table says are rated: a game it does not (one with options) counts for nobody
            update_stats = rated and status == "finished" and (game is None or bool(game["rated"]))
            rated_idx = [i for i, s in enumerate(seats) if s.get("strategy")] if update_stats else []
            engine = (game["engine"] if game is not None else None) or ""
            build = {i: (seats[i]["strategy"], seats[i].get("image") or engine) for i in rated_idx}
            before = {i: self._build_rating(c, *build[i], initial) for i in rated_idx}
            for i, s in enumerate(seats):
                c.execute(
                    """INSERT OR REPLACE INTO game_players(game_id, slot, strategy, image, score, place, points,
                       crashed, comment, cpu_sec, rating_before, rating_after, version_id, label)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (game_id, s["slot"], s.get("strategy"), s.get("image"), int(scores[i]), places[i], pts[i],
                     int(bool(s.get("crashed"))), s.get("comment"), s.get("cpu_sec"), before.get(i), before.get(i),
                     s.get("version_id"), s.get("label")),
                )
                if i in before:
                    c.execute(
                        """UPDATE strategies SET games=games+1, wins=wins+?, crashes=crashes+?,
                           points=points+?, place_sum=place_sum+? WHERE name=?""",
                        (int(places[i] == 1), int(bool(s.get("crashed"))), pts[i], places[i], s["strategy"]),
                    )
            c.execute("UPDATE games SET status=?, error=?, finished_at=?, duration_sec=?, seed=? WHERE id=?",
                      (status, error, now(), duration_sec, None if seed is None else str(seed), game_id))
            after = dict(before)
            if rated_idx:                           # the game is in the table now: fit it with all the others
                fitted = self._rerate(c, rating_cfg)
                for i in rated_idx:
                    after[i] = fitted.get(build[i], before[i])
                    c.execute("UPDATE game_players SET rating_after=? WHERE game_id=? AND slot=?",
                              (after[i], game_id, seats[i]["slot"]))
            out = [{**s, "score": int(scores[i]), "place": places[i], "points": pts[i],
                    "rating_before": before.get(i), "rating_after": after.get(i)} for i, s in enumerate(seats)]
        if rated_idx and leagues_cfg is not None:
            self.update_leagues(leagues_cfg)
        return out

    def mark_error(self, game_id: int, error: str, executor: str | None = None) -> None:
        with self.tx() as c:
            c.execute("UPDATE games SET status='error', error=?, finished_at=? WHERE id=?"
                      + (" AND status='running' AND executor=?" if executor else ""),
                      (error, now(), game_id) + ((executor,) if executor else ()))

    def abort_stale_running(self, executor: str | None = None) -> int:
        """Games left 'running' by a player that stopped (restarted, switched off, silent too long; `executor`
        limits it to that machine's games, None: every game). A queued game (its seats were chosen when it was
        queued: custom games) goes back to the queue and is played again; a sandbox game, made up on the spot,
        ends as an error and counts for nobody."""
        only = (" AND executor=?", (executor,)) if executor else ("", ())
        with self.tx() as c:
            back = c.execute("UPDATE games SET status='queued', started_at=NULL, executor=NULL, engine=NULL, error=NULL "
                             "WHERE status='running' AND EXISTS (SELECT 1 FROM game_players p WHERE p.game_id=games.id)"
                             + only[0], only[1]).rowcount
            dead = c.execute("UPDATE games SET status='error', error='the game server stopped during the game', "
                             "finished_at=? WHERE status='running'" + only[0], (now(),) + only[1]).rowcount
            return back + dead

    # Executors (hub.py) ------------------------------------------------------
    def heartbeat(self, name: str, gpu: bool, engine: str | None, info: dict) -> None:
        with self.tx() as c:
            c.execute("INSERT INTO executors(name, gpu, engine, info, first_seen, last_seen) VALUES (?, ?, ?, ?, ?, ?) "
                      "ON CONFLICT(name) DO UPDATE SET gpu=excluded.gpu, engine=excluded.engine, info=excluded.info, "
                      "last_seen=excluded.last_seen", (name, int(bool(gpu)), engine, json.dumps(info), now(), now()))

    def executors(self) -> list[sqlite3.Row]:
        return self.q("SELECT * FROM executors ORDER BY name")

    def executors_silent(self, seconds: float) -> list[str]:
        """Machines that hold running games or builds and have not been heard of for `seconds`."""
        cut = ts(datetime.now(timezone.utc) - timedelta(seconds=seconds))
        rows = self.q("SELECT name FROM executors WHERE last_seen<? AND (name IN (SELECT executor FROM games WHERE "
                      "status='running') OR name IN (SELECT executor FROM strategy_versions WHERE status='building'))",
                      cut)
        return [r["name"] for r in rows]

    def request_restore(self, game_id: int) -> None:
        with self.tx() as c:
            c.execute("UPDATE games SET restore_at=COALESCE(restore_at, ?) WHERE id=?", (now(), game_id))

    def restore_requests(self, executor: str) -> list[int]:
        return [r["id"] for r in self.q("SELECT id FROM games WHERE restore_at IS NOT NULL AND executor=? ORDER BY id",
                                        executor)]

    def restored(self, game_id: int) -> None:
        with self.tx() as c:
            c.execute("UPDATE games SET restore_at=NULL WHERE id=?", (game_id,))

    def games(self, limit: int = 50, offset: int = 0, kind: str | None = None, strategy: str | None = None,
              user_id: int | None = None, status: str | None = None) -> list[sqlite3.Row]:
        where, params = [], []
        if kind:
            where.append("g.kind=?")
            params.append(kind)
        if status:
            where.append("g.status=?")
            params.append(status)
        if user_id is not None:
            where.append("(g.created_by=? OR g.id IN (SELECT p.game_id FROM game_players p JOIN strategies s "
                         "ON s.name=p.strategy WHERE s.owner_id=?))")
            params += [user_id, user_id]
        if strategy:
            where.append("g.id IN (SELECT game_id FROM game_players WHERE strategy=?)")
            params.append(strategy)
        sql = "SELECT g.* FROM games g" + (" WHERE " + " AND ".join(where) if where else "") + \
              " ORDER BY g.id DESC LIMIT ? OFFSET ?"
        return self.q(sql, *params, limit, offset)

    def game(self, game_id: int):
        game = self.one("SELECT g.*, u.name AS creator_name FROM games g LEFT JOIN users u ON u.id=g.created_by "
                        "WHERE g.id=?", game_id)
        players = self.q("SELECT p.*, s.owner_id FROM game_players p LEFT JOIN strategies s ON s.name=p.strategy "
                         "WHERE p.game_id=? ORDER BY p.slot", game_id)
        return game, players

    def game_players_for(self, game_ids: list[int]) -> dict[int, list[sqlite3.Row]]:
        if not game_ids:
            return {}
        marks = ",".join("?" * len(game_ids))
        rows = self.q(f"SELECT * FROM game_players WHERE game_id IN ({marks}) ORDER BY game_id, slot", *game_ids)
        out: dict[int, list] = {}
        for r in rows:
            out.setdefault(r["game_id"], []).append(r)
        return out

    def strategy_games(self, name: str, limit: int = 100) -> list[sqlite3.Row]:
        return self.q(
            """SELECT g.*, p.slot, p.score, p.place, p.points, p.crashed, p.comment, p.cpu_sec,
                      p.rating_before, p.rating_after, p.version_id, p.label
               FROM game_players p JOIN games g ON g.id = p.game_id
               WHERE p.strategy=? ORDER BY g.id DESC LIMIT ?""", name, limit)

    def featured_games(self, limit: int = 8) -> list[sqlite3.Row]:
        """Finished games worth showing on the cover: many real (non built-in) strategies, long, recent."""
        return self.q(
            """SELECT g.*, (SELECT COUNT(*) FROM game_players p JOIN strategies s ON s.name=p.strategy
                            WHERE p.game_id=g.id AND s.builtin IS NULL) AS real_players
               FROM games g WHERE g.status='finished'
               ORDER BY real_players DESC, g.duration_sec DESC, g.id DESC LIMIT ?""", limit)

    def stats(self) -> dict:
        row = self.one("SELECT COUNT(*) AS n, SUM(status='finished') AS finished, SUM(status='running') AS running, "
                       "SUM(status='queued') AS queued FROM games")
        return dict(row) if row else {"n": 0, "finished": 0, "running": 0, "queued": 0}

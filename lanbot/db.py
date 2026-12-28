"""SQLite storage. Thin data access only; the rules live in service.py."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id             INTEGER PRIMARY KEY,
    guild_id       INTEGER NOT NULL,
    channel_id     INTEGER NOT NULL,
    name           TEXT    NOT NULL,
    phase          TEXT    NOT NULL DEFAULT 'suggest'
                   CHECK (phase IN ('suggest', 'planning', 'playing', 'ended')),
    ratings_public INTEGER NOT NULL DEFAULT 0,
    slot_minutes   INTEGER,
    -- The outline: when suggestions close, and when the LAN starts and ends (unix times).
    suggestions_end INTEGER,
    lan_start      INTEGER,
    lan_end        INTEGER,
    start_warned   INTEGER NOT NULL DEFAULT 0,
    -- 1: games can be suggested until the LAN ends, and all of them go into the pool.
    open_mode      INTEGER NOT NULL DEFAULT 0,
    -- 1: started without a schedule; each game's time box is added once the one before is picked.
    game_by_game   INTEGER NOT NULL DEFAULT 0,
    ended_at       INTEGER,
    -- The summary posted at the end, kept up to date while feedback is open, and the
    -- feedback message below it.
    summary_channel_id  INTEGER,
    summary_message_id  INTEGER,
    feedback_message_id INTEGER,
    -- 1 once players were reminded that feedback closes, and told that it has closed.
    feedback_reminded   INTEGER NOT NULL DEFAULT 0,
    feedback_closed     INTEGER NOT NULL DEFAULT 0,
    created_at     INTEGER NOT NULL
);
-- At most one LAN that is not ended per server.
CREATE UNIQUE INDEX IF NOT EXISTS one_open_session_per_guild
    ON sessions (guild_id) WHERE phase != 'ended';

CREATE TABLE IF NOT EXISTS games (
    id           INTEGER PRIMARY KEY,
    session_id   INTEGER NOT NULL REFERENCES sessions (id),
    name         TEXT    NOT NULL,
    norm_name    TEXT    NOT NULL,
    suggested_by INTEGER NOT NULL,
    message_id   INTEGER,
    in_pool      INTEGER NOT NULL DEFAULT 0,
    link         TEXT,
    genres       TEXT,
    modes        TEXT,
    image_url    TEXT,
    max_players  INTEGER,
    play_minutes INTEGER,
    card_version INTEGER NOT NULL DEFAULT 0,
    UNIQUE (session_id, norm_name)
);

CREATE TABLE IF NOT EXISTS votes (
    game_id INTEGER NOT NULL REFERENCES games (id),
    user_id INTEGER NOT NULL,
    kind    TEXT    NOT NULL CHECK (kind IN ('up', 'down', 'veto')),
    PRIMARY KEY (game_id, user_id)
);

CREATE TABLE IF NOT EXISTS slots (
    id                INTEGER PRIMARY KEY,
    session_id        INTEGER NOT NULL REFERENCES sessions (id),
    starts_at         INTEGER NOT NULL,
    ends_at           INTEGER NOT NULL,
    game_id           INTEGER REFERENCES games (id),
    resolved          INTEGER NOT NULL DEFAULT 0,
    vote_message_id   INTEGER,
    rating_message_id INTEGER,
    -- The game length the box was fitted to when its game was picked.
    fitted_minutes    INTEGER,
    -- 1 once the box's end was changed while its game ran (/slot edit, /slot next).
    adjusted          INTEGER NOT NULL DEFAULT 0,
    -- Game by game: 1 once an admin started the box's game with /slot start.
    released          INTEGER NOT NULL DEFAULT 0,
    -- When the game was cancelled (/slot cancel), e.g. because of technical problems.
    cancelled_at      INTEGER,
    -- 1 if the cancelled game can be voted for again at this LAN.
    play_again        INTEGER NOT NULL DEFAULT 0,
    -- The game an admin picked with /slot start, instead of the vote's winner.
    chosen_game_id    INTEGER REFERENCES games (id),
    -- 1 once an admin said when the game really ended (/slot stop).
    stopped           INTEGER NOT NULL DEFAULT 0,
    -- The end (unix time) players were last reminded of. A moved end is announced again.
    reminded_end      INTEGER
);

-- Games suggested while no LAN is open. The server's next LAN takes them over.
CREATE TABLE IF NOT EXISTS ideas (
    id           INTEGER PRIMARY KEY,
    guild_id     INTEGER NOT NULL,
    name         TEXT    NOT NULL,
    norm_name    TEXT    NOT NULL,
    suggested_by INTEGER NOT NULL,
    link         TEXT,
    genres       TEXT,
    modes        TEXT,
    image_url    TEXT,
    max_players  INTEGER,
    play_minutes INTEGER,
    -- The card that told everyone about the idea.
    channel_id   INTEGER,
    message_id   INTEGER,
    UNIQUE (guild_id, norm_name)
);

-- Why a game was cancelled, in the players' words. Shown at later LANs.
CREATE TABLE IF NOT EXISTS cancel_reasons (
    slot_id INTEGER NOT NULL REFERENCES slots (id),
    user_id INTEGER NOT NULL,
    reason  TEXT    NOT NULL,
    PRIMARY KEY (slot_id, user_id)
);

CREATE TABLE IF NOT EXISTS slot_votes (
    slot_id INTEGER NOT NULL REFERENCES slots (id),
    user_id INTEGER NOT NULL,
    game_id INTEGER NOT NULL REFERENCES games (id),
    PRIMARY KEY (slot_id, user_id)
);

CREATE TABLE IF NOT EXISTS ratings (
    slot_id INTEGER NOT NULL REFERENCES slots (id),
    user_id INTEGER NOT NULL,
    stars   INTEGER NOT NULL CHECK (stars BETWEEN 1 AND 5),
    PRIMARY KEY (slot_id, user_id)
);

-- Players' verdict on how long a played game's time box was.
CREATE TABLE IF NOT EXISTS slot_lengths (
    slot_id INTEGER NOT NULL REFERENCES slots (id),
    user_id INTEGER NOT NULL,
    verdict TEXT    NOT NULL CHECK (verdict IN ('short', 'right', 'long')),
    PRIMARY KEY (slot_id, user_id)
);

-- What players wrote about a played game, next to their rating. Shown at later LANs.
CREATE TABLE IF NOT EXISTS slot_notes (
    slot_id INTEGER NOT NULL REFERENCES slots (id),
    user_id INTEGER NOT NULL,
    note    TEXT    NOT NULL,
    PRIMARY KEY (slot_id, user_id)
);

-- Feedback on the whole LAN, given after it ends.
CREATE TABLE IF NOT EXISTS lan_feedback (
    session_id INTEGER NOT NULL REFERENCES sessions (id),
    user_id    INTEGER NOT NULL,
    stars      INTEGER CHECK (stars BETWEEN 1 AND 5),
    comment    TEXT,
    PRIMARY KEY (session_id, user_id)
);

-- Players' display names per server, saved when they use the bot. Cards show these
-- as plain text: Discord's mobile app shows mentions of members it hasn't loaded as IDs.
CREATE TABLE IF NOT EXISTS player_names (
    guild_id INTEGER NOT NULL,
    user_id  INTEGER NOT NULL,
    name     TEXT    NOT NULL,
    PRIMARY KEY (guild_id, user_id)
);
"""


def connect(path: str) -> sqlite3.Connection:
    if path != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.executescript(SCHEMA)
    _migrate(conn)
    return conn


# Columns added after the first release: (table, column, definition).
_ADDED_COLUMNS = [
    ("sessions", "slot_minutes", "INTEGER"),
    ("sessions", "suggestions_end", "INTEGER"),
    ("sessions", "lan_start", "INTEGER"),
    ("sessions", "lan_end", "INTEGER"),
    ("sessions", "start_warned", "INTEGER NOT NULL DEFAULT 0"),
    ("sessions", "ended_at", "INTEGER"),
    ("sessions", "open_mode", "INTEGER NOT NULL DEFAULT 0"),
    ("sessions", "game_by_game", "INTEGER NOT NULL DEFAULT 0"),
    ("sessions", "summary_channel_id", "INTEGER"),
    ("sessions", "summary_message_id", "INTEGER"),
    ("sessions", "feedback_message_id", "INTEGER"),
    ("sessions", "feedback_reminded", "INTEGER NOT NULL DEFAULT 0"),
    ("sessions", "feedback_closed", "INTEGER NOT NULL DEFAULT 0"),
    ("games", "link", "TEXT"),
    ("games", "genres", "TEXT"),
    ("games", "modes", "TEXT"),
    ("games", "image_url", "TEXT"),
    ("games", "max_players", "INTEGER"),
    ("games", "card_version", "INTEGER NOT NULL DEFAULT 0"),
    ("games", "play_minutes", "INTEGER"),
    ("slots", "fitted_minutes", "INTEGER"),
    ("slots", "adjusted", "INTEGER NOT NULL DEFAULT 0"),
    ("slots", "released", "INTEGER NOT NULL DEFAULT 0"),
    ("slots", "cancelled_at", "INTEGER"),
    ("slots", "play_again", "INTEGER NOT NULL DEFAULT 0"),
    ("slots", "chosen_game_id", "INTEGER REFERENCES games (id)"),
    ("slots", "stopped", "INTEGER NOT NULL DEFAULT 0"),
    ("slots", "reminded_end", "INTEGER"),
    ("ideas", "channel_id", "INTEGER"),
    ("ideas", "message_id", "INTEGER"),
]


def _migrate(conn: sqlite3.Connection) -> None:
    """Add columns that older databases don't have yet. Never drops anything."""
    for table, column, definition in _ADDED_COLUMNS:
        existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
        if column not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")

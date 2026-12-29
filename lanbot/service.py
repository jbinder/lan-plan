"""LAN session rules: phases, suggestions, votes, pool, slots, live votes, ratings.

Everything here works on a sqlite3 connection and knows nothing about Discord,
so it can be tested directly. Problems the user should see raise UserError.
"""

from __future__ import annotations

import random
import re
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass, fields, replace
from datetime import datetime, tzinfo
from enum import Enum
from urllib.parse import urlsplit

from .db import transaction

MAX_NAME_LENGTH = 80


class UserError(Exception):
    """A problem to show to the Discord user as is."""


class PhaseChanged(UserError):
    """The LAN moved on in the meantime, e.g. the scheduler and an admin at once."""


class Phase(str, Enum):
    SUGGEST = "suggest"
    PLANNING = "planning"
    PLAYING = "playing"
    ENDED = "ended"


PHASE_LABEL = {
    Phase.SUGGEST: "suggestion phase",
    Phase.PLANNING: "planning phase",
    Phase.PLAYING: "playing phase",
    Phase.ENDED: "ended",
}

VOTE_KINDS = ("up", "down", "veto")


@dataclass(frozen=True)
class Session:
    id: int
    guild_id: int
    channel_id: int
    name: str
    phase: Phase
    ratings_public: bool
    slot_minutes: int | None = None  # length of a time box; None means the configured default
    suggestions_end: int | None = None
    lan_start: int | None = None
    lan_end: int | None = None
    start_warned: bool = False
    ended_at: int | None = None
    open_mode: bool = False  # suggest until the LAN ends; every suggested game goes into the pool
    game_by_game: bool = False  # started without time boxes; they're added one at a time
    summary_channel_id: int | None = None
    summary_message_id: int | None = None
    feedback_message_id: int | None = None
    feedback_reminded: bool = False
    feedback_closed: bool = False

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> Session:
        return cls(
            id=row["id"],
            guild_id=row["guild_id"],
            channel_id=row["channel_id"],
            name=row["name"],
            phase=Phase(row["phase"]),
            ratings_public=bool(row["ratings_public"]),
            slot_minutes=row["slot_minutes"],
            suggestions_end=row["suggestions_end"],
            lan_start=row["lan_start"],
            lan_end=row["lan_end"],
            start_warned=bool(row["start_warned"]),
            ended_at=row["ended_at"],
            open_mode=bool(row["open_mode"]),
            game_by_game=bool(row["game_by_game"]),
            summary_channel_id=row["summary_channel_id"],
            summary_message_id=row["summary_message_id"],
            feedback_message_id=row["feedback_message_id"],
            feedback_reminded=bool(row["feedback_reminded"]),
            feedback_closed=bool(row["feedback_closed"]),
        )


@dataclass(frozen=True)
class Game:
    id: int
    session_id: int
    name: str
    suggested_by: int
    message_id: int | None
    in_pool: bool
    link: str | None = None
    genres: str | None = None
    modes: str | None = None
    image_url: str | None = None
    max_players: int | None = None
    play_minutes: int | None = None

    @property
    def details(self) -> Details:
        return Details(self.link, self.genres, self.modes, self.image_url, self.max_players, self.play_minutes)

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> Game:
        return cls(
            id=row["id"],
            session_id=row["session_id"],
            name=row["name"],
            suggested_by=row["suggested_by"],
            message_id=row["message_id"],
            in_pool=bool(row["in_pool"]),
            link=row["link"],
            genres=row["genres"],
            modes=row["modes"],
            image_url=row["image_url"],
            max_players=row["max_players"],
            play_minutes=row["play_minutes"],
        )


@dataclass(frozen=True)
class Details:
    """What is known about a game besides its name. None means unknown."""

    link: str | None = None
    genres: str | None = None  # "Strategy, Shooter"
    modes: str | None = None  # "LAN, Online, Co-op"
    image_url: str | None = None
    max_players: int | None = None
    play_minutes: int | None = None  # how long the game is usually played

    def or_else(self, other: Details | None) -> Details:
        """Each value from here, or from `other` where this one has none."""
        if other is None:
            return self
        return Details(*(getattr(self, f.name) or getattr(other, f.name) for f in fields(self)))


DETAIL_COLUMNS = tuple(f.name for f in fields(Details))


@dataclass(frozen=True)
class Tally:
    up: int = 0
    down: int = 0
    veto: int = 0

    @property
    def score(self) -> int:
        return self.up - self.down


@dataclass(frozen=True)
class RankedGame:
    game: Game
    tally: Tally
    vetoed: bool


@dataclass(frozen=True)
class Slot:
    id: int
    session_id: int
    starts_at: int
    ends_at: int
    game_id: int | None
    resolved: bool
    vote_message_id: int | None
    rating_message_id: int | None
    fitted_minutes: int | None = None
    adjusted: bool = False
    released: bool = False  # game by game: an admin started it
    cancelled_at: int | None = None
    chosen_game_id: int | None = None  # picked by an admin, instead of the vote's winner
    stopped: bool = False  # an admin said when it really ended
    reminded_end: int | None = None  # the end players were last reminded of

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> Slot:
        return cls(
            id=row["id"],
            session_id=row["session_id"],
            starts_at=row["starts_at"],
            ends_at=row["ends_at"],
            game_id=row["game_id"],
            resolved=bool(row["resolved"]),
            vote_message_id=row["vote_message_id"],
            rating_message_id=row["rating_message_id"],
            fitted_minutes=row["fitted_minutes"],
            adjusted=bool(row["adjusted"]),
            released=bool(row["released"]),
            cancelled_at=row["cancelled_at"],
            chosen_game_id=row["chosen_game_id"],
            stopped=bool(row["stopped"]),
            reminded_end=row["reminded_end"],
        )

    @property
    def vote_open(self) -> bool:
        return self.vote_message_id is not None and not self.resolved


@dataclass(frozen=True)
class RatingSummary:
    count: int
    average: float | None
    by_user: list[tuple[int, int]]  # (user_id, stars), only used when public


@dataclass(frozen=True)
class Action:
    kind: str  # "resolve", "open_vote" or "rate"
    slot: Slot


def normalize(name: str) -> str:
    return re.sub(r"\s+", " ", name).strip().casefold()


def clean_name(name: str) -> str:
    cleaned = re.sub(r"\s+", " ", name).strip()
    if not cleaned:
        raise UserError("The game name is empty.")
    if len(cleaned) > MAX_NAME_LENGTH:
        raise UserError(f"The game name is longer than {MAX_NAME_LENGTH} characters.")
    return cleaned


MAX_LINK_LENGTH = 300


def clean_link(text: str | None) -> str | None:
    """Check a link to where the game can be had. Empty means no link.

    Only http(s) links, so nobody posts javascript: or file: links. The bot
    never opens these links itself; it only shows them.
    """
    text = (text or "").strip()
    if not text:
        return None
    try:
        parts = urlsplit(text)
        hostname = parts.hostname
    except ValueError:  # e.g. "https://[abc"
        raise UserError("The link must be a web address starting with https://.") from None
    if (
        len(text) > MAX_LINK_LENGTH
        or parts.scheme.lower() not in ("http", "https")
        or not re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", hostname or "")
        or "@" in parts.netloc  # https://store.steampowered.com@evil.example hides the real site
        or any(c.isspace() or c in '<>"' for c in text)
    ):
        raise UserError("The link must be a web address starting with https://.")
    return text


MAX_PLAYERS = 999
MAX_INFO_LENGTH = 100
# Game images are only taken from the stores' own image servers.
IMAGE_HOSTS = ("steamstatic.com", "akamaihd.net", "gog-statics.com")


def clean_image_url(url: str | None) -> str | None:
    if not url:
        return None
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
    except ValueError:
        return None
    if parts.scheme != "https" or "@" in parts.netloc or len(url) > MAX_LINK_LENGTH:
        return None
    if not any(host == h or host.endswith("." + h) for h in IMAGE_HOSTS):
        return None
    return url


def clean_details(details: Details | None) -> Details:
    """Check everything that comes from players or stores before it's saved."""
    if details is None:
        return Details()
    players = details.max_players
    if players is not None and not 1 <= players <= MAX_PLAYERS:
        raise UserError(f"Players must be between 1 and {MAX_PLAYERS}.")
    minutes = details.play_minutes
    if minutes is not None and not MIN_SLOT_MINUTES <= minutes <= MAX_PLAY_MINUTES:
        raise UserError(f"A game's length must be between {MIN_SLOT_MINUTES} and {MAX_PLAY_MINUTES} minutes.")

    def info(text: str | None) -> str | None:
        text = " ".join((text or "").split())[:MAX_INFO_LENGTH]
        return text or None

    return Details(
        link=clean_link(details.link),
        genres=info(details.genres),
        modes=info(details.modes),
        image_url=clean_image_url(details.image_url),
        max_players=players,
        play_minutes=minutes,
    )


def require_phase(session: Session, *phases: Phase) -> None:
    if session.phase not in phases:
        wanted = " or ".join(PHASE_LABEL[p] for p in phases)
        raise UserError(
            f"**{session.name}** is in the {PHASE_LABEL[session.phase]}; "
            f"this only works in the {wanted}."
        )


def suggestion_phases(session: Session) -> tuple[Phase, ...]:
    """When games can be suggested: open mode keeps suggestions open until the LAN ends."""
    if session.open_mode:
        return (Phase.SUGGEST, Phase.PLANNING, Phase.PLAYING)
    return (Phase.SUGGEST,)


def pool_phases(session: Session) -> tuple[Phase, ...]:
    """When admins can change the pool: in open mode also during the LAN."""
    return (Phase.PLANNING, Phase.PLAYING) if session.open_mode else (Phase.PLANNING,)


# --- sessions -------------------------------------------------------------


def open_session(conn: sqlite3.Connection, guild_id: int) -> Session | None:
    row = conn.execute(
        "SELECT * FROM sessions WHERE guild_id = ? AND phase != 'ended'", (guild_id,)
    ).fetchone()
    return Session.from_row(row) if row else None


def require_open_session(conn: sqlite3.Connection, guild_id: int) -> Session:
    session = open_session(conn, guild_id)
    if session is None:
        raise UserError("No LAN is open. An admin can start one with `/lan create`.")
    return session


def get_session(conn: sqlite3.Connection, session_id: int) -> Session:
    return Session.from_row(
        conn.execute("SELECT * FROM sessions WHERE id = ?", (session_id,)).fetchone()
    )


def clean_lan_name(name: str) -> str:
    name = re.sub(r"\s+", " ", name).strip()
    if not name or len(name) > 100:
        raise UserError("The LAN name must be 1 to 100 characters.")
    return name


def rename_session(conn: sqlite3.Connection, session: Session, name: str) -> Session:
    conn.execute("UPDATE sessions SET name = ? WHERE id = ?", (clean_lan_name(name), session.id))
    return get_session(conn, session.id)


def create_session(
    conn: sqlite3.Connection,
    guild_id: int,
    channel_id: int,
    name: str,
    ratings_public: bool,
    now: int,
) -> Session:
    name = clean_lan_name(name)
    existing = open_session(conn, guild_id)
    if existing is not None:
        raise UserError(
            f"**{existing.name}** is still open. End it with `/lan end` first."
        )
    cur = conn.execute(
        "INSERT INTO sessions (guild_id, channel_id, name, ratings_public, created_at)"
        " VALUES (?, ?, ?, ?, ?)",
        (guild_id, channel_id, name, int(ratings_public), now),
    )
    return get_session(conn, cur.lastrowid)


def set_ratings_public(conn: sqlite3.Connection, session: Session, public: bool) -> Session:
    conn.execute(
        "UPDATE sessions SET ratings_public = ? WHERE id = ?", (int(public), session.id)
    )
    return get_session(conn, session.id)


def set_open_mode(conn: sqlite3.Connection, session: Session, on: bool, veto_threshold: int) -> Session:
    """Turn open mode on or off. Turned on after suggestions closed, it also brings in the
    suggested games that didn't make the pool. Turned off, the pool stays as it is."""
    if session.open_mode == on:
        return session
    with transaction(conn):
        conn.execute("UPDATE sessions SET open_mode = ? WHERE id = ?", (int(on), session.id))
        session = get_session(conn, session.id)
        if on and session.phase in pool_phases(session):
            _fill_pool(conn, session, veto_threshold, MAX_VOTE_OPTIONS)
    return session


def list_sessions(conn: sqlite3.Connection, guild_id: int) -> list[Session]:
    rows = conn.execute(
        "SELECT * FROM sessions WHERE guild_id = ? ORDER BY id DESC LIMIT 25", (guild_id,)
    ).fetchall()
    return [Session.from_row(r) for r in rows]


def _set_phase(
    conn: sqlite3.Connection, session: Session, phase: Phase, ended_at: int | None = None
) -> Session:
    """Move on from the phase `session` was read in; refuse if that's no longer the phase.

    Callers may hold a session object that was read before an await, so the
    database decides: only one of two simultaneous changes wins.
    """
    cur = conn.execute(
        "UPDATE sessions SET phase = ?, ended_at = COALESCE(?, ended_at) WHERE id = ? AND phase = ?",
        (phase.value, ended_at, session.id, session.phase.value),
    )
    if cur.rowcount != 1:
        current = get_session(conn, session.id)
        raise PhaseChanged(f"**{current.name}** is already in the {PHASE_LABEL[current.phase]} phase.")
    return get_session(conn, session.id)


# --- suggestions and pre-LAN votes ----------------------------------------


def get_game(conn: sqlite3.Connection, game_id: int) -> Game | None:
    row = conn.execute("SELECT * FROM games WHERE id = ?", (game_id,)).fetchone()
    return Game.from_row(row) if row else None


def find_game(conn: sqlite3.Connection, session: Session, name: str) -> Game | None:
    row = conn.execute(
        "SELECT * FROM games WHERE session_id = ? AND norm_name = ?",
        (session.id, normalize(name)),
    ).fetchone()
    return Game.from_row(row) if row else None


def earlier_details(conn: sqlite3.Connection, session: Session, name: str) -> Details:
    """What earlier LANs on this server knew about this game, newest first."""
    known = Details()
    for row in conn.execute(
        "SELECT g.* FROM games g JOIN sessions s ON s.id = g.session_id"
        " WHERE s.guild_id = ? AND s.id != ? AND g.norm_name = ? ORDER BY g.id DESC",
        (session.guild_id, session.id, normalize(name)),
    ):
        known = known.or_else(Game.from_row(row).details)
    return known


def _insert_game(
    conn: sqlite3.Connection,
    session: Session,
    user_id: int,
    name: str,
    details: Details,
    in_pool: bool,
) -> Game:
    # A length given now, else what earlier LANs took, else a length set at an earlier LAN.
    learned = past_lengths(conn, session).get(normalize(name))
    details = details.or_else(Details(play_minutes=learned.rounded if learned else None))
    details = details.or_else(earlier_details(conn, session, name))
    columns = ", ".join(DETAIL_COLUMNS)
    cur = conn.execute(
        f"INSERT INTO games (session_id, name, norm_name, suggested_by, in_pool, {columns})"
        f" VALUES (?, ?, ?, ?, ?{', ?' * len(DETAIL_COLUMNS)})",
        (session.id, name, normalize(name), user_id, int(in_pool),
         *(getattr(details, c) for c in DETAIL_COLUMNS)),
    )
    return get_game(conn, cur.lastrowid)


def _update_details(conn: sqlite3.Connection, game: Game, details: Details) -> None:
    """Set the values given; keep the others."""
    given = {c: getattr(details, c) for c in DETAIL_COLUMNS if getattr(details, c) is not None}
    if given:
        assignments = ", ".join(f"{c} = ?" for c in given)
        conn.execute(f"UPDATE games SET {assignments} WHERE id = ?", (*given.values(), game.id))


# Limits against flooding a LAN with suggestions; far above what a LAN needs,
# since the pool holds at most 25 games.
MAX_SUGGESTIONS_PER_PLAYER = 10
MAX_GAMES_PER_LAN = 100


def suggest(
    conn: sqlite3.Connection,
    session: Session,
    user_id: int,
    name: str,
    details: Details | None = None,
) -> Game:
    """Suggest a game. What isn't given is taken from earlier LANs, if they knew it.

    In open mode, a game suggested after the suggestion phase goes straight into the pool.
    """
    require_phase(session, *suggestion_phases(session))
    in_pool = session.phase is not Phase.SUGGEST
    name = clean_name(name)
    details = clean_details(details)
    if find_game(conn, session, name) is not None:
        raise UserError(f"**{name}** has already been suggested.")
    mine, total = conn.execute(
        "SELECT SUM(suggested_by = ?), COUNT(*) FROM games WHERE session_id = ?", (user_id, session.id)
    ).fetchone()
    if (mine or 0) >= MAX_SUGGESTIONS_PER_PLAYER:
        raise UserError(
            f"You've already suggested {MAX_SUGGESTIONS_PER_PLAYER} games. "
            "Remove one with `/game remove` to suggest another."
        )
    if total >= MAX_GAMES_PER_LAN:
        raise UserError(f"This LAN already has {MAX_GAMES_PER_LAN} games, the most it can have.")
    if in_pool:
        _require_pool_room(conn, session, MAX_VOTE_OPTIONS)
    try:
        return _insert_game(conn, session, user_id, name, details, in_pool=in_pool)
    except sqlite3.IntegrityError as exc:  # suggested at the same moment by someone else
        raise UserError(f"**{name}** has already been suggested.") from exc


# --- ideas: suggestions while no LAN is open -------------------------------


@dataclass(frozen=True)
class Idea:
    id: int
    name: str
    suggested_by: int
    details: Details
    channel_id: int | None = None  # where its card was posted
    message_id: int | None = None


def ideas(conn: sqlite3.Connection, guild_id: int) -> list[Idea]:
    """The games saved for the server's next LAN, oldest first."""
    return [
        Idea(
            r["id"], r["name"], r["suggested_by"], Details(*(r[c] for c in DETAIL_COLUMNS)),
            r["channel_id"], r["message_id"],
        )
        for r in conn.execute("SELECT * FROM ideas WHERE guild_id = ? ORDER BY id", (guild_id,))
    ]


def add_idea(conn: sqlite3.Connection, guild_id: int, user_id: int, name: str, details: Details | None = None) -> Idea:
    """Save a game for the next LAN. The limits are those of a LAN, so that it can take them all."""
    name = clean_name(name)
    details = clean_details(details)
    with transaction(conn):
        if open_session(conn, guild_id) is not None:
            raise UserError("A LAN was just opened. Suggest the game again to add it there.")
        saved = ideas(conn, guild_id)
        if any(normalize(i.name) == normalize(name) for i in saved):
            raise UserError(f"**{name}** is already saved for the next LAN.")
        if sum(i.suggested_by == user_id for i in saved) >= MAX_SUGGESTIONS_PER_PLAYER:
            raise UserError(
                f"You've already saved {MAX_SUGGESTIONS_PER_PLAYER} games. "
                "Remove one with `/ideas remove` to add another."
            )
        if len(saved) >= MAX_GAMES_PER_LAN:
            raise UserError(f"{MAX_GAMES_PER_LAN} games are already saved, the most a LAN can have.")
        columns = ", ".join(DETAIL_COLUMNS)
        cur = conn.execute(
            f"INSERT INTO ideas (guild_id, name, norm_name, suggested_by, {columns})"
            f" VALUES (?, ?, ?, ?{', ?' * len(DETAIL_COLUMNS)})",
            (guild_id, name, normalize(name), user_id, *(getattr(details, c) for c in DETAIL_COLUMNS)),
        )
    return Idea(cur.lastrowid, name, user_id, details)


def set_idea_message(conn: sqlite3.Connection, idea: Idea, channel_id: int, message_id: int) -> None:
    conn.execute("UPDATE ideas SET channel_id = ?, message_id = ? WHERE id = ?", (channel_id, message_id, idea.id))


def remove_idea(conn: sqlite3.Connection, guild_id: int, name: str, user_id: int, is_admin: bool) -> Idea:
    idea = next((i for i in ideas(conn, guild_id) if normalize(i.name) == normalize(name)), None)
    if idea is None:
        raise UserError(f"**{clean_name(name)}** isn't saved for the next LAN.")
    if idea.suggested_by != user_id and not is_admin:
        raise UserError("Only the player who suggested it, or an admin, can do this.")
    forget_idea(conn, idea)
    return idea


def forget_idea(conn: sqlite3.Connection, idea: Idea) -> None:
    conn.execute("DELETE FROM ideas WHERE id = ?", (idea.id,))


# Raise this when the suggestion card's layout changes: on start, the bot then
# redraws the cards of open LANs that were drawn with an older layout, once.
CARD_VERSION = 4


def set_game_message(conn: sqlite3.Connection, game_id: int, message_id: int) -> None:
    conn.execute(
        "UPDATE games SET message_id = ?, card_version = ? WHERE id = ?", (message_id, CARD_VERSION, game_id)
    )


def outdated_cards(conn: sqlite3.Connection) -> list[tuple[Session, Game]]:
    """Cards of open LANs drawn with an older layout than CARD_VERSION."""
    rows = conn.execute(
        "SELECT g.id AS game_id, s.id AS session_id FROM games g JOIN sessions s ON s.id = g.session_id"
        " WHERE s.phase != 'ended' AND g.message_id IS NOT NULL AND g.card_version < ? ORDER BY g.id",
        (CARD_VERSION,),
    ).fetchall()
    return [(get_session(conn, r["session_id"]), get_game(conn, r["game_id"])) for r in rows]


def mark_card_current(conn: sqlite3.Connection, game_id: int) -> None:
    conn.execute("UPDATE games SET card_version = ? WHERE id = ?", (CARD_VERSION, game_id))


def tally(conn: sqlite3.Connection, game_id: int) -> Tally:
    counts = dict(
        conn.execute(
            "SELECT kind, COUNT(*) FROM votes WHERE game_id = ? GROUP BY kind", (game_id,)
        ).fetchall()
    )
    return Tally(counts.get("up", 0), counts.get("down", 0), counts.get("veto", 0))


def voters(conn: sqlite3.Connection, game_id: int) -> dict[str, list[int]]:
    """Who voted 👍 and 👎 on a game, in the order they voted. Vetoes stay anonymous."""
    result: dict[str, list[int]] = {"up": [], "down": []}
    for row in conn.execute(
        "SELECT kind, user_id FROM votes WHERE game_id = ? AND kind != 'veto' ORDER BY rowid", (game_id,)
    ):
        result[row["kind"]].append(row["user_id"])
    return result


MAX_PLAYER_NAME_LENGTH = 32  # Discord's own limit for display names


def remember_name(conn: sqlite3.Connection, guild_id: int, user_id: int, name: str) -> None:
    """Save a player's display name on a server, to show it on cards."""
    name = " ".join(name.split())[:MAX_PLAYER_NAME_LENGTH]
    if not name:
        return
    conn.execute(
        "INSERT INTO player_names (guild_id, user_id, name) VALUES (?, ?, ?)"
        " ON CONFLICT (guild_id, user_id) DO UPDATE SET name = excluded.name"
        " WHERE name != excluded.name",
        (guild_id, user_id, name),
    )


def names(conn: sqlite3.Connection, guild_id: int) -> dict[int, str]:
    """The saved display names of a server's players: {user id: name}."""
    return {
        r["user_id"]: r["name"]
        for r in conn.execute("SELECT user_id, name FROM player_names WHERE guild_id = ?", (guild_id,))
    }


def recent_sessions(conn: sqlite3.Connection, ended_since: int) -> list[Session]:
    """LANs still open, or ended at or after `ended_since`, on every server."""
    rows = conn.execute(
        "SELECT * FROM sessions WHERE phase != 'ended' OR ended_at >= ? ORDER BY id", (ended_since,)
    )
    return [Session.from_row(r) for r in rows]


def unnamed_players(conn: sqlite3.Connection, session: Session) -> list[int]:
    """Players a LAN shows by name (suggesters, voters, raters) whose name isn't saved yet."""
    rows = conn.execute(
        "SELECT suggested_by AS user_id FROM games WHERE session_id = :s"
        " UNION SELECT v.user_id FROM votes v JOIN games g ON g.id = v.game_id"
        "   WHERE g.session_id = :s AND v.kind != 'veto'"
        " UNION SELECT r.user_id FROM ratings r JOIN slots sl ON sl.id = r.slot_id WHERE sl.session_id = :s"
        " UNION SELECT user_id FROM lan_feedback WHERE session_id = :s"
        " EXCEPT SELECT user_id FROM player_names WHERE guild_id = :g"
        " ORDER BY user_id",
        {"s": session.id, "g": session.guild_id},
    )
    return [r["user_id"] for r in rows]


def vetoes_used(conn: sqlite3.Connection, session: Session, user_id: int) -> int:
    return conn.execute(
        "SELECT COUNT(*) FROM votes v JOIN games g ON g.id = v.game_id"
        " WHERE g.session_id = ? AND v.user_id = ? AND v.kind = 'veto'",
        (session.id, user_id),
    ).fetchone()[0]


def cast_vote(
    conn: sqlite3.Connection,
    game: Game,
    user_id: int,
    kind: str,
    veto_limit: int,
) -> str:
    """Record a vote. Clicking your current choice again removes it.

    Returns a short confirmation for the voter.
    """
    if kind not in VOTE_KINDS:
        raise UserError("Unknown vote.")
    with transaction(conn):
        session = get_session(conn, game.session_id)
        require_phase(session, Phase.SUGGEST)
        row = conn.execute(
            "SELECT kind FROM votes WHERE game_id = ? AND user_id = ?", (game.id, user_id)
        ).fetchone()
        current = row["kind"] if row else None
        if current == kind:
            conn.execute(
                "DELETE FROM votes WHERE game_id = ? AND user_id = ?", (game.id, user_id)
            )
            return f"Removed your {_VOTE_WORD[kind]} for **{game.name}**."
        if kind == "veto" and vetoes_used(conn, session, user_id) >= veto_limit:
            raise UserError(
                f"You have used all {veto_limit} vetoes for this LAN. "
                "Click ⛔ on a game you vetoed to take one back."
            )
        conn.execute(
            "INSERT INTO votes (game_id, user_id, kind) VALUES (?, ?, ?)"
            " ON CONFLICT (game_id, user_id) DO UPDATE SET kind = excluded.kind",
            (game.id, user_id, kind),
        )
    if kind == "veto":
        left = veto_limit - vetoes_used(conn, session, user_id)
        return f"You vetoed **{game.name}**. Vetoes left: {left}."
    return f"You voted {_VOTE_WORD[kind]} for **{game.name}**."


_VOTE_WORD = {"up": "👍", "down": "👎", "veto": "⛔ veto"}


def ranking(conn: sqlite3.Connection, session: Session, veto_threshold: int) -> list[RankedGame]:
    games = [
        Game.from_row(r)
        for r in conn.execute("SELECT * FROM games WHERE session_id = ?", (session.id,))
    ]
    ranked = [
        RankedGame(g, t, t.veto >= veto_threshold)
        for g in games
        for t in [tally(conn, g.id)]
    ]
    ranked.sort(key=lambda r: (r.vetoed, -r.tally.score, -r.tally.up, r.game.name.casefold()))
    return ranked


def close_suggestions(
    conn: sqlite3.Connection, session: Session, veto_threshold: int, pool_size: int
) -> Session:
    """Move to planning and fill the pool with the best non-vetoed games."""
    require_phase(session, Phase.SUGGEST)
    with transaction(conn):
        _fill_pool(conn, session, veto_threshold, pool_limit(session, pool_size))
        return _set_phase(conn, session, Phase.PLANNING)


# --- pool -----------------------------------------------------------------

# Discord allows at most 25 buttons per message, and the live vote has one per game.
MAX_VOTE_OPTIONS = 25


def pool_limit(session: Session, pool_size: int) -> int:
    """The most unplayed games in the pool. Open mode takes as many as a live vote can show."""
    return MAX_VOTE_OPTIONS if session.open_mode else pool_size


def _require_pool_room(conn: sqlite3.Connection, session: Session, limit: int) -> None:
    if len(candidates(conn, session)) < limit:
        return
    if session.open_mode:
        raise UserError(
            f"The pool is full: a live vote can show at most {limit} games. "
            "There's room again once one is played or removed."
        )
    raise UserError(f"The pool is full ({limit} games). Remove one first.")


def _fill_pool(conn: sqlite3.Connection, session: Session, veto_threshold: int, limit: int) -> None:
    """Add the best suggested games that aren't vetoed, up to `limit` unplayed ones.
    Games with a negative score only get in with open mode."""
    room = max(0, limit - len(candidates(conn, session)))
    picks = [
        r for r in ranking(conn, session, veto_threshold)
        if not r.game.in_pool and not r.vetoed and (session.open_mode or r.tally.score >= 0)
    ][:room]
    conn.executemany("UPDATE games SET in_pool = 1 WHERE id = ?", [(r.game.id,) for r in picks])


def pool(conn: sqlite3.Connection, session: Session) -> list[Game]:
    rows = conn.execute(
        "SELECT * FROM games WHERE session_id = ? AND in_pool = 1 ORDER BY name COLLATE NOCASE",
        (session.id,),
    ).fetchall()
    return [Game.from_row(r) for r in rows]


def pool_add(
    conn: sqlite3.Connection,
    session: Session,
    user_id: int,
    name: str,
    pool_size: int,
    details: Details | None = None,
) -> Game:
    """Add a game to the pool. Details given here replace the game's own."""
    require_phase(session, *pool_phases(session))
    name = clean_name(name)
    details = clean_details(details)
    _require_pool_room(conn, session, pool_limit(session, pool_size))
    game = find_game(conn, session, name)
    if game is None:
        return _insert_game(conn, session, user_id, name, details, in_pool=True)
    if game.in_pool:
        raise UserError(f"**{game.name}** is already in the pool.")
    with transaction(conn):
        conn.execute("UPDATE games SET in_pool = 1 WHERE id = ?", (game.id,))
        _update_details(conn, game, details)
    return get_game(conn, game.id)


def _require_game_editor(session: Session, game: Game, user_id: int, is_admin: bool) -> None:
    """Admins can always change a game; whoever suggested it only while suggestions are open."""
    if is_admin:
        return
    if game.suggested_by != user_id:
        raise UserError(f"Only whoever suggested **{game.name}** or an admin can change it.")
    if session.phase not in suggestion_phases(session):
        raise UserError("Suggestions are closed, so only admins can change games now.")
    if session.phase is not Phase.SUGGEST and not game.in_pool:
        # Else a vetoed game could be removed or renamed, then suggested again without its vetoes.
        raise UserError(f"**{game.name}** isn't in the pool, so only admins can change it now.")


def _game_of_lan(conn: sqlite3.Connection, session: Session, name: str) -> Game:
    game = find_game(conn, session, name)
    if game is None:
        raise UserError(f"**{clean_name(name)}** isn't part of this LAN.")
    return game


def require_game_editor(
    conn: sqlite3.Connection, session: Session, name: str, user_id: int, is_admin: bool
) -> Game:
    """The game, if this user may change it; for checks before slow work like store lookups."""
    game = _game_of_lan(conn, session, name)
    _require_game_editor(session, game, user_id, is_admin)
    return game


def edit_game(
    conn: sqlite3.Connection,
    session: Session,
    name: str,
    user_id: int,
    is_admin: bool,
    new_name: str | None = None,
    details: Details | None = None,
    remove_link: bool = False,
    remove_players: bool = False,
    remove_length: bool = False,
) -> Game:
    """Rename a game or change its details. Values not given stay as they are."""
    require_phase(session, Phase.SUGGEST, Phase.PLANNING, Phase.PLAYING)
    game = _game_of_lan(conn, session, name)
    _require_game_editor(session, game, user_id, is_admin)
    details = clean_details(details)
    if new_name is None and details == Details() and not (remove_link or remove_players or remove_length):
        raise UserError("Give something to change: a new name, a link, players, a length, or what to remove.")
    if details.link is not None and remove_link:
        raise UserError("Give a link or remove_link, not both.")
    if details.max_players is not None and remove_players:
        raise UserError("Give players or remove_players, not both.")
    if details.play_minutes is not None and remove_length:
        raise UserError("Give a length or remove_length, not both.")
    with transaction(conn):
        if new_name is not None:
            new_name = clean_name(new_name)
            other = find_game(conn, session, new_name)
            if other is not None and other.id != game.id:
                raise UserError(f"**{other.name}** is already part of this LAN.")
            conn.execute(
                "UPDATE games SET name = ?, norm_name = ? WHERE id = ?",
                (new_name, normalize(new_name), game.id),
            )
        _update_details(conn, game, details)
        if remove_link:
            conn.execute("UPDATE games SET link = NULL WHERE id = ?", (game.id,))
        if remove_players:
            conn.execute("UPDATE games SET max_players = NULL WHERE id = ?", (game.id,))
        if remove_length:
            conn.execute("UPDATE games SET play_minutes = NULL WHERE id = ?", (game.id,))
    return get_game(conn, game.id)


def remove_game(
    conn: sqlite3.Connection, session: Session, name: str, user_id: int, is_admin: bool
) -> Game:
    """Delete a game and its votes, e.g. a typo or a duplicate. Not once it's been picked."""
    require_phase(session, Phase.SUGGEST, Phase.PLANNING, Phase.PLAYING)
    game = _game_of_lan(conn, session, name)
    _require_game_editor(session, game, user_id, is_admin)
    if not delete_game(conn, game):
        raise UserError(f"**{game.name}** has already been picked for a time box, so it stays.")
    return game


def is_played(conn: sqlite3.Connection, game: Game) -> bool:
    """Whether the game has been picked for a time box, by vote or by an admin."""
    return conn.execute(
        "SELECT 1 FROM slots WHERE game_id = ? OR chosen_game_id = ?", (game.id, game.id)
    ).fetchone() is not None


def is_done(conn: sqlite3.Connection, game: Game) -> bool:
    """Whether the game was played and can't be voted for again (see cancel_game)."""
    return conn.execute(
        "SELECT 1 FROM slots WHERE game_id = ? AND play_again = 0", (game.id,)
    ).fetchone() is not None


def delete_game(conn: sqlite3.Connection, game: Game) -> bool:
    """Delete a game and its votes, unless it's been picked for a time box. No permission checks."""
    with transaction(conn):
        if is_played(conn, game):
            return False
        conn.execute("DELETE FROM votes WHERE game_id = ?", (game.id,))
        conn.execute("DELETE FROM slot_votes WHERE game_id = ?", (game.id,))
        conn.execute("DELETE FROM games WHERE id = ?", (game.id,))
    return True


def pool_remove(conn: sqlite3.Connection, session: Session, name: str) -> Game:
    """Take a game out of the pool, with any votes it has in an open live vote."""
    require_phase(session, *pool_phases(session))
    game = find_game(conn, session, name)
    if game is None or not game.in_pool:
        raise UserError(f"**{clean_name(name)}** is not in the pool.")
    if is_done(conn, game):
        raise UserError(f"**{game.name}** has already been picked for a time box, so it stays.")
    with transaction(conn):
        conn.execute("UPDATE games SET in_pool = 0 WHERE id = ?", (game.id,))
        conn.execute(
            "DELETE FROM slot_votes WHERE game_id = ? AND slot_id IN (SELECT id FROM slots WHERE resolved = 0)",
            (game.id,),
        )
    return game


def candidates(conn: sqlite3.Connection, session: Session) -> list[Game]:
    """Pool games that have not been picked for a slot yet (no game is played twice), and
    cancelled ones that may be played again."""
    rows = conn.execute(
        "SELECT * FROM games WHERE session_id = ? AND in_pool = 1"
        " AND id NOT IN (SELECT game_id FROM slots WHERE session_id = ? AND game_id IS NOT NULL AND play_again = 0)"
        " ORDER BY name COLLATE NOCASE",
        (session.id, session.id),
    ).fetchall()
    return [Game.from_row(r) for r in rows]


# --- slots ----------------------------------------------------------------


def slots(conn: sqlite3.Connection, session: Session) -> list[Slot]:
    rows = conn.execute(
        "SELECT * FROM slots WHERE session_id = ? ORDER BY starts_at", (session.id,)
    ).fetchall()
    return [Slot.from_row(r) for r in rows]


def get_slot(conn: sqlite3.Connection, slot_id: int) -> Slot | None:
    row = conn.execute("SELECT * FROM slots WHERE id = ?", (slot_id,)).fetchone()
    return Slot.from_row(row) if row else None


MIN_SLOT_MINUTES = 5
MAX_PLAY_MINUTES = 1440
MAX_SLOTS = 100
BEFORE_PLAYING = (Phase.SUGGEST, Phase.PLANNING)


def segment(starts_at: int, ends_at: int, length: int) -> list[tuple[int, int]]:
    """Split a LAN into time boxes of `length` seconds; the last one may be shorter."""
    boxes = []
    t = starts_at
    while t < ends_at:
        boxes.append((t, min(t + length, ends_at)))
        t += length
    return boxes


def _plan_boxes(starts_at: int, ends_at: int, slot_minutes: int) -> list[tuple[int, int]]:
    if ends_at <= starts_at:
        raise UserError("The LAN must end after it starts.")
    if slot_minutes < MIN_SLOT_MINUTES:
        raise UserError(f"A time box must be at least {MIN_SLOT_MINUTES} minutes.")
    length = slot_minutes * 60
    count = -(-(ends_at - starts_at) // length)  # counted before building, so huge ranges stay cheap
    if count > MAX_SLOTS:
        raise UserError(f"That would make {count} time boxes; the most is {MAX_SLOTS}.")
    return segment(starts_at, ends_at, length)


def set_outline(
    conn: sqlite3.Connection,
    session: Session,
    now: int,
    default_slot_minutes: int,
    suggestions_end: int | None = None,
    lan_start: int | None = None,
    lan_end: int | None = None,
    slot_minutes: int | None = None,
) -> Session:
    """Set when suggestions close and when the LAN starts and ends. Only the
    given values change. Before the LAN starts, a new start, end or box length
    splits the LAN into time boxes again, replacing the current ones."""
    if suggestions_end is not None:
        require_phase(session, Phase.SUGGEST)
    if lan_start is not None or slot_minutes is not None:
        require_phase(session, *BEFORE_PLAYING)
    if lan_end is not None:
        require_phase(session, Phase.SUGGEST, Phase.PLANNING, Phase.PLAYING)
        if session.phase is Phase.PLAYING and lan_end <= now:
            raise UserError("The new end must be in the future.")

    new_suggestions_end = suggestions_end if suggestions_end is not None else session.suggestions_end
    new_start = lan_start if lan_start is not None else session.lan_start
    new_end = lan_end if lan_end is not None else session.lan_end
    new_minutes = slot_minutes or session.slot_minutes or default_slot_minutes
    if new_suggestions_end and new_start and new_suggestions_end > new_start:
        raise UserError("Suggestions must close before the LAN starts.")
    if new_start and new_end and new_end <= new_start:
        raise UserError("The LAN must end after it starts.")

    changed_schedule = lan_start is not None or lan_end is not None or slot_minutes is not None
    boxes = None
    if session.phase in BEFORE_PLAYING and changed_schedule and new_start and new_end:
        boxes = _plan_boxes(new_start, new_end, new_minutes)

    with transaction(conn):
        conn.execute(
            "UPDATE sessions SET suggestions_end = ?, lan_start = ?, lan_end = ?,"
            " slot_minutes = ?, start_warned = 0 WHERE id = ?",
            (new_suggestions_end, new_start, new_end, slot_minutes or session.slot_minutes, session.id),
        )
        if boxes is not None:
            conn.execute("DELETE FROM slots WHERE session_id = ?", (session.id,))
            conn.executemany(
                "INSERT INTO slots (session_id, starts_at, ends_at) VALUES (?, ?, ?)",
                [(session.id, a, b) for a, b in boxes],
            )
    return get_session(conn, session.id)


def set_schedule(
    conn: sqlite3.Connection,
    session: Session,
    starts_at: int,
    ends_at: int,
    slot_minutes: int,
) -> list[Slot]:
    """Split the LAN from start to end into time boxes, replacing the current ones."""
    require_phase(session, *BEFORE_PLAYING)
    session = set_outline(
        conn, session, 0, slot_minutes, lan_start=starts_at, lan_end=ends_at, slot_minutes=slot_minutes
    )
    return slots(conn, session)


def _check_fits(
    all_slots: list[Slot], starts_at: int, ends_at: int, ignore: set[int] = frozenset()
) -> None:
    if ends_at <= starts_at:
        raise UserError("A time box must end after it starts.")
    for other in all_slots:
        if other.id not in ignore and starts_at < other.ends_at and other.starts_at < ends_at:
            raise UserError(
                "That overlaps another time box. Remove or move it first, "
                "or use `shift_following` when editing."
            )


def add_slot(
    conn: sqlite3.Connection, session: Session, starts_at: int, ends_at: int, now: int
) -> Slot:
    require_phase(session, Phase.SUGGEST, Phase.PLANNING, Phase.PLAYING)
    if session.phase is Phase.PLAYING and starts_at <= now:
        raise UserError("During the LAN, new time boxes must start in the future.")
    all_slots = slots(conn, session)
    if len(all_slots) >= MAX_SLOTS:
        raise UserError(f"The most is {MAX_SLOTS} time boxes.")
    _check_fits(all_slots, starts_at, ends_at)
    cur = conn.execute(
        "INSERT INTO slots (session_id, starts_at, ends_at) VALUES (?, ?, ?)",
        (session.id, starts_at, ends_at),
    )
    return get_slot(conn, cur.lastrowid)


def _slot_by_number(all_slots: list[Slot], number: int) -> Slot:
    if not 1 <= number <= len(all_slots):
        raise UserError(f"There is no time box #{number}.")
    return all_slots[number - 1]


def edit_slot(
    conn: sqlite3.Connection,
    session: Session,
    number: int,
    starts_at: int,
    ends_at: int,
    shift_following: bool,
    now: int,
) -> list[Slot]:
    """Move or resize time box #number. With shift_following, every later time
    box moves by as much as this one's end moved, e.g. when a game runs long."""
    require_phase(session, Phase.SUGGEST, Phase.PLANNING, Phase.PLAYING)
    all_slots = slots(conn, session)
    slot = _slot_by_number(all_slots, number)
    playing = session.phase is Phase.PLAYING
    if slot.resolved and starts_at != slot.starts_at:
        raise UserError("This time box has already started; only its end can change.")
    if playing and not slot.resolved and starts_at <= now:
        raise UserError("During the LAN, a time box can only be moved into the future.")
    if playing and ends_at <= now:
        raise UserError("The new end must be in the future.")

    moved = _shift_later(all_slots, slot, ends_at - slot.ends_at, now if playing else None) if shift_following else {}
    proposed = [(slot.id, starts_at, ends_at)] + [(i, a, b) for i, (a, b) in moved.items()]
    untouched = [s for s in all_slots if s.id not in {p[0] for p in proposed}]
    for _, a, b in proposed:
        _check_fits(untouched, a, b)
    with transaction(conn):
        conn.executemany(
            "UPDATE slots SET starts_at = ?, ends_at = ? WHERE id = ?",
            [(a, b, i) for i, a, b in proposed],
        )
        if slot.resolved and ends_at != slot.ends_at:  # the game ran long or short: worth learning
            conn.execute("UPDATE slots SET adjusted = 1 WHERE id = ?", (slot.id,))
    return slots(conn, session)


def _shift_later(
    all_slots: list[Slot], slot: Slot, delta: int, now: int | None
) -> dict[int, tuple[int, int]]:
    """New (start, end) of every time box after `slot`, moved by `delta` seconds.

    Breaks between them keep their length. With `now` (during the LAN), none may
    move into the past. Boxes that have started can't move.
    """
    later = [s for s in all_slots if s.starts_at > slot.starts_at]
    moved = {s.id: (s.starts_at + delta, s.ends_at + delta) for s in later}
    for other in later:
        if delta and other.resolved:
            raise UserError("A later time box has already started; it can't be shifted.")
        if delta and now is not None and moved[other.id][0] <= now:
            raise UserError("Shifting would move a later time box into the past.")
    return moved


def _move_end(
    conn: sqlite3.Connection, session: Session, slot: Slot, new_end: int, now: int | None,
    default_minutes: int | None,
) -> None:
    """Give a box a new end and move every later box by the difference (breaks keep their length).

    With a LAN end, boxes moved past it are dropped, unless their vote is open, the last one is
    cut at it, and time a shorter box frees gets new boxes of `default_minutes`. Raises UserError
    (before changing anything) if a later box has started or would move into the past.
    """
    delta = new_end - slot.ends_at
    all_slots = slots(conn, session)
    moved = _shift_later(all_slots, slot, delta, now)
    voting = {s.id for s in all_slots if s.vote_message_id is not None}
    conn.execute("UPDATE slots SET ends_at = ? WHERE id = ?", (new_end, slot.id))
    kept = {}
    for slot_id, (a, b) in moved.items():
        cut = min(b, session.lan_end) if session.lan_end else b
        if slot_id in voting:
            kept[slot_id] = (a, max(cut, a + MIN_SLOT_MINUTES * 60))
        elif cut - a < MIN_SLOT_MINUTES * 60:  # moved past the LAN's end, or what's left is too short
            conn.execute("DELETE FROM slots WHERE id = ?", (slot_id,))
        else:
            kept[slot_id] = (a, cut)
    conn.executemany("UPDATE slots SET starts_at = ?, ends_at = ? WHERE id = ?", [(a, b, i) for i, (a, b) in kept.items()])
    if delta < 0 and session.lan_end and default_minutes:
        last_end = max([new_end] + [b for a, b in kept.values()])
        room = MAX_SLOTS - (len(all_slots) - len(moved) + len(kept))
        boxes = [
            (a, b) for a, b in segment(last_end, min(session.lan_end, last_end - delta), default_minutes * 60)
            if b - a >= MIN_SLOT_MINUTES * 60
        ][: max(room, 0)]
        conn.executemany(
            "INSERT INTO slots (session_id, starts_at, ends_at) VALUES (?, ?, ?)",
            [(session.id, a, b) for a, b in boxes],
        )


def _fit_slot(
    conn: sqlite3.Connection, session: Session, slot: Slot, game: Game, now: int,
    default_minutes: int | None,
) -> None:
    """Give a picked game's time box the game's length (see _move_end). Nothing happens for a
    game without a length. Part of resolve_slot's transaction."""
    if not game.play_minutes:
        return
    new_end = slot.starts_at + game.play_minutes * 60
    if session.lan_end and slot.starts_at < session.lan_end:
        new_end = min(new_end, session.lan_end)
    if new_end - slot.starts_at < MIN_SLOT_MINUTES * 60:
        return
    try:
        _move_end(conn, session, slot, new_end, now, default_minutes)
    except UserError:  # e.g. catching up after a restart: leave the schedule as it is
        return
    conn.execute("UPDATE slots SET fitted_minutes = ? WHERE id = ?", (game.play_minutes, slot.id))


def finish_current(
    conn: sqlite3.Connection, session: Session, now: int, lead_seconds: int, default_minutes: int | None = None
) -> Slot:
    """End the running game early: its box ends in `lead_seconds`, so the rating and the
    vote for the next game come right away, and every later box moves earlier."""
    require_phase(session, Phase.PLAYING)
    with transaction(conn):
        running = next((s for s in slots(conn, session) if s.resolved and s.starts_at <= now < s.ends_at), None)
        if running is None or running.game_id is None or running.cancelled_at is not None:
            raise UserError("No game is running right now.")
        new_end = now + lead_seconds
        if new_end >= running.ends_at or running.rating_message_id is not None:
            raise UserError("This game is ending soon anyway; the rating and the next vote are already due.")
        _move_end(conn, session, running, new_end, now, default_minutes)
        conn.execute("UPDATE slots SET adjusted = 1 WHERE id = ?", (running.id,))
    return get_slot(conn, running.id)


MAX_REASON_LENGTH = 200
MAX_NOTE_LENGTH = 200


def cancel_game(
    conn: sqlite3.Connection, session: Session, user_id: int, now: int, lead_seconds: int,
    default_minutes: int, reason: str | None = None, play_again: bool = False,
) -> Slot:
    """Stop the running game, e.g. because of technical problems. It isn't rated, teaches no
    length, and is only voted on again with `play_again`. The next vote comes right away.

    With a schedule, the next game starts in `lead_seconds`. Game by game, it waits for an admin;
    there a game can also be cancelled after its box ended, until the next one starts.
    """
    require_phase(session, Phase.PLAYING)
    with transaction(conn):
        started = [s for s in slots(conn, session) if s.resolved]
        running = started[-1] if started else None
        if (
            running is None or running.game_id is None or running.cancelled_at is not None or running.stopped
            or (now >= running.ends_at and not session.game_by_game)
        ):
            raise UserError("No game is running right now. To remove a time box that hasn't started, use `/slot remove`.")
        if session.game_by_game:
            conn.execute("UPDATE slots SET ends_at = ? WHERE id = ?", (min(running.ends_at, now), running.id))
        elif now + lead_seconds < running.ends_at:
            _move_end(conn, session, running, now + lead_seconds, now, default_minutes)
        conn.execute(
            "UPDATE slots SET cancelled_at = ?, play_again = ? WHERE id = ?", (now, int(play_again), running.id)
        )
        if len(candidates(conn, session)) > MAX_VOTE_OPTIONS:
            raise UserError(f"The pool already has {MAX_VOTE_OPTIONS} games to vote on, so this one can't go back in.")
        if reason and reason.strip():
            _save_reason(conn, running.id, user_id, reason)
    return get_slot(conn, running.id)


def _save_reason(conn: sqlite3.Connection, slot_id: int, user_id: int, text: str) -> None:
    text = " ".join(text.split())
    if len(text) > MAX_REASON_LENGTH:
        raise UserError(f"The reason can be at most {MAX_REASON_LENGTH} characters.")
    if text:
        conn.execute(
            "INSERT INTO cancel_reasons (slot_id, user_id, reason) VALUES (?, ?, ?)"
            " ON CONFLICT (slot_id, user_id) DO UPDATE SET reason = excluded.reason",
            (slot_id, user_id, text),
        )
    else:
        conn.execute("DELETE FROM cancel_reasons WHERE slot_id = ? AND user_id = ?", (slot_id, user_id))


def require_reasons_open(conn: sqlite3.Connection, slot_id: int, now: int, feedback_seconds: int) -> Slot:
    """The cancelled slot, if players can still say what went wrong."""
    slot = get_slot(conn, slot_id)
    if slot is None or slot.cancelled_at is None:
        raise UserError("This game wasn't cancelled.")
    _require_feedback_open(get_session(conn, slot.session_id), now, feedback_seconds)
    return slot


def give_reason(
    conn: sqlite3.Connection, slot_id: int, user_id: int, text: str, now: int, feedback_seconds: int
) -> str:
    """Save what went wrong for a player; a new text replaces their old one. Empty deletes it."""
    with transaction(conn):
        slot = require_reasons_open(conn, slot_id, now, feedback_seconds)
        _save_reason(conn, slot.id, user_id, text)
    return "Thanks! This is shown when the game comes up at a later LAN." if text.strip() else "Your answer was removed."


def cancel_reasons(conn: sqlite3.Connection, slot: Slot) -> list[tuple[int, str]]:
    """(user_id, reason) for a cancelled game, in the order they were given."""
    return [
        (r["user_id"], r["reason"])
        for r in conn.execute("SELECT user_id, reason FROM cancel_reasons WHERE slot_id = ? ORDER BY rowid", (slot.id,))
    ]


def remove_slot(conn: sqlite3.Connection, session: Session, number: int) -> Slot:
    """Remove a time box by its 1-based position in the schedule."""
    require_phase(session, Phase.SUGGEST, Phase.PLANNING, Phase.PLAYING)
    slot = _slot_by_number(slots(conn, session), number)
    if slot.resolved or slot.vote_open:
        raise UserError("That time box has started or its vote is open; it can't be removed.")
    conn.execute("DELETE FROM slots WHERE id = ?", (slot.id,))
    return slot


def start_playing(conn: sqlite3.Connection, session: Session) -> Session:
    require_phase(session, Phase.PLANNING)
    if not slots(conn, session):
        raise UserError(
            "There are no time boxes. Add some with `/slot add`, or go without: "
            "`/lan start` then adds one per game."
        )
    _require_pool(conn, session)
    return _set_phase(conn, session, Phase.PLAYING)


def _require_pool(conn: sqlite3.Connection, session: Session) -> None:
    if not pool(conn, session):
        raise UserError("The game pool is empty. Add games with `/pool add` first.")


def start_game_by_game(
    conn: sqlite3.Connection, session: Session, now: int, default_minutes: int
) -> Session:
    """Start playing now without a schedule: only the first time box is added; add_next_box adds
    the others. Each waits for start_next_game. The end stays open unless the LAN has one."""
    require_phase(session, Phase.PLANNING)
    _require_pool(conn, session)
    with transaction(conn):
        conn.execute("UPDATE sessions SET game_by_game = 1, lan_start = ? WHERE id = ?", (now, session.id))
        session = _set_phase(conn, session, Phase.PLAYING)
        if add_next_box(conn, session, now, default_minutes) is None:
            raise UserError("The LAN's end is already reached. Set a new one with `/lan edit lan_end:…` first.")
    return session


def add_next_box(
    conn: sqlite3.Connection, session: Session, now: int, default_minutes: int
) -> Slot | None:
    """Game by game: once every time box has started, add the next one right after the last.

    None if there's nothing to add: another box is still to come, no game is left (it goes on
    once there is one) or the LAN's end is reached.
    """
    if not session.game_by_game or session.phase is not Phase.PLAYING:
        return None
    all_slots = slots(conn, session)
    if any(not s.resolved for s in all_slots) or len(all_slots) >= MAX_SLOTS or not candidates(conn, session):
        return None
    starts_at = max([now] + [s.ends_at for s in all_slots])
    ends_at = starts_at + default_minutes * 60
    if session.lan_end:
        ends_at = min(ends_at, session.lan_end)
    if ends_at - starts_at < MIN_SLOT_MINUTES * 60:
        return None
    cur = conn.execute(
        "INSERT INTO slots (session_id, starts_at, ends_at) VALUES (?, ?, ?)", (session.id, starts_at, ends_at)
    )
    return get_slot(conn, cur.lastrowid)


def _require_game_by_game(session: Session) -> None:
    require_phase(session, Phase.PLAYING)
    if not session.game_by_game:
        raise UserError("This LAN follows its schedule, so games start on time. Change it with `/slot edit`.")


def start_next_game(
    conn: sqlite3.Connection, session: Session, now: int, default_minutes: int, name: str | None = None
) -> Slot:
    """Game by game: close the open vote and start its game now. The scheduler then picks the
    winner. A game still running ends now.

    With `name`, that game of the LAN starts instead, whatever the votes say and also if no vote
    is open. It may have been played before or not be in the pool: it's the admin's choice.
    """
    _require_game_by_game(session)
    with transaction(conn):
        chosen = _game_of_lan(conn, session, name) if name else None
        all_slots = slots(conn, session)
        if any(s.released and not s.resolved for s in all_slots):
            raise UserError("A game is already starting.")
        slot = next((s for s in all_slots if not s.resolved and (s.vote_open or chosen)), None)
        if slot is None and chosen is None:
            raise UserError(
                "No vote is open, so there's no winner to start. Pick a game with `/slot start game:…`, "
                "or use `/slot next` to finish the running game and open the next vote."
            )
        if slot is None:  # no box is waiting, e.g. because the pool ran out
            if len(all_slots) >= MAX_SLOTS:
                raise UserError(f"The most is {MAX_SLOTS} time boxes.")
            slot = get_slot(conn, conn.execute(
                "INSERT INTO slots (session_id, starts_at, ends_at) VALUES (?, ?, ?)", (session.id, now, now)
            ).lastrowid)
        ends_at = now + default_minutes * 60
        if session.lan_end and session.lan_end - now >= MIN_SLOT_MINUTES * 60:
            ends_at = min(ends_at, session.lan_end)
        conn.execute(
            "UPDATE slots SET ends_at = ?, adjusted = 1 WHERE session_id = ? AND resolved = 1 AND ends_at > ?",
            (now, session.id, now),
        )
        for later in all_slots:  # boxes an admin added by hand
            if later.starts_at > slot.starts_at:
                delta = max(0, ends_at - slot.ends_at)
                conn.execute(
                    "UPDATE slots SET starts_at = ?, ends_at = ? WHERE id = ?",
                    (later.starts_at + delta, later.ends_at + delta, later.id),
                )
        conn.execute(
            "UPDATE slots SET starts_at = ?, ends_at = ?, released = 1, chosen_game_id = ? WHERE id = ?",
            (now, ends_at, chosen.id if chosen else None, slot.id),
        )
    return get_slot(conn, slot.id)


def stop_game(
    conn: sqlite3.Connection, session: Session, now: int, number: int | None = None, ended_at: int | None = None
) -> Slot:
    """Game by game: save when a game really ended, before or after its time box did. That's the
    time later LANs learn. The rating and the next vote come right away if they aren't there yet.

    Takes the game started last, or the one in time box `number`. Without `ended_at` it ends now.
    """
    _require_game_by_game(session)
    with transaction(conn):
        all_slots = slots(conn, session)
        started = [s for s in all_slots if s.resolved]
        slot = _slot_by_number(all_slots, number) if number else (started[-1] if started else None)
        if slot is None or not slot.resolved or slot.game_id is None:
            raise UserError("No game was started there yet." if number else "No game was started yet.")
        if slot.cancelled_at is not None:
            raise UserError("This game was cancelled, so it has no play time.")
        following = next((s for s in started if s.starts_at > slot.starts_at), None)
        if ended_at is None:
            if following is not None:
                raise UserError("Another game has started since. Say when this one ended with `ended`, e.g. 22:15.")
            if slot.stopped:
                raise UserError("This game was already stopped. To correct the time, give `ended`, e.g. 22:15.")
            ended_at = now
        if ended_at <= slot.starts_at:
            raise UserError("A game must end after it starts.")
        if ended_at > now:
            raise UserError("That's in the future. To make a game's time box longer, use `/slot edit`.")
        if following is not None and ended_at > following.starts_at:
            raise UserError("The next game had already started by then.")
        if following is None:  # boxes still waiting keep their distance to this one
            delta = ended_at - slot.ends_at
            conn.execute(
                "UPDATE slots SET starts_at = starts_at + ?, ends_at = ends_at + ?"
                " WHERE session_id = ? AND resolved = 0 AND starts_at > ?",
                (delta, delta, session.id, slot.starts_at),
            )
        conn.execute("UPDATE slots SET ends_at = ?, adjusted = 1, stopped = 1 WHERE id = ?", (ended_at, slot.id))
    return get_slot(conn, slot.id)


def reopen_vote(conn: sqlite3.Connection, session: Session, now: int) -> Game:
    """Game by game: undo the start of the running game, so its box gets a new vote.
    Returns the game, which can be picked again. Only before its rating is posted."""
    _require_game_by_game(session)
    with transaction(conn):
        all_slots = slots(conn, session)
        started = [s for s in all_slots if s.resolved]
        running = started[-1] if started else None
        if running is None or running.game_id is None or running.cancelled_at is not None or now >= running.ends_at:
            raise UserError("No game is running right now.")
        upcoming = [s for s in all_slots if not s.resolved]
        if running.rating_message_id is not None or any(s.vote_message_id is not None for s in upcoming):
            raise UserError("The rating or the next vote is already posted, so this game stays.")
        game = get_game(conn, running.game_id)
        # No vote was open for the boxes after it; add_next_box adds the next one again.
        conn.executemany("DELETE FROM slots WHERE id = ?", [(s.id,) for s in upcoming])
        conn.execute("DELETE FROM slot_votes WHERE slot_id = ?", (running.id,))
        conn.execute(
            "UPDATE slots SET resolved = 0, released = 0, game_id = NULL, vote_message_id = NULL,"
            " fitted_minutes = NULL, adjusted = 0, chosen_game_id = NULL WHERE id = ?",
            (running.id,),
        )
    return game


def due_actions(all_slots: list[Slot], now: int, lead_seconds: int, by_hand: bool = False) -> list[Action]:
    """What the scheduler should do now, in order. Pure function.

    - A slot whose start has passed gets its game picked ("resolve").
    - The next slot's vote opens once the previous slot is resolved and its
      remaining time is under the lead time (the first slot opens right away).
    - A slot with a game gets its rating message ("rate") when the vote for
      the next slot is due, just before that vote opens: rate first, then vote.
    - A cancelled game isn't rated.
    - `by_hand` (game by game): a slot also waits until an admin has started it.
    """
    actions: list[Action] = []
    previous: Slot | None = None
    previous_resolved = True
    for slot in sorted(all_slots, key=lambda s: s.starts_at):
        resolved = slot.resolved
        if not resolved and previous_resolved:
            if now >= slot.starts_at and (slot.released or not by_hand):
                actions.append(Action("resolve", slot))
                resolved = True
            elif slot.vote_message_id is None:
                opens_at = (
                    now if previous is None
                    else max(previous.starts_at, previous.ends_at - lead_seconds)
                )
                if now >= opens_at:
                    actions.append(Action("open_vote", slot))
        no_game = slot.resolved and slot.game_id is None
        rate_at = max(slot.starts_at, slot.ends_at - lead_seconds)
        unrated = not no_game and slot.cancelled_at is None and slot.rating_message_id is None
        if resolved and unrated and now >= rate_at:
            actions.append(Action("rate", slot))
        previous, previous_resolved = slot, resolved
    return actions


def due_reminder(all_slots: list[Slot], now: int, reminder_seconds: int) -> Slot | None:
    """The running game's time box, if everyone should be reminded now that it ends soon. Pure.
    A box too short to be announced later than its start gets no reminder."""
    for slot in all_slots:
        remind_at = slot.ends_at - reminder_seconds
        if (
            reminder_seconds and slot.resolved and slot.game_id is not None and slot.cancelled_at is None
            and slot.starts_at < remind_at <= now < slot.ends_at and slot.reminded_end != slot.ends_at
        ):
            return slot
    return None


def mark_reminded(conn: sqlite3.Connection, slot: Slot) -> None:
    conn.execute("UPDATE slots SET reminded_end = ? WHERE id = ?", (slot.ends_at, slot.id))


def set_vote_message(conn: sqlite3.Connection, slot: Slot, message_id: int) -> None:
    conn.execute("UPDATE slots SET vote_message_id = ? WHERE id = ?", (message_id, slot.id))


def set_rating_message(conn: sqlite3.Connection, slot: Slot, message_id: int) -> None:
    conn.execute("UPDATE slots SET rating_message_id = ? WHERE id = ?", (message_id, slot.id))


def cast_slot_vote(conn: sqlite3.Connection, slot_id: int, user_id: int, game_id: int) -> str:
    """Vote for the next game. One vote per player; clicking it again removes it."""
    with transaction(conn):
        slot = get_slot(conn, slot_id)
        if slot is None or not slot.vote_open:
            raise UserError("This vote is closed.")
        session = get_session(conn, slot.session_id)
        if session.phase is not Phase.PLAYING:
            raise UserError("This vote is closed.")
        game = get_game(conn, game_id)
        if game is None or game.id not in {g.id for g in candidates(conn, session)}:
            raise UserError("That game is no longer available.")
        row = conn.execute(
            "SELECT game_id FROM slot_votes WHERE slot_id = ? AND user_id = ?",
            (slot.id, user_id),
        ).fetchone()
        if row and row["game_id"] == game.id:
            conn.execute(
                "DELETE FROM slot_votes WHERE slot_id = ? AND user_id = ?", (slot.id, user_id)
            )
            return f"Removed your vote for **{game.name}**."
        conn.execute(
            "INSERT INTO slot_votes (slot_id, user_id, game_id) VALUES (?, ?, ?)"
            " ON CONFLICT (slot_id, user_id) DO UPDATE SET game_id = excluded.game_id",
            (slot.id, user_id, game.id),
        )
    return f"You voted for **{game.name}**."


def slot_vote_counts(conn: sqlite3.Connection, slot: Slot) -> dict[int, int]:
    return dict(
        conn.execute(
            "SELECT game_id, COUNT(*) FROM slot_votes WHERE slot_id = ? GROUP BY game_id",
            (slot.id,),
        ).fetchall()
    )


def resolve_slot(
    conn: sqlite3.Connection, slot: Slot, rng: random.Random | None = None,
    now: int | None = None, default_minutes: int | None = None,
) -> Game | None:
    """Pick the slot's game: most live votes, then best pre-LAN score, then random. A game
    chosen by an admin (see start_next_game) goes before all of them.

    The box then takes the game's length (see _fit_slot); `default_minutes` is the
    length of boxes added to fill time a shorter game frees.
    """
    rng = rng or random.Random()
    with transaction(conn):
        slot = get_slot(conn, slot.id)
        if slot.resolved:
            return get_game(conn, slot.game_id) if slot.game_id else None
        session = get_session(conn, slot.session_id)
        options = candidates(conn, session)
        winner = get_game(conn, slot.chosen_game_id) if slot.chosen_game_id else None
        if winner is None and options:
            counts = slot_vote_counts(conn, slot)
            scores = {g.id: tally(conn, g.id).score for g in options}

            def key(g: Game) -> tuple[int, int]:
                return counts.get(g.id, 0), scores[g.id]

            best = max(key(g) for g in options)
            winner = rng.choice([g for g in options if key(g) == best])
        conn.execute(
            "UPDATE slots SET resolved = 1, game_id = ? WHERE id = ?",
            (winner.id if winner else None, slot.id),
        )
        if winner is not None:
            _fit_slot(conn, session, slot, winner, slot.starts_at if now is None else now, default_minutes)
    return winner


# --- ratings --------------------------------------------------------------


def feedback_closes_at(session: Session, feedback_seconds: int) -> int | None:
    """When ratings and feedback close: a while after the LAN ended. None while it runs."""
    if session.phase is not Phase.ENDED:
        return None
    return (session.ended_at or 0) + feedback_seconds


def _require_feedback_open(session: Session, now: int, feedback_seconds: int) -> None:
    closes = feedback_closes_at(session, feedback_seconds)
    if closes is not None and now >= closes:
        raise UserError(f"Feedback for **{session.name}** is closed.")


def rate(
    conn: sqlite3.Connection,
    slot_id: int,
    user_id: int,
    stars: int,
    now: int,
    feedback_seconds: int,
) -> str:
    """Rate a played game. Open during the LAN and for the feedback window after it."""
    if not 1 <= stars <= 5:
        raise UserError("Ratings go from 1 to 5 stars.")
    with transaction(conn):
        slot = get_slot(conn, slot_id)
        if slot is None or slot.game_id is None:
            raise UserError("There is nothing to rate here.")
        _require_feedback_open(get_session(conn, slot.session_id), now, feedback_seconds)
        conn.execute(
            "INSERT INTO ratings (slot_id, user_id, stars) VALUES (?, ?, ?)"
            " ON CONFLICT (slot_id, user_id) DO UPDATE SET stars = excluded.stars",
            (slot.id, user_id, stars),
        )
        game = get_game(conn, slot.game_id)
    return f"You rated **{game.name}** {'⭐' * stars}."


def require_notes_open(conn: sqlite3.Connection, slot_id: int, now: int, feedback_seconds: int) -> Slot:
    """The played slot, if players can still write a note about its game."""
    slot = get_slot(conn, slot_id)
    if slot is None or slot.game_id is None:
        raise UserError("There is nothing to write about here.")
    _require_feedback_open(get_session(conn, slot.session_id), now, feedback_seconds)
    return slot


def give_note(
    conn: sqlite3.Connection, slot_id: int, user_id: int, text: str, now: int, feedback_seconds: int
) -> str:
    """Save a player's note about a played game; a new one replaces their old one. Empty deletes it."""
    text = " ".join(text.split())
    if len(text) > MAX_NOTE_LENGTH:
        raise UserError(f"A note can be at most {MAX_NOTE_LENGTH} characters.")
    with transaction(conn):
        slot = require_notes_open(conn, slot_id, now, feedback_seconds)
        if text:
            conn.execute(
                "INSERT INTO slot_notes (slot_id, user_id, note) VALUES (?, ?, ?)"
                " ON CONFLICT (slot_id, user_id) DO UPDATE SET note = excluded.note",
                (slot.id, user_id, text),
            )
        else:
            conn.execute("DELETE FROM slot_notes WHERE slot_id = ? AND user_id = ?", (slot.id, user_id))
    return "Thanks! Your note is shown when the game comes up at a later LAN." if text else "Your note was removed."


def notes(conn: sqlite3.Connection, slot: Slot) -> list[tuple[int, str]]:
    """(user_id, note) for a played game, in the order they were given."""
    return [
        (r["user_id"], r["note"])
        for r in conn.execute("SELECT user_id, note FROM slot_notes WHERE slot_id = ? ORDER BY rowid", (slot.id,))
    ]


def note_counts(conn: sqlite3.Connection, session: Session) -> dict[int, int]:
    """{slot id: number of notes} for a LAN's games."""
    return dict(
        conn.execute(
            "SELECT n.slot_id, COUNT(*) FROM slot_notes n JOIN slots sl ON sl.id = n.slot_id"
            " WHERE sl.session_id = ? GROUP BY n.slot_id",
            (session.id,),
        ).fetchall()
    )


def rating_summary(conn: sqlite3.Connection, slot: Slot) -> RatingSummary:
    rows = conn.execute(
        "SELECT user_id, stars FROM ratings WHERE slot_id = ? ORDER BY stars DESC, user_id",
        (slot.id,),
    ).fetchall()
    by_user = [(r["user_id"], r["stars"]) for r in rows]
    average = sum(s for _, s in by_user) / len(by_user) if by_user else None
    return RatingSummary(len(by_user), average, by_user)


def past_ratings(conn: sqlite3.Connection, session: Session) -> dict[str, tuple[float, int]]:
    """Average rating per game (by normalized name) over earlier LANs on this server:
    {norm_name: (average, number of ratings)}. Lets a game re-suggested later keep its rating."""
    rows = conn.execute(
        "SELECT g.norm_name, AVG(r.stars) AS avg, COUNT(r.stars) AS n"
        " FROM ratings r"
        " JOIN slots sl ON sl.id = r.slot_id"
        " JOIN games g ON g.id = sl.game_id"
        " JOIN sessions s ON s.id = sl.session_id"
        " WHERE s.guild_id = ? AND s.id != ?"
        " GROUP BY g.norm_name",
        (session.guild_id, session.id),
    ).fetchall()
    return {r["norm_name"]: (r["avg"], r["n"]) for r in rows}


@dataclass(frozen=True)
class PastLength:
    """How long a game took at earlier LANs on this server, and what players said about it."""

    minutes: float | None  # average play time; None if no box counted
    lans: int
    short: int = 0
    right: int = 0
    long: int = 0

    @property
    def rounded(self) -> int | None:
        """The average in steps of 5 minutes, as a starting length."""
        if self.minutes is None:
            return None
        return min(MAX_PLAY_MINUTES, max(MIN_SLOT_MINUTES, round(self.minutes / 5) * 5))


def past_lengths(conn: sqlite3.Connection, session: Session) -> dict[str, PastLength]:
    """{norm_name: PastLength} over earlier LANs on this server.

    A box counts with the time it really took, if that says something about the game: it was
    fitted to the game's length, or changed while the game ran (`/slot edit`, `/slot next`).
    Boxes cut short by the LAN's end, or by ending the LAN early, don't count.
    """
    rows = conn.execute(
        "SELECT g.norm_name, AVG(sl.ends_at - sl.starts_at) / 60.0 AS minutes, COUNT(DISTINCT s.id) AS lans"
        " FROM slots sl"
        " JOIN games g ON g.id = sl.game_id"
        " JOIN sessions s ON s.id = sl.session_id"
        " WHERE s.guild_id = ? AND s.id != ? AND sl.resolved = 1 AND sl.cancelled_at IS NULL"
        "   AND (sl.fitted_minutes IS NOT NULL OR sl.adjusted = 1)"
        "   AND (s.ended_at IS NULL OR sl.ends_at <= s.ended_at)"
        "   AND NOT (s.lan_end IS NOT NULL AND sl.ends_at >= s.lan_end"
        "            AND (sl.fitted_minutes IS NULL OR sl.ends_at - sl.starts_at < sl.fitted_minutes * 60))"
        " GROUP BY g.norm_name",
        (session.guild_id, session.id),
    ).fetchall()
    found = {r["norm_name"]: PastLength(r["minutes"], r["lans"]) for r in rows}
    verdicts = conn.execute(
        "SELECT g.norm_name, l.verdict, COUNT(*) AS n"
        " FROM slot_lengths l"
        " JOIN slots sl ON sl.id = l.slot_id"
        " JOIN games g ON g.id = sl.game_id"
        " JOIN sessions s ON s.id = sl.session_id"
        " WHERE s.guild_id = ? AND s.id != ? AND sl.cancelled_at IS NULL"
        " GROUP BY g.norm_name, l.verdict",
        (session.guild_id, session.id),
    ).fetchall()
    for r in verdicts:
        current = found.get(r["norm_name"], PastLength(None, 0))
        found[r["norm_name"]] = replace(current, **{r["verdict"]: r["n"]})
    return found


LENGTH_VERDICTS = {"short": "too short", "right": "just right", "long": "too long"}


def vote_length(
    conn: sqlite3.Connection, slot_id: int, user_id: int, verdict: str, now: int, feedback_seconds: int
) -> str:
    """Say whether a played game's box was too short, right or too long. Clicking it again removes it."""
    if verdict not in LENGTH_VERDICTS:
        raise UserError("That's not a choice here.")
    with transaction(conn):
        slot = get_slot(conn, slot_id)
        if slot is None or slot.game_id is None:
            raise UserError("There is nothing to rate here.")
        _require_feedback_open(get_session(conn, slot.session_id), now, feedback_seconds)
        row = conn.execute(
            "SELECT verdict FROM slot_lengths WHERE slot_id = ? AND user_id = ?", (slot.id, user_id)
        ).fetchone()
        if row and row["verdict"] == verdict:
            conn.execute("DELETE FROM slot_lengths WHERE slot_id = ? AND user_id = ?", (slot.id, user_id))
            return "Removed your say on the length."
        conn.execute(
            "INSERT INTO slot_lengths (slot_id, user_id, verdict) VALUES (?, ?, ?)"
            " ON CONFLICT (slot_id, user_id) DO UPDATE SET verdict = excluded.verdict",
            (slot.id, user_id, verdict),
        )
    return f"Noted: the time was {LENGTH_VERDICTS[verdict]}."


def length_votes(conn: sqlite3.Connection, slot: Slot) -> dict[str, int]:
    return dict(
        conn.execute(
            "SELECT verdict, COUNT(*) FROM slot_lengths WHERE slot_id = ? GROUP BY verdict", (slot.id,)
        ).fetchall()
    )


def name_suggestions(
    conn: sqlite3.Connection, session: Session, typed: str, limit: int = 25
) -> list[tuple[str, bool]]:
    """Game names for autocomplete: (name, already suggested in this LAN).

    Offers games of this LAN and of earlier LANs on this server, so players pick
    an existing spelling instead of adding a duplicate. Matches anywhere in the
    name, ignoring case; names starting with the typed text come first.
    """
    current = {
        r["norm_name"]: r["name"]
        for r in conn.execute("SELECT name, norm_name FROM games WHERE session_id = ?", (session.id,))
    }
    earlier: dict[str, str] = {}
    for r in conn.execute(
        "SELECT g.name, g.norm_name FROM games g JOIN sessions s ON s.id = g.session_id"
        " WHERE s.guild_id = ? AND s.id != ? ORDER BY g.id DESC",
        (session.guild_id, session.id),
    ):
        earlier.setdefault(r["norm_name"], r["name"])  # newest spelling wins
    names = {**earlier, **current}
    return [(names[n], n in current) for n in _matching(names, typed)[:limit]]


def known_names(conn: sqlite3.Connection, guild_id: int, typed: str, limit: int = 25) -> list[tuple[str, bool]]:
    """Like name_suggestions while no LAN is open: (name, already saved for the next LAN)."""
    saved = {normalize(i.name): i.name for i in ideas(conn, guild_id)}
    names: dict[str, str] = {}
    for r in conn.execute(
        "SELECT g.name, g.norm_name FROM games g JOIN sessions s ON s.id = g.session_id"
        " WHERE s.guild_id = ? ORDER BY g.id DESC",
        (guild_id,),
    ):
        names.setdefault(r["norm_name"], r["name"])  # newest spelling wins
    names.update(saved)
    return [(names[n], n in saved) for n in _matching(names, typed)[:limit]]


def _matching(names: Iterable[str], typed: str) -> list[str]:
    """The normalized names that contain the typed text; those starting with it come first."""
    needle = normalize(typed)
    return sorted((n for n in names if needle in n), key=lambda n: (not n.startswith(needle), n))


def played(conn: sqlite3.Connection, session: Session) -> list[tuple[Slot, Game, RatingSummary]]:
    result = []
    for slot in slots(conn, session):
        if slot.game_id is not None:
            result.append((slot, get_game(conn, slot.game_id), rating_summary(conn, slot)))
    return result


@dataclass(frozen=True)
class Play:
    """One time a game was played, at any LAN of a server."""

    lan: str
    starts_at: int
    ends_at: int  # when it really ended, if it was cancelled or the LAN was ended during the game
    running: bool
    rating: RatingSummary
    lengths: dict[str, int]  # {verdict: votes}
    cancelled: bool = False
    reasons: tuple[str, ...] = ()  # why it was cancelled
    notes: tuple[str, ...] = ()  # what players wrote about it

    @property
    def minutes(self) -> float:
        return (self.ends_at - self.starts_at) / 60


def _plays(
    conn: sqlite3.Connection, guild_id: int, name: str, now: int, other_than: int | None = None
) -> list[tuple[str, Play]]:
    """(the game's name then, play) for every time a game was played on this server, newest
    first, without the LAN `other_than`."""
    rows = conn.execute(
        "SELECT sl.*, g.name AS game, s.name AS lan, s.ended_at FROM slots sl"
        " JOIN games g ON g.id = sl.game_id"
        " JOIN sessions s ON s.id = sl.session_id"
        " WHERE s.guild_id = ? AND g.norm_name = ? AND sl.resolved = 1"
        "   AND (s.ended_at IS NULL OR sl.starts_at < s.ended_at) AND s.id IS NOT ?"
        " ORDER BY sl.starts_at DESC",
        (guild_id, normalize(name), other_than),
    ).fetchall()
    plays = []
    for r in rows:
        slot = Slot.from_row(r)
        cancelled = slot.cancelled_at is not None
        ends_at = slot.cancelled_at if cancelled else slot.ends_at
        if r["ended_at"]:
            ends_at = min(ends_at, r["ended_at"])
        plays.append((r["game"], Play(
            r["lan"], slot.starts_at, ends_at, not cancelled and ends_at > now,
            rating_summary(conn, slot), length_votes(conn, slot),
            cancelled, tuple(reason for _, reason in cancel_reasons(conn, slot)),
            tuple(note for _, note in notes(conn, slot)),
        )))
    return plays


def game_history(conn: sqlite3.Connection, guild_id: int, name: str, now: int) -> tuple[str, list[Play]]:
    """The game's newest name and every time it was played on this server, newest first."""
    found = _plays(conn, guild_id, name, now)
    if not found:
        raise UserError(f"**{clean_name(name)}** hasn't been played on this server yet.")
    return found[0][0], [play for _, play in found]


def earlier_feedback(conn: sqlite3.Connection, session: Session, name: str, now: int, limit: int = 3) -> list[Play]:
    """The last times a game was played at other LANs on this server that players rated or
    wrote about, or that were cancelled. Each keeps its own feedback, since opinions change."""
    return _with_feedback(_plays(conn, session.guild_id, name, now, other_than=session.id), limit)


def idea_feedback(conn: sqlite3.Connection, guild_id: int, name: str, now: int, limit: int = 3) -> list[Play]:
    """Like earlier_feedback, for a game suggested while no LAN is open."""
    return _with_feedback(_plays(conn, guild_id, name, now), limit)


def _with_feedback(plays: list[tuple[str, Play]], limit: int) -> list[Play]:
    return [p for _, p in plays if p.rating.count or p.notes or p.cancelled][:limit]


def played_names(conn: sqlite3.Connection, guild_id: int, typed: str, limit: int | None = 25) -> list[str]:
    """Names of the games played on this server, for autocomplete; the newest spelling of each."""
    names: dict[str, str] = {}
    for r in conn.execute(
        "SELECT g.name, g.norm_name FROM slots sl"
        " JOIN games g ON g.id = sl.game_id"
        " JOIN sessions s ON s.id = sl.session_id"
        " WHERE s.guild_id = ? AND sl.resolved = 1 ORDER BY sl.starts_at DESC",
        (guild_id,),
    ):
        names.setdefault(r["norm_name"], r["name"])
    return [names[n] for n in _matching(names, typed)[:limit]]


@dataclass(frozen=True)
class PlayedGame:
    """A game with everything players thought of it, over all LANs of a server."""

    name: str
    plays: list[Play]  # newest first

    @property
    def rating(self) -> tuple[float | None, int]:
        """(average over all ratings, how many)."""
        count = sum(p.rating.count for p in self.plays)
        total = sum(p.rating.average * p.rating.count for p in self.plays if p.rating.count)
        return (total / count if count else None), count


def all_played(conn: sqlite3.Connection, guild_id: int, now: int) -> list[PlayedGame]:
    """Every game played on this server, best rated first and unrated ones last."""
    games = []
    for name in played_names(conn, guild_id, "", limit=None):
        plays = [play for _, play in _plays(conn, guild_id, name, now)]
        if plays:
            games.append(PlayedGame(name, plays))
    return sorted(games, key=lambda g: (-(g.rating[0] or 0), -g.rating[1], normalize(g.name)))


@dataclass(frozen=True)
class MyVotes:
    """One player's votes and ratings in a LAN, for their personal overview."""

    votes: list[tuple[Game, str | None]]  # each suggested game and this player's vote, if any
    vetoes_left: int
    live: list[tuple[int, Slot, Game | None]]  # open live votes: (time box number, slot, my pick)
    ratings: list[tuple[int, Slot, Game, int | None]]  # played games: (number, slot, game, my stars)


def my_votes(conn: sqlite3.Connection, session: Session, user_id: int, veto_limit: int) -> MyVotes:
    mine = dict(
        conn.execute(
            "SELECT v.game_id, v.kind FROM votes v JOIN games g ON g.id = v.game_id"
            " WHERE g.session_id = ? AND v.user_id = ?",
            (session.id, user_id),
        ).fetchall()
    )
    # Only games with a card can be voted on; games added straight to the pool can't.
    cards = [
        Game.from_row(r)
        for r in conn.execute(
            "SELECT * FROM games WHERE session_id = ? AND message_id IS NOT NULL ORDER BY name COLLATE NOCASE",
            (session.id,),
        )
    ]
    live, rated = [], []
    for number, slot in enumerate(slots(conn, session), start=1):
        if slot.vote_open:
            row = conn.execute(
                "SELECT game_id FROM slot_votes WHERE slot_id = ? AND user_id = ?", (slot.id, user_id)
            ).fetchone()
            live.append((number, slot, get_game(conn, row["game_id"]) if row else None))
        if slot.game_id is not None and (slot.cancelled_at is None or slot.rating_message_id is not None):
            row = conn.execute(
                "SELECT stars FROM ratings WHERE slot_id = ? AND user_id = ?", (slot.id, user_id)
            ).fetchone()
            rated.append((number, slot, get_game(conn, slot.game_id), row["stars"] if row else None))
    return MyVotes(
        votes=[(g, mine.get(g.id)) for g in cards],
        vetoes_left=max(0, veto_limit - vetoes_used(conn, session, user_id)),
        live=live,
        ratings=rated,
    )


def mark_start_warned(conn: sqlite3.Connection, session: Session) -> None:
    conn.execute("UPDATE sessions SET start_warned = 1 WHERE id = ?", (session.id,))


def due_phase_change(
    session: Session,
    all_slots: list[Slot],
    now: int,
    vote_lead_seconds: int,
    rating_grace_seconds: int,
) -> str | None:
    """Which phase change the outline calls for now: "plan", "start", "end" or None. Pure.

    The playing phase starts one vote lead time before the LAN (or its first
    time box, if earlier), so the vote for the first game is open in time.
    The LAN ends once its end time and the last time box are both past, plus a
    grace period to rate the last game.
    """
    if session.phase is Phase.SUGGEST and session.suggestions_end and now >= session.suggestions_end:
        return "plan"
    if session.phase is Phase.PLANNING and session.lan_start:
        first = min([session.lan_start] + [s.starts_at for s in all_slots])
        if now >= first - vote_lead_seconds:
            return "start"
    if session.phase is Phase.PLAYING and session.lan_end:
        last = max([session.lan_end] + [s.ends_at for s in all_slots])
        if now >= last + rating_grace_seconds:
            return "end"
    return None


def end_session(conn: sqlite3.Connection, session: Session, now: int) -> Session:
    if session.phase is Phase.ENDED:
        raise PhaseChanged(f"**{session.name}** has already ended.")
    return _set_phase(conn, session, Phase.ENDED, ended_at=now)


# --- feedback on the whole LAN --------------------------------------------

MAX_COMMENT_LENGTH = 1000


@dataclass(frozen=True)
class Feedback:
    count: int  # players who rated the LAN
    average: float | None
    by_user: list[tuple[int, int]]  # (user_id, stars)
    comments: list[tuple[int, str]]  # (user_id, comment)


DAY = 86400
# From this hour until that one the next morning, feedback notices wait: they tag everyone.
# Less than a day in between, so a held notice is never too late to be sent.
NIGHT_STARTS, NIGHT_ENDS = 22, 10


def set_summary_message(conn: sqlite3.Connection, session: Session, channel_id: int, message_id: int) -> None:
    conn.execute(
        "UPDATE sessions SET summary_channel_id = ?, summary_message_id = ? WHERE id = ?",
        (channel_id, message_id, session.id),
    )


def set_feedback_message(conn: sqlite3.Connection, session: Session, message_id: int) -> None:
    conn.execute("UPDATE sessions SET feedback_message_id = ? WHERE id = ?", (message_id, session.id))


def due_feedback_notice(session: Session, now: int, feedback_seconds: int) -> str | None:
    """What to tell players about a LAN's feedback now: "remind" a day before it closes, "close"
    once it has, or None. Pure. After more than a day offline, it's too late for a goodbye."""
    closes = feedback_closes_at(session, feedback_seconds)
    if closes is None or session.feedback_closed:
        return None
    if closes <= now < closes + DAY:
        return "close"
    # With a feedback window of a day or less, a reminder would follow the end of the LAN at once.
    if feedback_seconds > DAY and closes - DAY <= now < closes and not session.feedback_reminded:
        return "remind"
    return None


def is_night(now: int, timezone: tzinfo) -> bool:
    hour = datetime.fromtimestamp(now, timezone).hour
    return hour >= NIGHT_STARTS or hour < NIGHT_ENDS


def awaiting_feedback(conn: sqlite3.Connection, now: int, feedback_seconds: int) -> list[int]:
    """Ids of ended LANs that may still need a feedback notice."""
    return [
        r["id"]
        for r in conn.execute(
            "SELECT id FROM sessions WHERE phase = 'ended' AND feedback_closed = 0 AND ended_at > ? ORDER BY id",
            (now - feedback_seconds - DAY,),
        )
    ]


def mark_feedback_notice(conn: sqlite3.Connection, session: Session, notice: str) -> None:
    column = {"remind": "feedback_reminded", "close": "feedback_closed"}[notice]
    conn.execute(f"UPDATE sessions SET {column} = 1 WHERE id = ?", (session.id,))


def require_feedback_open(session: Session, now: int, feedback_seconds: int) -> None:
    """LAN feedback is open from the end of the LAN for the feedback window."""
    if session.phase is not Phase.ENDED:
        raise UserError("Feedback opens when the LAN ends.")
    _require_feedback_open(session, now, feedback_seconds)


def rate_lan(
    conn: sqlite3.Connection, session: Session, user_id: int, stars: int, now: int,
    feedback_seconds: int,
) -> str:
    if not 1 <= stars <= 5:
        raise UserError("Ratings go from 1 to 5 stars.")
    require_feedback_open(session, now, feedback_seconds)
    conn.execute(
        "INSERT INTO lan_feedback (session_id, user_id, stars) VALUES (?, ?, ?)"
        " ON CONFLICT (session_id, user_id) DO UPDATE SET stars = excluded.stars",
        (session.id, user_id, stars),
    )
    return f"You rated **{session.name}** {'⭐' * stars}. Thanks!"


def comment_lan(
    conn: sqlite3.Connection, session: Session, user_id: int, text: str, now: int,
    feedback_seconds: int,
) -> str:
    """Save a player's written feedback; a new one replaces their old one. Empty deletes it."""
    require_feedback_open(session, now, feedback_seconds)
    text = text.strip()
    if len(text) > MAX_COMMENT_LENGTH:
        raise UserError(f"Feedback can be at most {MAX_COMMENT_LENGTH} characters.")
    conn.execute(
        "INSERT INTO lan_feedback (session_id, user_id, comment) VALUES (?, ?, ?)"
        " ON CONFLICT (session_id, user_id) DO UPDATE SET comment = excluded.comment",
        (session.id, user_id, text or None),
    )
    return "Thanks for your feedback!" if text else "Your written feedback was removed."


def own_comment(conn: sqlite3.Connection, session: Session, user_id: int) -> str:
    row = conn.execute(
        "SELECT comment FROM lan_feedback WHERE session_id = ? AND user_id = ?",
        (session.id, user_id),
    ).fetchone()
    return (row["comment"] or "") if row else ""


def feedback(conn: sqlite3.Connection, session: Session) -> Feedback:
    rows = conn.execute(
        "SELECT user_id, stars, comment FROM lan_feedback WHERE session_id = ? ORDER BY user_id",
        (session.id,),
    ).fetchall()
    by_user = [(r["user_id"], r["stars"]) for r in rows if r["stars"] is not None]
    average = sum(s for _, s in by_user) / len(by_user) if by_user else None
    comments = [(r["user_id"], r["comment"]) for r in rows if r["comment"]]
    return Feedback(len(by_user), average, by_user, comments)


# --- everything ever suggested ----------------------------------------------


@dataclass(frozen=True)
class SuggestedGame:
    """A game suggested on a server, at any LAN or for the next one."""

    name: str
    link: str | None
    lans: int  # at how many LANs it was on the list
    up: int
    down: int
    saved: bool  # an idea for the next LAN
    played: PlayedGame | None


def all_suggested(conn: sqlite3.Connection, guild_id: int, now: int) -> list[SuggestedGame]:
    """Every game ever suggested or added on this server, by name."""
    played_by_name = {normalize(g.name): g for g in all_played(conn, guild_id, now)}
    saved = {normalize(i.name): i for i in ideas(conn, guild_id)}
    found: dict[str, SuggestedGame] = {}
    for r in conn.execute(
        "SELECT g.name, g.norm_name, g.link,"
        " (SELECT COUNT(*) FROM votes v WHERE v.game_id = g.id AND v.kind = 'up') AS up,"
        " (SELECT COUNT(*) FROM votes v WHERE v.game_id = g.id AND v.kind = 'down') AS down"
        " FROM games g JOIN sessions s ON s.id = g.session_id WHERE s.guild_id = ? ORDER BY g.id DESC",
        (guild_id,),
    ):
        key = r["norm_name"]
        newer = found.get(key)  # the newest spelling and link win
        found[key] = SuggestedGame(
            newer.name if newer else r["name"], (newer.link if newer else None) or r["link"],
            (newer.lans if newer else 0) + 1, (newer.up if newer else 0) + r["up"],
            (newer.down if newer else 0) + r["down"], key in saved, played_by_name.get(key),
        )
    for key, idea in saved.items():
        if key not in found:
            found[key] = SuggestedGame(idea.name, idea.details.link, 0, 0, 0, True, None)
    return [found[key] for key in sorted(found)]

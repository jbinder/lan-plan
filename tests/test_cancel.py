import asyncio
import sqlite3
from types import SimpleNamespace

import pytest

from lanbot import db, render, service
from lanbot.bot import LanBot
from lanbot.commands import register
from lanbot.config import Config
from lanbot.service import UserError

NOW = 1_800_000_000
MIN = 60
LEAD = 30 * MIN
WEEK = 7 * 24 * 60 * MIN


@pytest.fixture
def conn():
    return db.connect(":memory:")


def by_hand(conn, *games, name="First", now=NOW, open_mode=False):
    """A LAN going game by game whose first game runs since `now`."""
    session = service.create_session(conn, 1, 10, name, False, now)
    session = service.set_open_mode(conn, session, open_mode, 1)
    for game in games:
        service.suggest(conn, session, 7, game)
    session = service.close_suggestions(conn, session, 1, 25)
    session = service.start_game_by_game(conn, session, now, 60)
    session = service.get_session(conn, session.id)
    service.add_next_box(conn, session, now, 60)
    return session, play(conn, session, games[0], now)


def play(conn, session, game, now):
    slot = next(s for s in service.slots(conn, session) if not s.resolved)
    service.set_vote_message(conn, slot, 99)
    service.cast_slot_vote(conn, slot.id, 7, service.find_game(conn, session, game).id)
    service.start_next_game(conn, session, now, 60)
    service.resolve_slot(conn, service.get_slot(conn, slot.id), now=now, default_minutes=60)
    return service.get_slot(conn, slot.id)


def cancel(conn, session, minute, **kwargs):
    return service.cancel_game(conn, session, 7, NOW + minute * MIN, LEAD, 60, **kwargs)


def names(conn, session):
    return [g.name for g in service.candidates(conn, session)]


def due(conn, session, minute):
    actions = service.due_actions(service.slots(conn, session), NOW + minute * MIN, LEAD, session.game_by_game)
    return [a.kind for a in actions]


def test_cancelling_opens_the_next_vote_without_a_rating(conn):
    session, slot = by_hand(conn, "Civ", "Doom")
    service.add_next_box(conn, session, NOW + MIN, 60)
    assert due(conn, session, 10) == []
    cancelled = cancel(conn, session, 10, reason="  crashed\non start ")
    assert cancelled.id == slot.id and cancelled.ends_at == cancelled.cancelled_at == NOW + 10 * MIN
    assert service.cancel_reasons(conn, cancelled) == [(7, "crashed on start")]
    assert due(conn, session, 10) == ["open_vote"]
    assert names(conn, session) == ["Doom"]
    assert play(conn, session, "Doom", NOW + 12 * MIN).starts_at == NOW + 12 * MIN


def test_play_again_puts_the_game_back(conn):
    session, _ = by_hand(conn, "Civ")
    assert names(conn, session) == []
    cancel(conn, session, 10, play_again=True)
    assert names(conn, session) == ["Civ"]
    service.add_next_box(conn, session, NOW + 11 * MIN, 60)
    play(conn, session, "Civ", NOW + 15 * MIN)
    assert names(conn, session) == []  # now it's been played


def test_a_game_put_back_can_leave_the_pool_but_not_be_deleted(conn):
    session, _ = by_hand(conn, "Civ", "Doom", open_mode=True)
    cancel(conn, session, 10, play_again=True)
    assert not service.delete_game(conn, service.find_game(conn, session, "Civ"))
    service.pool_remove(conn, session, "Civ")
    assert names(conn, session) == ["Doom"]


def test_a_full_pool_takes_no_game_back(conn):
    session, slot = by_hand(conn, "Civ", open_mode=True)
    for i in range(service.MAX_VOTE_OPTIONS):
        service.suggest(conn, session, 100 + i, f"Game {i}")
    with pytest.raises(UserError, match="can't go back"):
        cancel(conn, session, 10, play_again=True)
    assert service.get_slot(conn, slot.id) == slot  # nothing changed


def test_only_a_started_game_can_be_cancelled_and_only_once(conn):
    session, _ = by_hand(conn, "Civ", "Doom")
    cancel(conn, session, 70)  # its box is over, but nothing else has started
    for change in (
        lambda: cancel(conn, session, 71),
        lambda: service.reopen_vote(conn, session, NOW + 5 * MIN),
        lambda: service.finish_current(conn, session, NOW + 5 * MIN, LEAD, 60),
    ):
        with pytest.raises(UserError, match="No game is running"):
            change()


def test_a_too_long_reason_cancels_nothing(conn):
    session, slot = by_hand(conn, "Civ")
    with pytest.raises(UserError, match="at most"):
        cancel(conn, session, 10, reason="x" * 201)
    assert service.get_slot(conn, slot.id) == slot


def test_with_a_schedule_the_next_game_starts_after_the_vote(conn):
    session = service.create_session(conn, 1, 10, "First", False, NOW)
    for game in ("Civ", "Doom"):
        service.suggest(conn, session, 7, game)
    session = service.set_outline(conn, session, NOW, 60, lan_start=NOW, lan_end=NOW + 180 * MIN)
    session = service.start_playing(conn, service.close_suggestions(conn, session, 1, 20))
    first = service.slots(conn, session)[0]
    service.resolve_slot(conn, first, now=NOW, default_minutes=60)
    cancel(conn, session, 10)
    assert service.slots(conn, session)[1].starts_at == NOW + 40 * MIN
    assert due(conn, session, 10) == ["open_vote"]


def test_players_say_what_went_wrong(conn):
    session, slot = by_hand(conn, "Civ")
    with pytest.raises(UserError, match="wasn't cancelled"):
        service.give_reason(conn, slot.id, 8, "lag", NOW, WEEK)
    slot = cancel(conn, session, 10, reason="crash")
    service.give_reason(conn, slot.id, 8, "lag", NOW + 11 * MIN, WEEK)
    service.give_reason(conn, slot.id, 8, "no [server](http://x)", NOW + 12 * MIN, WEEK)
    game = service.get_game(conn, slot.game_id)
    embed, view = render.cancelled(game, slot, service.cancel_reasons(conn, slot), False, {8: "Ann"})
    assert "• crash" in embed.description and "Ann" not in embed.description
    assert "\\[server](http://x)" in embed.description  # escaped, so not a masked link
    assert view.children[0].item.custom_id == f"lan:x:{slot.id}"
    public, _ = render.cancelled(game, slot, service.cancel_reasons(conn, slot), True, {8: "Ann"})
    assert "Ann: no" in public.description
    service.give_reason(conn, slot.id, 8, " ", NOW + 13 * MIN, WEEK)
    assert service.cancel_reasons(conn, slot) == [(7, "crash")]
    service.end_session(conn, session, NOW + 20 * MIN)
    with pytest.raises(UserError, match="closed"):
        service.give_reason(conn, slot.id, 8, "late", NOW + 21 * MIN + WEEK, WEEK)


def test_later_lans_show_why_and_learn_no_length(conn):
    session, slot = by_hand(conn, "Civ", "Doom")
    conn.execute("UPDATE slots SET adjusted = 1 WHERE id = ?", (slot.id,))
    cancel(conn, session, 10, reason="crash")
    schedule = render.ratings(session, service.played(conn, session), "Ratings").description
    assert "Civ: 🛑 cancelled" in schedule
    assert service.my_votes(conn, session, 7, 2).ratings == []
    service.end_session(conn, session, NOW + 20 * MIN)

    later = service.create_session(conn, 1, 10, "Second", False, NOW + WEEK)
    earlier = service.earlier_feedback(conn, later, "civ", NOW + WEEK)
    assert [(p.lan, p.cancelled, p.reasons) for p in earlier] == [("First", True, ("crash",))]
    assert service.earlier_feedback(conn, session, "civ", NOW + WEEK) == []
    assert "civ" not in service.past_lengths(conn, later)
    game = service.suggest(conn, later, 7, "Civ")
    card, _ = render.suggestion(
        game, service.Tally(), False, True, earlier=earlier
    )
    assert f'**First**, <t:{NOW}:D>: 🛑 cancelled\nWhy: "crash"' in card.description
    text = render.game_history(*service.game_history(conn, 1, "Civ", NOW + WEEK)).description
    assert "**cancelled after 10 min**" in text and 'Why: "crash"' in text and "Played" not in text


def test_older_databases_get_the_new_columns(tmp_path):
    path = str(tmp_path / "old.sqlite3")
    old = sqlite3.connect(path)
    old.executescript(
        "CREATE TABLE slots (id INTEGER PRIMARY KEY, session_id INTEGER NOT NULL, starts_at INTEGER NOT NULL,"
        " ends_at INTEGER NOT NULL, game_id INTEGER, resolved INTEGER NOT NULL DEFAULT 0,"
        " vote_message_id INTEGER, rating_message_id INTEGER);"
        "INSERT INTO slots (id, session_id, starts_at, ends_at, resolved) VALUES (1, 1, 10, 20, 1);"
    )
    old.close()
    slot = service.get_slot(db.connect(path), 1)
    assert (slot.starts_at, slot.ends_at, slot.resolved) == (10, 20, True)
    assert slot.cancelled_at is None and slot.chosen_game_id is None


def test_the_command_and_form_work_together(monkeypatch):
    config = Config.from_env({"DISCORD_TOKEN": "x", "DB_PATH": ":memory:", "STORE_LOOKUP": "false"})
    bot = LanBot(config, db.connect(":memory:"))
    register(bot)
    now = NOW + 10 * MIN
    monkeypatch.setattr("time.time", lambda: now)
    session, slot = by_hand(bot.conn, "Civ", "Doom")
    posted, replies, edits = [], [], []

    async def send(**kwargs):
        posted.append(kwargs["embed"].title)
        return SimpleNamespace(id=len(posted))

    async def channel_for(session):
        return SimpleNamespace(send=send)

    async def reply(text=None, **kwargs):
        replies.append(text)

    async def modal(form):
        replies.append(form)

    async def edit(**kwargs):
        edits.append(kwargs["embed"].description)

    monkeypatch.setattr(bot, "channel_for", channel_for)
    admin = SimpleNamespace(id=7, display_name="Ann", roles=[], guild_permissions=SimpleNamespace(manage_guild=True))
    monkeypatch.setattr("lanbot.commands.discord.Member", SimpleNamespace)
    interaction = SimpleNamespace(
        guild_id=1, user=admin, permissions=SimpleNamespace(manage_guild=True),
        response=SimpleNamespace(send_message=reply, send_modal=modal),
        message=SimpleNamespace(edit=edit),
    )

    async def scenario():
        await bot.tree.get_command("slot").get_command("cancel").callback(interaction, "crash", False)
        await bot.handle_reason_button(interaction, slot.id)
        assert replies[-1].text.default == "crash"
        await bot.handle_reason_text(interaction, slot.id, "wrong version")

    asyncio.run(scenario())
    assert posted == ["🛑 Civ was cancelled", "🗳️ What do we play next?"]
    assert "• wrong version" in edits[0] and "crash" not in edits[0]

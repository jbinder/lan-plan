import asyncio
from dataclasses import replace
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import discord
import pytest

from lanbot import db, render, service
from lanbot.bot import LanBot
from lanbot.commands import register
from lanbot.config import Config

NOW = 1_800_000_000
MIN = 60
DAY = 24 * 60 * MIN
WEEK = 7 * DAY


@pytest.fixture
def bot(monkeypatch):
    config = Config.from_env({"DISCORD_TOKEN": "x", "DB_PATH": ":memory:", "STORE_LOOKUP": "false", "TZ": "Etc/GMT-4"})  # NOW is noon
    bot = LanBot(config, db.connect(":memory:"))
    register(bot)
    bot.sent, bot.edits, bot.embeds = [], [], 2

    async def send(content=None, **kwargs):
        bot.sent.append((content, kwargs.get("embed")))
        return SimpleNamespace(id=len(bot.sent))

    async def edit(**kwargs):
        bot.edits.append(kwargs["embeds"])

    async def fetch_message(message_id):
        if bot.embeds is None:
            raise discord.NotFound(SimpleNamespace(status=404, reason=""), "gone")
        return SimpleNamespace(id=message_id, embeds=[None] * bot.embeds, edit=edit)

    async def channel_for(session):
        return SimpleNamespace(send=send)

    async def no_attach(session):
        return False

    monkeypatch.setattr(bot, "channel_for", channel_for)
    monkeypatch.setattr(bot, "can_attach", no_attach)
    monkeypatch.setattr(bot, "get_partial_messageable", lambda channel_id: SimpleNamespace(fetch_message=fetch_message))
    return bot


def at(monkeypatch, when):
    monkeypatch.setattr("time.time", lambda: when)


def lan(bot, *games, name="First", ended=NOW):
    """An ended LAN where each game was played for an hour. Returns it and the slot ids."""
    session = service.create_session(bot.conn, 1, 10, name, False, ended - DAY)
    ids = []
    for number, game in enumerate(games):
        start = ended - (len(games) - number) * 60 * MIN
        found = service.suggest(bot.conn, session, 7, game)
        ids.append(bot.conn.execute(
            "INSERT INTO slots (session_id, starts_at, ends_at, game_id, resolved, rating_message_id)"
            " VALUES (?, ?, ?, ?, 1, 90)", (session.id, start, start + 60 * MIN, found.id),
        ).lastrowid)
    return service.end_session(bot.conn, session, ended), ids


def click():
    async def nothing(*args, **kwargs):
        pass

    return SimpleNamespace(
        guild_id=1, user=SimpleNamespace(id=7, display_name="Ann"), message=None,
        response=SimpleNamespace(edit_message=nothing, send_message=nothing, is_done=lambda: False),
        followup=SimpleNamespace(send=nothing),
    )


# --- the summary ----------------------------------------------------------


def test_ratings_and_notes_update_the_summary(bot, monkeypatch):
    at(monkeypatch, NOW + DAY)
    session, (slot,) = lan(bot, "Quake")
    service.set_summary_message(bot.conn, session, 20, 55)
    asyncio.run(bot.handle_rating(click(), slot, 4))
    banner, ratings = bot.edits[-1]
    assert banner.image.url == "attachment://ended.png"
    assert "Quake: ⭐ 4.0 (1)" in ratings.description and "📝" not in ratings.description
    bot.embeds = 1  # posted without the banner
    asyncio.run(bot.handle_note_text(click(), slot, "fun"))
    (ratings,) = bot.edits[-1]
    assert "⭐ 4.0 (1) · 📝 1 · [rate]" in ratings.description


def test_a_deleted_or_unknown_summary_does_not_stop_the_rating(bot, monkeypatch):
    at(monkeypatch, NOW + DAY)
    session, (slot,) = lan(bot, "Quake")
    asyncio.run(bot.handle_rating(click(), slot, 4))
    service.set_summary_message(bot.conn, session, 20, 55)
    bot.embeds = None
    asyncio.run(bot.handle_rating(click(), slot, 5))
    assert bot.edits == []
    assert service.rating_summary(bot.conn, service.get_slot(bot.conn, slot)).average == 5


def test_both_ways_to_end_a_lan_remember_their_messages(bot, monkeypatch):
    monkeypatch.setattr("lanbot.commands.discord.Member", SimpleNamespace)
    at(monkeypatch, NOW)
    session = service.create_session(bot.conn, 1, 10, "By hand", False, NOW)

    async def answer(**kwargs):
        return SimpleNamespace(message_id=55)

    rights = SimpleNamespace(manage_guild=True)
    interaction = SimpleNamespace(
        guild_id=1, channel_id=20, permissions=rights, app_permissions=SimpleNamespace(attach_files=False, mention_everyone=False),
        user=SimpleNamespace(id=7, roles=[], guild_permissions=rights), response=SimpleNamespace(send_message=answer),
    )
    asyncio.run(bot.tree.get_command("lan").get_command("end").callback(interaction))
    session = service.get_session(bot.conn, session.id)
    assert (session.summary_channel_id, session.summary_message_id, session.feedback_message_id) == (20, 55, 1)

    session = service.create_session(bot.conn, 1, 10, "On time", False, NOW)
    bot.conn.execute("UPDATE sessions SET phase = 'playing', lan_end = ? WHERE id = ?", (NOW - DAY, session.id))
    asyncio.run(bot.tick())
    session = service.get_session(bot.conn, session.id)
    assert (session.summary_channel_id, session.summary_message_id, session.feedback_message_id) == (10, 2, 3)


# --- reminder and goodbye -------------------------------------------------


def test_players_are_reminded_a_day_before_and_thanked_at_the_end(bot, monkeypatch):
    session, (quake, civ, doom) = lan(bot, "Quake", "Civ", "Doom")
    service.set_feedback_message(bot.conn, session, 77)
    service.rate(bot.conn, quake, 7, 5, NOW, WEEK)
    service.rate(bot.conn, civ, 7, 3, NOW, WEEK)
    service.rate_lan(bot.conn, session, 7, 4, NOW, WEEK)
    bot.conn.execute("UPDATE slots SET cancelled_at = ends_at WHERE id = ?", (doom,))

    def tick(when):
        before = len(bot.sent)
        at(monkeypatch, when)
        asyncio.run(bot.tick())
        asyncio.run(bot.tick())
        return bot.sent[before:]

    assert tick(NOW + 6 * DAY - 1) == []
    ((text, embed),) = tick(NOW + 6 * DAY)
    assert f"closes <t:{NOW + WEEK}:R>" in text and "/myvotes" in text and "/77)" in text
    assert "[rate]" in embed.description
    assert tick(NOW + WEEK - 1) == []
    ((text, _),) = tick(NOW + WEEK)
    assert "Thank you all" in text and "We played 2 games and you gave the LAN ⭐ 4.0." in text
    assert "Best rated: **Quake** (⭐ 5.0)" in text and "look forward to the next one" in text
    assert tick(NOW + WEEK + 60) == []


def test_the_goodbye_fits_a_lan_without_games_and_one_followed_by_another(bot, monkeypatch):
    lan(bot)
    service.create_session(bot.conn, 1, 10, "Second", False, NOW)
    at(monkeypatch, NOW + WEEK)
    asyncio.run(bot.tick())
    (text, _), = bot.sent
    assert "We played" not in text and "Best rated" not in text and "**Second** is already open" in text


def test_notices_are_only_sent_when_they_make_sense(bot):
    session, _ = lan(bot)
    due = service.due_feedback_notice
    assert due(session, NOW + WEEK + DAY - 1, WEEK) == "close"
    assert due(session, NOW + WEEK + DAY, WEEK) is None  # e.g. LANs from before the update
    assert service.awaiting_feedback(bot.conn, NOW + WEEK + DAY, WEEK) == []
    assert due(session, NOW, DAY) is None  # the window is too short for a reminder
    assert due(session, NOW + DAY, DAY) == "close"
    assert due(replace(session, feedback_closed=True), NOW + WEEK, WEEK) is None
    assert due(replace(session, phase=service.Phase.PLAYING, ended_at=None), NOW + WEEK, WEEK) is None


def test_notices_wait_for_the_morning(bot, monkeypatch):
    night = NOW + 15 * 60 * MIN  # the LAN ends at 3:00
    session, _ = lan(bot, ended=night)

    def sent(when):
        before = len(bot.sent)
        at(monkeypatch, when)
        asyncio.run(bot.tick())
        return len(bot.sent) - before

    for due in (night + 6 * DAY, night + WEEK):
        assert [sent(due), sent(due + 7 * 60 * MIN - 1), sent(due + 7 * 60 * MIN)] == [0, 0, 1]
    assert "Thank you all" in bot.sent[-1][0]
    with pytest.raises(service.UserError):  # closed on time, even though the goodbye came later
        service.rate_lan(bot.conn, session, 7, 4, night + WEEK, WEEK)


@pytest.mark.parametrize("hour, night", [(0, True), (9, True), (10, False), (21, False), (22, True)])
def test_night_follows_the_time_zone(hour, night):
    berlin = ZoneInfo("Europe/Berlin")
    for month in (1, 7):  # winter and summer time
        assert service.is_night(int(datetime(2027, month, 4, hour, 30, tzinfo=berlin).timestamp()), berlin) is night


def test_a_channel_that_cannot_be_used_gets_the_notice_later(bot, monkeypatch):
    session, _ = lan(bot)
    working = bot.channel_for

    async def unreachable(session):
        return None

    at(monkeypatch, NOW + WEEK)
    monkeypatch.setattr(bot, "channel_for", unreachable)
    asyncio.run(bot.tick())
    assert not service.get_session(bot.conn, session.id).feedback_closed
    monkeypatch.setattr(bot, "channel_for", working)
    asyncio.run(bot.tick())
    assert len(bot.sent) == 1


# --- /games show:suggested ------------------------------------------------


def test_all_suggested_games_are_listed_once(bot):
    first, (quake,) = lan(bot, "Quake", ended=NOW - WEEK)
    service.rate(bot.conn, quake, 7, 5, NOW - WEEK, WEEK)
    second = service.create_session(bot.conn, 1, 10, "Second", False, NOW)
    again = service.suggest(bot.conn, second, 8, "QUAKE", service.Details(link="https://example.com/q"))
    service.suggest(bot.conn, second, 8, "Anno")
    service.cast_vote(bot.conn, again, 7, "up", 2)
    service.end_session(bot.conn, second, NOW)
    service.add_idea(bot.conn, 1, 7, "Doom")
    service.add_idea(bot.conn, 2, 7, "Elsewhere")
    (page,) = render.suggested_pages(service.all_suggested(bot.conn, 1, NOW))
    assert page.title.endswith("(3)")
    assert page.description.splitlines() == [
        "• **Anno** · at 1 LAN · not played yet",
        "• **Doom** · 💡 saved for the next LAN · not played yet",
        "• [**QUAKE**](https://example.com/q) · at 2 LANs: 👍 1 👎 0 · ⭐ 5.0 (1) · played once, 1 h",
    ]


def test_the_games_command_shows_either_list(bot, monkeypatch):
    at(monkeypatch, NOW)
    lan(bot, "Quake")
    service.add_idea(bot.conn, 1, 7, "Doom")
    shown = []

    async def answer(**kwargs):
        shown.append(kwargs["embed"])

    interaction = SimpleNamespace(guild_id=1, response=SimpleNamespace(send_message=answer))
    command = bot.tree.get_command("games")
    asyncio.run(command.callback(interaction))
    asyncio.run(command.callback(interaction, show="suggested"))
    assert "Doom" not in shown[0].description and "Doom" in shown[1].description
    assert [c.value for c in command._params["show"].choices] == ["played", "suggested"]


def test_long_lists_of_suggestions_get_pages(bot):
    games = [service.SuggestedGame(f"{'x' * 70} {i}", "https://example.com", 1, 1, 0, False, None) for i in range(100)]
    pages = render.suggested_pages(games)
    assert len(pages) > 1 and sum(p.description.count("•") for p in pages) == 100
    assert "/games show:suggested page:2" in pages[0].footer.text

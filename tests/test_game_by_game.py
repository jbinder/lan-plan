import asyncio
from types import SimpleNamespace

import pytest

from lanbot import db, service
from lanbot.bot import LanBot
from lanbot.commands import register
from lanbot.config import Config
from lanbot.service import Phase, UserError

NOW = 1_800_000_000
MIN = 60


@pytest.fixture
def bot():
    config = Config.from_env({"DISCORD_TOKEN": "x", "DB_PATH": ":memory:", "STORE_LOOKUP": "false"})
    return LanBot(config, db.connect(":memory:"))


def planned(bot, *games, open_mode=False, lan_end=None):
    """A LAN in planning without time boxes; games are (name, length) pairs."""
    session = service.create_session(bot.conn, 1, 10, "Winter LAN", False, NOW)
    session = service.set_open_mode(bot.conn, session, open_mode, 1)
    for name, minutes in games:
        service.suggest(bot.conn, session, 7, name, service.Details(play_minutes=minutes))
    if lan_end:
        session = service.set_outline(bot.conn, session, NOW, 60, lan_end=lan_end)
    return service.close_suggestions(bot.conn, session, 1, 20)


def start(bot, session, now=NOW):
    return service.start_game_by_game(bot.conn, session, now, 5 * MIN, 60)


def boxes(bot, session):
    return [((s.starts_at - NOW) // MIN, (s.ends_at - NOW) // MIN) for s in service.slots(bot.conn, session)]


@pytest.fixture
def sent(bot, monkeypatch):
    messages = []

    class Channel:
        async def send(self, content=None, **kwargs):
            messages.append(content or kwargs["embed"].title)
            return SimpleNamespace(id=len(messages))

        def get_partial_message(self, message_id):
            async def edit(**kwargs):
                pass

            return SimpleNamespace(edit=edit)

    async def channel_for(session):
        return Channel()

    async def no_attach(session):
        return False

    monkeypatch.setattr(bot, "channel_for", channel_for)
    monkeypatch.setattr(bot, "can_attach", no_attach)
    return messages


def run(bot, session, minutes):
    session = service.get_session(bot.conn, session.id)
    asyncio.run(bot.run_session(session, NOW + minutes * MIN))


def test_boxes_follow_each_game_with_an_open_end(bot, sent):
    session = start(bot, planned(bot, ("Civ", 90), ("Quake", None)))
    assert session.phase is Phase.PLAYING and session.lan_end is None
    assert boxes(bot, session) == [(5, 65)]
    run(bot, session, 0)
    assert sent == ["🗳️ What do we play next?"]
    civ = service.find_game(bot.conn, session, "Civ")
    service.cast_slot_vote(bot.conn, service.slots(bot.conn, session)[0].id, 7, civ.id)
    run(bot, session, 5)
    assert "**Civ**" in sent[-1]
    run(bot, session, 6)
    assert boxes(bot, session) == [(5, 95), (95, 155)]  # Civ's own length, then one more box
    run(bot, session, 65)
    assert sent[-2:] == ["⭐ Rate Civ", "🗳️ What do we play next?"]
    run(bot, session, 95)
    assert "**Quake**" in sent[-1] and "last game in the pool" in sent[-1]
    run(bot, session, 500)
    assert len(boxes(bot, session)) == 2  # no games left: nothing more is added


def test_goes_on_when_a_game_is_suggested_after_the_pool_ran_out(bot, sent):
    session = start(bot, planned(bot, ("Quake", None), open_mode=True))
    for minutes in (0, 5, 200):
        run(bot, session, minutes)
    assert boxes(bot, session) == [(5, 65)]
    service.suggest(bot.conn, session, 8, "Doom")
    run(bot, session, 201)
    assert boxes(bot, session) == [(5, 65), (206, 266)]
    assert sent[-1] == "🗳️ What do we play next?"


def test_finishing_early_pulls_the_next_box_forward(bot, sent):
    session = start(bot, planned(bot, ("Quake", None), ("Civ", None)))
    for minutes in (0, 5, 6):
        run(bot, session, minutes)
    service.finish_current(bot.conn, session, NOW + 20 * MIN, 10 * MIN, 60)
    assert boxes(bot, session) == [(5, 30), (30, 90)]


def test_a_given_end_is_kept(bot, sent):
    session = start(bot, planned(bot, ("A", None), ("B", None), ("C", None), lan_end=NOW + 90 * MIN))
    for minutes in (0, 5, 6, 65, 66):
        run(bot, session, minutes)
    assert boxes(bot, session) == [(5, 65), (65, 90)]


def test_a_failed_start_changes_nothing(bot):
    session = planned(bot, ("Quake", None), lan_end=NOW + 90 * MIN)
    with pytest.raises(UserError, match="end is already reached"):
        start(bot, session, NOW + 90 * MIN)
    assert service.get_session(bot.conn, session.id) == session
    assert boxes(bot, session) == []


def test_needs_games_in_the_pool(bot):
    with pytest.raises(UserError, match="pool is empty"):
        start(bot, planned(bot))


def test_planned_boxes_are_not_added_to(bot, sent):
    session = planned(bot, ("Quake", None), ("Civ", None))
    service.add_slot(bot.conn, session, NOW, NOW + 60 * MIN, NOW)
    bot.enter_playing(session, False, game_by_game=True)
    for minutes in (0, 1, 70):
        run(bot, session, minutes)
    assert boxes(bot, session) == [(0, 60)]


def test_lan_start_command_starts_without_time_boxes(bot, sent, monkeypatch):
    monkeypatch.setattr("lanbot.bot.time.time", lambda: NOW)
    monkeypatch.setattr("lanbot.commands.discord.Member", SimpleNamespace)
    register(bot)
    session = planned(bot, ("Quake", None))
    replies = []

    async def reply(**kwargs):
        replies.append(kwargs["content"])

    user = SimpleNamespace(id=7, guild_permissions=SimpleNamespace(manage_guild=True), roles=[])
    interaction = SimpleNamespace(
        guild_id=1, user=user, app_permissions=SimpleNamespace(attach_files=False),
        response=SimpleNamespace(send_message=reply),
    )
    asyncio.run(bot.tree.get_command("lan").get_command("start").callback(interaction))
    assert "game by game until an admin ends it" in replies[0]
    assert sent == ["🗳️ What do we play next?"]
    assert boxes(bot, session) == [(5, 65)]


def test_scheduled_start_without_boxes_still_waits_for_the_command(bot):
    with pytest.raises(UserError, match="no time boxes"):
        bot.enter_playing(planned(bot, ("Quake", None)), False)

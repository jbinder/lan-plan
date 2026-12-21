import asyncio
from types import SimpleNamespace

import pytest

from lanbot import db, service
from lanbot.bot import LanBot
from lanbot.config import Config
from lanbot.service import UserError

NOW = 1_800_000_000


@pytest.fixture
def bot():
    config = Config.from_env({"DISCORD_TOKEN": "x", "DB_PATH": ":memory:", "STORE_LOOKUP": "false"})
    return LanBot(config, db.connect(":memory:"))


def test_buttons_only_work_in_their_own_server(bot):
    session = service.create_session(bot.conn, 1, 10, "Winter LAN", False, NOW)
    assert bot.session_for(SimpleNamespace(guild_id=1), session.id).id == session.id
    with pytest.raises(UserError, match="doesn't belong to this server"):
        bot.session_for(SimpleNamespace(guild_id=2), session.id)


def test_scheduler_never_runs_twice_at_once(bot, monkeypatch):
    service.create_session(bot.conn, 1, 10, "Winter LAN", False, NOW)
    running, overlaps = [], []

    async def slow_follow(session, now):
        if running:
            overlaps.append(session.id)
        running.append(session.id)
        await asyncio.sleep(0.01)  # e.g. waiting for Discord
        running.pop()
        return session

    monkeypatch.setattr(bot, "follow_outline", slow_follow)

    async def run():
        await asyncio.gather(bot.tick(), bot.tick(), bot.tick())

    asyncio.run(run())
    assert overlaps == []


def test_scheduler_survives_errors(bot, monkeypatch):
    service.create_session(bot.conn, 1, 10, "Winter LAN", False, NOW)

    async def broken(session, now):
        raise RuntimeError("boom")

    monkeypatch.setattr(bot, "follow_outline", broken)
    asyncio.run(bot.tick())  # logged, not raised


def test_phase_change_by_someone_else_is_not_announced_twice(bot, monkeypatch):
    session = service.create_session(bot.conn, 1, 10, "Winter LAN", False, NOW)
    session = service.set_outline(bot.conn, session, NOW, 60, suggestions_end=NOW - 60)
    stale = service.get_session(bot.conn, session.id)
    service.close_suggestions(bot.conn, session, 1, 20)  # an admin ran /lan plan meanwhile
    sent = []

    async def fake_channel(session):
        return SimpleNamespace(send=lambda **kwargs: sent.append(kwargs) or asyncio.sleep(0))

    monkeypatch.setattr(bot, "channel_for", fake_channel)
    result = asyncio.run(bot.follow_outline(stale, NOW))
    assert sent == []
    assert result.phase is service.Phase.PLANNING


def test_old_cards_are_redrawn_once(bot, monkeypatch):
    session = service.create_session(bot.conn, 1, 10, "Winter LAN", False, NOW)
    quake = service.suggest(bot.conn, session, 201, "Quake")
    service.set_game_message(bot.conn, quake.id, 11)
    bot.conn.execute("UPDATE games SET card_version = 0")
    edited = []

    async def fake_edit(session, message_id, **kwargs):
        edited.append(message_id)
        return True

    async def no_attach(session):
        return False

    monkeypatch.setattr(bot, "edit_message", fake_edit)
    monkeypatch.setattr(bot, "can_attach", no_attach)
    asyncio.run(bot.update_old_cards())
    asyncio.run(bot.update_old_cards())
    assert edited == [11]

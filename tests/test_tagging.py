import asyncio
from types import SimpleNamespace

import discord
import pytest

from lanbot import db, service
from lanbot.bot import TAG_PAUSE_SECONDS, LanBot
from lanbot.commands import register
from lanbot.config import Config

NOW = 1_800_000_000
MIN = 60
DAY = 24 * 60 * MIN


class Channel:
    """The LAN's channel; `may_tag` is the bot's permission to mention everyone there."""

    def __init__(self, may_tag=True):
        self.guild = SimpleNamespace(me=None)
        self.may_tag = may_tag
        self.sent = []

    def permissions_for(self, member):
        return discord.Permissions(mention_everyone=self.may_tag)

    async def send(self, content=None, **kwargs):
        self.sent.append({"content": content, **kwargs})
        return SimpleNamespace(id=len(self.sent))

    def tags(self):
        """For each message, whether it pings @everyone. The tag and the right to ping go together."""
        found = []
        for message in self.sent:
            mentions = message.get("allowed_mentions")
            pings = bool(mentions and mentions.everyone)
            assert pings == ("@everyone" in (message["content"] or ""))
            assert not pings or not (mentions.users or mentions.roles)
            found.append(pings)
        return found


def make_bot(monkeypatch, channel, **env):
    config = Config.from_env({"DISCORD_TOKEN": "x", "DB_PATH": ":memory:", "STORE_LOOKUP": "false", "TZ": "Etc/GMT-4", **env})  # NOW is noon
    bot = LanBot(config, db.connect(":memory:"))
    register(bot)

    async def channel_for(session):
        return channel

    monkeypatch.setattr(bot, "channel_for", channel_for)
    at(monkeypatch, NOW)
    return bot


def at(monkeypatch, when):
    monkeypatch.setattr("time.time", lambda: when)


def playing(bot):
    """A LAN with two time boxes of an hour, the first starting now."""
    session = service.create_session(bot.conn, 1, 10, "Winter LAN", False, NOW - DAY)
    for name in ("Quake", "Civ", "Doom"):
        service.suggest(bot.conn, session, 7, name)
    session = service.close_suggestions(bot.conn, session, 1, 20)
    for start in (NOW, NOW + 60 * MIN):
        service.add_slot(bot.conn, session, start, start + 60 * MIN, NOW - DAY)
    return service.start_playing(bot.conn, session)


def test_game_start_rating_and_reminder_tag_everyone_and_the_vote_right_after_does_not(monkeypatch):
    channel = Channel()
    bot = make_bot(monkeypatch, channel)
    playing(bot)
    asyncio.run(bot.tick())
    assert "Welcome to **Winter LAN**" in channel.sent[0]["content"]
    assert channel.tags() == [True]

    channel.sent.clear()
    at(monkeypatch, NOW + 30 * MIN)
    asyncio.run(bot.tick())
    rating, vote = channel.sent
    assert rating["content"].startswith("⭐ How was **") and rating["embed"].title.startswith("⭐ Rate")
    assert channel.tags() == [True, False]

    channel.sent.clear()
    at(monkeypatch, NOW + 56 * MIN)
    asyncio.run(bot.tick())
    assert channel.sent[0]["content"].startswith("⏳") and channel.tags() == [True]


def test_a_vote_that_opens_on_its_own_tags_everyone(monkeypatch):
    channel = Channel()
    bot = make_bot(monkeypatch, channel)
    playing(bot)
    at(monkeypatch, NOW - 30 * MIN)
    asyncio.run(bot.tick())
    assert channel.sent[0]["content"] == "🗳️ Which game is next?\n@everyone"
    assert channel.tags() == [True]


@pytest.mark.parametrize("may_tag, env", [(False, {}), (True, {"TAG_EVERYONE": "false"})])
def test_no_tag_without_the_permission_or_when_turned_off(monkeypatch, may_tag, env):
    channel = Channel(may_tag)
    bot = make_bot(monkeypatch, channel, **env)
    playing(bot)
    for minute in (0, 30, 56):
        at(monkeypatch, NOW + minute * MIN)
        asyncio.run(bot.tick())
    assert channel.tags() == [False] * 4


def test_the_end_of_the_lan_and_of_feedback_tag_everyone(monkeypatch):
    channel = Channel()
    bot = make_bot(monkeypatch, channel)
    session = service.create_session(bot.conn, 1, 10, "Winter LAN", False, NOW - DAY)
    bot.conn.execute("UPDATE sessions SET phase = 'playing', lan_end = ? WHERE id = ?", (NOW - DAY, session.id))
    asyncio.run(bot.tick())
    assert channel.tags() == [True, False]  # the summary, then the feedback message
    for days in (6, 7):
        at(monkeypatch, NOW + days * DAY)
        asyncio.run(bot.tick())
    assert channel.tags() == [True, False, True, True]


def test_the_pause_between_tags_is_per_lan(monkeypatch):
    bot = make_bot(monkeypatch, Channel())
    first = service.create_session(bot.conn, 1, 10, "First", False, NOW)
    other = service.create_session(bot.conn, 2, 20, "Other", False, NOW)
    assert "allowed_mentions" in bot.tagged(first, True, content="a")
    assert bot.tagged(first, True, content="b") == {"content": "b"}
    assert "allowed_mentions" in bot.tagged(other, True, content="c")
    at(monkeypatch, NOW + TAG_PAUSE_SECONDS)
    assert "allowed_mentions" in bot.tagged(first, True, content="d")


@pytest.mark.parametrize("may_tag", [True, False])
def test_a_command_tags_everyone_if_the_bot_may(monkeypatch, may_tag):
    bot = make_bot(monkeypatch, Channel())
    session = service.create_session(bot.conn, 1, 10, "Winter LAN", False, NOW)
    service.suggest(bot.conn, session, 7, "Quake")
    replies = Channel()
    member = object.__new__(discord.Member)
    monkeypatch.setattr(discord.Member, "guild_permissions", discord.Permissions(manage_guild=True))
    interaction = SimpleNamespace(
        guild_id=1, channel_id=10, user=member,
        app_permissions=discord.Permissions(mention_everyone=may_tag),
        response=SimpleNamespace(send_message=replies.send),
    )
    asyncio.run(bot.tree.get_command("lan").get_command("plan").callback(interaction))
    assert "Planning phase" in replies.sent[0]["content"]
    assert replies.tags() == [may_tag]

import asyncio
from dataclasses import replace
from types import SimpleNamespace

import discord
import pytest

from lanbot import db, service
from lanbot.bot import BANNERS, LanBot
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


def test_names_of_buttons_and_commands_users_are_saved(bot):
    user = SimpleNamespace(id=7, display_name="Nick")
    assert asyncio.run(bot.remember_name(SimpleNamespace(guild_id=1, user=user))) is True
    assert asyncio.run(bot.remember_name(SimpleNamespace(guild_id=None, user=user))) is True  # DM: skipped
    assert service.names(bot.conn, 1) == {7: "Nick"}


def test_cards_show_saved_names(bot):
    session = service.create_session(bot.conn, 1, 10, "Winter LAN", False, NOW)
    game = service.suggest(bot.conn, session, 7, "Quake")
    service.remember_name(bot.conn, 1, 7, "Nick")
    embed, _ = bot.render_suggestion(session, game)
    assert embed.description.startswith("Suggested by Nick")


def test_commands_save_names_too(bot):
    assert bot.tree.interaction_check == bot.remember_name


def test_saving_a_name_never_blocks_the_interaction(bot, monkeypatch):
    def broken(*args):
        raise RuntimeError("database locked")

    monkeypatch.setattr(service, "remember_name", broken)
    user = SimpleNamespace(id=7, display_name="Nick")
    assert asyncio.run(bot.remember_name(SimpleNamespace(guild_id=1, user=user))) is True


class FakeGuild:
    """Players 7 and 8 are on the server (8 only by lookup); 9 left it."""

    id = 1
    name = "Test server"

    def __init__(self, error=None):
        self.error = error
        self.fetched = []

    def get_member(self, user_id):
        return SimpleNamespace(display_name="Seven") if user_id == 7 else None

    async def fetch_member(self, user_id):
        self.fetched.append(user_id)
        if self.error:
            raise self.error
        if user_id == 9:
            raise discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), "Unknown Member")
        return SimpleNamespace(display_name="Eight")


def lan_with_players(bot):
    session = service.create_session(bot.conn, 1, 10, "Winter LAN", False, NOW)
    game = service.suggest(bot.conn, session, 7, "Quake")
    for user in (8, 9):
        service.cast_vote(bot.conn, game, user, "up", veto_limit=2)
    return session


def test_missing_names_are_looked_up_on_start(bot, monkeypatch):
    lan_with_players(bot)
    guild = FakeGuild()
    monkeypatch.setattr(bot, "get_guild", lambda guild_id: guild)
    asyncio.run(bot.fill_in_names())
    assert service.names(bot.conn, 1) == {7: "Seven", 8: "Eight"}  # 9 left: stays a mention
    assert guild.fetched == [8, 9]


def test_name_lookup_stops_when_discord_refuses(bot, monkeypatch):
    lan_with_players(bot)
    guild = FakeGuild(error=discord.HTTPException(SimpleNamespace(status=429, reason="Too Many"), "slow down"))
    monkeypatch.setattr(bot, "get_guild", lambda guild_id: guild)
    asyncio.run(bot.fill_in_names())
    assert service.names(bot.conn, 1) == {7: "Seven"}
    assert guild.fetched == [8]


def test_scheduler_announces_a_fitted_box_and_plans_the_rest_next_round(bot, monkeypatch):
    session = service.create_session(bot.conn, 1, 10, "Winter LAN", False, NOW - 7 * 86400)
    service.suggest(bot.conn, session, 7, "Civ", service.Details(play_minutes=90))
    session = service.get_session(bot.conn, session.id)
    service.set_schedule(bot.conn, session, NOW, NOW + 4 * 3600, 60)
    session = service.start_playing(bot.conn, service.close_suggestions(bot.conn, session, 1, 20))
    sent = []

    class Channel:
        async def send(self, content=None, **kwargs):
            sent.append(content)
            return SimpleNamespace(id=len(sent))

    async def channel_for(session):
        return Channel()

    async def no_attach(session):
        return False

    async def no_fetch(url):
        return None

    monkeypatch.setattr(bot, "channel_for", channel_for)
    monkeypatch.setattr(bot, "can_attach", no_attach)
    monkeypatch.setattr(bot.images, "fetch", no_fetch)
    asyncio.run(bot.run_session(session, NOW))
    assert len(sent) == 1 and "later time boxes move by +30 min" in sent[0]
    starts = [(s.starts_at - NOW) // 60 for s in service.slots(bot.conn, session)]
    assert starts == [0, 90, 150, 210]


def picture_names(message):
    """The attached pictures a message's embeds show, in order; checks that each one is attached."""
    shown = [e.image.url.removeprefix("attachment://") for e in message["embeds"] if e.image.url]
    assert sorted(shown) == sorted(f.filename for f in message["files"])
    return shown


def lan_in_planning(bot, starts_at):
    session = service.create_session(bot.conn, 1, 10, "Winter LAN", False, NOW - 7 * 86400)
    for name in ("Quake", "Civ"):
        service.suggest(bot.conn, session, 7, name)
    service.set_schedule(bot.conn, session, starts_at, starts_at + 2 * 3600, 60)
    return session


def test_each_phase_change_has_its_banner(bot, monkeypatch):
    monkeypatch.setattr("lanbot.bot.time.time", lambda: NOW)
    session = lan_in_planning(bot, NOW + 1800)
    planning = bot.enter_planning(session, attach=True)
    playing = bot.enter_playing(service.get_session(bot.conn, session.id), attach=True)
    _, ended = bot.enter_ended(service.get_session(bot.conn, session.id), attach=True)
    assert [picture_names(m) for m in (planning, playing, ended)] == [["planning.png"], ["ready.png"], ["ended.png"]]
    assert [len(m["embeds"]) for m in (planning, playing, ended)] == [2, 2, 2]  # the details follow the banner


def test_no_get_ready_banner_when_the_first_box_starts_right_away(bot, monkeypatch):
    monkeypatch.setattr("lanbot.bot.time.time", lambda: NOW)
    session = lan_in_planning(bot, NOW)
    bot.enter_planning(session, attach=True)
    assert picture_names(bot.enter_playing(service.get_session(bot.conn, session.id), attach=True)) == []


def test_without_attach_files_messages_have_no_banner(bot):
    message = bot.enter_planning(lan_in_planning(bot, NOW), attach=False)
    assert picture_names(message) == [] and len(message["embeds"]) == 1


def test_only_the_first_box_welcomes_players(bot, monkeypatch):
    session = lan_in_planning(bot, NOW)
    session = service.start_playing(bot.conn, service.close_suggestions(bot.conn, session, 1, 20))
    sent = []

    class Channel:
        async def send(self, content=None, **kwargs):
            sent.append((content, kwargs))
            return SimpleNamespace(id=len(sent))

    async def channel_for(session):
        return Channel()

    async def attach(session):
        return True

    monkeypatch.setattr(bot, "channel_for", channel_for)
    monkeypatch.setattr(bot, "can_attach", attach)
    asyncio.run(bot.run_session(session, NOW))
    asyncio.run(bot.run_session(session, NOW + 3600))
    starts = [(text, picture_names(kwargs)) for text, kwargs in sent if text]
    assert [pictures for _, pictures in starts] == [["welcome.png"], ["game.png"]]
    assert ["Welcome to **Winter LAN**" in text for text, _ in starts] == [True, False]


def test_a_starting_game_shows_its_own_picture(bot, monkeypatch, tmp_path):
    path = tmp_path / "quake.jpg"
    path.write_bytes(b"x")
    monkeypatch.setattr(bot.images, "cached", lambda url: path)
    session = service.create_session(bot.conn, 1, 10, "Winter LAN", False, NOW)
    game = replace(service.suggest(bot.conn, session, 7, "Quake"), image_url="https://example.com/quake.jpg")
    assert picture_names(bot.start_message(game, attach=True, first=False)) == ["quake.jpg"]
    assert picture_names(bot.start_message(game, attach=True, first=True)) == ["welcome.png", "quake.jpg"]


def test_all_banners_are_there():
    used = {"suggest", "planning", "ready", "welcome", "game", "ended"}
    assert {p.stem for p in BANNERS.glob("*.png")} == used

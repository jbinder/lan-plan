import asyncio
from datetime import datetime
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
    return service.start_game_by_game(bot.conn, session, now, 60)


def go(bot, session, minutes):
    """`/slot start` and the scheduler round after it."""
    session = service.get_session(bot.conn, session.id)
    service.start_next_game(bot.conn, session, NOW + minutes * MIN, 60)
    run(bot, session, minutes)


def vote(bot, session, name, user=7):
    slot = next(s for s in service.slots(bot.conn, session) if s.vote_open)
    service.cast_slot_vote(bot.conn, slot.id, user, service.find_game(bot.conn, session, name).id)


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


def test_the_vote_stays_open_until_an_admin_starts_the_game(bot, sent):
    session = start(bot, planned(bot, ("Civ", 90), ("Quake", None)))
    assert session.phase is Phase.PLAYING and session.lan_end is None
    run(bot, session, 0)
    vote(bot, session, "Civ")
    run(bot, session, 300)
    assert sent == ["🗳️ What do we play next?"]
    embed, _ = bot.render_open_vote(session, service.slots(bot.conn, session)[0])
    assert "Votes so far: **1**" in embed.description and "/slot start" in embed.description
    go(bot, session, 301)
    assert "**Civ**" in sent[-1] and "later time boxes" not in sent[-1]
    assert boxes(bot, session) == [(301, 391)]  # from the actual start, with Civ's length


def test_games_follow_each_other_with_an_open_end(bot, sent):
    session = start(bot, planned(bot, ("Civ", 90), ("Quake", None)))
    run(bot, session, 0)
    vote(bot, session, "Civ")
    go(bot, session, 5)
    run(bot, session, 6)
    with pytest.raises(UserError, match="No vote is open"):
        go(bot, session, 7)
    run(bot, session, 65)
    assert sent[-2:] == ["⭐ Rate Civ", "🗳️ What do we play next?"]
    run(bot, session, 120)
    assert len(sent) == 4  # over time: still waiting
    go(bot, session, 130)
    assert "**Quake**" in sent[-1] and "last game in the pool" in sent[-1]
    assert boxes(bot, session) == [(5, 95), (130, 190)]
    run(bot, session, 500)
    assert len(boxes(bot, session)) == 2  # no games left: nothing more is added


def test_starting_the_next_game_ends_the_running_one(bot, sent):
    session = start(bot, planned(bot, ("Quake", None), ("Civ", None)))
    run(bot, session, 0)
    go(bot, session, 5)
    run(bot, session, 40)  # rating and next vote are posted
    go(bot, session, 45)
    assert boxes(bot, session) == [(5, 45), (45, 105)]


def test_finishing_early_opens_the_next_vote(bot, sent):
    session = start(bot, planned(bot, ("Quake", None), ("Civ", None)))
    run(bot, session, 0)
    go(bot, session, 5)
    run(bot, session, 6)
    service.finish_current(bot.conn, session, NOW + 20 * MIN, 30 * MIN, 60)
    run(bot, session, 20)
    assert sent[-1] == "🗳️ What do we play next?"
    go(bot, session, 22)
    assert boxes(bot, session) == [(5, 22), (22, 82)]


def test_revote_undoes_a_start(bot, sent):
    session = start(bot, planned(bot, ("Civ", 90), ("Quake", None)))
    run(bot, session, 0)
    vote(bot, session, "Civ")
    go(bot, session, 5)
    run(bot, session, 6)
    assert service.reopen_vote(bot.conn, session, NOW + 8 * MIN).name == "Civ"
    run(bot, session, 8)
    assert sent[-1] == "🗳️ What do we play next?"
    slot = service.slots(bot.conn, session)[0]
    assert service.slot_vote_counts(bot.conn, slot) == {}
    assert [g.name for g in service.candidates(bot.conn, session)] == ["Civ", "Quake"]
    vote(bot, session, "Quake")
    go(bot, session, 12)
    assert "**Quake**" in sent[-1]
    assert boxes(bot, session) == [(12, 72)]


def test_revote_is_refused_once_the_rating_is_posted_or_nothing_runs(bot, sent):
    session = start(bot, planned(bot, ("Civ", None), ("Quake", None)))
    run(bot, session, 0)
    with pytest.raises(UserError, match="No game is running"):
        service.reopen_vote(bot.conn, session, NOW)
    go(bot, session, 5)
    run(bot, session, 40)
    with pytest.raises(UserError, match="already posted"):
        service.reopen_vote(bot.conn, session, NOW + 41 * MIN)


def test_a_lan_started_before_the_update_can_revote(bot, sent):
    """Its first box started on a timer, so it was never released by hand."""
    session = start(bot, planned(bot, ("Civ", 90), ("Quake", None)))
    run(bot, session, 0)
    go(bot, session, 5)
    run(bot, session, 6)
    bot.conn.execute("UPDATE slots SET released = 0")
    run(bot, session, 7)
    assert len(sent) == 2  # the running game isn't started again
    service.reopen_vote(bot.conn, session, NOW + 8 * MIN)
    run(bot, session, 8)
    go(bot, session, 12)
    assert boxes(bot, session)[0][0] == 12


def test_goes_on_when_a_game_is_suggested_after_the_pool_ran_out(bot, sent):
    session = start(bot, planned(bot, ("Quake", None), open_mode=True))
    run(bot, session, 0)
    go(bot, session, 5)
    run(bot, session, 200)
    assert boxes(bot, session) == [(5, 65)]
    service.suggest(bot.conn, session, 8, "Doom")
    run(bot, session, 201)
    assert sent[-1] == "🗳️ What do we play next?"


def test_a_given_end_is_kept(bot, sent):
    session = start(bot, planned(bot, ("A", None), ("B", None), ("C", None), lan_end=NOW + 90 * MIN))
    run(bot, session, 0)
    go(bot, session, 5)
    run(bot, session, 40)
    go(bot, session, 65)
    run(bot, session, 66)
    assert boxes(bot, session) == [(5, 65), (65, 90)]


def test_scheduled_lans_start_games_on_time_only(bot, sent):
    session = planned(bot, ("Quake", None))
    service.add_slot(bot.conn, session, NOW, NOW + 60 * MIN, NOW)
    session = service.start_playing(bot.conn, session)
    for change in (lambda: service.start_next_game(bot.conn, session, NOW, 60),
                   lambda: service.reopen_vote(bot.conn, session, NOW)):
        with pytest.raises(UserError, match="follows its schedule"):
            change()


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
        guild_id=1, user=user, app_permissions=SimpleNamespace(attach_files=False, mention_everyone=False),
        response=SimpleNamespace(send_message=reply),
    )
    asyncio.run(bot.tree.get_command("lan").get_command("start").callback(interaction))
    assert "game by game until an admin ends it" in replies[0]
    assert sent == ["🗳️ What do we play next?"]
    assert boxes(bot, session) == [(0, 60)]
    slot_group = bot.tree.get_command("slot")
    interaction.response.send_message = lambda *args, **kwargs: asyncio.sleep(0)
    asyncio.run(slot_group.get_command("start").callback(interaction))
    assert "**Quake**" in sent[-1]
    asyncio.run(slot_group.get_command("revote").callback(interaction))
    assert sent[-1] == "🗳️ What do we play next?"


def test_scheduled_start_without_boxes_still_waits_for_the_command(bot):
    with pytest.raises(UserError, match="no time boxes"):
        bot.enter_playing(planned(bot, ("Quake", None)), False)


def pick(bot, session, minutes, name):
    """`/slot start game:…` and the scheduler round after it."""
    session = service.get_session(bot.conn, session.id)
    service.start_next_game(bot.conn, session, NOW + minutes * MIN, 60, name)
    run(bot, session, minutes)


def test_an_admin_can_start_a_game_against_the_vote(bot, sent):
    session = start(bot, planned(bot, ("Quake", None), ("Civ", 90)))
    run(bot, session, 0)
    vote(bot, session, "Quake")
    pick(bot, session, 5, "civ")
    assert "**Civ**" in sent[-1]
    assert boxes(bot, session) == [(5, 95)]
    assert [g.name for g in service.candidates(bot.conn, session)] == ["Quake"]


def test_an_admin_can_start_a_game_while_another_runs_without_a_vote(bot, sent):
    session = start(bot, planned(bot, ("Quake", None), ("Civ", None), ("Doom", None)))
    run(bot, session, 0)
    pick(bot, session, 5, "Quake")
    run(bot, session, 6)
    assert not any(s.vote_open for s in service.slots(bot.conn, session))
    pick(bot, session, 15, "Doom")
    assert sent[-2:-1] == ["⭐ Rate Quake"] and "**Doom**" in sent[-1]
    assert boxes(bot, session) == [(5, 15), (15, 75)]
    run(bot, session, 50)  # and then it goes on as usual
    assert sent[-1] == "🗳️ What do we play next?"


def test_a_picked_game_can_be_played_again_when_the_pool_ran_out(bot, sent):
    session = start(bot, planned(bot, ("Quake", None)))
    run(bot, session, 0)
    pick(bot, session, 5, "Quake")
    run(bot, session, 50)
    pick(bot, session, 60, "Quake")
    assert boxes(bot, session) == [(5, 60), (60, 120)]
    assert [g.name for _, g, _ in service.played(bot.conn, session)] == ["Quake", "Quake"]


def test_a_picked_start_can_be_undone(bot, sent):
    session = start(bot, planned(bot, ("Quake", None), ("Civ", None)))
    run(bot, session, 0)
    pick(bot, session, 5, "Civ")
    service.reopen_vote(bot.conn, session, NOW + 6 * MIN)
    run(bot, session, 6)
    vote(bot, session, "Quake")
    go(bot, session, 8)
    assert "**Quake**" in sent[-1]  # the vote counts again


def test_picking_checks_the_game_and_happens_once(bot, sent):
    session = start(bot, planned(bot, ("Quake", None), ("Civ", None)))
    run(bot, session, 0)
    before = boxes(bot, session)
    with pytest.raises(UserError):
        service.start_next_game(bot.conn, session, NOW + MIN, 60, "Unknown")
    assert boxes(bot, session) == before
    service.start_next_game(bot.conn, session, NOW + MIN, 60, "Civ")
    assert not service.delete_game(bot.conn, service.find_game(bot.conn, session, "Civ"))
    with pytest.raises(UserError, match="already starting"):
        service.start_next_game(bot.conn, session, NOW + MIN, 60, "Quake")


def test_the_start_command_takes_a_game(bot, sent, monkeypatch):
    register(bot)
    monkeypatch.setattr("lanbot.commands.discord.Member", SimpleNamespace)
    monkeypatch.setattr("time.time", lambda: NOW + 5 * MIN)
    session = start(bot, planned(bot, ("Quake", None), ("Civ", None)))
    run(bot, session, 0)
    replies = []

    async def reply(text, **kwargs):
        replies.append(text)

    admin = SimpleNamespace(id=7, roles=[], guild_permissions=SimpleNamespace(manage_guild=True))
    interaction = SimpleNamespace(
        guild_id=1, user=admin, permissions=admin.guild_permissions, response=SimpleNamespace(send_message=reply)
    )
    asyncio.run(bot.tree.get_command("slot").get_command("start").callback(interaction, "Civ"))
    assert replies == ["▶️ **Civ** starts now."]
    assert any("**Civ**" in text for text in sent)


def stop(bot, session, minutes, **kwargs):
    """`/slot stop` and the scheduler round after it."""
    session = service.get_session(bot.conn, session.id)
    slot = service.stop_game(bot.conn, session, NOW + minutes * MIN, **kwargs)
    run(bot, session, minutes)
    return slot


def test_stopping_a_game_that_ran_long_saves_the_real_time(bot, sent):
    session = start(bot, planned(bot, ("Quake", 60), ("Civ", None)))
    run(bot, session, 0)
    pick(bot, session, 5, "Quake")
    run(bot, session, 40)  # rating and next vote
    vote(bot, session, "Civ")
    before = len(sent)
    stop(bot, session, 100)
    assert boxes(bot, session) == [(5, 100), (100, 160)]
    assert len(sent) == before  # both were already posted, and the vote goes on
    go(bot, session, 110)
    assert "**Civ**" in sent[-1]
    assert boxes(bot, session) == [(5, 100), (110, 170)]  # the break doesn't count
    service.end_session(bot.conn, session, NOW + 200 * MIN)
    later = service.create_session(bot.conn, 1, 10, "Later", False, NOW + 300 * MIN)
    assert service.past_lengths(bot.conn, later)["quake"].minutes == 95


def test_stopping_early_brings_the_rating_and_the_vote(bot, sent):
    session = start(bot, planned(bot, ("Quake", 60), ("Civ", None)))
    run(bot, session, 0)
    pick(bot, session, 5, "Quake")
    run(bot, session, 6)
    stop(bot, session, 15)
    assert sent[-2:] == ["⭐ Rate Quake", "🗳️ What do we play next?"]
    assert boxes(bot, session) == [(5, 15), (15, 75)]


def test_a_forgotten_stop_can_be_entered_later(bot, sent):
    session = start(bot, planned(bot, ("Quake", 60), ("Civ", None)))
    run(bot, session, 0)
    pick(bot, session, 5, "Quake")
    run(bot, session, 40)
    pick(bot, session, 120, "Civ")
    with pytest.raises(UserError, match="Another game has started"):
        stop(bot, session, 125, number=1)
    with pytest.raises(UserError, match="already started by then"):
        stop(bot, session, 125, number=1, ended_at=NOW + 121 * MIN)
    stop(bot, session, 125, number=1, ended_at=NOW + 110 * MIN)
    assert boxes(bot, session)[:2] == [(5, 110), (120, 180)]


def test_stopping_twice_needs_a_time(bot, sent):
    session = start(bot, planned(bot, ("Quake", 60), ("Civ", None)))
    run(bot, session, 0)
    with pytest.raises(UserError, match="No game was started"):
        stop(bot, session, 1)
    pick(bot, session, 5, "Quake")
    stop(bot, session, 90)
    with pytest.raises(UserError, match="already stopped"):
        stop(bot, session, 95)
    with pytest.raises(UserError, match="future"):
        stop(bot, session, 95, ended_at=NOW + 96 * MIN)
    with pytest.raises(UserError, match="after it starts"):
        stop(bot, session, 95, ended_at=NOW + 5 * MIN)
    with pytest.raises(UserError, match="No game is running"):
        service.cancel_game(bot.conn, service.get_session(bot.conn, session.id), 7, NOW + 95 * MIN, 0, 60)
    stop(bot, session, 95, ended_at=NOW + 80 * MIN)
    assert boxes(bot, session) == [(5, 80), (80, 140)]


def test_the_stop_command_takes_a_time_of_day(bot, sent, monkeypatch):
    register(bot)
    monkeypatch.setattr("lanbot.commands.discord.Member", SimpleNamespace)
    session = start(bot, planned(bot, ("Quake", 60), ("Civ", None)))
    run(bot, session, 0)
    pick(bot, session, 0, "Quake")
    run(bot, session, 40)
    monkeypatch.setattr("time.time", lambda: NOW + 120 * MIN)
    replies = []

    async def reply(text, **kwargs):
        replies.append(text)

    admin = SimpleNamespace(id=7, roles=[], guild_permissions=SimpleNamespace(manage_guild=True))
    interaction = SimpleNamespace(
        guild_id=1, user=admin, permissions=admin.guild_permissions, response=SimpleNamespace(send_message=reply)
    )
    command = bot.tree.get_command("slot").get_command("stop")
    ended = datetime.fromtimestamp(NOW + 90 * MIN, bot.config.timezone).strftime("%H:%M")
    asyncio.run(command.callback(interaction, ended))
    assert replies == [f"⏹️ **Quake** ended <t:{NOW + 90 * MIN}:t>: played 1 h 30 min."]
    assert boxes(bot, session)[0] == (0, 90)

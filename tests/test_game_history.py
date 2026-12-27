import asyncio
from types import SimpleNamespace

import pytest

from lanbot import db, render, service
from lanbot.bot import LanBot
from lanbot.commands import register
from lanbot.config import Config
from lanbot.service import UserError

NOW = 1_800_000_000
MIN = 60
DAY = 24 * 60 * MIN


@pytest.fixture
def conn():
    return db.connect(":memory:")


def lan(conn, name, start, *played, guild=1, ended=None):
    """A LAN with (game, start minute, end minute) boxes that have been played."""
    session = service.create_session(conn, guild, 10, name, False, start)
    ids = []
    for game, a, b in played:
        found = service.find_game(conn, session, game) or service.suggest(conn, session, 7, game)
        ids.append(conn.execute(
            "INSERT INTO slots (session_id, starts_at, ends_at, game_id, resolved) VALUES (?, ?, ?, ?, 1)",
            (session.id, start + a * MIN, start + b * MIN, found.id),
        ).lastrowid)
    if ended is not None:
        conn.execute(
            "UPDATE sessions SET phase = 'ended', ended_at = ? WHERE id = ?", (start + ended * MIN, session.id)
        )
    return ids


def test_lists_each_play_of_all_lans_newest_first(conn):
    lan(conn, "First", NOW, ("Civ", 0, 90), ("Doom", 90, 120), ended=200)
    (slot,) = lan(conn, "Second", NOW + DAY, ("CIV", 0, 120), ended=200)
    conn.execute("INSERT INTO ratings VALUES (?, 7, 4)", (slot,))
    conn.execute("INSERT INTO slot_lengths VALUES (?, 7, 'long')", (slot,))

    name, plays = service.game_history(conn, 1, "civ", NOW + 2 * DAY)

    assert name == "CIV"
    assert [(p.lan, p.minutes, p.running) for p in plays] == [("Second", 120, False), ("First", 90, False)]
    text = render.game_history(name, plays).description
    assert "Played 2 times, 1 h 45 min on average." in text
    assert "**2 h**" in text and "**1 h 30 min**" in text
    assert "⭐ 4.0 (1)" in text and "1× too long" in text


def test_a_running_game_has_no_duration_yet(conn):
    lan(conn, "Now", NOW, ("Civ", 0, 60))
    name, plays = service.game_history(conn, 1, "Civ", NOW + 30 * MIN)
    assert plays[0].running
    text = render.game_history(name, plays).description
    assert "running now" in text and "Played" not in text


def test_ending_the_lan_cuts_the_running_game(conn):
    lan(conn, "Short", NOW, ("Civ", 0, 60), ("Doom", 60, 120), ended=40)
    assert service.game_history(conn, 1, "Civ", NOW + DAY)[1][0].minutes == 40
    with pytest.raises(UserError, match="hasn't been played"):
        service.game_history(conn, 1, "Doom", NOW + DAY)


def test_other_servers_and_unplayed_games_stay_out(conn):
    lan(conn, "Theirs", NOW, ("Civ", 0, 60), guild=2)
    session = service.create_session(conn, 1, 10, "Ours", False, NOW)
    service.suggest(conn, session, 7, "Civ")
    with pytest.raises(UserError, match="hasn't been played"):
        service.game_history(conn, 1, "Civ", NOW + DAY)
    assert service.played_names(conn, 1, "") == []
    assert service.played_names(conn, 2, "ci") == ["Civ"]


def test_names_from_players_are_shown_as_text(conn):
    lan(conn, "[x](http://evil)", NOW, ("Civ", 0, 60), ended=60)
    text = render.game_history(*service.game_history(conn, 1, "Civ", NOW + DAY)).description
    assert "\\[x](http://evil)" in text  # escaped, so not a masked link


def test_the_command_works_without_an_open_lan():
    config = Config.from_env({"DISCORD_TOKEN": "x", "DB_PATH": ":memory:", "STORE_LOOKUP": "false"})
    bot = LanBot(config, db.connect(":memory:"))
    register(bot)
    lan(bot.conn, "First", NOW - 10 * 365 * DAY, ("Civ", 0, 90), ended=90)
    sent = []

    async def send_message(**kwargs):
        sent.append(kwargs)

    interaction = SimpleNamespace(guild_id=1, response=SimpleNamespace(send_message=send_message))
    command = bot.tree.get_command("game").get_command("history")
    asyncio.run(command.callback(interaction, "Civ"))
    assert sent[0]["ephemeral"] and "**1 h 30 min**" in sent[0]["embed"].description

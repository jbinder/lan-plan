import asyncio
from dataclasses import replace
from types import SimpleNamespace

import discord
import pytest

from lanbot import db, render, service
from lanbot.bot import IDEAS_PER_ROUND, LanBot
from lanbot.commands import register
from lanbot.config import Config
from lanbot.service import Phase, UserError

NOW = 1_800_000_000
MIN = 60
WEEK = 7 * 24 * 60 * MIN


@pytest.fixture
def bot(monkeypatch):
    config = Config.from_env({"DISCORD_TOKEN": "x", "DB_PATH": ":memory:", "STORE_LOOKUP": "false"})
    bot = LanBot(config, db.connect(":memory:"))
    register(bot)
    bot.sent, bot.fail = [], None

    async def send(content=None, **kwargs):
        if bot.fail:
            raise bot.fail
        bot.sent.append(content or kwargs["embed"].title)
        return SimpleNamespace(id=len(bot.sent), jump_url="url")

    async def channel_for(session):
        return SimpleNamespace(send=send)

    async def no_attach(session):
        return False

    monkeypatch.setattr(bot, "channel_for", channel_for)
    monkeypatch.setattr(bot, "can_attach", no_attach)
    monkeypatch.setattr("time.time", lambda: NOW)
    return bot


def lan(bot, name="First", now=NOW, guild=1):
    return service.create_session(bot.conn, guild, 10, name, False, now)


def command(bot, *path, user=7, admin=False, **options):
    """Run a slash command and return what it answered."""
    answers = []

    async def answer(content=None, **kwargs):
        answers.append(content or kwargs["embed"].description)
        answers.append(kwargs.get("ephemeral"))
        if bot.fail and kwargs.get("embed"):
            raise bot.fail
        return SimpleNamespace(id=500 + len(answers))

    async def defer(**kwargs):
        pass

    rights = SimpleNamespace(manage_guild=admin)
    interaction = SimpleNamespace(
        guild_id=1, channel_id=20, permissions=rights, app_permissions=SimpleNamespace(attach_files=False), user=SimpleNamespace(id=user, roles=[], guild_permissions=rights),
        response=SimpleNamespace(send_message=answer, defer=defer), followup=SimpleNamespace(send=answer),
    )
    found = bot.tree.get_command(path[0])
    for part in path[1:]:
        found = found.get_command(part)
    asyncio.run(found.callback(interaction, **options))
    return answers


def error(kind, status):
    return kind(SimpleNamespace(status=status, reason=""), "no")


# --- ideas ----------------------------------------------------------------


def test_games_suggested_without_a_lan_join_the_next_one(bot):
    assert "Saved **Quake** for the next LAN" in command(bot, "suggest", game="Quake", players=8)[0]
    command(bot, "suggest", game="Civ", user=8)
    assert "• Quake, by <@7>" in command(bot, "ideas", "list")[0]
    with pytest.raises(UserError, match="already saved"):
        command(bot, "suggest", game="quake", user=8)

    session = lan(bot)
    asyncio.run(bot.tick())
    asyncio.run(bot.tick())
    assert bot.sent == ["🎮 Quake", "🎮 Civ"]  # once each
    quake = service.find_game(bot.conn, session, "Quake")
    assert (quake.suggested_by, quake.max_players, quake.message_id) == (7, 8, 1)
    assert service.ideas(bot.conn, 1) == []


def test_an_idea_is_shown_to_everyone(bot):
    service.remember_name(bot.conn, 1, 7, "Ann")
    first = lan(bot, now=NOW - 100 * MIN)
    play(bot, first, "Quake", NOW - 90 * MIN, [4], "fun")
    service.end_session(bot.conn, first, NOW - 10 * MIN)
    confirmed, private, card, card_private = command(bot, "suggest", game="Quake", link="https://example.com/q")
    assert "Saved" in confirmed and private is True and card_private is False
    assert "Suggested by Ann" in card and "example.com" in card and "next LAN" in card
    assert "**First**" in card and "⭐ 4.0 (1)" in card and '"fun"' in card
    (idea,) = service.ideas(bot.conn, 1)
    assert (idea.channel_id, idea.message_id) == (20, 504)


def test_an_idea_stays_saved_if_its_card_cannot_be_posted(bot):
    bot.fail = error(discord.Forbidden, 403)
    command(bot, "suggest", game="Quake")
    (idea,) = service.ideas(bot.conn, 1)
    assert idea.message_id is None


def test_removing_an_idea_deletes_its_card(bot, monkeypatch):
    deleted = []

    def messageable(channel_id):
        async def delete():
            deleted.append(channel_id)
        return SimpleNamespace(get_partial_message=lambda message_id: SimpleNamespace(delete=delete))

    monkeypatch.setattr(bot, "get_partial_messageable", messageable)
    command(bot, "suggest", game="Quake")
    command(bot, "ideas", "remove", game="Quake")
    assert deleted == [20] and service.ideas(bot.conn, 1) == []


def test_ideas_of_other_servers_stay_there(bot):
    service.add_idea(bot.conn, 2, 7, "Quake")
    lan(bot)
    asyncio.run(bot.tick())
    assert bot.sent == [] and len(service.ideas(bot.conn, 2)) == 1


def test_an_idea_suggested_by_hand_meanwhile_is_not_posted_twice(bot):
    service.add_idea(bot.conn, 1, 7, "Quake")
    session = lan(bot)
    service.suggest(bot.conn, session, 8, "quake")
    asyncio.run(bot.tick())
    assert bot.sent == [] and service.ideas(bot.conn, 1) == []


def test_ideas_over_a_players_limit_wait_for_another_lan(bot):
    service.add_idea(bot.conn, 1, 7, "Quake")
    service.add_idea(bot.conn, 1, 8, "Civ")
    session = lan(bot)
    for i in range(service.MAX_SUGGESTIONS_PER_PLAYER):
        service.suggest(bot.conn, session, 7, f"Game {i}")
    asyncio.run(bot.tick())
    assert bot.sent == ["🎮 Civ"]
    assert [i.name for i in service.ideas(bot.conn, 1)] == ["Quake"]


@pytest.mark.parametrize("problem", [error(discord.Forbidden, 403), error(discord.HTTPException, 400)])
def test_an_idea_whose_card_cannot_be_posted_is_kept(bot, problem):
    service.add_idea(bot.conn, 1, 7, "Quake")
    session = lan(bot)
    bot.fail = problem
    asyncio.run(bot.tick())
    assert len(service.ideas(bot.conn, 1)) == 1 and service.find_game(bot.conn, session, "Quake") is None
    bot.fail = None
    bot._unreachable_until.clear()
    asyncio.run(bot.tick())
    assert bot.sent == ["🎮 Quake"]


def test_many_ideas_are_taken_over_in_rounds(bot):
    for i in range(IDEAS_PER_ROUND + 2):
        service.add_idea(bot.conn, 1, i, f"Game {i}")
    lan(bot)
    asyncio.run(bot.tick())
    assert len(bot.sent) == IDEAS_PER_ROUND
    asyncio.run(bot.tick())
    assert len(bot.sent) == IDEAS_PER_ROUND + 2


def test_ideas_are_limited_and_removed_only_by_their_player_or_admins(bot, monkeypatch):
    monkeypatch.setattr("lanbot.commands.discord.Member", SimpleNamespace)
    for i in range(service.MAX_SUGGESTIONS_PER_PLAYER):
        service.add_idea(bot.conn, 1, 7, f"Game {i}")
    with pytest.raises(UserError, match="already saved 10"):
        service.add_idea(bot.conn, 1, 7, "One more")
    with pytest.raises(UserError, match="Only the player"):
        command(bot, "ideas", "remove", game="game 1", user=8)
    command(bot, "ideas", "remove", game="game 1")
    command(bot, "ideas", "remove", game="Game 2", user=8, admin=True)
    assert len(service.ideas(bot.conn, 1)) == service.MAX_SUGGESTIONS_PER_PLAYER - 2


def test_a_lan_opened_meanwhile_takes_no_late_idea(bot):
    lan(bot)
    with pytest.raises(UserError, match="LAN was just opened"):
        service.add_idea(bot.conn, 1, 7, "Quake")


def test_autocomplete_works_with_and_without_a_lan(bot):
    def choices(group, name, option="game", typed="qu"):
        found = bot.tree.get_command(group)
        found = found.get_command(name) if name else found
        interaction = SimpleNamespace(guild_id=1, namespace=SimpleNamespace(game="Quake"))
        return [c.name for c in asyncio.run(found._params[option].autocomplete(interaction, typed))]

    service.add_idea(bot.conn, 1, 7, "Quake")
    assert choices("suggest", None) == ["Quake (already suggested)"]
    assert choices("suggest", None, "link", "") == []
    assert choices("ideas", "remove") == ["Quake"]
    session = lan(bot)
    service.suggest(bot.conn, session, 7, "Quake")
    service.close_suggestions(bot.conn, session, 1, 20)
    bot.conn.execute("UPDATE games SET in_pool = 0")
    assert choices("suggest", None) == ["Quake (already suggested)"]
    assert choices("pool", "add") == ["Quake"]


# --- /games ---------------------------------------------------------------


def play(bot, session, game, start, stars=None, note=None, cancelled=False):
    found = service.find_game(bot.conn, session, game) or service.suggest(bot.conn, session, 7, game)
    slot_id = bot.conn.execute(
        "INSERT INTO slots (session_id, starts_at, ends_at, game_id, resolved, cancelled_at) VALUES (?, ?, ?, ?, 1, ?)",
        (session.id, start, start + 60 * MIN, found.id, start + 5 * MIN if cancelled else None),
    ).lastrowid
    for user, given in enumerate(stars or ()):
        service.rate(bot.conn, slot_id, user, given, NOW, WEEK)
    if note:
        service.give_note(bot.conn, slot_id, 7, note, NOW, WEEK)
    return slot_id


def test_games_lists_everything_played_best_first(bot):
    start = NOW - 300 * MIN
    first = lan(bot, now=start)
    play(bot, first, "Quake", start, [5, 5], "fun")
    play(bot, first, "Civ", start + 60 * MIN, [2])
    slot = play(bot, first, "Doom", start + 120 * MIN, cancelled=True)
    service.give_reason(bot.conn, slot, 7, "crash", NOW, WEEK)
    service.suggest(bot.conn, first, 7, "Never played")
    service.end_session(bot.conn, first, start + 200 * MIN)
    second = lan(bot, "Second")
    play(bot, second, "civ", start + 220 * MIN, [5, 5], "better [now](http://x)")

    text, private = command(bot, "games")
    assert private is True
    assert [line.split("**")[1] for line in text.splitlines() if line.startswith("**")] == ["1. Quake", "2. civ", "3. Doom"]
    assert "⭐ 4.0 (3) · played 2 times, 1 h" in text  # over both LANs, each rating counts once
    assert '"fun"' in text and "better \\[now](http://x)" in text and 'cancelled: "crash"' in text
    assert "Never played" not in text
    assert command(bot, "games", for_everyone=True)[1] is False


def test_games_without_any_played(bot):
    assert command(bot, "games")[0] == "No games played yet."


def test_a_long_list_of_games_gets_pages_that_lose_nothing(bot):
    session = lan(bot)
    summary = service.RatingSummary(1, 4.0, [(7, 4)])
    one = service.Play("LAN", NOW, NOW + 60 * MIN, False, summary, {}, notes=("x" * 200,) * 5)
    games = [service.PlayedGame(f"Game {i}", [one, replace(one, starts_at=NOW - WEEK)]) for i in range(12)]
    pages = render.game_pages(games)
    assert len(pages) > 1 and all(len(p.description) <= 4096 for p in pages)
    joined = "\n".join(p.description for p in pages)
    assert all(f". Game {i}**" in joined for i in range(12)) and joined.count("x" * 200) == 120
    assert "Page 1 of" in pages[0].footer.text
    assert session.phase is Phase.SUGGEST and command(bot, "games", page=99)[0] == "No games played yet."


# --- reminder -------------------------------------------------------------


def running(bot, by_hand=True):
    session = lan(bot)
    slot_id = play(bot, session, "Quake", NOW)
    bot.conn.execute(
        "UPDATE sessions SET phase = 'playing', game_by_game = ? WHERE id = ?", (int(by_hand), session.id)
    )
    bot.conn.execute("UPDATE slots SET rating_message_id = 1 WHERE id = ?", (slot_id,))
    return service.get_session(bot.conn, session.id), slot_id


def remind(bot, session, minute):
    before = len(bot.sent)
    asyncio.run(bot.remind_of_end(session, NOW + minute * MIN))
    return bot.sent[before:]


def test_everyone_is_reminded_once_shortly_before_the_end(bot):
    session, slot_id = running(bot)
    assert remind(bot, session, 54) == []
    (text,) = remind(bot, session, 55)
    assert text.startswith(f"⏳ **Quake** ends <t:{NOW + 60 * MIN}:R>.") and "/slot stop" in text
    assert "Vote for the next game" not in text
    assert remind(bot, session, 56) == []
    bot.conn.execute("UPDATE slots SET ends_at = ? WHERE id = ?", (NOW + 90 * MIN, slot_id))  # /slot edit
    assert remind(bot, session, 60) == []
    assert len(remind(bot, session, 86)) == 1


def test_the_reminder_links_the_open_vote(bot):
    session, _ = running(bot, by_hand=False)
    bot.conn.execute(
        "INSERT INTO slots (session_id, starts_at, ends_at, vote_message_id) VALUES (?, ?, ?, 77)",
        (session.id, NOW + 60 * MIN, NOW + 120 * MIN),
    )
    (text,) = remind(bot, session, 57)
    assert "/slot edit" in text and "/77)" in text


def test_no_reminder_when_over_cancelled_too_short_or_turned_off(bot):
    session, slot_id = running(bot)
    (slot,) = service.slots(bot.conn, session)
    late = NOW + 57 * MIN
    assert service.due_reminder([slot], late, 5 * MIN) == slot
    assert service.due_reminder([slot], late, 0) is None
    assert service.due_reminder([slot], slot.ends_at, 5 * MIN) is None
    assert service.due_reminder([replace(slot, cancelled_at=late)], late, 5 * MIN) is None
    assert service.due_reminder([replace(slot, ends_at=NOW + 5 * MIN)], NOW + MIN, 5 * MIN) is None


def test_the_scheduler_sends_the_reminder(bot, monkeypatch):
    running(bot)
    monkeypatch.setattr("time.time", lambda: NOW + 56 * MIN)
    asyncio.run(bot.tick())
    assert sum(text.startswith("⏳") for text in bot.sent) == 1

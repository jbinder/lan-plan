import asyncio
from types import SimpleNamespace

import pytest

from lanbot import db, render, service
from lanbot.bot import LanBot
from lanbot.config import Config
from lanbot.service import UserError

NOW = 1_800_000_000
MIN = 60
WEEK = 7 * 24 * 60 * MIN


@pytest.fixture
def bot():
    config = Config.from_env({"DISCORD_TOKEN": "x", "DB_PATH": ":memory:", "STORE_LOOKUP": "false"})
    return LanBot(config, db.connect(":memory:"))


def played(bot, name="First", guild=1, public=False, start=NOW):
    session = service.create_session(bot.conn, guild, 10, name, public, start)
    game = service.suggest(bot.conn, session, 7, "Civ")
    slot_id = bot.conn.execute(
        "INSERT INTO slots (session_id, starts_at, ends_at, game_id, resolved) VALUES (?, ?, ?, ?, 1)",
        (session.id, start, start + 60 * MIN, game.id),
    ).lastrowid
    return session, service.get_slot(bot.conn, slot_id)


def note(bot, slot, user, text, now=NOW):
    return service.give_note(bot.conn, slot.id, user, text, now, WEEK)


def test_each_player_has_one_note_that_can_change(bot):
    _, slot = played(bot)
    note(bot, slot, 7, "  too\nlong ")
    note(bot, slot, 8, "fun")
    note(bot, slot, 7, "more fun in teams")
    assert sorted(service.notes(bot.conn, slot)) == [(7, "more fun in teams"), (8, "fun")]
    assert "removed" in note(bot, slot, 8, "  ")
    assert service.notes(bot.conn, slot) == [(7, "more fun in teams")]
    with pytest.raises(UserError, match="at most 200"):
        note(bot, slot, 7, "x" * 201)


def test_notes_close_with_the_feedback_round(bot):
    session, slot = played(bot)
    service.end_session(bot.conn, session, NOW)
    note(bot, slot, 7, "fun", NOW + WEEK - 1)
    with pytest.raises(UserError, match="closed"):
        note(bot, slot, 7, "late", NOW + WEEK)


@pytest.mark.parametrize("public", [False, True])
def test_the_rating_shows_notes_with_names_only_if_public(bot, public):
    session, slot = played(bot, public=public)
    service.remember_name(bot.conn, 1, 7, "Ann")
    service.rate(bot.conn, slot.id, 7, 5, NOW, WEEK)
    note(bot, slot, 7, "see [this](http://x)")
    embed, view = bot.render_rating(session, slot)
    assert "\\[this](http://x)" in embed.description  # escaped, so not a masked link
    assert ("Ann: see" in embed.description) is public
    assert ("Ann ⭐⭐⭐⭐⭐" in embed.description) is public
    assert [i.item.custom_id for i in view.children][-1] == f"lan:n:{slot.id}"


def test_anonymous_ratings_show_who_rated_but_not_their_stars(bot):
    session, slot = played(bot)
    assert "Rated by" not in bot.render_rating(session, slot)[0].description
    for user, name, given in ((7, "Zoe", 5), (8, "ann", 1), (9, "Ben", 3)):
        service.remember_name(bot.conn, 1, user, name)
        service.rate(bot.conn, slot.id, user, given, NOW, WEEK)
    text = bot.render_rating(session, slot)[0].description
    assert "Rated by ann, Ben, Zoe" in text  # by name, not by stars
    assert "⭐⭐" not in text


def test_later_lans_of_the_server_show_the_notes(bot):
    session, slot = played(bot)
    note(bot, slot, 7, "more fun in teams")
    assert service.earlier_feedback(bot.conn, session, "Civ", NOW) == []  # not on the same LAN's card
    service.end_session(bot.conn, session, NOW + 60 * MIN)
    later = service.create_session(bot.conn, 1, 10, "Second", False, NOW + WEEK)
    card, _ = bot.render_suggestion(later, service.suggest(bot.conn, later, 7, "civ"))
    assert f'**First**, <t:{NOW}:D>\n📝 Notes: "more fun in teams"' in card.description
    history = render.game_history(*service.game_history(bot.conn, 1, "Civ", NOW + WEEK))
    assert '📝 Notes: "more fun in teams"' in history.description
    other = service.create_session(bot.conn, 2, 10, "Theirs", False, NOW)
    assert service.earlier_feedback(bot.conn, other, "Civ", NOW) == []


def test_each_lan_keeps_its_own_feedback(bot):
    for number, (name, stars, text) in enumerate((("First", 2, "crashes"), ("Second", 5, "fixed now"))):
        start = NOW + number * WEEK
        session, slot = played(bot, name, start=start)
        service.rate(bot.conn, slot.id, 7, stars, start, WEEK)
        note(bot, slot, 7, text, start)
        service.end_session(bot.conn, session, start + 60 * MIN)
    later = service.create_session(bot.conn, 1, 10, "Third", False, NOW + 2 * WEEK)
    text = bot.render_suggestion(later, service.suggest(bot.conn, later, 7, "Civ"))[0].description
    second = f'**Second**, <t:{NOW + WEEK}:D>: ⭐ 5.0 (1)\n📝 Notes: "fixed now"'
    first = f'**First**, <t:{NOW}:D>: ⭐ 2.0 (1)\n📝 Notes: "crashes"'
    assert text.index(second) < text.index(first)  # newest first, never mixed


def test_the_card_leaves_out_plays_without_feedback_and_old_ones(bot):
    for number in range(5):
        start = NOW + number * WEEK
        session, slot = played(bot, f"LAN {number}", start=start)
        if number != 4:
            note(bot, slot, 7, "fun", start)
        service.end_session(bot.conn, session, start + 60 * MIN)
    later = service.create_session(bot.conn, 1, 10, "Later", False, NOW + 5 * WEEK)
    plays = service.earlier_feedback(bot.conn, later, "Civ", NOW + 5 * WEEK)
    assert [p.lan for p in plays] == ["LAN 3", "LAN 2", "LAN 1"]


def test_the_button_and_form_save_a_note(bot, monkeypatch):
    monkeypatch.setattr("time.time", lambda: NOW)
    session, slot = played(bot)
    replies, edits = [], []

    async def reply(content=None, **kwargs):
        replies.append(content)

    async def edit(**kwargs):
        edits.append(kwargs["embed"].description)

    interaction = SimpleNamespace(
        guild_id=1, user=SimpleNamespace(id=7, display_name="Ann"),
        response=SimpleNamespace(send_message=reply, send_modal=reply, is_done=lambda: False),
        message=SimpleNamespace(edit=edit),
    )

    async def scenario():
        await bot.handle_note_text(interaction, slot.id, "fun")
        await bot.handle_note_button(interaction, slot.id)
        assert replies[-1].text.default == "fun"
        interaction.guild_id = 2
        await bot.handle_note_text(interaction, slot.id, "from elsewhere")

    asyncio.run(scenario())
    assert "• fun" in edits[0] and len(edits) == 1
    assert service.notes(bot.conn, slot) == [(7, "fun")]

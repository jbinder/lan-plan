"""Game lengths: fitting time boxes, learning across LANs, players' say on the length."""

import random

import pytest

from lanbot import db, render, service
from lanbot.components import LengthVote
from lanbot.service import Details, Phase, UserError

GUILD = 1
ADMIN = 100
ALICE, BOB, CARL = 201, 202, 203
NOW = 1_800_000_000
HOUR = 3600
WEEK = 7 * 24 * HOUR


@pytest.fixture
def conn():
    return db.connect(":memory:")


@pytest.fixture
def session(conn):
    return service.create_session(conn, GUILD, 10, "Winter LAN", False, NOW - WEEK)


def spans(conn, session):
    return [((b.starts_at - NOW) // 60, (b.ends_at - NOW) // 60) for b in service.slots(conn, session)]


def play(conn, session, minutes, hours=4, start=NOW, name="Civ"):
    """A LAN from `start` for `hours` in 1-hour boxes, whose only game lasts `minutes`; its first box is resolved."""
    service.suggest(conn, session, ALICE, name, Details(play_minutes=minutes))
    session = service.get_session(conn, session.id)
    service.set_schedule(conn, session, start, start + hours * HOUR, 60)
    session = service.start_playing(conn, service.close_suggestions(conn, session, 1, 20))
    first = service.slots(conn, session)[0]
    winner = service.resolve_slot(conn, first, random.Random(1), now=first.starts_at, default_minutes=60)
    assert winner.name == name
    return session


# --- fitting ----------------------------------------------------------------


def test_longer_game_moves_later_boxes_and_the_last_is_cut_at_the_lan_end(conn, session):
    session = play(conn, session, 90)
    assert spans(conn, session) == [(0, 90), (90, 150), (150, 210), (210, 240)]
    assert service.slots(conn, session)[0].fitted_minutes == 90


def test_boxes_moved_past_the_lan_end_are_dropped(conn, session):
    session = play(conn, session, 200)
    assert spans(conn, session) == [(0, 200), (200, 240)]


def test_game_longer_than_the_lan_ends_with_it(conn, session):
    session = play(conn, session, 600)
    assert spans(conn, session) == [(0, 240)]


def test_shorter_game_fills_the_freed_time_with_new_boxes(conn, session):
    session = play(conn, session, 30)
    assert spans(conn, session) == [(0, 30), (30, 90), (90, 150), (150, 210), (210, 240)]


def test_breaks_keep_their_length_and_without_a_lan_end_nothing_is_added(conn, session):
    service.suggest(conn, session, ALICE, "Civ", Details(play_minutes=30))
    session = service.get_session(conn, session.id)
    service.add_slot(conn, session, NOW, NOW + HOUR, NOW - WEEK)
    service.add_slot(conn, session, NOW + 90 * 60, NOW + 150 * 60, NOW - WEEK)  # 30 min break before
    session = service.start_playing(conn, service.close_suggestions(conn, session, 1, 20))
    service.resolve_slot(conn, service.slots(conn, session)[0], now=NOW, default_minutes=60)
    assert spans(conn, session) == [(0, 30), (60, 120)]


def test_game_without_length_keeps_the_box(conn, session):
    session = play(conn, session, None)
    assert spans(conn, session) == [(0, 60), (60, 120), (120, 180), (180, 240)]
    assert service.slots(conn, session)[0].fitted_minutes is None


def test_late_pick_that_would_move_boxes_into_the_past_keeps_the_schedule(conn, session):
    service.suggest(conn, session, ALICE, "Civ", Details(play_minutes=30))
    session = service.get_session(conn, session.id)
    service.set_schedule(conn, session, NOW, NOW + 2 * HOUR, 60)
    session = service.start_playing(conn, service.close_suggestions(conn, session, 1, 20))
    # The bot was down: the first box is picked only 50 minutes after it started.
    service.resolve_slot(conn, service.slots(conn, session)[0], now=NOW + 50 * 60, default_minutes=60)
    assert spans(conn, session) == [(0, 60), (60, 120)]


# --- finishing early ----------------------------------------------------------


def test_finishing_early_ends_the_box_after_the_vote_lead_and_pulls_later_boxes(conn, session):
    session = play(conn, session, None)
    finished = service.finish_current(conn, session, NOW + 10 * 60, 15 * 60)
    assert (finished.ends_at - NOW) // 60 == 25
    assert spans(conn, session) == [(0, 25), (25, 85), (85, 145), (145, 205)]
    # The rating and the next vote are due right away.
    kinds = [a.kind for a in service.due_actions(service.slots(conn, session), NOW + 10 * 60, 15 * 60)]
    assert sorted(kinds) == ["open_vote", "rate"]


def test_finishing_early_needs_a_running_game_that_isnt_ending_anyway(conn, session):
    session = play(conn, session, None)
    with pytest.raises(UserError, match="ending soon"):
        service.finish_current(conn, session, NOW + 50 * 60, 15 * 60)
    with pytest.raises(UserError, match="No game is running"):
        service.finish_current(conn, session, NOW + 5 * HOUR, 15 * 60)


# --- learning -----------------------------------------------------------------


def end_lan(conn, session, at):
    service.end_session(conn, service.get_session(conn, session.id), at)


def test_lengths_are_learned_from_earlier_lans_and_prefilled(conn, session):
    played = play(conn, session, None)
    service.edit_slot(conn, played, 1, NOW, NOW + 100 * 60, True, NOW + 30 * 60)  # it ran long
    end_lan(conn, played, NOW + 5 * HOUR)
    later = service.create_session(conn, GUILD, 10, "Spring LAN", False, NOW + WEEK)
    learned = service.past_lengths(conn, later)["civ"]
    assert (learned.minutes, learned.lans, learned.rounded) == (100, 1, 100)
    assert service.suggest(conn, later, BOB, "Civ").play_minutes == 100
    other = service.create_session(conn, 2, 20, "Other server", False, NOW + WEEK)
    assert service.past_lengths(conn, other) == {}  # nothing learned on another server


def test_given_length_beats_the_learned_one(conn, session):
    end_lan(conn, play(conn, session, 90), NOW + 5 * HOUR)
    later = service.create_session(conn, GUILD, 10, "Spring LAN", False, NOW + WEEK)
    assert service.suggest(conn, later, BOB, "Civ", Details(play_minutes=45)).play_minutes == 45


def test_box_cut_by_the_lan_end_is_not_learned(conn, session):
    played = play(conn, session, 600)  # cut at the LAN's end after 4 h
    end_lan(conn, played, NOW + 5 * HOUR)
    later = service.create_session(conn, GUILD, 10, "Spring LAN", False, NOW + WEEK)
    assert "civ" not in service.past_lengths(conn, later)


def test_lan_ended_early_does_not_teach_the_cut_box(conn, session):
    played = play(conn, session, 90)
    end_lan(conn, played, NOW + 30 * 60)  # ended 30 minutes into a 90-minute game
    later = service.create_session(conn, GUILD, 10, "Spring LAN", False, NOW + WEEK)
    assert "civ" not in service.past_lengths(conn, later)


# --- players' say on the length --------------------------------------------------


def test_length_votes_switch_toggle_and_are_counted_at_later_lans(conn, session):
    played = play(conn, session, 90)
    slot = service.slots(conn, played)[0]
    assert "too long" in service.vote_length(conn, slot.id, BOB, "long", NOW, WEEK)
    service.vote_length(conn, slot.id, CARL, "long", NOW, WEEK)
    service.vote_length(conn, slot.id, ALICE, "short", NOW, WEEK)
    service.vote_length(conn, slot.id, ALICE, "right", NOW, WEEK)  # switches
    assert service.length_votes(conn, slot) == {"long": 2, "right": 1}
    assert "Removed" in service.vote_length(conn, slot.id, CARL, "long", NOW, WEEK)
    end_lan(conn, played, NOW + 5 * HOUR)
    later = service.create_session(conn, GUILD, 10, "Spring LAN", False, NOW + WEEK)
    learned = service.past_lengths(conn, later)["civ"]
    assert (learned.long, learned.right, learned.short) == (1, 1, 0)
    with pytest.raises(UserError, match="closed"):
        service.vote_length(conn, slot.id, BOB, "short", NOW + 5 * HOUR + WEEK, WEEK)
    with pytest.raises(UserError, match="not a choice"):
        service.vote_length(conn, slot.id, BOB, "huge", NOW, WEEK)


# --- setting the length ---------------------------------------------------------


def test_length_can_be_changed_or_removed_and_is_checked(conn, session):
    service.suggest(conn, session, ALICE, "Civ")
    assert service.edit_game(conn, session, "Civ", ALICE, False, details=Details(play_minutes=150)).play_minutes == 150
    assert service.edit_game(conn, session, "Civ", ALICE, False, remove_length=True).play_minutes is None
    with pytest.raises(UserError, match="between"):
        service.edit_game(conn, session, "Civ", ALICE, False, details=Details(play_minutes=2))
    with pytest.raises(UserError, match="not both"):
        service.edit_game(conn, session, "Civ", ALICE, False, details=Details(play_minutes=60), remove_length=True)


# --- display -------------------------------------------------------------------


def test_length_labels():
    assert [render.length_label(m) for m in (45, 60, 90, 150.4)] == ["45 min", "1 h", "1 h 30 min", "2 h 30 min"]
    found = service.PastLength(110, 2, long=3)
    assert render.length_history(found) == "1 h 50 min at 2 earlier LANs, 3× too long"
    assert render.length_history(service.PastLength(None, 0, short=1)) == "earlier: 1× too short"


def test_card_and_lists_show_the_length(conn, session):
    game = service.suggest(conn, session, ALICE, "Civ", Details(play_minutes=150))
    assert "⏱ ~2 h 30 min" in render.details_line(game)
    assert render.brief(game).endswith("⏱ 2 h 30 min")
    learned = service.PastLength(110, 2, long=3)
    embed, _ = render.suggestion(game, service.tally(conn, game.id), False, True, lengths=learned)
    assert "Play time: 1 h 50 min at 2 earlier LANs, 3× too long" in embed.description
    assert "⏱ 1 h 50 min" in render.past_length(game, {"civ": learned})


def test_announcement_tells_when_later_boxes_move(conn, session):
    played = play(conn, session, 90)
    slot = service.slots(conn, played)[0]
    game = service.get_game(conn, slot.game_id)
    assert "move by +30 min" in render.announcement(1, slot, game, 30 * 60)
    assert "move by" not in render.announcement(1, slot, game)


def test_rating_message_asks_about_the_length(conn, session):
    played = play(conn, session, 90)
    slot = service.slots(conn, played)[0]
    game = service.get_game(conn, slot.game_id)
    embed, view = render.rating(1, game, service.rating_summary(conn, slot), False, slot, lengths={"long": 2})
    assert "⏱ Played 1 h 30 min: 2× too long" in embed.description
    ids = [item.custom_id for item in view.children]
    assert f"lan:l:{slot.id}:short" in ids and f"lan:l:{slot.id}:long" in ids
    assert LengthVote.__discord_ui_compiled_template__.fullmatch(f"lan:l:{slot.id}:right")
    assert played.phase is Phase.PLAYING


# --- review follow-ups ------------------------------------------------------------


def test_untouched_default_boxes_teach_nothing(conn, session):
    end_lan(conn, play(conn, session, None), NOW + 5 * HOUR)  # played in a plain 1-hour box
    later = service.create_session(conn, GUILD, 10, "Spring LAN", False, NOW + WEEK)
    assert "civ" not in service.past_lengths(conn, later)
    assert service.suggest(conn, later, BOB, "Civ").play_minutes is None


def test_finishing_early_also_learns_and_fills_the_freed_time(conn, session):
    played = play(conn, session, None)
    service.finish_current(conn, played, NOW + 10 * 60, 15 * 60, default_minutes=60)
    assert spans(conn, played) == [(0, 25), (25, 85), (85, 145), (145, 205), (205, 240)]
    assert service.slots(conn, played)[0].adjusted
    end_lan(conn, played, NOW + 5 * HOUR)
    later = service.create_session(conn, GUILD, 10, "Spring LAN", False, NOW + WEEK)
    assert service.past_lengths(conn, later)["civ"].minutes == 25


def test_a_box_with_an_open_vote_is_never_dropped(conn, session):
    service.suggest(conn, session, ALICE, "Civ", Details(play_minutes=600))
    session = service.get_session(conn, session.id)
    service.set_schedule(conn, session, NOW, NOW + 2 * HOUR, 60)
    session = service.start_playing(conn, service.close_suggestions(conn, session, 1, 20))
    first, second = service.slots(conn, session)
    service.set_vote_message(conn, second, 999)  # e.g. 60-minute boxes with a 60-minute vote lead
    service.resolve_slot(conn, first, now=NOW, default_minutes=60)
    assert [s.id for s in service.slots(conn, session)] == [first.id, second.id]


def test_box_left_shorter_than_the_minimum_is_not_fitted(conn, session):
    service.suggest(conn, session, ALICE, "Civ", Details(play_minutes=90))
    session = service.get_session(conn, session.id)
    service.set_outline(conn, session, NOW - WEEK, 60, lan_start=NOW, lan_end=NOW + 3 * 60)
    session = service.start_playing(conn, service.close_suggestions(conn, session, 1, 20))
    service.resolve_slot(conn, service.slots(conn, session)[0], now=NOW, default_minutes=60)
    assert spans(conn, session) == [(0, 3)]
    assert service.slots(conn, session)[0].fitted_minutes is None

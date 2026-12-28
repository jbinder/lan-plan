import random

import pytest

from lanbot import db, service
from lanbot.service import Phase, UserError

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
    return service.create_session(conn, GUILD, 10, "Winter LAN", False, NOW)


def suggest_all(conn, session, *names):
    return [service.suggest(conn, session, ALICE, n) for n in names]


def to_planning(conn, session, threshold=1, size=20):
    return service.close_suggestions(conn, session, threshold, size)


def to_playing(conn, session, slot_count=2):
    session = service.get_session(conn, session.id)
    for i in range(slot_count):
        service.add_slot(conn, session, NOW + i * 2 * HOUR, NOW + (i * 2 + 1) * HOUR, NOW - HOUR)
    return service.start_playing(conn, session)


# --- sessions -------------------------------------------------------------


def test_only_one_open_session_per_server(conn, session):
    with pytest.raises(UserError, match="still open"):
        service.create_session(conn, GUILD, 10, "Second", False, NOW)
    service.end_session(conn, session, NOW)
    assert service.create_session(conn, GUILD, 10, "Second", False, NOW).name == "Second"


def test_other_server_can_have_its_own_session(conn, session):
    assert service.create_session(conn, 2, 20, "Other", False, NOW).guild_id == 2


def test_servers_share_nothing_even_with_the_same_player(conn, session):
    other = service.create_session(conn, 2, 20, "Other", False, NOW)
    quake = service.suggest(conn, session, ALICE, "Quake")
    # Same name on the other server is its own game, not a duplicate.
    other_quake = service.suggest(conn, other, ALICE, "Quake")
    assert other_quake.id != quake.id
    service.suggest(conn, session, ALICE, "Doom")
    # Vetoes are counted per LAN, so a veto here doesn't use one up there.
    service.cast_vote(conn, quake, ALICE, "veto", veto_limit=1)
    assert service.vetoes_used(conn, other, ALICE) == 0
    service.cast_vote(conn, other_quake, ALICE, "veto", veto_limit=1)
    assert [r.game.name for r in service.ranking(conn, other, 1)] == ["Quake"]
    # Autocomplete only offers this server's games.
    assert service.name_suggestions(conn, other, "") == [("Quake", True)]
    assert service.past_ratings(conn, other) == {}


def test_rename_lan(conn, session):
    assert service.rename_session(conn, session, "  New   Year LAN ").name == "New Year LAN"
    with pytest.raises(UserError, match="1 to 100"):
        service.rename_session(conn, session, " ")


def test_no_open_session_gives_hint(conn):
    with pytest.raises(UserError, match="/lan create"):
        service.require_open_session(conn, GUILD)


# --- suggestions and votes ------------------------------------------------


def test_suggest_rejects_duplicates_ignoring_case_and_spaces(conn, session):
    service.suggest(conn, session, ALICE, "Counter-Strike 2")
    with pytest.raises(UserError, match="already"):
        service.suggest(conn, session, BOB, "  counter-strike   2 ")


def test_suggest_only_in_suggestion_phase(conn, session):
    session = to_planning(conn, session)
    with pytest.raises(UserError, match="suggestion phase"):
        service.suggest(conn, session, ALICE, "Quake")


def test_suggest_rejects_empty_and_long_names(conn, session):
    with pytest.raises(UserError):
        service.suggest(conn, session, ALICE, "   ")
    with pytest.raises(UserError):
        service.suggest(conn, session, ALICE, "x" * 81)


def test_vote_switches_and_clicking_again_removes(conn, session):
    (game,) = suggest_all(conn, session, "Quake")
    service.cast_vote(conn, game, BOB, "up", 2)
    assert service.tally(conn, game.id) == service.Tally(1, 0, 0)
    service.cast_vote(conn, game, BOB, "down", 2)
    assert service.tally(conn, game.id) == service.Tally(0, 1, 0)
    service.cast_vote(conn, game, BOB, "down", 2)
    assert service.tally(conn, game.id) == service.Tally(0, 0, 0)


def test_veto_limit_per_player_and_taking_one_back(conn, session):
    a, b, c = suggest_all(conn, session, "A", "B", "C")
    service.cast_vote(conn, a, BOB, "veto", 2)
    service.cast_vote(conn, b, BOB, "veto", 2)
    with pytest.raises(UserError, match="all 2 vetoes"):
        service.cast_vote(conn, c, BOB, "veto", 2)
    service.cast_vote(conn, a, BOB, "veto", 2)  # take it back
    service.cast_vote(conn, c, BOB, "veto", 2)
    assert service.vetoes_used(conn, session, BOB) == 2


def test_votes_closed_after_suggestion_phase(conn, session):
    (game,) = suggest_all(conn, session, "Quake")
    to_planning(conn, session)
    with pytest.raises(UserError, match="suggestion phase"):
        service.cast_vote(conn, game, BOB, "up", 2)


def test_ranking_orders_by_score_and_puts_vetoed_last(conn, session):
    a, b, c = suggest_all(conn, session, "A", "B", "C")
    service.cast_vote(conn, b, ALICE, "up", 2)
    service.cast_vote(conn, b, BOB, "up", 2)
    service.cast_vote(conn, a, ALICE, "up", 2)
    service.cast_vote(conn, c, ALICE, "up", 2)
    service.cast_vote(conn, c, BOB, "up", 2)
    service.cast_vote(conn, c, CARL, "veto", 2)
    ranked = service.ranking(conn, session, veto_threshold=1)
    assert [(r.game.name, r.vetoed) for r in ranked] == [("B", False), ("A", False), ("C", True)]


def test_veto_threshold_above_one(conn, session):
    (game,) = suggest_all(conn, session, "A")
    service.cast_vote(conn, game, BOB, "veto", 2)
    assert not service.ranking(conn, session, veto_threshold=2)[0].vetoed
    service.cast_vote(conn, game, CARL, "veto", 2)
    assert service.ranking(conn, session, veto_threshold=2)[0].vetoed


# --- planning -------------------------------------------------------------


def test_close_fills_pool_without_vetoed_or_negative_games(conn, session):
    good, meh, bad, vetoed = suggest_all(conn, session, "Good", "Meh", "Bad", "Vetoed")
    service.cast_vote(conn, good, BOB, "up", 2)
    service.cast_vote(conn, bad, BOB, "down", 2)
    service.cast_vote(conn, vetoed, BOB, "veto", 2)
    session = to_planning(conn, session)
    assert session.phase is Phase.PLANNING
    assert [g.name for g in service.pool(conn, session)] == ["Good", "Meh"]


def test_close_respects_pool_size(conn, session):
    suggest_all(conn, session, "A", "B", "C")
    session = to_planning(conn, session, size=2)
    assert len(service.pool(conn, session)) == 2


def test_pool_add_and_remove(conn, session):
    suggest_all(conn, session, "A")
    session = to_planning(conn, session)
    service.pool_add(conn, session, ADMIN, "Brand New", 20)
    with pytest.raises(UserError, match="already in the pool"):
        service.pool_add(conn, session, ADMIN, "brand new", 20)
    service.pool_remove(conn, session, "a")
    assert [g.name for g in service.pool(conn, session)] == ["Brand New"]
    with pytest.raises(UserError, match="not in the pool"):
        service.pool_remove(conn, session, "A")


def test_pool_add_respects_size(conn, session):
    suggest_all(conn, session, "A", "B")
    session = to_planning(conn, session)
    with pytest.raises(UserError, match="full"):
        service.pool_add(conn, session, ADMIN, "C", 2)


def test_slots_reject_overlap_and_bad_order(conn, session):
    session = to_planning(conn, session)
    service.add_slot(conn, session, NOW, NOW + HOUR, NOW)
    with pytest.raises(UserError, match="overlaps"):
        service.add_slot(conn, session, NOW + HOUR // 2, NOW + 2 * HOUR, NOW)
    with pytest.raises(UserError, match="end after"):
        service.add_slot(conn, session, NOW + 3 * HOUR, NOW + 2 * HOUR, NOW)
    service.add_slot(conn, session, NOW + HOUR, NOW + 2 * HOUR, NOW)  # touching is fine


def test_start_needs_slots_and_pool(conn, session):
    session = to_planning(conn, session)
    with pytest.raises(UserError, match="time box"):
        service.start_playing(conn, session)
    service.add_slot(conn, session, NOW, NOW + HOUR, NOW)
    with pytest.raises(UserError, match="pool is empty"):
        service.start_playing(conn, session)


# --- scheduler ------------------------------------------------------------


def slot(id_, start, end, **kw):
    return service.Slot(
        id=id_, session_id=1, starts_at=start, ends_at=end,
        game_id=kw.get("game_id"), resolved=kw.get("resolved", False),
        vote_message_id=kw.get("vote"), rating_message_id=kw.get("rating"),
    )


def kinds(actions):
    return [(a.kind, a.slot.id) for a in actions]


def test_first_vote_opens_immediately():
    slots = [slot(1, NOW + HOUR, NOW + 2 * HOUR), slot(2, NOW + 2 * HOUR, NOW + 3 * HOUR)]
    assert kinds(service.due_actions(slots, NOW, 1800)) == [("open_vote", 1)]


def test_slot_start_resolves_and_next_vote_waits_for_lead_time():
    slots = [slot(1, NOW, NOW + 2 * HOUR, vote=5), slot(2, NOW + 2 * HOUR, NOW + 3 * HOUR)]
    assert kinds(service.due_actions(slots, NOW, 1800)) == [("resolve", 1)]
    slots[0] = slot(1, NOW, NOW + 2 * HOUR, vote=5, resolved=True, game_id=9)
    assert kinds(service.due_actions(slots, NOW + HOUR, 1800)) == []
    # Rate the current game first, then vote for the next one.
    assert kinds(service.due_actions(slots, NOW + 2 * HOUR - 1800, 1800)) == [("rate", 1), ("open_vote", 2)]


def test_rating_is_asked_once_near_the_end_even_for_the_last_box():
    slots = [slot(1, NOW, NOW + HOUR, resolved=True, game_id=9)]
    assert kinds(service.due_actions(slots, NOW + HOUR - 1801, 1800)) == []
    assert kinds(service.due_actions(slots, NOW + HOUR - 1800, 1800)) == [("rate", 1)]
    slots = [slot(1, NOW, NOW + HOUR, resolved=True, game_id=9, rating=7)]
    assert kinds(service.due_actions(slots, NOW + HOUR, 1800)) == []


def test_slot_without_game_gets_no_rating():
    slots = [slot(1, NOW, NOW + HOUR, resolved=True)]
    assert service.due_actions(slots, NOW + 2 * HOUR, 1800) == []


def test_catch_up_after_downtime_handles_slots_in_order():
    slots = [slot(1, NOW, NOW + HOUR), slot(2, NOW + HOUR, NOW + 2 * HOUR)]
    assert kinds(service.due_actions(slots, NOW + 3 * HOUR, 1800)) == [
        ("resolve", 1), ("rate", 1), ("resolve", 2), ("rate", 2),
    ]


def test_short_slot_opens_next_vote_at_its_start_not_before():
    slots = [slot(1, NOW, NOW + 600, resolved=True, game_id=9), slot(2, NOW + 600, NOW + 1200)]
    assert kinds(service.due_actions(slots, NOW, 1800)) == [("rate", 1), ("open_vote", 2)]


# --- live votes and ratings -----------------------------------------------


def test_live_vote_picks_winner_and_no_game_repeats(conn, session):
    a, b, c = suggest_all(conn, session, "A", "B", "C")
    service.cast_vote(conn, a, ALICE, "up", 2)  # A has the best pre-LAN score
    session = to_playing(conn, to_planning(conn, session), slot_count=3)
    first, second, third = service.slots(conn, session)

    service.set_vote_message(conn, first, 1)
    service.cast_slot_vote(conn, first.id, BOB, b.id)
    service.cast_slot_vote(conn, first.id, CARL, b.id)
    service.cast_slot_vote(conn, first.id, ALICE, c.id)
    assert service.resolve_slot(conn, first).name == "B"
    assert {g.name for g in service.candidates(conn, session)} == {"A", "C"}

    service.set_vote_message(conn, second, 2)
    with pytest.raises(UserError, match="no longer available"):
        service.cast_slot_vote(conn, second.id, BOB, b.id)
    # No votes: the best pre-LAN score wins.
    assert service.resolve_slot(conn, second).name == "A"
    assert service.resolve_slot(conn, third).name == "C"
    assert service.candidates(conn, session) == []


def test_live_vote_switch_and_remove(conn, session):
    a, b = suggest_all(conn, session, "A", "B")
    session = to_playing(conn, to_planning(conn, session), slot_count=1)
    (first,) = service.slots(conn, session)
    service.set_vote_message(conn, first, 1)
    service.cast_slot_vote(conn, first.id, BOB, a.id)
    service.cast_slot_vote(conn, first.id, BOB, b.id)
    assert service.slot_vote_counts(conn, first) == {b.id: 1}
    service.cast_slot_vote(conn, first.id, BOB, b.id)
    assert service.slot_vote_counts(conn, first) == {}


def test_live_vote_tie_is_random_among_leaders(conn, session):
    a, b, c = suggest_all(conn, session, "A", "B", "C")
    service.cast_vote(conn, c, ALICE, "down", 2)
    session = to_playing(conn, to_planning(conn, session), slot_count=1)
    (first,) = service.slots(conn, session)
    winner = service.resolve_slot(conn, first, random.Random(1))
    assert winner.name in {"A", "B"}


def test_vote_closed_before_open_and_after_resolve(conn, session):
    (a,) = suggest_all(conn, session, "A")
    session = to_playing(conn, to_planning(conn, session), slot_count=1)
    (first,) = service.slots(conn, session)
    with pytest.raises(UserError, match="closed"):
        service.cast_slot_vote(conn, first.id, BOB, a.id)
    service.set_vote_message(conn, first, 1)
    service.resolve_slot(conn, first)
    with pytest.raises(UserError, match="closed"):
        service.cast_slot_vote(conn, first.id, BOB, a.id)


def test_resolve_with_empty_pool_marks_slot_without_game(conn, session):
    (a,) = suggest_all(conn, session, "A")
    session = to_playing(conn, to_planning(conn, session), slot_count=2)
    first, second = service.slots(conn, session)
    assert service.resolve_slot(conn, first).name == "A"
    assert service.resolve_slot(conn, second) is None
    assert service.get_slot(conn, second.id).resolved


def test_rating_overwrites_and_summarizes(conn, session):
    suggest_all(conn, session, "A")
    session = to_playing(conn, to_planning(conn, session), slot_count=1)
    (first,) = service.slots(conn, session)
    service.resolve_slot(conn, first)
    service.rate(conn, first.id, BOB, 2, NOW, WEEK)
    service.rate(conn, first.id, BOB, 5, NOW, WEEK)
    service.rate(conn, first.id, CARL, 4, NOW, WEEK)
    summary = service.rating_summary(conn, first)
    assert summary.count == 2
    assert summary.average == 4.5
    assert summary.by_user == [(BOB, 5), (CARL, 4)]
    with pytest.raises(UserError):
        service.rate(conn, first.id, BOB, 6, NOW, WEEK)


def test_missed_games_can_be_rated_until_feedback_closes(conn, session):
    suggest_all(conn, session, "A")
    session = to_playing(conn, to_planning(conn, session), slot_count=1)
    (first,) = service.slots(conn, session)
    service.resolve_slot(conn, first)
    service.end_session(conn, session, NOW)
    service.rate(conn, first.id, BOB, 4, NOW + WEEK - 1, WEEK)
    with pytest.raises(UserError, match="closed"):
        service.rate(conn, first.id, CARL, 4, NOW + WEEK, WEEK)


def test_rating_history_from_earlier_lans(conn, session):
    suggest_all(conn, session, "Quake")
    session = to_playing(conn, to_planning(conn, session), slot_count=1)
    (first,) = service.slots(conn, session)
    service.resolve_slot(conn, first)
    service.rate(conn, first.id, BOB, 4, NOW, WEEK)
    service.end_session(conn, session, first.ends_at)

    later = service.create_session(conn, GUILD, 10, "Summer LAN", False, NOW)
    (play,) = service.earlier_feedback(conn, later, "quake", NOW)
    assert (play.lan, play.rating.average, play.rating.count) == ("Winter LAN", 4.0, 1)
    other = service.create_session(conn, 2, 10, "Theirs", False, NOW)
    assert service.earlier_feedback(conn, other, "quake", NOW) == []


def test_new_lan_starts_with_a_clean_list(conn, session):
    suggest_all(conn, session, "Quake")
    service.end_session(conn, session, NOW)
    later = service.create_session(conn, GUILD, 10, "Summer LAN", False, NOW)
    service.suggest(conn, later, ALICE, "Quake")
    assert [r.game.name for r in service.ranking(conn, later, 1)] == ["Quake"]


# --- LAN schedule -----------------------------------------------------------


def test_segment_splits_evenly_and_shortens_the_last_box():
    assert service.segment(0, 3 * HOUR, HOUR) == [(0, HOUR), (HOUR, 2 * HOUR), (2 * HOUR, 3 * HOUR)]
    assert service.segment(0, 90 * 60, HOUR) == [(0, HOUR), (HOUR, 90 * 60)]


def test_schedule_from_2pm_to_midnight_in_1h_boxes(conn, session):
    boxes = service.set_schedule(conn, session, NOW, NOW + 10 * HOUR, 60)
    assert len(boxes) == 10
    assert boxes[0].starts_at == NOW and boxes[-1].ends_at == NOW + 10 * HOUR
    assert service.get_session(conn, session.id).slot_minutes == 60


def test_schedule_replaces_existing_boxes(conn, session):
    service.set_schedule(conn, session, NOW, NOW + 4 * HOUR, 60)
    boxes = service.set_schedule(conn, session, NOW, NOW + 4 * HOUR, 120)
    assert [(b.starts_at, b.ends_at) for b in boxes] == [(NOW, NOW + 2 * HOUR), (NOW + 2 * HOUR, NOW + 4 * HOUR)]


def test_schedule_rejects_bad_input_and_is_locked_once_playing(conn, session):
    with pytest.raises(UserError, match="end after"):
        service.set_schedule(conn, session, NOW, NOW, 60)
    with pytest.raises(UserError, match="at least"):
        service.set_schedule(conn, session, NOW, NOW + HOUR, 1)
    with pytest.raises(UserError, match="most"):
        service.set_schedule(conn, session, NOW, NOW + 200 * HOUR, 60)
    suggest_all(conn, session, "A")
    session = to_playing(conn, to_planning(conn, session), slot_count=1)
    with pytest.raises(UserError, match="planning phase"):
        service.set_schedule(conn, session, NOW, NOW + HOUR, 60)


def spans(conn, session):
    return [((b.starts_at - NOW) // 60, (b.ends_at - NOW) // 60) for b in service.slots(conn, session)]


def test_edit_end_shifts_following_boxes(conn, session):
    service.set_schedule(conn, session, NOW, NOW + 3 * HOUR, 60)
    service.edit_slot(conn, session, 1, NOW, NOW + 90 * 60, True, NOW - HOUR)
    assert spans(conn, session) == [(0, 90), (90, 150), (150, 210)]


def test_edit_without_shift_rejects_overlap_but_allows_shrinking(conn, session):
    service.set_schedule(conn, session, NOW, NOW + 3 * HOUR, 60)
    with pytest.raises(UserError, match="overlaps"):
        service.edit_slot(conn, session, 1, NOW, NOW + 90 * 60, False, NOW - HOUR)
    service.edit_slot(conn, session, 1, NOW, NOW + 45 * 60, False, NOW - HOUR)
    assert spans(conn, session) == [(0, 45), (60, 120), (120, 180)]


def test_edit_shrinking_with_shift_pulls_later_boxes_forward(conn, session):
    service.set_schedule(conn, session, NOW, NOW + 3 * HOUR, 60)
    service.edit_slot(conn, session, 2, NOW + HOUR, NOW + 90 * 60, True, NOW - HOUR)
    assert spans(conn, session) == [(0, 60), (60, 90), (90, 150)]


def test_running_game_can_be_extended_but_not_moved(conn, session):
    suggest_all(conn, session, "A", "B")
    session = service.get_session(conn, session.id)
    service.set_schedule(conn, session, NOW, NOW + 2 * HOUR, 60)
    session = service.start_playing(conn, to_planning(conn, session))
    first = service.slots(conn, session)[0]
    service.resolve_slot(conn, first)  # game is running
    now = NOW + 30 * 60
    service.edit_slot(conn, session, 1, NOW, NOW + 80 * 60, True, now)
    assert spans(conn, session) == [(0, 80), (80, 140)]
    with pytest.raises(UserError, match="only its end"):
        service.edit_slot(conn, session, 1, NOW + 60, NOW + 80 * 60, True, now)
    with pytest.raises(UserError, match="future"):
        service.edit_slot(conn, session, 1, NOW, NOW + 20 * 60, True, now)


def test_ending_a_game_early_pulls_the_next_box_forward(conn, session):
    suggest_all(conn, session, "A", "B")
    session = service.get_session(conn, session.id)
    service.set_schedule(conn, session, NOW, NOW + 2 * HOUR, 60)
    session = service.start_playing(conn, to_planning(conn, session))
    service.resolve_slot(conn, service.slots(conn, session)[0])
    service.edit_slot(conn, session, 1, NOW, NOW + 40 * 60, True, NOW + 39 * 60)
    assert spans(conn, session) == [(0, 40), (40, 100)]


def test_slots_can_be_planned_during_suggestion_phase(conn, session):
    service.add_slot(conn, session, NOW, NOW + HOUR, NOW - HOUR)
    service.remove_slot(conn, session, 1)
    assert service.slots(conn, session) == []


def test_migration_adds_slot_minutes_to_old_databases(tmp_path):
    path = str(tmp_path / "old.sqlite3")
    import sqlite3
    old = sqlite3.connect(path)
    old.executescript(
        "CREATE TABLE sessions (id INTEGER PRIMARY KEY, guild_id INTEGER NOT NULL,"
        " channel_id INTEGER NOT NULL, name TEXT NOT NULL, phase TEXT NOT NULL DEFAULT 'suggest',"
        " ratings_public INTEGER NOT NULL DEFAULT 0, created_at INTEGER NOT NULL);"
        "INSERT INTO sessions (guild_id, channel_id, name, created_at) VALUES (1, 10, 'Old LAN', 0);"
    )
    old.commit()
    old.close()
    conn = db.connect(path)
    session = service.require_open_session(conn, 1)
    assert session.name == "Old LAN" and session.slot_minutes is None


# --- outline and automatic phase changes ----------------------------------


def test_outline_sets_times_and_builds_time_boxes(conn, session):
    session = service.set_outline(
        conn, session, NOW, 60,
        suggestions_end=NOW - HOUR, lan_start=NOW, lan_end=NOW + 10 * HOUR,
    )
    assert (session.suggestions_end, session.lan_start, session.lan_end) == (NOW - HOUR, NOW, NOW + 10 * HOUR)
    assert len(service.slots(conn, session)) == 10


def test_outline_changes_only_what_is_given(conn, session):
    session = service.set_outline(conn, session, NOW, 60, lan_start=NOW, lan_end=NOW + 4 * HOUR)
    session = service.set_outline(conn, session, NOW, 60, suggestions_end=NOW - HOUR)
    assert session.lan_start == NOW and len(service.slots(conn, session)) == 4
    session = service.set_outline(conn, session, NOW, 60, slot_minutes=120)
    assert len(service.slots(conn, session)) == 2


def test_outline_keeps_custom_boxes_when_only_suggestions_end_changes(conn, session):
    session = service.set_outline(conn, session, NOW, 60, lan_start=NOW, lan_end=NOW + 3 * HOUR)
    service.edit_slot(conn, session, 1, NOW, NOW + 90 * 60, True, NOW - HOUR)
    session = service.set_outline(conn, session, NOW, 60, suggestions_end=NOW - HOUR)
    assert spans(conn, session)[0] == (0, 90)


def test_outline_validates_order(conn, session):
    with pytest.raises(UserError, match="before the LAN starts"):
        service.set_outline(conn, session, NOW, 60, suggestions_end=NOW + HOUR, lan_start=NOW)
    with pytest.raises(UserError, match="end after"):
        service.set_outline(conn, session, NOW, 60, lan_start=NOW, lan_end=NOW - HOUR)
    session = service.set_outline(conn, session, NOW, 60, lan_start=NOW)
    with pytest.raises(UserError, match="end after"):
        service.set_outline(conn, session, NOW, 60, lan_end=NOW - HOUR)


def test_outline_during_lan_only_moves_the_end(conn, session):
    suggest_all(conn, session, "A")
    session = service.set_outline(conn, session, NOW, 60, lan_start=NOW, lan_end=NOW + 2 * HOUR)
    session = service.start_playing(conn, to_planning(conn, session))
    with pytest.raises(UserError, match="planning phase"):
        service.set_outline(conn, session, NOW, 60, lan_start=NOW + HOUR)
    with pytest.raises(UserError, match="future"):
        service.set_outline(conn, session, NOW + 3 * HOUR, 60, lan_end=NOW + HOUR)
    session = service.set_outline(conn, session, NOW, 60, lan_end=NOW + 5 * HOUR)
    assert session.lan_end == NOW + 5 * HOUR
    assert len(service.slots(conn, session)) == 2  # boxes untouched during the LAN


def outlined(phase, **times):
    return service.Session(id=1, guild_id=GUILD, channel_id=10, name="L", phase=phase,
                           ratings_public=False, **times)


def test_phase_changes_follow_the_outline():
    lead, grace = 1800, 1800
    s = outlined(Phase.SUGGEST, suggestions_end=NOW)
    assert service.due_phase_change(s, [], NOW - 1, lead, grace) is None
    assert service.due_phase_change(s, [], NOW, lead, grace) == "plan"

    s = outlined(Phase.PLANNING, lan_start=NOW)
    assert service.due_phase_change(s, [], NOW - lead - 1, lead, grace) is None
    assert service.due_phase_change(s, [], NOW - lead, lead, grace) == "start"

    s = outlined(Phase.PLAYING, lan_start=NOW, lan_end=NOW + HOUR)
    late_box = [slot(1, NOW, NOW + 2 * HOUR, resolved=True, game_id=1)]
    assert service.due_phase_change(s, late_box, NOW + HOUR + grace, lead, grace) is None
    assert service.due_phase_change(s, late_box, NOW + 2 * HOUR + grace, lead, grace) == "end"


def test_no_outline_means_phases_change_by_hand_only():
    for phase in (Phase.SUGGEST, Phase.PLANNING, Phase.PLAYING):
        assert service.due_phase_change(outlined(phase), [], NOW + 1000 * HOUR, 1800, 1800) is None


def test_playing_starts_early_enough_for_an_earlier_first_box():
    s = outlined(Phase.PLANNING, lan_start=NOW)
    early = [slot(1, NOW - HOUR, NOW)]
    assert service.due_phase_change(s, early, NOW - HOUR - 1800, 1800, 1800) == "start"


# --- feedback after the LAN -----------------------------------------------


def ended_lan(conn, session):
    suggest_all(conn, session, "A")
    session = to_playing(conn, to_planning(conn, session), slot_count=1)
    return service.end_session(conn, session, NOW)


def test_lan_feedback_only_after_the_end_and_within_the_window(conn, session):
    with pytest.raises(UserError, match="when the LAN ends"):
        service.rate_lan(conn, session, BOB, 5, NOW, WEEK)
    session = ended_lan(conn, session)
    service.rate_lan(conn, session, BOB, 5, NOW, WEEK)
    with pytest.raises(UserError, match="closed"):
        service.comment_lan(conn, session, BOB, "late", NOW + WEEK, WEEK)


def test_lan_feedback_rating_and_comment_are_kept_together(conn, session):
    session = ended_lan(conn, session)
    service.rate_lan(conn, session, BOB, 4, NOW, WEEK)
    service.rate_lan(conn, session, CARL, 2, NOW, WEEK)
    service.comment_lan(conn, session, BOB, "  More breaks please  ", NOW, WEEK)
    service.rate_lan(conn, session, BOB, 5, NOW, WEEK)  # changing stars keeps the comment
    fb = service.feedback(conn, session)
    assert (fb.count, fb.average) == (2, 3.5)
    assert fb.comments == [(BOB, "More breaks please")]
    assert service.own_comment(conn, session, BOB) == "More breaks please"
    service.comment_lan(conn, session, BOB, "", NOW, WEEK)  # empty removes the comment
    assert service.feedback(conn, session).comments == []
    assert service.feedback(conn, session).count == 2


def test_lan_feedback_comment_length_limit(conn, session):
    session = ended_lan(conn, session)
    with pytest.raises(UserError, match="at most"):
        service.comment_lan(conn, session, BOB, "x" * 1001, NOW, WEEK)


# --- carried-over ratings and duplicate-free suggestions -------------------


def play_and_rate(conn, session, name, stars_by_user):
    suggest_all(conn, session, name)
    session = to_playing(conn, to_planning(conn, session), slot_count=1)
    (first,) = service.slots(conn, session)
    service.resolve_slot(conn, first)
    for user, stars in stars_by_user.items():
        service.rate(conn, first.id, user, stars, NOW, WEEK)
    return service.end_session(conn, session, NOW)


def test_ratings_carry_over_to_future_lans(conn, session):
    play_and_rate(conn, session, "Quake", {BOB: 4, CARL: 5})
    second = service.create_session(conn, GUILD, 10, "Spring LAN", False, NOW)
    play_and_rate(conn, second, "quake", {BOB: 3})
    third = service.create_session(conn, GUILD, 10, "Summer LAN", False, NOW)
    assert service.past_ratings(conn, third) == {"quake": (4.0, 3)}
    other_server = service.create_session(conn, 2, 20, "Other", False, NOW)
    assert service.past_ratings(conn, other_server) == {}


def test_name_suggestions_offer_current_and_earlier_games(conn, session):
    play_and_rate(conn, session, "Counter-Strike 2", {})
    later = service.create_session(conn, GUILD, 10, "Summer LAN", False, NOW)
    service.suggest(conn, later, ALICE, "Age of Empires II")
    assert service.name_suggestions(conn, later, "") == [
        ("Age of Empires II", True), ("Counter-Strike 2", False),
    ]
    assert service.name_suggestions(conn, later, "strike") == [("Counter-Strike 2", False)]
    assert service.name_suggestions(conn, later, "a")[0] == ("Age of Empires II", True)


# --- editing and removing games -----------------------------------------------


def test_suggester_can_rename_own_game_while_suggestions_are_open(conn, session):
    service.suggest(conn, session, ALICE, "Quak")
    renamed = service.edit_game(conn, session, "quak", ALICE, False, new_name="Quake")
    assert renamed.name == "Quake"
    assert service.find_game(conn, session, "quake").id == renamed.id
    assert service.find_game(conn, session, "quak") is None


def test_rename_can_fix_only_the_case(conn, session):
    service.suggest(conn, session, ALICE, "quake")
    assert service.edit_game(conn, session, "quake", ALICE, False, new_name="Quake").name == "Quake"


def test_rename_onto_another_game_is_refused(conn, session):
    suggest_all(conn, session, "Quake", "Doom")
    with pytest.raises(UserError, match="already part of this LAN"):
        service.edit_game(conn, session, "Doom", ALICE, False, new_name="quake")
    assert service.find_game(conn, session, "Doom") is not None


def test_edit_needs_something_to_change(conn, session):
    service.suggest(conn, session, ALICE, "Quake")
    with pytest.raises(UserError, match="Give something to change"):
        service.edit_game(conn, session, "Quake", ALICE, False)


def test_others_cannot_edit_or_remove_a_game(conn, session):
    service.suggest(conn, session, ALICE, "Quake")
    with pytest.raises(UserError, match="Only whoever suggested"):
        service.edit_game(conn, session, "Quake", BOB, False, new_name="Doom")
    with pytest.raises(UserError, match="Only whoever suggested"):
        service.remove_game(conn, session, "Quake", BOB, False)


def test_after_suggestions_only_admins_change_games(conn, session):
    service.suggest(conn, session, ALICE, "Quake")
    session = to_planning(conn, session)
    with pytest.raises(UserError, match="only admins"):
        service.edit_game(conn, session, "Quake", ALICE, False, new_name="Quake Live")
    assert service.edit_game(conn, session, "Quake", ADMIN, True, new_name="Quake Live").name == "Quake Live"


def test_remove_game_deletes_its_votes(conn, session):
    quake, doom = suggest_all(conn, session, "Quake", "Doom")
    service.cast_vote(conn, quake, BOB, "veto", veto_limit=2)
    removed = service.remove_game(conn, session, "quake", ALICE, False)
    assert removed.id == quake.id
    assert service.find_game(conn, session, "Quake") is None
    assert service.vetoes_used(conn, session, BOB) == 0  # the veto is given back
    assert [r.game.name for r in service.ranking(conn, session, 1)] == ["Doom"]


def test_removed_game_leaves_the_live_vote(conn, session):
    suggest_all(conn, session, "Quake", "Doom")
    session = to_planning(conn, session)
    session = to_playing(conn, session)
    slot = service.slots(conn, session)[0]
    service.set_vote_message(conn, slot, 999)
    doom = service.find_game(conn, session, "Doom")
    service.cast_slot_vote(conn, slot.id, BOB, doom.id)
    service.remove_game(conn, session, "Doom", ADMIN, True)
    assert [g.name for g in service.candidates(conn, session)] == ["Quake"]
    assert service.slot_vote_counts(conn, service.get_slot(conn, slot.id)) == {}


def test_picked_game_cannot_be_removed(conn, session):
    suggest_all(conn, session, "Quake")
    session = to_planning(conn, session)
    session = to_playing(conn, session)
    slot = service.slots(conn, session)[0]
    service.set_vote_message(conn, slot, 999)
    service.resolve_slot(conn, service.get_slot(conn, slot.id), random.Random(1))
    with pytest.raises(UserError, match="already been picked"):
        service.remove_game(conn, session, "Quake", ADMIN, True)


def test_unknown_game_cannot_be_edited(conn, session):
    with pytest.raises(UserError, match="isn't part of this LAN"):
        service.edit_game(conn, session, "Quake", ADMIN, True, new_name="Doom")


# --- review fixes: limits and races -----------------------------------------------


def test_huge_lan_is_refused_without_building_boxes(conn, session, monkeypatch):
    def no_building(*args):
        raise AssertionError("boxes must not be built for a range that's too long")

    monkeypatch.setattr(service, "segment", no_building)
    with pytest.raises(UserError, match="time boxes; the most is"):
        service.set_outline(conn, session, NOW, 5, lan_start=NOW, lan_end=NOW + 10**12, slot_minutes=5)


def test_phase_change_happens_only_once(conn, session):
    stale = service.get_session(conn, session.id)
    service.close_suggestions(conn, session, 1, 20)
    with pytest.raises(service.PhaseChanged):
        service.close_suggestions(conn, stale, 1, 20)


def test_ending_twice_is_refused_and_keeps_the_first_end(conn, session):
    stale = service.get_session(conn, session.id)
    ended = service.end_session(conn, session, NOW)
    with pytest.raises(service.PhaseChanged):
        service.end_session(conn, stale, NOW + HOUR)
    with pytest.raises(service.PhaseChanged):
        service.end_session(conn, ended, NOW + HOUR)
    assert service.get_session(conn, session.id).ended_at == NOW


def test_suggestions_per_player_are_limited(conn, session, monkeypatch):
    monkeypatch.setattr(service, "MAX_SUGGESTIONS_PER_PLAYER", 2)
    suggest_all(conn, session, "Quake", "Doom")
    with pytest.raises(UserError, match="already suggested 2 games"):
        service.suggest(conn, session, ALICE, "Unreal")
    assert service.suggest(conn, session, BOB, "Unreal").name == "Unreal"  # others still can


def test_games_per_lan_are_limited(conn, session, monkeypatch):
    monkeypatch.setattr(service, "MAX_GAMES_PER_LAN", 2)
    service.suggest(conn, session, ALICE, "Quake")
    service.suggest(conn, session, BOB, "Doom")
    with pytest.raises(UserError, match="already has 2 games"):
        service.suggest(conn, session, CARL, "Unreal")


def test_require_game_editor(conn, session):
    service.suggest(conn, session, ALICE, "Quake")
    assert service.require_game_editor(conn, session, "quake", ALICE, False).name == "Quake"
    with pytest.raises(UserError, match="Only whoever suggested"):
        service.require_game_editor(conn, session, "Quake", BOB, False)


# --- a player's own votes ---------------------------------------------------------


def test_my_votes_before_the_lan(conn, session):
    quake, doom, unreal = suggest_all(conn, session, "Quake", "Doom", "Unreal")
    for game, message in ((quake, 11), (doom, 12), (unreal, 13)):
        service.set_game_message(conn, game.id, message)
    service.cast_vote(conn, service.get_game(conn, quake.id), BOB, "up", veto_limit=2)
    service.cast_vote(conn, service.get_game(conn, doom.id), BOB, "veto", veto_limit=2)
    service.cast_vote(conn, service.get_game(conn, unreal.id), CARL, "down", veto_limit=2)  # not Bob's
    mine = service.my_votes(conn, session, BOB, veto_limit=2)
    assert [(g.name, vote) for g, vote in mine.votes] == [("Doom", "veto"), ("Quake", "up"), ("Unreal", None)]
    assert mine.vetoes_left == 1
    assert mine.live == [] and mine.ratings == []


def test_my_votes_during_the_lan(conn, session):
    suggest_all(conn, session, "Quake", "Doom")
    session = to_planning(conn, session)
    session = to_playing(conn, session)
    first, second = service.slots(conn, session)
    service.set_vote_message(conn, first, 21)
    doom = service.find_game(conn, session, "Doom")
    service.cast_slot_vote(conn, first.id, BOB, doom.id)
    [(number, _, pick)] = service.my_votes(conn, session, BOB, 2).live
    assert (number, pick.name) == (1, "Doom")
    winner = service.resolve_slot(conn, service.get_slot(conn, first.id), random.Random(1))
    service.rate(conn, first.id, BOB, 4, NOW, WEEK)
    mine = service.my_votes(conn, session, BOB, 2)
    assert mine.live == []  # the vote closed
    assert [(n, g.name, stars) for n, _, g, stars in mine.ratings] == [(1, winner.name, 4)]
    assert [(n, stars) for n, _, _, stars in service.my_votes(conn, session, CARL, 2).ratings] == [(1, None)]


def test_my_votes_only_counts_this_lan(conn, session):
    quake = service.suggest(conn, session, ALICE, "Quake")
    service.set_game_message(conn, quake.id, 11)
    service.cast_vote(conn, service.get_game(conn, quake.id), BOB, "veto", veto_limit=2)
    other = service.create_session(conn, 2, 20, "Other", False, NOW)
    assert service.my_votes(conn, other, BOB, 2) == service.MyVotes([], 2, [], [])


def test_outdated_cards_are_found_once(conn, session):
    quake, doom = suggest_all(conn, session, "Quake", "Doom")
    service.set_game_message(conn, quake.id, 11)  # posted with the current layout
    service.set_game_message(conn, doom.id, 12)
    conn.execute("UPDATE games SET card_version = 0 WHERE id = ?", (doom.id,))  # an older card
    assert [g.name for _, g in service.outdated_cards(conn)] == ["Doom"]
    service.mark_card_current(conn, doom.id)
    assert service.outdated_cards(conn) == []


def test_cards_of_ended_lans_are_left_alone(conn, session):
    quake = service.suggest(conn, session, ALICE, "Quake")
    service.set_game_message(conn, quake.id, 11)
    conn.execute("UPDATE games SET card_version = 0")
    service.end_session(conn, session, NOW)
    assert service.outdated_cards(conn) == []


def test_names_are_saved_per_server_and_updated(conn, session):
    service.remember_name(conn, session.guild_id, ALICE, "  Alice \n Cooper ")
    service.remember_name(conn, 999, ALICE, "Other server")
    assert service.names(conn, session.guild_id) == {ALICE: "Alice Cooper"}
    service.remember_name(conn, session.guild_id, ALICE, "Ali")
    service.remember_name(conn, session.guild_id, BOB, "   ")  # nothing to show: not saved
    assert service.names(conn, session.guild_id) == {ALICE: "Ali"}
    service.remember_name(conn, session.guild_id, BOB, "x" * 50)
    assert service.names(conn, session.guild_id)[BOB] == "x" * service.MAX_PLAYER_NAME_LENGTH


def test_unnamed_players_lists_who_a_lan_shows_without_a_saved_name(conn, session):
    quake = service.suggest(conn, session, ALICE, "Quake")
    service.cast_vote(conn, quake, BOB, "up", veto_limit=2)
    service.cast_vote(conn, quake, 303, "veto", veto_limit=2)  # vetoes are never shown
    assert service.unnamed_players(conn, session) == sorted([ALICE, BOB])
    service.remember_name(conn, session.guild_id, BOB, "Bob")
    service.remember_name(conn, 999, ALICE, "Alice elsewhere")
    assert service.unnamed_players(conn, session) == [ALICE]


def test_recent_sessions_keeps_open_and_lately_ended_lans(conn, session):
    old = service.create_session(conn, 2, 20, "Old LAN", False, 0)
    service.end_session(conn, old, 100)
    assert [s.id for s in service.recent_sessions(conn, 50)] == [session.id, old.id]
    assert [s.id for s in service.recent_sessions(conn, 200)] == [session.id]

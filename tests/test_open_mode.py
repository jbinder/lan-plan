import pytest

from lanbot import db, service
from lanbot.service import UserError

ALICE, BOB = 201, 202
NOW = 1_800_000_000
HOUR = 3600


@pytest.fixture
def conn():
    return db.connect(":memory:")


@pytest.fixture
def session(conn):
    session = service.create_session(conn, 1, 10, "Winter LAN", False, NOW)
    return service.set_open_mode(conn, session, True, 1)


def names(games):
    return [g.name for g in games]


def to_playing(conn, session):
    """Start playing with two time boxes; the first one's vote is open."""
    session = service.close_suggestions(conn, session, 1, 20)
    service.set_schedule(conn, session, NOW, NOW + 2 * HOUR, 60)
    session = service.start_playing(conn, service.get_session(conn, session.id))
    first = service.slots(conn, session)[0]
    service.set_vote_message(conn, first, 50)
    return session, service.get_slot(conn, first.id)


def test_open_mode_is_off_by_default(conn):
    assert service.create_session(conn, 1, 10, "Winter LAN", False, NOW).open_mode is False


def test_older_databases_get_open_mode_off(tmp_path):
    path = str(tmp_path / "old.sqlite3")
    conn = db.connect(path)
    service.create_session(conn, 1, 10, "Winter LAN", False, NOW)
    conn.execute("ALTER TABLE sessions DROP COLUMN open_mode")
    conn.close()
    assert service.open_session(db.connect(path), 1).open_mode is False


def test_all_suggested_games_but_vetoed_ones_are_in_the_pool(conn, session):
    disliked, vetoed, _ = [service.suggest(conn, session, ALICE, n) for n in ("Disliked", "Vetoed", "Plain")]
    service.cast_vote(conn, disliked, BOB, "down", 2)
    service.cast_vote(conn, vetoed, BOB, "veto", 2)
    session = service.close_suggestions(conn, session, 1, pool_size=1)  # POOL_SIZE isn't used
    assert names(service.pool(conn, session)) == ["Disliked", "Plain"]


def test_a_game_suggested_while_playing_can_win_the_open_vote(conn, session):
    service.suggest(conn, session, ALICE, "Quake")
    session, slot = to_playing(conn, session)
    doom = service.suggest(conn, session, BOB, "Doom")
    service.cast_slot_vote(conn, slot.id, BOB, doom.id)
    assert service.resolve_slot(conn, slot).name == "Doom"
    with pytest.raises(UserError, match="already been suggested"):
        service.suggest(conn, session, ALICE, "doom")


def test_suggesting_in_planning_goes_into_the_pool(conn, session):
    session = service.close_suggestions(conn, session, 1, 20)
    service.suggest(conn, session, ALICE, "Quake")
    assert names(service.pool(conn, session)) == ["Quake"]


def test_nothing_can_be_suggested_after_the_end(conn, session):
    session = service.end_session(conn, session, NOW)
    with pytest.raises(UserError):
        service.suggest(conn, session, ALICE, "Quake")


def test_pool_holds_as_many_unplayed_games_as_a_vote_can_show(conn, session, monkeypatch):
    monkeypatch.setattr(service, "MAX_VOTE_OPTIONS", 2)
    for name in ("A", "B", "C"):
        service.suggest(conn, session, ALICE, name)
    session, slot = to_playing(conn, session)
    assert len(service.candidates(conn, session)) == 2
    with pytest.raises(UserError, match="pool is full"):
        service.suggest(conn, session, ALICE, "D")
    service.resolve_slot(conn, slot)  # one is played, so there's room for another
    service.suggest(conn, session, ALICE, "D")
    assert len(service.candidates(conn, session)) == 2


def test_turning_it_on_while_playing_brings_in_the_left_out_games(conn, session):
    session = service.set_open_mode(conn, session, False, 1)
    disliked, vetoed, _ = [service.suggest(conn, session, ALICE, n) for n in ("Disliked", "Vetoed", "Plain")]
    service.cast_vote(conn, disliked, BOB, "down", 2)
    service.cast_vote(conn, vetoed, BOB, "veto", 2)
    session, _ = to_playing(conn, session)
    assert names(service.candidates(conn, session)) == ["Plain"]
    session = service.set_open_mode(conn, session, True, 1)
    assert names(service.candidates(conn, session)) == ["Disliked", "Plain"]
    session = service.set_open_mode(conn, session, False, 1)
    assert names(service.candidates(conn, session)) == ["Disliked", "Plain"]
    with pytest.raises(UserError, match="suggestion phase"):
        service.suggest(conn, session, ALICE, "Doom")


def test_turning_it_on_again_keeps_removed_games_out(conn, session):
    service.suggest(conn, session, ALICE, "Quake")
    session = service.close_suggestions(conn, session, 1, 20)
    service.pool_remove(conn, session, "Quake")
    service.set_open_mode(conn, session, True, 1)  # already on
    assert service.pool(conn, session) == []


def test_admins_can_change_the_pool_while_playing(conn, session):
    for name in ("Quake", "Civ"):
        service.suggest(conn, session, ALICE, name)
    session, slot = to_playing(conn, session)
    quake = service.find_game(conn, session, "Quake")
    service.cast_slot_vote(conn, slot.id, BOB, quake.id)
    service.pool_remove(conn, session, "Quake")
    assert service.slot_vote_counts(conn, slot) == {}
    assert service.resolve_slot(conn, slot).name == "Civ"
    service.pool_add(conn, session, ALICE, "Quake", 20)
    assert names(service.candidates(conn, session)) == ["Quake"]
    with pytest.raises(UserError, match="already been picked"):
        service.pool_remove(conn, session, "Civ")


def test_suggester_can_change_and_remove_own_game_while_playing(conn, session):
    service.suggest(conn, session, ALICE, "Quake")
    session, _ = to_playing(conn, session)
    service.suggest(conn, session, BOB, "Dom")
    assert service.edit_game(conn, session, "Dom", BOB, False, new_name="Doom").name == "Doom"
    with pytest.raises(UserError, match="Only whoever suggested"):
        service.remove_game(conn, session, "Doom", ALICE, False)
    service.remove_game(conn, session, "Doom", BOB, False)
    assert names(service.candidates(conn, session)) == ["Quake"]


def test_a_veto_cannot_be_dodged_by_removing_or_renaming_the_game(conn, session):
    game = service.suggest(conn, session, ALICE, "Vetoed")
    service.suggest(conn, session, ALICE, "Quake")
    service.cast_vote(conn, game, BOB, "veto", 2)
    session, _ = to_playing(conn, session)
    with pytest.raises(UserError, match="only admins"):
        service.remove_game(conn, session, "Vetoed", ALICE, False)
    with pytest.raises(UserError, match="only admins"):
        service.edit_game(conn, session, "Vetoed", ALICE, False, new_name="Other")
    service.remove_game(conn, session, "Vetoed", ALICE, True)  # admins still can

import pytest

from lanbot import db, render, service, stores
from lanbot.config import Config
from lanbot.service import UserError

GUILD = 1
ALICE, BOB = 201, 202
NOW = 1_800_000_000
STEAM_AOE = "https://store.steampowered.com/app/813780/"


@pytest.fixture
def conn():
    return db.connect(":memory:")


@pytest.fixture
def session(conn):
    return service.create_session(conn, GUILD, 10, "Winter LAN", False, NOW)


# --- checking links ---------------------------------------------------------


@pytest.mark.parametrize("text", ["", "   ", None])
def test_empty_link_means_none(text):
    assert service.clean_link(text) is None


def test_link_is_kept_as_given():
    assert service.clean_link(f"  {STEAM_AOE} ") == STEAM_AOE


@pytest.mark.parametrize(
    "text",
    [
        "javascript:alert(1)",
        "file:///etc/passwd",
        "store.steampowered.com/app/1",
        "https://",
        "https://store.steampowered.com@evil.example/",
        "https://exa mple.com/",
        "https://example.com/<script>",
        "https://localhost/",
        "https://" + "a" * 300 + ".com/",
    ],
)
def test_bad_links_are_refused(text):
    with pytest.raises(UserError, match="https://"):
        service.clean_link(text)


# --- links on games -----------------------------------------------------------


def test_suggest_with_link(conn, session):
    game = service.suggest(conn, session, ALICE, "Age of Empires II", STEAM_AOE)
    assert game.link == STEAM_AOE


def test_bad_link_stops_the_suggestion(conn, session):
    with pytest.raises(UserError):
        service.suggest(conn, session, ALICE, "Quake", "ftp://example.com/quake")
    assert service.find_game(conn, session, "Quake") is None


def test_link_carries_over_to_the_next_lan(conn, session):
    service.suggest(conn, session, ALICE, "Age of Empires II", STEAM_AOE)
    service.end_session(conn, session, NOW)
    later = service.create_session(conn, GUILD, 10, "Summer LAN", False, NOW)
    assert service.suggest(conn, later, BOB, "age of empires ii").link == STEAM_AOE
    # A link given now wins over the earlier one.
    service.end_session(conn, later, NOW)
    third = service.create_session(conn, GUILD, 10, "Autumn LAN", False, NOW)
    gog = "https://www.gog.com/en/game/age_of_empires_ii"
    assert service.suggest(conn, third, BOB, "Age of Empires II", gog).link == gog


def test_link_does_not_carry_over_to_another_server(conn, session):
    service.suggest(conn, session, ALICE, "Age of Empires II", STEAM_AOE)
    other = service.create_session(conn, 2, 10, "Other", False, NOW)
    assert service.suggest(conn, other, ALICE, "Age of Empires II").link is None


def test_pool_add_sets_or_keeps_the_link(conn, session):
    service.suggest(conn, session, ALICE, "Quake", "https://example.com/quake")
    service.suggest(conn, session, ALICE, "Doom")
    session = service.close_suggestions(conn, session, 1, 0)  # empty pool
    assert service.pool_add(conn, session, BOB, "Quake", 20).link == "https://example.com/quake"
    assert service.pool_add(conn, session, BOB, "Doom", 20, "https://example.com/doom").link == (
        "https://example.com/doom"
    )
    assert service.pool_add(conn, session, BOB, "Unreal", 20, "https://example.com/u").link == (
        "https://example.com/u"
    )


def test_suggester_and_admins_can_change_the_link(conn, session):
    service.suggest(conn, session, ALICE, "Quake")
    assert service.edit_game(conn, session, "quake", ALICE, False, link=STEAM_AOE).link == STEAM_AOE
    with pytest.raises(UserError, match="Only whoever suggested"):
        service.edit_game(conn, session, "Quake", BOB, False, remove_link=True)
    assert service.edit_game(conn, session, "Quake", BOB, True, remove_link=True).link is None


def test_link_and_remove_link_together_is_refused(conn, session):
    service.suggest(conn, session, ALICE, "Quake")
    with pytest.raises(UserError, match="not both"):
        service.edit_game(conn, session, "Quake", ALICE, False, link=STEAM_AOE, remove_link=True)


def test_old_database_gets_the_link_column(tmp_path):
    path = tmp_path / "old.sqlite3"
    conn = db.connect(str(path))
    conn.execute("ALTER TABLE games DROP COLUMN link")
    conn.close()
    conn = db.connect(str(path))
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(games)")}
    assert "link" in columns


# --- showing links ------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "name"),
    [
        (STEAM_AOE, "Steam"),
        ("https://www.gog.com/en/game/quake", "GOG"),
        ("https://store.epicgames.com/p/x", "Epic Games"),
        ("https://someone.itch.io/game", "itch.io"),
        ("https://www.example.com/game", "example.com"),
        ("https://notsteampowered.com/", "notsteampowered.com"),
    ],
)
def test_store_name(url, name):
    assert render.store_name(url) == name


def test_named_links_and_escapes(conn, session):
    game = service.suggest(conn, session, ALICE, "Half_Life (1998)", "https://example.com/a_(b)")
    assert render.named(game) == r"[Half\_Life (1998)](https://example.com/a_%28b%29)"
    plain = service.suggest(conn, session, ALICE, "Doom")
    assert render.named(plain, bold=True) == "**Doom**"


def test_suggestion_card_shows_where_to_get_it(conn, session):
    game = service.suggest(conn, session, ALICE, "Age of Empires II", STEAM_AOE)
    embed, _ = render.suggestion(game, service.tally(conn, game.id), False, True)
    assert embed.url == STEAM_AOE
    assert f"Get it: [Steam]({STEAM_AOE})" in embed.description


# --- Steam and GOG answers ----------------------------------------------------


def test_parse_steam():
    data = {
        "items": [
            {"type": "app", "id": 813780, "name": "Age of Empires II: Definitive Edition"},
            {"type": "sub", "id": 1, "name": "Age of Empires Bundle"},
            {"type": "app", "id": 2, "name": "Something Else"},
            "junk",
        ]
    }
    assert stores.parse_steam(data, "age of empires") == [
        stores.StoreHit("Steam", "Age of Empires II: Definitive Edition", STEAM_AOE)
    ]


def test_parse_gog_keeps_only_matching_store_links():
    data = {
        "products": [
            {"title": "Quake", "storeLink": "https://www.gog.com/en/game/quake_the_offering"},
            {"title": "Ozymandias", "storeLink": "https://www.gog.com/en/game/ozymandias"},
            {"title": "Quake II", "storeLink": "https://evil.example/quake2"},
        ]
    }
    assert stores.parse_gog(data, "quake") == [
        stores.StoreHit("GOG", "Quake", "https://www.gog.com/en/game/quake_the_offering")
    ]


@pytest.mark.parametrize("data", [None, [], {"items": "x"}, {"products": None}, "oops"])
def test_odd_answers_give_no_hits(data):
    assert stores.parse_steam(data, "quake") == []
    assert stores.parse_gog(data, "quake") == []


def test_store_lookup_is_on_by_default_and_can_be_turned_off():
    assert Config.from_env({"DISCORD_TOKEN": "x"}).store_lookup is True
    assert Config.from_env({"DISCORD_TOKEN": "x", "STORE_LOOKUP": "false"}).store_lookup is False

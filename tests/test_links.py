import pytest

from lanbot import db, render, service, stores
from lanbot.config import Config
from lanbot.service import UserError

GUILD = 1
ALICE, BOB = 201, 202
NOW = 1_800_000_000
STEAM_AOE = "https://store.steampowered.com/app/813780/"
AOE_IMAGE = "https://shared.akamai.steamstatic.com/store_item_assets/steam/apps/813780/header.jpg"


def L(link):  # noqa: N802 - short helper: details with just a link
    return service.Details(link=link)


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
    game = service.suggest(conn, session, ALICE, "Age of Empires II", L(STEAM_AOE))
    assert game.link == STEAM_AOE


def test_bad_link_stops_the_suggestion(conn, session):
    with pytest.raises(UserError):
        service.suggest(conn, session, ALICE, "Quake", L("ftp://example.com/quake"))
    assert service.find_game(conn, session, "Quake") is None


def test_link_carries_over_to_the_next_lan(conn, session):
    service.suggest(conn, session, ALICE, "Age of Empires II", L(STEAM_AOE))
    service.end_session(conn, session, NOW)
    later = service.create_session(conn, GUILD, 10, "Summer LAN", False, NOW)
    assert service.suggest(conn, later, BOB, "age of empires ii").link == STEAM_AOE
    # A link given now wins over the earlier one.
    service.end_session(conn, later, NOW)
    third = service.create_session(conn, GUILD, 10, "Autumn LAN", False, NOW)
    gog = "https://www.gog.com/en/game/age_of_empires_ii"
    assert service.suggest(conn, third, BOB, "Age of Empires II", L(gog)).link == gog


def test_link_does_not_carry_over_to_another_server(conn, session):
    service.suggest(conn, session, ALICE, "Age of Empires II", L(STEAM_AOE))
    other = service.create_session(conn, 2, 10, "Other", False, NOW)
    assert service.suggest(conn, other, ALICE, "Age of Empires II").link is None


def test_pool_add_sets_or_keeps_the_link(conn, session):
    service.suggest(conn, session, ALICE, "Quake", L("https://example.com/quake"))
    service.suggest(conn, session, ALICE, "Doom")
    session = service.close_suggestions(conn, session, 1, 0)  # empty pool
    assert service.pool_add(conn, session, BOB, "Quake", 20).link == "https://example.com/quake"
    assert service.pool_add(conn, session, BOB, "Doom", 20, L("https://example.com/doom")).link == (
        "https://example.com/doom"
    )
    assert service.pool_add(conn, session, BOB, "Unreal", 20, L("https://example.com/u")).link == (
        "https://example.com/u"
    )


def test_suggester_and_admins_can_change_the_link(conn, session):
    service.suggest(conn, session, ALICE, "Quake")
    assert service.edit_game(conn, session, "quake", ALICE, False, details=L(STEAM_AOE)).link == STEAM_AOE
    with pytest.raises(UserError, match="Only whoever suggested"):
        service.edit_game(conn, session, "Quake", BOB, False, remove_link=True)
    assert service.edit_game(conn, session, "Quake", BOB, True, remove_link=True).link is None


def test_link_and_remove_link_together_is_refused(conn, session):
    service.suggest(conn, session, ALICE, "Quake")
    with pytest.raises(UserError, match="not both"):
        service.edit_game(conn, session, "Quake", ALICE, False, details=L(STEAM_AOE), remove_link=True)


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
    game = service.suggest(conn, session, ALICE, "Half_Life (1998)", L("https://example.com/a_(b)"))
    assert render.named(game) == r"[Half\_Life (1998)](https://example.com/a_%28b%29)"
    plain = service.suggest(conn, session, ALICE, "Doom")
    assert render.named(plain, bold=True) == "**Doom**"


def test_suggestion_card_shows_where_to_get_it(conn, session):
    game = service.suggest(conn, session, ALICE, "Age of Empires II", L(STEAM_AOE))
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


# --- picking a game from Steam or GOG -------------------------------------------


@pytest.mark.parametrize(
    ("term", "title", "expected"),
    [
        ("age of emp", "Age of Empires II: Definitive Edition", True),  # still typing
        ("age of empires", "Age of Empires II: Definitive Edition", True),
        ("empires age", "Age of Empires II: Definitive Edition", True),
        ("ag of empires", "Age of Empires II: Definitive Edition", False),  # only the last word may be partial
        ("quake", "Ozymandias: Bronze Age Empire Sim", False),
        ("", "Quake", False),
    ],
)
def test_matches(term, title, expected):
    assert stores.matches(term, title) is expected


def test_clean_title():
    assert stores.clean_title("  DOOM®  Eternal™ ") == "DOOM Eternal"
    long = stores.clean_title("A" * 200)
    assert len(long) == stores.MAX_TITLE and long.endswith("…")
    assert service.clean_name(long) == long  # always usable as a game name


@pytest.mark.parametrize(
    ("url", "app_id"),
    [
        ("https://store.steampowered.com/app/813780/", 813780),
        ("https://store.steampowered.com/app/813780/Age_of_Empires_II_Definitive_Edition/", 813780),
        ("https://store.steampowered.com/app/813780", 813780),
        ("https://store.steampowered.com.evil.example/app/1/", None),
        ("https://www.gog.com/en/game/quake", None),
    ],
)
def test_steam_app_id(url, app_id):
    assert stores.steam_app_id(url) == app_id


def test_parse_steam_details():
    data = {"813780": {"success": True, "data": {"name": "Age of Empires II: Definitive Edition™"}}}
    assert stores.parse_steam_details(data, 813780) == stores.StoreHit(
        "Steam", "Age of Empires II: Definitive Edition", STEAM_AOE
    )
    assert stores.parse_steam_details({"1": {"success": False}}, 1) is None
    assert stores.parse_steam_details(None, 1) is None


def test_resolve_uses_offered_hits_then_steam(monkeypatch):
    import asyncio

    search = stores.StoreSearch()
    gog = stores.StoreHit("GOG", "Quake", "https://www.gog.com/en/game/quake_the_offering")
    search._remember(gog)
    asked = []

    async def fake_get(url, params):
        asked.append(params)
        return {"813780": {"success": True, "data": {"name": "Age of Empires II: Definitive Edition"}}}

    monkeypatch.setattr(search, "_get", fake_get)

    async def run():
        assert await search.resolve(gog.url) == gog
        assert (await search.resolve(STEAM_AOE + "Age_of_Empires/")).url == STEAM_AOE
        assert await search.resolve("https://www.gog.com/en/game/unknown") is None
        assert await search.resolve("https://evil.example/") is None

    asyncio.run(run())
    assert asked == [{"appids": "813780", "filters": "basic,genres,categories", "l": "english"}]  # Steam, once


# --- genres, modes, players and images ----------------------------------------


def test_details_are_saved_and_carry_over(conn, session):
    details = service.Details(
        link=STEAM_AOE, genres="Strategy", modes="LAN, Online, Co-op", image_url=AOE_IMAGE, max_players=8
    )
    game = service.suggest(conn, session, ALICE, "Age of Empires II", details)
    assert game.details == details
    service.end_session(conn, session, NOW)
    later = service.create_session(conn, GUILD, 10, "Summer LAN", False, NOW)
    again = service.suggest(conn, later, BOB, "age of empires ii", service.Details(max_players=4))
    assert again.details == service.Details(STEAM_AOE, "Strategy", "LAN, Online, Co-op", AOE_IMAGE, 4)


@pytest.mark.parametrize(
    ("url", "kept"),
    [
        (AOE_IMAGE, True),
        ("https://cdn.akamai.steamstatic.com/steam/apps/1/header.jpg", True),
        ("https://images.gog-statics.com/abc.png", True),
        ("http://images.gog-statics.com/abc.png", False),
        ("https://evil.example/steamstatic.com.jpg", False),
        ("https://steamstatic.com.evil.example/a.jpg", False),
        ("https://images.gog-statics.com@evil.example/a.png", False),
        ("https://169.254.169.254/latest", False),
    ],
)
def test_images_only_from_store_image_servers(url, kept):
    assert (service.clean_image_url(url) == url) is kept


def test_players_must_be_sensible(conn, session):
    with pytest.raises(UserError, match="between 1 and"):
        service.suggest(conn, session, ALICE, "Quake", service.Details(max_players=0))
    with pytest.raises(UserError, match="between 1 and"):
        service.suggest(conn, session, ALICE, "Quake", service.Details(max_players=5000))


def test_edit_players_and_details(conn, session):
    service.suggest(conn, session, ALICE, "Quake", service.Details(genres="Shooter"))
    game = service.edit_game(conn, session, "Quake", ALICE, False, details=service.Details(max_players=16))
    assert (game.genres, game.max_players) == ("Shooter", 16)  # other details stay
    assert service.edit_game(conn, session, "Quake", ALICE, False, remove_players=True).max_players is None
    with pytest.raises(UserError, match="not both"):
        service.edit_game(conn, session, "Quake", ALICE, False, details=service.Details(max_players=2),
                          remove_players=True)


def test_store_text_is_tidied(conn, session):
    game = service.suggest(conn, session, ALICE, "Quake", service.Details(genres="  Shooter,\n  Action " + "x" * 200))
    assert "\n" not in game.genres and len(game.genres) <= service.MAX_INFO_LENGTH


@pytest.mark.parametrize(
    ("categories", "modes"),
    [
        (["Single-player", "Multi-player", "PvP", "Online PvP", "LAN PvP", "Co-op", "Online Co-op", "LAN Co-op"],
         "LAN, Online, Co-op, PvP"),
        (["Single-player", "Shared/Split Screen Co-op", "Shared/Split Screen"], "Split screen, Co-op"),
        (["Single-player", "Multi-player"], "Multiplayer"),
        (["Single-player", "Steam Achievements"], "Single-player"),
        ([], None),
    ],
)
def test_steam_modes(categories, modes):
    assert stores.steam_modes(categories) == modes


def test_parse_gog_with_details():
    data = {"products": [{
        "title": "Quake",
        "storeLink": "https://www.gog.com/en/game/quake_the_offering",
        "genres": [{"name": "Shooter"}, {"name": "FPP"}, {"name": "Horror"}, {"name": "Action"}],
        "features": [{"name": "Single-player"}, {"name": "Multi-player"}],
        "coverHorizontal": "https://images.gog-statics.com/" + "a" * 64 + ".png",
    }]}
    [hit] = stores.parse_gog(data, "quake")
    assert (hit.genres, hit.modes) == ("Shooter, FPP, Horror", "Multiplayer")
    assert hit.image_url == "https://images.gog-statics.com/" + "a" * 64 + "_product_tile_extended_432x243.jpg"


@pytest.mark.parametrize("url", [None, 5, "https://evil.example/" + "a" * 64 + ".png",
                                 "https://images.gog-statics.com/short.png"])
def test_gog_card_image_ignores_anything_else(url):
    assert stores.gog_card_image(url) is None


def test_parse_steam_details_with_genres_and_modes():
    data = {"1": {"success": True, "data": {
        "name": "Game", "header_image": AOE_IMAGE,
        "genres": [{"description": "Action"}, {"description": "Indie"}],
        "categories": [{"description": "Single-player"}, {"description": "LAN Co-op"}],
    }}}
    hit = stores.parse_steam_details(data, 1)
    assert (hit.genres, hit.modes, hit.image_url) == ("Action, Indie", "LAN, Co-op", AOE_IMAGE)


def test_details_line_and_brief(conn, session):
    game = service.suggest(conn, session, ALICE, "Quake", service.Details(
        genres="Shooter, Action", modes="LAN, Online", max_players=16))
    assert render.details_line(game) == "🏷️ Shooter, Action · 🔌 LAN, Online · 👥 up to 16"
    assert render.brief(game) == " · Shooter · LAN · 👥 16"
    plain = service.suggest(conn, session, ALICE, "Doom")
    assert render.details_line(plain) == "" and render.brief(plain) == ""
    assert render.now_playing(plain, None) is None


def test_suggestion_card_shows_image_and_details(conn, session):
    game = service.suggest(conn, session, ALICE, "Quake", service.Details(genres="Shooter", image_url=AOE_IMAGE))
    embed, _ = render.suggestion(game, service.tally(conn, game.id), False, True, image="attachment://q.jpg")
    assert embed.image.url == "attachment://q.jpg"
    assert "🏷️ Shooter" in embed.description


def test_old_database_gets_the_details_columns(tmp_path):
    path = tmp_path / "old.sqlite3"
    conn = db.connect(str(path))
    for column in ("genres", "modes", "image_url", "max_players"):
        conn.execute(f"ALTER TABLE games DROP COLUMN {column}")
    conn.close()
    conn = db.connect(str(path))
    columns = {row["name"] for row in conn.execute("PRAGMA table_info(games)")}
    assert {"genres", "modes", "image_url", "max_players"} <= columns


def test_resolve_gog_link_by_searching_the_name(monkeypatch):
    import asyncio

    search = stores.StoreSearch()
    gog = stores.StoreHit("GOG", "Quake", "https://www.gog.com/en/game/quake_the_offering", genres="Shooter")
    searched = []

    async def fake_search(term):
        searched.append(term)
        search._remember(gog)
        return [gog]

    monkeypatch.setattr(search, "search", fake_search)

    async def run():
        assert await search.resolve(gog.url) is None  # no name, nothing to search for
        assert await search.resolve(gog.url, "Quake") == gog
        assert await search.resolve(gog.url, "Quake") == gog  # remembered now
        assert await search.resolve("https://evil.example/quake", "Quake") is None

    asyncio.run(run())
    assert searched == ["Quake"]


@pytest.mark.parametrize("text", ["https://[abc", "https://[::1"])
def test_malformed_links_get_a_clear_error(text):
    with pytest.raises(UserError, match="https://"):
        service.clean_link(text)
    assert service.clean_image_url(text) is None
    assert render.store_name(text) in ("link", "")


def test_identical_searches_share_one_request_and_failures_are_remembered(monkeypatch):
    import asyncio

    search = stores.StoreSearch()
    calls = []

    async def failing_get(url, params):
        calls.append(url)
        await asyncio.sleep(0.01)
        return None  # store unreachable

    monkeypatch.setattr(search, "_get", failing_get)

    async def run():
        await asyncio.gather(*(search.search("quake") for _ in range(5)))
        await search.search("Quake")  # same term again, right after the failure

    asyncio.run(run())
    assert len(calls) == 2  # one Steam and one GOG request in total


def test_steam_details_are_cached_by_app_id(monkeypatch):
    import asyncio

    search = stores.StoreSearch()
    calls = []

    async def fake_get(url, params):
        calls.append(params["appids"])
        return {"813780": {"success": True, "data": {"name": "Age of Empires II"}}}

    monkeypatch.setattr(search, "_get", fake_get)

    async def run():
        for suffix in ("", "a1", "a2", "Age_of_Empires/"):
            assert (await search.resolve(STEAM_AOE + suffix)).title == "Age of Empires II"

    asyncio.run(run())
    assert calls == ["813780"]


def test_my_votes_embed_groups_and_links(conn, session):
    quake = service.suggest(conn, session, ALICE, "Quake")
    doom = service.suggest(conn, session, ALICE, "Doom")
    service.set_game_message(conn, quake.id, 11)
    service.set_game_message(conn, doom.id, 12)
    service.cast_vote(conn, service.get_game(conn, quake.id), BOB, "up", veto_limit=2)
    embed = render.my_votes(session, service.my_votes(conn, session, BOB, 2), 2)
    text = embed.description
    assert text.index("Not voted yet") < text.index("👍 Up")
    assert f"[Doom](https://discord.com/channels/{GUILD}/10/12)" in text
    assert "Vetoes left: **2** of 2" in text


def test_card_names_voters_but_not_vetoes(conn, session):
    quake = service.suggest(conn, session, ALICE, "Quake")
    for user, kind in ((BOB, "up"), (ALICE, "up"), (303, "down"), (404, "veto")):
        service.cast_vote(conn, service.get_game(conn, quake.id), user, kind, veto_limit=2)
    voters = service.voters(conn, quake.id)
    assert voters == {"up": [BOB, ALICE], "down": [303]}
    names = {BOB: "Bob", ALICE: "Alice"}
    embed, _ = render.suggestion(quake, service.tally(conn, quake.id), False, True, voters=voters, names=names)
    assert embed.description.startswith("Suggested by Alice")
    fields = [(f.name, f.value) for f in embed.fields]
    assert fields == [
        ("👍 Want (2)", "Bob\nAlice"),
        ("👎 Meh (1)", "<@303>"),  # no saved name: a mention
        ("⛔ Veto (1)", "anonymous"),  # vetoes stay anonymous
    ]
    assert all(f.inline for f in embed.fields)


def test_many_voters_get_one_line_per_vote(conn, session):
    quake = service.suggest(conn, session, ALICE, "Quake")
    for user in range(1000, 1011):  # 11 voters
        service.cast_vote(conn, service.get_game(conn, quake.id), user, "up", veto_limit=2)
    voters = service.voters(conn, quake.id)
    embed, _ = render.suggestion(quake, service.tally(conn, quake.id), False, True, voters=voters)
    assert embed.fields == []
    assert "👍 **11** · <@1000>, <@1001>" in embed.description
    assert "👎 **0**" in embed.description and "⛔ **0**" in embed.description


def test_card_without_votes_shows_empty_columns(conn, session):
    quake = service.suggest(conn, session, ALICE, "Quake")
    embed, _ = render.suggestion(quake, service.tally(conn, quake.id), False, True, voters={})
    assert [f.value for f in embed.fields] == ["-", "-", "-"]


def test_long_voter_lists_are_shortened():
    assert render.people(list(range(1, 26)), {}).endswith("<@20> +5 more")


def test_names_are_plain_text_not_markdown():
    assert render.who(1, {1: "**Bo**_b"}) == "\\*\\*Bo\\*\\*\\_b"
    assert render.people([1, 2], {1: "Ann Lee"}) == "Ann Lee, <@2>"


def test_names_cannot_pose_as_mentions():
    assert render.who(1, {1: "<@2>"}) == "\\<@2>"
    assert render.who(1, {1: "<t:0:R>"}) == "\\<t:0:R>"

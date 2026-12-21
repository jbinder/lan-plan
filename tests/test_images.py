import asyncio

from lanbot import images

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 100
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 100
WEBP = b"RIFF\x00\x00\x00\x00WEBP" + b"\x00" * 100
URL = "https://shared.akamai.steamstatic.com/store_item_assets/steam/apps/1/capsule_231x87.jpg"  # no larger versions


def test_kind_of():
    assert images.kind_of(JPEG) == ".jpg"
    assert images.kind_of(PNG) == ".png"
    assert images.kind_of(WEBP) == ".webp"
    assert images.kind_of(b"<html>not an image</html>") is None


def make_cache(tmp_path, monkeypatch, answer):
    cache = images.ImageCache(tmp_path / "images")
    asked = []

    async def fake_download(url):
        asked.append(url)
        return answer

    monkeypatch.setattr(cache, "_download", fake_download)
    return cache, asked


def test_fetch_saves_once_and_reuses(tmp_path, monkeypatch):
    cache, asked = make_cache(tmp_path, monkeypatch, JPEG)
    first = asyncio.run(cache.fetch(URL))
    second = asyncio.run(cache.fetch(URL))
    assert first == second == cache.cached(URL)
    assert first.read_bytes() == JPEG and first.suffix == ".jpg"
    assert first.parent == tmp_path / "images"
    assert asked == [URL]  # downloaded only once
    assert not list((tmp_path / "images").glob("*.tmp"))


def test_fetch_refuses_other_hosts_without_asking(tmp_path, monkeypatch):
    cache, asked = make_cache(tmp_path, monkeypatch, JPEG)
    assert asyncio.run(cache.fetch("https://evil.example/a.jpg")) is None
    assert asyncio.run(cache.fetch(None)) is None
    assert asked == []


def test_fetch_refuses_what_isnt_an_image(tmp_path, monkeypatch):
    cache, _ = make_cache(tmp_path, monkeypatch, b"<html>nope</html>")
    assert asyncio.run(cache.fetch(URL)) is None
    assert cache.cached(URL) is None


def test_failed_download_gives_none(tmp_path, monkeypatch):
    cache, _ = make_cache(tmp_path, monkeypatch, None)
    assert asyncio.run(cache.fetch(URL)) is None


STEAM_HEADER = "https://shared.akamai.steamstatic.com/store_item_assets/steam/apps/517710/header.jpg?t=1"
GOG_CARD = "https://images.gog-statics.com/" + "a" * 64 + "_product_tile_extended_432x243.jpg"


def test_larger_versions():
    base = "https://shared.akamai.steamstatic.com/store_item_assets/steam/apps/517710"
    assert images.larger_versions(STEAM_HEADER) == [f"{base}/header_2x.jpg", f"{base}/capsule_616x353.jpg"]
    assert images.larger_versions(GOG_CARD) == ["https://images.gog-statics.com/" + "a" * 64 + "_1600.jpg"]
    assert images.larger_versions("https://cdn.akamai.steamstatic.com/steam/apps/1/capsule_231x87.jpg") == []
    assert images.larger_versions("https://evil.example/apps/1/header.jpg") == []


def test_fetch_prefers_the_largest_version_that_exists(tmp_path, monkeypatch):
    cache = images.ImageCache(tmp_path / "images")
    asked = []
    available = {images.larger_versions(STEAM_HEADER)[1]: PNG, STEAM_HEADER: JPEG}

    async def fake_download(url):
        asked.append(url)
        return available.get(url)  # header_2x is missing for this game

    monkeypatch.setattr(cache, "_download", fake_download)
    path = asyncio.run(cache.fetch(STEAM_HEADER))
    assert path.read_bytes() == PNG and path == cache.cached(STEAM_HEADER)
    assert asked == images.larger_versions(STEAM_HEADER)  # stopped at the first one found


def test_failed_image_is_not_retried_right_away(tmp_path, monkeypatch):
    cache, asked = make_cache(tmp_path, monkeypatch, None)
    asyncio.run(cache.fetch(URL))
    asyncio.run(cache.fetch(URL))
    assert asked == [URL]

import asyncio

from lanbot import images

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 100
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 100
WEBP = b"RIFF\x00\x00\x00\x00WEBP" + b"\x00" * 100
URL = "https://shared.akamai.steamstatic.com/store_item_assets/steam/apps/1/header.jpg"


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

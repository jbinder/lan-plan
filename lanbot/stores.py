"""Looks up games on Steam and GOG, for the game and link autocomplete.

Only these two fixed addresses are ever contacted; what players type is sent
as a search term, never used as an address. Lookups are best effort: errors
and slow answers give no results instead of failing the command.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass

import aiohttp

log = logging.getLogger(__name__)

STEAM_SEARCH = "https://store.steampowered.com/api/storesearch/"
GOG_SEARCH = "https://catalog.gog.com/v1/catalog"
STEAM_DETAILS = "https://store.steampowered.com/api/appdetails"
STEAM_APP = "https://store.steampowered.com/app/{id}/"
STEAM_APP_URL = re.compile(r"https://store\.steampowered\.com/app/(\d{1,10})(?:/|$)")
GOG_PREFIX = "https://www.gog.com/"
# GOG's covers are large PNGs; the image server makes a card-sized JPEG from a suffix.
GOG_IMAGE = re.compile(r"(https://images\.gog-statics\.com/[0-9a-f]{64})\.(?:png|jpg|webp)")
GOG_CARD_SUFFIX = "_product_tile_extended_432x243.jpg"

PER_STORE = 5
# Discord gives autocomplete 3 seconds to answer; leave room for the rest.
TIMEOUT_SECONDS = 2.0
CACHE_SECONDS = 3600
CACHE_SIZE = 500
MAX_TITLE = 80


@dataclass(frozen=True)
class StoreHit:
    store: str
    title: str
    url: str
    genres: str | None = None
    modes: str | None = None
    image_url: str | None = None


MAX_GENRES = 3
MODE_ORDER = ("LAN", "Online", "Split screen", "Co-op", "PvP", "Multiplayer", "Single-player")


def _join(names: list[str], limit: int = MAX_GENRES) -> str | None:
    unique = list(dict.fromkeys(n.strip() for n in names if isinstance(n, str) and n.strip()))
    return ", ".join(unique[:limit]) or None


def steam_modes(categories: list[str]) -> str | None:
    """How a game can be played together, from Steam's store categories."""
    modes = set()
    for c in categories:
        if c.startswith("LAN "):
            modes.add("LAN")
        if c.startswith("Online ") or c == "MMO":
            modes.add("Online")
        if c.startswith("Shared/Split Screen"):
            modes.add("Split screen")
        if "Co-op" in c:
            modes.add("Co-op")
        if "PvP" in c:
            modes.add("PvP")
        if c == "Multi-player":
            modes.add("Multiplayer")
    if modes - {"Multiplayer"}:
        modes.discard("Multiplayer")  # the specific modes say more
    if not modes and "Single-player" in categories:
        modes.add("Single-player")
    return _join([m for m in MODE_ORDER if m in modes], limit=len(MODE_ORDER))


def gog_modes(features: list[str]) -> str | None:
    modes = set()
    for f in features:
        if f == "Multi-player":
            modes.add("Multiplayer")
        elif f == "Co-op":
            modes.add("Co-op")
        elif f == "Single-player":
            modes.add("Single-player")
    if len(modes) > 1:
        modes.discard("Single-player")
    return _join([m for m in MODE_ORDER if m in modes], limit=len(MODE_ORDER))


def gog_card_image(url: object) -> str | None:
    match = GOG_IMAGE.fullmatch(url) if isinstance(url, str) else None
    return match.group(1) + GOG_CARD_SUFFIX if match else None


def _names(items: object, key: str) -> list[str]:
    if not isinstance(items, list):
        return []
    return [i.get(key) for i in items if isinstance(i, dict) and isinstance(i.get(key), str)]


def _words(text: str) -> list[str]:
    return re.findall(r"[0-9a-z]+", text.casefold())


def matches(term: str, title: str) -> bool:
    """Every word typed appears in the title; the last one may still be half typed.

    GOG returns loosely related games otherwise.
    """
    words = _words(title)
    typed = _words(term)
    if not typed:
        return False
    *whole, last = typed
    return all(w in words for w in whole) and any(w.startswith(last) for w in words)


def clean_title(title: str) -> str:
    """Store titles without ™/®/©, in one line, short enough to be a game name."""
    title = " ".join(re.sub("[™®©]", "", title).split())
    return title if len(title) <= MAX_TITLE else title[: MAX_TITLE - 1].rstrip() + "…"


def _items(data: object, key: str) -> list[dict]:
    items = data.get(key) if isinstance(data, dict) else None
    return [i for i in items if isinstance(i, dict)] if isinstance(items, list) else []


def parse_steam(data: object, term: str) -> list[StoreHit]:
    hits = []
    for item in _items(data, "items"):
        app_id, title = item.get("id"), item.get("name")
        if item.get("type") == "app" and isinstance(app_id, int) and isinstance(title, str):
            if matches(term, title):
                hits.append(StoreHit("Steam", clean_title(title), STEAM_APP.format(id=app_id)))
    return hits[:PER_STORE]


def parse_gog(data: object, term: str) -> list[StoreHit]:
    hits = []
    for item in _items(data, "products"):
        title, url = item.get("title"), item.get("storeLink")
        if isinstance(title, str) and isinstance(url, str) and url.startswith(GOG_PREFIX):
            if matches(term, title):
                hits.append(
                    StoreHit(
                        "GOG",
                        clean_title(title),
                        url,
                        genres=_join(_names(item.get("genres"), "name")),
                        modes=gog_modes(_names(item.get("features"), "name")),
                        image_url=gog_card_image(item.get("coverHorizontal")),
                    )
                )
    return hits[:PER_STORE]


def steam_app_id(url: str) -> int | None:
    match = STEAM_APP_URL.match(url.strip())
    return int(match.group(1)) if match else None


def parse_steam_details(data: object, app_id: int) -> StoreHit | None:
    entry = data.get(str(app_id)) if isinstance(data, dict) else None
    info = entry.get("data") if isinstance(entry, dict) and entry.get("success") else None
    title = info.get("name") if isinstance(info, dict) else None
    if not isinstance(title, str) or not title.strip():
        return None
    image = info.get("header_image")
    return StoreHit(
        "Steam",
        clean_title(title),
        STEAM_APP.format(id=app_id),
        genres=_join(_names(info.get("genres"), "description")),
        modes=steam_modes(_names(info.get("categories"), "description")),
        image_url=image if isinstance(image, str) else None,
    )


class StoreSearch:
    """Searches Steam and GOG at once, with a small in-memory cache."""

    def __init__(self) -> None:
        self._http: aiohttp.ClientSession | None = None
        self._cache: dict[str, tuple[float, list[StoreHit]]] = {}
        # Hits offered recently, by link: a picked choice only carries the link.
        self._offered: dict[str, StoreHit] = {}
        self._detailed: dict[str, StoreHit] = {}

    async def close(self) -> None:
        if self._http is not None:
            await self._http.close()

    async def search(self, term: str) -> list[StoreHit]:
        term = " ".join(term.split())[:80]
        if len(term) < 2:
            return []
        key = term.casefold()
        cached = self._cache.get(key)
        if cached and time.monotonic() - cached[0] < CACHE_SECONDS:
            return cached[1]
        steam, gog = await asyncio.gather(
            self._get(STEAM_SEARCH, {"term": term, "cc": "us", "l": "english"}),
            self._get(GOG_SEARCH, {"query": f"like:{term}", "limit": "20", "productType": "in:game,pack"}),
        )
        hits = parse_steam(steam, term) + parse_gog(gog, term)
        for hit in hits:
            self._remember(hit)
        if steam is not None and gog is not None:  # don't cache a failed lookup
            if len(self._cache) >= CACHE_SIZE:
                self._cache.pop(next(iter(self._cache)))
            self._cache[key] = (time.monotonic(), hits)
        return hits

    async def resolve(self, url: str, name: str | None = None) -> StoreHit | None:
        """The game behind a store link, with genres, modes and image where known.

        Steam games are looked up by their app id. GOG has no lookup by link, so
        GOG games come from a recent search, or from searching for `name`.
        """
        url = url.strip()
        if url in self._detailed:
            return self._detailed[url]
        app_id = steam_app_id(url)
        if app_id is None:
            if url not in self._offered and name and url.startswith(GOG_PREFIX):
                await self.search(name)
            return self._offered.get(url)
        hit = parse_steam_details(
            await self._get(
                STEAM_DETAILS,
                {"appids": str(app_id), "filters": "basic,genres,categories", "l": "english"},
            ),
            app_id,
        )
        if hit is None:
            return self._offered.get(STEAM_APP.format(id=app_id))  # name only, if offered
        if len(self._detailed) >= CACHE_SIZE:
            self._detailed.pop(next(iter(self._detailed)))
        self._detailed[url] = hit
        return hit

    def _remember(self, hit: StoreHit) -> None:
        if hit.url not in self._offered and len(self._offered) >= CACHE_SIZE:
            self._offered.pop(next(iter(self._offered)))
        self._offered[hit.url] = hit

    async def _get(self, url: str, params: dict[str, str]) -> object | None:
        if self._http is None:
            self._http = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=TIMEOUT_SECONDS),
                headers={"User-Agent": "lanbot (self-hosted Discord bot)"},
            )
        try:
            async with self._http.get(url, params=params, allow_redirects=False) as response:
                if response.status != 200:
                    log.info("Store lookup at %s answered %s", url, response.status)
                    return None
                return await response.json(content_type=None)
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as exc:
            log.info("Store lookup at %s failed: %s", url, exc)
            return None

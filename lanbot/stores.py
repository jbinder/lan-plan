"""Looks up games on Steam and GOG, for the link autocomplete.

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
STEAM_APP = "https://store.steampowered.com/app/{id}/"
GOG_PREFIX = "https://www.gog.com/"

PER_STORE = 5
# Discord gives autocomplete 3 seconds to answer; leave room for the rest.
TIMEOUT_SECONDS = 2.0
CACHE_SECONDS = 3600
CACHE_SIZE = 500


@dataclass(frozen=True)
class StoreHit:
    store: str
    title: str
    url: str


def _words(text: str) -> list[str]:
    return re.findall(r"[0-9a-z]+", text.casefold())


def matches(term: str, title: str) -> bool:
    """Every word typed appears in the title. GOG returns loose matches otherwise."""
    words = set(_words(title))
    return all(w in words for w in _words(term))


def _items(data: object, key: str) -> list[dict]:
    items = data.get(key) if isinstance(data, dict) else None
    return [i for i in items if isinstance(i, dict)] if isinstance(items, list) else []


def parse_steam(data: object, term: str) -> list[StoreHit]:
    hits = []
    for item in _items(data, "items"):
        app_id, title = item.get("id"), item.get("name")
        if item.get("type") == "app" and isinstance(app_id, int) and isinstance(title, str):
            if matches(term, title):
                hits.append(StoreHit("Steam", title, STEAM_APP.format(id=app_id)))
    return hits[:PER_STORE]


def parse_gog(data: object, term: str) -> list[StoreHit]:
    hits = []
    for item in _items(data, "products"):
        title, url = item.get("title"), item.get("storeLink")
        if isinstance(title, str) and isinstance(url, str) and url.startswith(GOG_PREFIX):
            if matches(term, title):
                hits.append(StoreHit("GOG", title, url))
    return hits[:PER_STORE]


class StoreSearch:
    """Searches Steam and GOG at once, with a small in-memory cache."""

    def __init__(self) -> None:
        self._http: aiohttp.ClientSession | None = None
        self._cache: dict[str, tuple[float, list[StoreHit]]] = {}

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
        if steam is not None and gog is not None:  # don't cache a failed lookup
            if len(self._cache) >= CACHE_SIZE:
                self._cache.pop(next(iter(self._cache)))
            self._cache[key] = (time.monotonic(), hits)
        return hits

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

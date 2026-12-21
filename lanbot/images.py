"""Keeps copies of game images in the data folder, so cards don't depend on store links.

Only images from the stores' image servers are fetched (see service.IMAGE_HOSTS),
without following redirects, up to MAX_BYTES, and only real JPEG, PNG or WebP files.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import re
import time
from pathlib import Path
from urllib.parse import urlsplit

import aiohttp

from .service import clean_image_url

log = logging.getLogger(__name__)

MAX_BYTES = 2 * 1024 * 1024
TIMEOUT_SECONDS = 4.0  # per download
FETCH_SECONDS = 8.0  # for one image, all versions tried included
FAILED_PAUSE_SECONDS = 600  # don't retry an image that just failed
SUFFIXES = (".jpg", ".png", ".webp")


def kind_of(data: bytes) -> str | None:
    """The file type from the first bytes, whatever the server claims."""
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    return None


STEAM_HEADER = re.compile(r"(https://[a-z0-9.-]+\.steamstatic\.com/[^?#]*)/header\.jpg")
GOG_CARD = re.compile(r"(https://images\.gog-statics\.com/[0-9a-f]{64})_product_tile_extended_432x243\.jpg")


def larger_versions(url: str) -> list[str]:
    """Bigger versions of a store image that still show the game's title, best first.

    Clicking an image in Discord opens it at its own size, so a bigger file gives
    a big picture on click. Not every game has every version; missing ones are skipped.
    """
    steam = STEAM_HEADER.match(url)
    if steam and urlsplit(url).path.endswith("/header.jpg"):
        return [f"{steam.group(1)}/header_2x.jpg", f"{steam.group(1)}/capsule_616x353.jpg"]
    gog = GOG_CARD.fullmatch(url)
    if gog:
        return [f"{gog.group(1)}_1600.jpg"]
    return []


def file_stem(url: str) -> str:
    return hashlib.sha256(url.encode()).hexdigest()[:24]


class ImageCache:
    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self._http: aiohttp.ClientSession | None = None
        self._failed: dict[str, float] = {}  # url -> time to try again

    async def close(self) -> None:
        if self._http is not None:
            await self._http.close()

    def cached(self, url: str | None) -> Path | None:
        if not url:
            return None
        stem = file_stem(url)
        for suffix in SUFFIXES:
            path = self.directory / f"{stem}{suffix}"
            if path.is_file():
                return path
        return None

    async def fetch(self, url: str | None) -> Path | None:
        """The image on disk, downloading it first if needed. None if that isn't possible.

        The largest available version is saved, under the name of `url`.
        """
        url = clean_image_url(url)
        if url is None:
            return None
        path = self.cached(url)
        if path is not None:
            return path
        if time.monotonic() < self._failed.get(url, 0):
            return None
        try:
            data, suffix = await asyncio.wait_for(self._best_version(url), FETCH_SECONDS)
        except TimeoutError:
            data, suffix = None, None
        if suffix is None:
            if len(self._failed) > 1000:
                self._failed.clear()
            self._failed[url] = time.monotonic() + FAILED_PAUSE_SECONDS
            return None
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self.directory / f"{file_stem(url)}{suffix}"
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, path)  # never leave half-written images behind
        return path

    async def _best_version(self, url: str) -> tuple[bytes | None, str | None]:
        for candidate in [*larger_versions(url), url]:
            data = await self._download(candidate)
            suffix = kind_of(data) if data else None
            if suffix is not None:
                return data, suffix
        return None, None

    async def _download(self, url: str) -> bytes | None:
        if self._http is None:
            self._http = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=TIMEOUT_SECONDS),
                headers={"User-Agent": "lanbot (self-hosted Discord bot)"},
            )
        try:
            async with self._http.get(url, allow_redirects=False) as response:
                if response.status != 200:
                    log.info("Image %s answered %s", url, response.status)
                    return None
                chunks, size = [], 0
                async for chunk in response.content.iter_chunked(64 * 1024):
                    size += len(chunk)
                    if size > MAX_BYTES:
                        log.info("Image %s is larger than %d bytes", url, MAX_BYTES)
                        return None
                    chunks.append(chunk)
                return b"".join(chunks)
        except (aiohttp.ClientError, TimeoutError) as exc:
            log.info("Image %s failed: %s", url, exc)
            return None

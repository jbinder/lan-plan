"""Keeps copies of game images in the data folder, so cards don't depend on store links.

Only images from the stores' image servers are fetched (see service.IMAGE_HOSTS),
without following redirects, up to MAX_BYTES, and only real JPEG, PNG or WebP files.
"""

from __future__ import annotations

import hashlib
import logging
import os
from pathlib import Path

import aiohttp

from .service import clean_image_url

log = logging.getLogger(__name__)

MAX_BYTES = 2 * 1024 * 1024
TIMEOUT_SECONDS = 5.0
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


def file_stem(url: str) -> str:
    return hashlib.sha256(url.encode()).hexdigest()[:24]


class ImageCache:
    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self._http: aiohttp.ClientSession | None = None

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
        """The image on disk, downloading it first if needed. None if that isn't possible."""
        url = clean_image_url(url)
        if url is None:
            return None
        path = self.cached(url)
        if path is not None:
            return path
        data = await self._download(url)
        suffix = kind_of(data) if data else None
        if suffix is None:
            return None
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self.directory / f"{file_stem(url)}{suffix}"
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, path)  # never leave half-written images behind
        return path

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

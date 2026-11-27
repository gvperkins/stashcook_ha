"""Meal photos from a recipe's source page, cached on disk.

For meals without a Stashcook photo, the integration looks at the recipe's source page
("Inspired by https://..."), takes its main photo (og:image, twitter:image or the
schema.org Recipe image) and saves a copy under /config/www/stashcook/, served as
/local/stashcook/<hash>.<ext>. Each page is fetched once; failures are retried weekly.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import time
from typing import Any
from urllib.parse import urljoin, urlparse

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.storage import Store

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
)
MAX_PAGE = 3 * 1024 * 1024
MAX_IMAGE = 8 * 1024 * 1024
RETRY_FAILED = 7 * 24 * 3600
EXT = {"image/jpeg": "jpg", "image/jpg": "jpg", "image/png": "png", "image/webp": "webp", "image/avif": "avif"}

_META_RE = re.compile(r"<meta\b[^>]*>", re.I)
_ATTR_RE = re.compile(r'([a-zA-Z:_-]+)\s*=\s*(?:"([^"]*)"|\'([^\']*)\')')
_LDJSON_RE = re.compile(r'<script[^>]+application/ld\+json[^>]*>(.*?)</script>', re.I | re.S)


async def _read_limited(resp: Any, limit: int) -> bytes:
    """Read the whole body, up to `limit` bytes. (StreamReader.read(n) stops after one chunk.)"""
    buf = bytearray()
    async for chunk in resp.content.iter_chunked(64 * 1024):
        buf.extend(chunk)
        if len(buf) >= limit:
            break
    return bytes(buf[:limit])


def find_image_url(html: str, page_url: str) -> str | None:
    """The page's main photo: og:image, twitter:image, then the schema.org Recipe image."""
    metas: dict[str, str] = {}
    for tag in _META_RE.findall(html):
        attrs = {m.group(1).lower(): (m.group(2) if m.group(2) is not None else m.group(3)) for m in _ATTR_RE.finditer(tag)}
        key = (attrs.get("property") or attrs.get("name") or "").lower()
        if key and attrs.get("content") and key not in metas:
            metas[key] = attrs["content"].strip()
    for key in ("og:image:secure_url", "og:image", "og:image:url", "twitter:image", "twitter:image:src"):
        if metas.get(key):
            return urljoin(page_url, metas[key])

    for block in _LDJSON_RE.findall(html):
        try:
            data = json.loads(block.strip())
        except ValueError:
            continue
        image = _ld_image(data)
        if image:
            return urljoin(page_url, image)
    return None


def _ld_image(data: Any) -> str | None:
    if isinstance(data, list):
        for item in data:
            if found := _ld_image(item):
                return found
        return None
    if not isinstance(data, dict):
        return None
    if "@graph" in data:
        return _ld_image(data["@graph"])
    types = data.get("@type")
    types = types if isinstance(types, list) else [types]
    if "Recipe" in types:
        image = data.get("image")
        if isinstance(image, list):
            image = image[0] if image else None
        if isinstance(image, dict):
            image = image.get("url")
        return image if isinstance(image, str) else None
    return None


class SourceImages:
    """Downloads and remembers one photo per source page."""

    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass
        self._store: Store[dict[str, Any]] = Store(hass, 1, f"{DOMAIN}.source_images")
        self._data: dict[str, Any] | None = None
        self._folder = hass.config.path("www", "stashcook")

    async def _load(self) -> dict[str, Any]:
        if self._data is None:
            data = await self._store.async_load() or {}
            # Retry failures once after each restart (and drop files saved by 0.3.0,
            # which could be cut short); after that, failures are retried weekly.
            self._data = {
                url: entry for url, entry in data.items()
                if entry.get("file") and entry.get("v", 0) >= 2
            }
        return self._data

    async def image_for(self, page_url: str | None) -> dict[str, str] | None:
        """{"url": "/local/stashcook/x.jpg", "credit": "tesco.com"} or None."""
        if not page_url or not page_url.startswith(("http://", "https://")):
            return None
        data = await self._load()
        entry = data.get(page_url)
        if entry and entry.get("file") and os.path.exists(os.path.join(self._folder, entry["file"])):
            return {"url": f"/local/stashcook/{entry['file']}?v={int(entry.get('ts', 0))}", "credit": entry.get("credit", "")}
        if entry and not entry.get("file") and time.time() - entry.get("ts", 0) < RETRY_FAILED:
            return None

        result = await self._download(page_url)
        data[page_url] = {"ts": time.time(), **(result or {})}
        self._store.async_delay_save(lambda: data, 5)
        if not result:
            return None
        return {"url": f"/local/stashcook/{result['file']}?v={int(data[page_url]['ts'])}", "credit": result["credit"]}

    async def _download(self, page_url: str) -> dict[str, str] | None:
        session = async_get_clientsession(self.hass)
        headers = {"User-Agent": UA, "Accept": "text/html,application/xhtml+xml"}
        try:
            async with session.get(page_url, headers=headers, timeout=20, allow_redirects=True) as resp:
                if resp.status != 200:
                    _LOGGER.debug("Source page %s returned %s", page_url, resp.status)
                    return None
                html = (await _read_limited(resp, MAX_PAGE)).decode(resp.charset or "utf-8", "replace")
            image_url = find_image_url(html, page_url)
            if not image_url:
                _LOGGER.debug("No photo found on %s", page_url)
                return None
            async with session.get(image_url, headers={"User-Agent": UA, "Referer": page_url}, timeout=30) as resp:
                ctype = (resp.content_type or "").lower()
                if resp.status != 200 or ctype not in EXT:
                    _LOGGER.debug("Photo %s returned %s %s", image_url, resp.status, ctype)
                    return None
                body = await _read_limited(resp, MAX_IMAGE + 1)
            if len(body) > MAX_IMAGE or len(body) < 1024:
                return None
        except Exception as err:  # noqa: BLE001 - a missing photo is never fatal
            _LOGGER.debug("Could not fetch a photo for %s: %s", page_url, err)
            return None

        name = f"{hashlib.sha1(page_url.encode()).hexdigest()[:16]}.{EXT[ctype]}"
        await self.hass.async_add_executor_job(self._write, name, body)
        host = urlparse(page_url).hostname or ""
        return {"file": name, "credit": host.removeprefix("www."), "image": image_url, "v": 2}

    def _write(self, name: str, body: bytes) -> None:
        os.makedirs(self._folder, exist_ok=True)
        tmp = os.path.join(self._folder, f".{name}.tmp")
        with open(tmp, "wb") as fh:
            fh.write(body)
        os.replace(tmp, os.path.join(self._folder, name))

"""Search real, legitimately-licensed images from free sources.

Sources (no invention): Wikimedia Commons (no key required), Unsplash
(``UNSPLASH_ACCESS_KEY``), Pexels (``PEXELS_API_KEY``). Every result includes
attribution + license info for compliance. Returns an honest empty list on
failure; never fabricates a URL.
"""
from __future__ import annotations

import logging
from typing import Any

import httpx

from app.config import Settings

logger = logging.getLogger(__name__)

COMMONS_API = "https://commons.wikimedia.org/w/api.php"
UNSPLASH_API = "https://api.unsplash.com/search/photos"
PEXELS_API = "https://api.pexels.com/v1/search"
USER_AGENT = "CLASRUM/1.0 (educational; contact: admin@avelut.xyz)"

IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg", ".tif", ".tiff")


async def search_images(query: str, settings: Settings, *, limit: int = 8) -> list[dict[str, Any]]:
    query = query.strip()
    if not query:
        return []
    results: list[dict[str, Any]] = []
    # Wikimedia Commons first (no key, broadly licensed, education-friendly).
    results.extend(await _commons(query, limit))
    if len(results) < limit and getattr(settings, "unsplash_access_key", ""):
        results.extend(await _unsplash(query, settings.unsplash_access_key, limit - len(results)))
    if len(results) < limit and getattr(settings, "pexels_api_key", ""):
        results.extend(await _pexels(query, settings.pexels_api_key, limit - len(results)))
    # de-dup by url
    seen: set[str] = set()
    unique = [r for r in results if not (r["url"] in seen or seen.add(r["url"]))]
    return unique[:limit]


async def _commons(query: str, limit: int) -> list[dict[str, Any]]:
    try:
        async with httpx.AsyncClient(timeout=20.0, headers={"User-Agent": USER_AGENT}) as client:
            resp = await client.get(COMMONS_API, params={
                "action": "query", "format": "json", "generator": "search",
                "gsrsearch": query, "gsrnamespace": "6", "gsrlimit": str(limit),
                "prop": "imageinfo", "iiprop": "url|extmetadata|mime", "iiurlwidth": "800",
            })
            resp.raise_for_status()
            data = resp.json()
    except (httpx.HTTPError, ValueError):
        logger.debug("commons image search failed", exc_info=True)
        return []
    pages = ((data.get("query") or {}).get("pages") or {})
    out: list[dict[str, Any]] = []
    for page in pages.values():
        infos = page.get("imageinfo") or []
        if not infos:
            continue
        info = infos[0]
        url = info.get("url") or ""
        if not url.lower().endswith(IMAGE_EXTS):
            continue
        meta = info.get("extmetadata") or {}
        out.append({
            "url": url,
            "thumb": info.get("thumburl") or url,
            "title": (page.get("title") or "").replace("File:", ""),
            "source": "Wikimedia Commons",
            "license": _meta(meta, "LicenseShortName") or "see source",
            "attribution": _meta(meta, "Artist") or _meta(meta, "Credit") or "Wikimedia Commons",
            "description_url": info.get("descriptionurl"),
        })
    return out


async def _unsplash(query: str, key: str, limit: int) -> list[dict[str, Any]]:
    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.get(UNSPLASH_API, params={"query": query, "per_page": str(max(1, limit))},
                                    headers={"Authorization": f"Client-ID {key}", "Accept-Version": "v1"})
            resp.raise_for_status()
            data = resp.json()
    except (httpx.HTTPError, ValueError):
        return []
    out = []
    for r in data.get("results") or []:
        urls = r.get("urls") or {}
        user = r.get("user") or {}
        out.append({
            "url": urls.get("regular") or urls.get("small") or "",
            "thumb": urls.get("thumb") or urls.get("small") or "",
            "title": r.get("alt_description") or r.get("description") or query,
            "source": "Unsplash",
            "license": "Unsplash License",
            "attribution": user.get("name") or "Unsplash",
            "description_url": (r.get("links") or {}).get("html"),
        })
    return [o for o in out if o["url"]]


async def _pexels(query: str, key: str, limit: int) -> list[dict[str, Any]]:
    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.get(PEXELS_API, params={"query": query, "per_page": str(max(1, limit))},
                                    headers={"Authorization": key})
            resp.raise_for_status()
            data = resp.json()
    except (httpx.HTTPError, ValueError):
        return []
    out = []
    for r in data.get("photos") or []:
        src = r.get("src") or {}
        out.append({
            "url": src.get("large") or src.get("medium") or src.get("original") or "",
            "thumb": src.get("small") or src.get("tiny") or "",
            "title": r.get("alt") or query,
            "source": "Pexels",
            "license": "Pexels License",
            "attribution": r.get("photographer") or "Pexels",
            "description_url": r.get("url"),
        })
    return [o for o in out if o["url"]]


def _meta(meta: dict[str, Any], key: str) -> str | None:
    raw = (meta.get(key) or {}).get("value")
    if not isinstance(raw, str):
        return None
    # strip HTML tags from attribution
    import re
    return re.sub(r"<[^>]+>", "", raw).strip() or None

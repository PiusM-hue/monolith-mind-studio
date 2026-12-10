"""B-ROLL — Dual Free HD Stock Fetcher (Pixabay + Pexels — $0/mo, zero vendor lock-in)."""

from __future__ import annotations

import hashlib
import json
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any


def fetch_stock_broll_clip(
    *,
    query: str,
    cache_dir: Path,
    pixabay_api_key: str = "",
    pexels_api_key: str = "",
    timeout: int = 20,
) -> Path | None:
    """Fetch & cache an HD royalty-free MP4 from Pixabay (primary) or Pexels (fallback)."""
    if not query.strip():
        return None
    if pixabay_api_key:
        hit = fetch_pixabay_clip(api_key=pixabay_api_key, query=query, cache_dir=cache_dir, timeout=timeout)
        if hit is not None:
            return hit
    if pexels_api_key:
        return fetch_pexels_vertical_clip(api_key=pexels_api_key, query=query, cache_dir=cache_dir, timeout=timeout)
    return None


def fetch_pixabay_clip(
    *,
    api_key: str,
    query: str,
    cache_dir: Path,
    timeout: int = 20,
) -> Path | None:
    """Download & cache one HD royalty-free MP4 from Pixabay Video API (100 req/min free)."""
    if not api_key or not query.strip():
        return None

    cache_dir.mkdir(parents=True, exist_ok=True)
    slug = hashlib.sha1(f"px:{query.strip().lower()}".encode("utf-8")).hexdigest()[:12]
    cached_mp4 = cache_dir / f"broll_{slug}.mp4"
    if cached_mp4.is_file() and cached_mp4.stat().st_size > 100_000:
        return cached_mp4

    params = urllib.parse.urlencode(
        {
            "key": api_key,
            "q": query.strip()[:95],
            "per_page": 6,
            "safesearch": "true",
        }
    )
    url = f"https://pixabay.com/api/videos/?{params}"
    req = urllib.request.Request(url, headers={"User-Agent": "AugustHouseStudio/2.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None

    best_link = _pick_best_pixabay_mp4(data.get("hits") or [])
    if not best_link:
        return None

    try:
        dl_req = urllib.request.Request(best_link, headers={"User-Agent": "AugustHouseStudio/2.0"})
        with urllib.request.urlopen(dl_req, timeout=45) as resp:
            cached_mp4.write_bytes(resp.read())
        return cached_mp4 if cached_mp4.stat().st_size > 100_000 else None
    except Exception:
        return None


def _pick_best_pixabay_mp4(hits: list[dict[str, Any]]) -> str | None:
    """Prefer medium/large HD MP4 (portrait preferred if present, else clean HD for 9:16 crop)."""
    portrait: list[str] = []
    hd_any: list[str] = []
    for hit in hits:
        vids = hit.get("videos") or {}
        for tier in ("medium", "large", "small"):
            info = vids.get(tier) or {}
            link = str(info.get("url") or "").strip()
            if not link:
                continue
            w = int(info.get("width") or 0)
            h = int(info.get("height") or 0)
            if h > w and h >= 720:
                portrait.append(link)
                break
            if w >= 960 or h >= 720:
                hd_any.append(link)
                break
    if portrait:
        return portrait[0]
    return hd_any[0] if hd_any else None


def fetch_pexels_vertical_clip(
    *,
    api_key: str,
    query: str,
    cache_dir: Path,
    timeout: int = 20,
) -> Path | None:
    """Download & cache one crisp portrait HD MP4 from Pexels for a 2.5s B-roll cutaway."""
    if not api_key or not query.strip():
        return None

    cache_dir.mkdir(parents=True, exist_ok=True)
    slug = hashlib.sha1(f"pe:{query.strip().lower()}".encode("utf-8")).hexdigest()[:12]
    cached_mp4 = cache_dir / f"broll_{slug}.mp4"
    if cached_mp4.is_file() and cached_mp4.stat().st_size > 100_000:
        return cached_mp4

    params = urllib.parse.urlencode(
        {
            "query": query.strip(),
            "orientation": "portrait",
            "size": "medium",
            "per_page": 6,
        }
    )
    url = f"https://api.pexels.com/videos/search?{params}"
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": api_key,
            "User-Agent": "AugustHouseStudio/2.0",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None

    best_link = _pick_best_portrait_mp4(data.get("videos") or [])
    if not best_link:
        return None

    try:
        dl_req = urllib.request.Request(best_link, headers={"User-Agent": "AugustHouseStudio/2.0"})
        with urllib.request.urlopen(dl_req, timeout=45) as resp:
            cached_mp4.write_bytes(resp.read())
        return cached_mp4 if cached_mp4.stat().st_size > 100_000 else None
    except Exception:
        return None


def _pick_best_portrait_mp4(videos: list[dict[str, Any]]) -> str | None:
    """Choose the sharpest portrait H.264 MP4 (ideally 720-1080px wide, height > width)."""
    candidates: list[tuple[int, str]] = []
    for vid in videos:
        for f in vid.get("video_files") or []:
            if f.get("file_type") != "video/mp4" or not f.get("link"):
                continue
            w = int(f.get("width") or 0)
            h = int(f.get("height") or 0)
            if h > w and 540 <= w <= 1440:
                score = abs(1080 - w)
                candidates.append((score, str(f["link"])))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0])
    return candidates[0][1]

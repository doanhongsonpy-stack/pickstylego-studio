"""Fetch 3 distinct Full HD royalty-free B-roll clips from Pexels/Pixabay Video APIs for vertical Reels."""

from __future__ import annotations

import os
from pathlib import Path
from typing import List

import requests

from config import TMP_DIR

CATEGORY_FALLBACK_QUERIES = {
    "fashion": ["editorial fashion street style", "luxury tailoring coat paris", "woman walking city chic"],
    "beauty": ["luxury skincare beauty studio", "minimalist makeup portrait", "perfume bottle editorial"],
    "runway": ["fashion runway model catwalk", "haute couture atelier dress", "fashion week backstage"],
    "culture": ["modern art museum gallery", "cinema fashion editorial", "paris architecture afternoon"],
    "shopping": ["luxury leather handbag closeup", "boutique wardrobe rack", "minimalist fashion accessories"],
    "style": ["minimalist chic outfit lookbook", "monochrome knitwear street style", "sunglasses trench coat"],
}


def _search_pexels_videos(query: str, count: int = 3) -> List[str]:
    api_key = os.environ.get("PEXELS_API_KEY", "").strip()
    if not api_key:
        return []
    try:
        resp = requests.get(
            "https://api.pexels.com/videos/search",
            params={"query": query, "orientation": "portrait", "per_page": count * 3},
            headers={"Authorization": api_key},
            timeout=20,
        )
        resp.raise_for_status()
        urls: List[str] = []
        seen: set[str] = set()
        for vid in resp.json().get("videos", []):
            files = sorted(
                vid.get("video_files", []),
                key=lambda f: abs((f.get("height") or 0) - 1920),
            )
            mp4 = next((f.get("link") for f in files if f.get("file_type") == "video/mp4"), None)
            if mp4 and mp4 not in seen:
                seen.add(mp4)
                urls.append(mp4)
            if len(urls) >= count:
                break
        return urls
    except Exception:
        return []


def _search_pixabay_videos(query: str, count: int = 3) -> List[str]:
    api_key = os.environ.get("PIXABAY_API_KEY", "").strip()
    if not api_key:
        return []
    try:
        resp = requests.get(
            "https://pixabay.com/api/videos/",
            params={"key": api_key, "q": query, "safesearch": "true", "per_page": max(count * 3, 10)},
            timeout=20,
        )
        resp.raise_for_status()
        urls: List[str] = []
        seen: set[str] = set()
        for hit in resp.json().get("hits", []):
            vids = hit.get("videos", {})
            # Prefer Full HD (large) first to avoid blurry upscaling on 1080x1920 Reels
            mp4 = next(
                (
                    (vids.get(sz) or {}).get("url")
                    for sz in ("large", "medium", "small")
                    if (vids.get(sz) or {}).get("url")
                ),
                None,
            )
            if mp4 and mp4 not in seen:
                seen.add(mp4)
                urls.append(mp4)
            if len(urls) >= count:
                break
        return urls
    except Exception:
        return []


def _gather_unique_urls(query: str, target_count: int, category: str) -> List[str]:
    queries = [query] + CATEGORY_FALLBACK_QUERIES.get(category, CATEGORY_FALLBACK_QUERIES["fashion"])
    urls: List[str] = []
    seen: set[str] = set()

    for q in queries:
        if len(urls) >= target_count:
            break
        need = target_count - len(urls)
        for u in _search_pexels_videos(q, need) + _search_pixabay_videos(q, need):
            if u not in seen:
                seen.add(u)
                urls.append(u)
                if len(urls) >= target_count:
                    break
    return urls[:target_count]


def download_broll_clips(
    query: str, job_id: str, target_count: int = 3, category: str = "fashion"
) -> List[Path]:
    """Download distinct Full HD B-roll clips into tmp/broll/<job_id>/."""
    out_dir = TMP_DIR / "broll" / job_id
    out_dir.mkdir(parents=True, exist_ok=True)

    urls = _gather_unique_urls(query, target_count, category)
    saved: List[Path] = []
    for idx, url in enumerate(urls[:target_count]):
        dest = out_dir / f"clip_{idx + 1}.mp4"
        try:
            r = requests.get(url, timeout=60, stream=True)
            r.raise_for_status()
            with dest.open("wb") as fh:
                for chunk in r.iter_content(chunk_size=65536):
                    if chunk:
                        fh.write(chunk)
            saved.append(dest)
        except Exception as exc:
            print(f"[fetch_broll] Failed clip {idx + 1}: {exc}")

    return saved

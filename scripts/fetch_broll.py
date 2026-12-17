"""Fetch 3 distinct Full HD royalty-free B-roll clips from Pexels/Pixabay Video APIs for vertical Reels."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import List

import requests

from config import TMP_DIR

OFF_NICHE_BLOCKLIST = {
    "dog", "dogs", "cat", "cats", "pet", "pets", "puppy", "puppies",
    "kitten", "kittens", "animal", "animals", "bird", "birds", "fish",
    "horse", "horses", "cow", "cows", "vet", "veterinary",
    "cleaning", "kitchen", "cooking", "food", "recipe",
    "car", "cars", "truck", "trucks", "traffic", "construction",
    "gaming", "football", "soccer", "basketball",
    "baby", "toddler", "hospital", "medical", "dentist",
    "office", "laptop", "coding", "crypto", "farming", "tractor",
}

CATEGORY_ANCHOR_KEYWORDS = {
    "beauty": "skincare",
    "runway": "runway fashion",
    "shopping": "luxury fashion",
    "style": "fashion style",
    "culture": "art fashion",
    "fashion": "fashion",
}

FASHION_ANCHOR_WORDS = {
    "fashion", "style", "beauty", "skincare", "makeup", "perfume",
    "runway", "couture", "model", "outfit", "dress", "bag", "handbag",
    "jewelry", "editorial", "luxury", "art", "museum", "gallery", "chic",
}


def _is_on_niche_hit(text_blob: str) -> bool:
    """Return False if any word token matches OFF_NICHE_BLOCKLIST (word-level avoids blocking 'catwalk')."""
    tokens = set(re.findall(r"[a-z]+", (text_blob or "").lower()))
    return not bool(tokens & OFF_NICHE_BLOCKLIST)


def _sanitize_query(query: str, category: str) -> str:
    """Strip off-niche words from B-roll query and ensure a category anchor keyword is present."""
    raw_tokens = re.findall(r"[a-zA-Z0-9-]+", (query or "").strip())
    kept = [t for t in raw_tokens if t.lower() not in OFF_NICHE_BLOCKLIST]
    lower_kept = {t.lower() for t in kept}
    anchor = CATEGORY_ANCHOR_KEYWORDS.get(category, "fashion")
    if not (lower_kept & FASHION_ANCHOR_WORDS):
        kept.extend(anchor.split())
    return " ".join(kept).strip() or anchor


CATEGORY_FALLBACK_QUERIES = {
    "fashion": ["luxury fashion editorial model", "paris street style coat", "designer handbag trench coat"],
    "beauty": ["luxury skincare serum studio", "editorial makeup glow portrait", "luxury perfume glass bottle"],
    "runway": ["fashion runway model catwalk", "haute couture atelier dress", "backstage fashion week"],
    "culture": ["modern art museum gallery", "classic cinema fashion editorial", "paris haussmann architecture"],
    "shopping": ["luxury leather handbag closeup", "boutique designer wardrobe rack", "gold jewelry accessories"],
    "style": ["minimalist chic outfit lookbook", "quiet luxury cashmere coat", "sunglasses tailored blazer"],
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
            if not _is_on_niche_hit(str(vid.get("url") or "")):
                continue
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
        hits = sorted(
            resp.json().get("hits", []),
            key=lambda h: (
                0 if ((h.get("videos", {}).get("large") or {}).get("height", 0) >= (h.get("videos", {}).get("large") or {}).get("width", 1)) else 1
            ),
        )
        for hit in hits:
            hit_meta = f"{hit.get('tags', '')} {hit.get('pageURL', '')}"
            if not _is_on_niche_hit(hit_meta):
                continue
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
    safe_query = _sanitize_query(query, category)
    queries = [safe_query] + CATEGORY_FALLBACK_QUERIES.get(category, CATEGORY_FALLBACK_QUERIES["fashion"])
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

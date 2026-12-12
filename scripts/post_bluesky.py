"""Bluesky Publisher: staggered 6 posts/day via AT Protocol with 1200x675 External Website Cards."""

from __future__ import annotations

import hashlib
import io
import os
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from urllib.parse import urlencode

import requests
from PIL import Image, ImageOps

from config import (
    BLUESKY_POSTED_JSON,
    NEWS_FEED_JSON_URL,
    WINNING_STRATEGY_JSON,
    load_json,
    save_json,
)
from gemini_client import GeminiClient

BSKY_API = "https://bsky.social/xrpc"


def _create_session(handle: str, app_password: str) -> Dict[str, str]:
    resp = requests.post(
        f"{BSKY_API}/com.atproto.server.createSession",
        json={"identifier": handle, "password": app_password},
        timeout=20,
    )
    resp.raise_for_status()
    return resp.json()


def prepare_cover_jpeg(image_url: str, max_bytes: int = 900 * 1024) -> Optional[bytes]:
    """Download article cover image, fit to 1200x675, and compress JPEG under max_bytes."""
    if not image_url:
        return None
    try:
        resp = requests.get(image_url, timeout=25)
        resp.raise_for_status()
        img = Image.open(io.BytesIO(resp.content)).convert("RGB")
        fitted = ImageOps.fit(img, (1200, 675), method=Image.Resampling.LANCZOS)
        for quality in (88, 78, 68, 55, 45):
            buf = io.BytesIO()
            fitted.save(buf, format="JPEG", quality=quality, optimize=True)
            data = buf.getvalue()
            if len(data) <= max_bytes:
                return data
        return data
    except Exception as exc:
        print(f"[post_bluesky] Cover JPEG preparation failed for {image_url}: {exc}")
        return None


def _upload_blob(jwt: str, jpeg_bytes: bytes) -> Dict[str, Any]:
    resp = requests.post(
        f"{BSKY_API}/com.atproto.repo.uploadBlob",
        headers={
            "Authorization": f"Bearer {jwt}",
            "Content-Type": "image/jpeg",
        },
        data=jpeg_bytes,
        timeout=30,
    )
    resp.raise_for_status()
    return resp.json()["blob"]


def prioritize_articles(
    articles: List[Dict[str, Any]], seen_md5: set[str], top_categories: List[str]
) -> List[Dict[str, Any]]:
    fresh = []
    for art in articles:
        digest = hashlib.md5(art["url"].encode("utf-8")).hexdigest()
        if digest not in seen_md5:
            fresh.append((art, digest))
    if not top_categories:
        return [a for a, _ in fresh]
    cat_rank = {c: idx for idx, c in enumerate(top_categories)}
    fresh.sort(key=lambda pair: cat_rank.get(pair[0].get("category", ""), 99))
    return [a for a, _ in fresh]


def trim_complete_sentences(text: str, max_len: int) -> str:
    """Return complete sentences within max_len with zero mid-sentence '...' truncation."""
    cleaned = re.sub(r"\s+", " ", (text or "").strip())
    cleaned = re.sub(r"\.{3,}$", "", cleaned).strip()
    if not cleaned:
        return ""
    if len(cleaned) <= max_len:
        return cleaned if cleaned[-1] in ".!?" else f"{cleaned}."

    # Keep as many complete sentences as fit inside max_len
    sentences = re.split(r"(?<=[.!?])\s+", cleaned)
    picked: List[str] = []
    for sent in sentences:
        sent = sent.strip()
        if not sent:
            continue
        candidate = " ".join(picked + [sent])
        if len(candidate) <= max_len:
            picked.append(sent)
        else:
            break
    if picked:
        out = " ".join(picked)
        return out if out[-1] in ".!?" else f"{out}."

    # Single sentence exceeded max_len: trim cleanly at word boundary without '...'
    cut = cleaned[: max_len - 1].rsplit(" ", 1)[0].rstrip(",;:-")
    return f"{cut}." if cut else cleaned[: max_len - 1] + "."


def _build_complete_caption(
    art: Dict[str, Any], bsky_strat: Dict[str, Any], gemini: GeminiClient
) -> str:
    cat = art.get("category", "pet")
    default_tags = ["#PetSafety", "#Dogs", "#Cats"] if cat == "pet" else ["#HomeTips", "#CleanHome"]
    raw_tags = bsky_strat.get("best_hashtags") or default_tags
    clean_tags = [
        t if str(t).startswith("#") else f"#{str(t).strip()}"
        for t in raw_tags
        if str(t).strip()
    ][:3]
    tag_str = " ".join(clean_tags)

    angles = bsky_strat.get("winning_angles") or ["actionable_tip"]
    hook_template = bsky_strat.get("hook_template", "")

    lead = ""
    if gemini.has_keys():
        try:
            prompt = f"""Write 1-2 complete, natural U.S. English sentences (strictly 120-200 characters total) for a Bluesky post.
Rules:
- MUST be complete sentences ending with '.', '!', or '?'. NEVER end with '...' or cut mid-thought.
- NO URLs, NO links, NO hashtags (the website link card and hashtags will be added separately).
- Winning editorial angle: {angles[0]}
- Hook pattern reference: {hook_template}
Article Title: {art['title']}
Article Summary: {art.get('excerpt', '')[:280]}
Return JSON: {{"caption": "..."}}"""
            res = gemini.generate_json(prompt, max_output_tokens=256, temperature=0.45)
            candidate = (res.get("caption") or "").strip()
            if candidate:
                lead = trim_complete_sentences(candidate, 220)
        except Exception:
            pass

    if not lead:
        title_sent = trim_complete_sentences(art.get("title", ""), 140)
        excerpt_sent = trim_complete_sentences(art.get("excerpt", ""), 220)
        combined = f"{title_sent} {excerpt_sent}".strip()
        lead = combined if len(combined) <= 220 else (excerpt_sent or title_sent)
        lead = trim_complete_sentences(lead, 220)

    # Fit caption + 2-3 hashtags comfortably inside 300-char Bluesky limit
    max_lead = 300 - len(tag_str) - 2
    if len(lead) > max_lead:
        lead = trim_complete_sentences(lead, max(120, max_lead))
    if len(lead) + len(tag_str) + 2 > 300:
        tag_str = " ".join(clean_tags[:2])

    return f"{lead}\n\n{tag_str}".strip()


def _build_tag_facets(text: str) -> List[Dict[str, Any]]:
    facets: List[Dict[str, Any]] = []
    for match in re.finditer(r"(?<!\w)#([A-Za-z0-9_]+)", text):
        b_start = len(text[: match.start()].encode("utf-8"))
        b_end = len(text[: match.end()].encode("utf-8"))
        facets.append(
            {
                "index": {"byteStart": b_start, "byteEnd": b_end},
                "features": [{"$type": "app.bsky.richtext.facet#tag", "tag": match.group(1)}],
            }
        )
    return facets


def post_bluesky_batch(target_posts: int | None = None) -> int:
    if target_posts is None:
        target_posts = int(os.environ.get("BLUESKY_POSTS_PER_RUN", "1"))

    handle = os.environ.get("BLUESKY_HANDLE", "").strip()
    app_password = os.environ.get("BLUESKY_APP_PASSWORD", "").strip()
    if not handle or not app_password:
        print("[post_bluesky] Missing BLUESKY_HANDLE or BLUESKY_APP_PASSWORD; skipping.")
        return 0

    posted: List[Dict[str, Any]] = load_json(BLUESKY_POSTED_JSON, [])
    seen_md5 = {p.get("md5") for p in posted}
    articles = requests.get(NEWS_FEED_JSON_URL, timeout=20).json().get("articles", [])

    bsky_strat = load_json(WINNING_STRATEGY_JSON, {}).get("bluesky", {})
    top_cats = bsky_strat.get("top_categories", [])
    ordered_articles = prioritize_articles(articles, seen_md5, top_cats)

    session = _create_session(handle, app_password)
    jwt = session["accessJwt"]
    did = session["did"]
    gemini = GeminiClient()

    sent = 0
    for art in ordered_articles:
        if sent >= target_posts:
            break
        digest = hashlib.md5(art["url"].encode("utf-8")).hexdigest()
        if digest in seen_md5:
            continue

        cat = art.get("category", "pet")
        utm_url = f"{art['url']}?{urlencode({'utm_source': 'bluesky', 'utm_medium': 'social', 'utm_campaign': cat})}"
        text = _build_complete_caption(art, bsky_strat, gemini)

        thumb_blob: Optional[Dict[str, Any]] = None
        jpeg_bytes = prepare_cover_jpeg(art.get("image_url", ""))
        if jpeg_bytes:
            try:
                thumb_blob = _upload_blob(jwt, jpeg_bytes)
            except Exception as exc:
                print(f"[post_bluesky] uploadBlob failed: {exc}")

        external_card: Dict[str, Any] = {
            "uri": utm_url,
            "title": (art.get("title") or "")[:200],
            "description": trim_complete_sentences(art.get("excerpt") or art.get("title") or "", 280),
        }
        if thumb_blob:
            external_card["thumb"] = thumb_blob

        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        record: Dict[str, Any] = {
            "$type": "app.bsky.feed.post",
            "text": text,
            "createdAt": now_iso,
            "langs": ["en-US"],
            "embed": {
                "$type": "app.bsky.embed.external",
                "external": external_card,
            },
        }
        facets = _build_tag_facets(text)
        if facets:
            record["facets"] = facets

        resp = requests.post(
            f"{BSKY_API}/com.atproto.repo.createRecord",
            headers={"Authorization": f"Bearer {jwt}"},
            json={
                "repo": did,
                "collection": "app.bsky.feed.post",
                "record": record,
            },
            timeout=20,
        )
        if resp.ok:
            posted.append(
                {
                    "article_id": art["id"],
                    "category": cat,
                    "md5": digest,
                    "uri": resp.json().get("uri", ""),
                    "utm_url": utm_url,
                    "has_thumb": bool(thumb_blob),
                    "posted_at": now_iso,
                }
            )
            seen_md5.add(digest)
            sent += 1
        else:
            print(f"[post_bluesky] createRecord failed HTTP {resp.status_code}: {resp.text[:300]}")

    save_json(BLUESKY_POSTED_JSON, posted[-2000:])
    print(f"[post_bluesky] Posted {sent} updates with external website cards.")
    return sent


if __name__ == "__main__":
    post_bluesky_batch()

"""Publish multi-photo editorial Lookbook albums (6-7 photos) to Facebook Pages, alternating with Reels."""

from __future__ import annotations

import argparse
import os
import re
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import requests

from composio_fb import (
    ComposioFacebookClient,
    build_utm_article_url,
    format_composite_post_id,
)
from config import (
    CHANNELS_JSON,
    NEWS_FEED_JSON_URL,
    POSTED_HISTORY_JSON,
    SITE_URL,
    load_json,
    save_json,
)
from gemini_client import GeminiClient
from platform_guard import (
    NICHE_HASHTAGS,
    can_post_to_platform,
    human_jitter,
    score_commerce_intent,
)

SHOPMY_URL = "https://shopmy.us/shop/doanhongson1593gmailcom"
HFB_URL = (
    "https://herfantasybox.com/?growi=sean1"
    "&utm_source=growi&utm_medium=affiliatedtc"
    "&utm_campaign=ambassador-program&utm_term=sean1"
)
ACTIVE_LOOKBOOK_CHANNELS = ("psg", "beauty")
ALBUM_TARGET_COUNT = 6


def _to_absolute_image_url(article: Dict[str, Any]) -> str:
    raw = str(article.get("image_url") or article.get("image") or article.get("image_local") or "").strip()
    if not raw:
        return ""
    if raw.startswith("http://") or raw.startswith("https://"):
        url = raw
    elif raw.startswith("/"):
        url = f"{SITE_URL}{raw}"
    else:
        url = f"{SITE_URL}/{raw}"
    # Prefer JPEG/PNG over WebP for reliable Facebook Graph API photo ingestion
    if url.lower().endswith(".webp"):
        return ""
    return url


def _resolve_article_url(article: Dict[str, Any]) -> str:
    for key in ("url", "canonical_url"):
        val = str(article.get(key) or "").strip()
        if val.startswith(SITE_URL):
            return val
    rel = str(article.get("rel_url") or "").strip()
    if rel.startswith("/"):
        return f"{SITE_URL}{rel}"
    return ""


def _build_album_images(
    lead: Dict[str, Any],
    all_articles: List[Dict[str, Any]],
    channel_cats: List[str],
    target_count: int = ALBUM_TARGET_COUNT,
) -> List[str]:
    selected: List[str] = []
    seen: set[str] = set()

    def _add(art: Dict[str, Any]) -> bool:
        img = _to_absolute_image_url(art)
        if not img or img in seen:
            return False
        if not img.lower().startswith("https://"):
            return False
        if not re.search(r"\.(?:jpg|jpeg|png)(?:\?|$)", img, flags=re.IGNORECASE):
            return False
        seen.add(img)
        selected.append(img)
        return True

    _add(lead)

    cats_set = {c.lower().strip() for c in channel_cats if c}
    same_cat = [
        a
        for a in all_articles
        if a.get("id") != lead.get("id")
        and str(a.get("category") or a.get("sub_category") or "").lower().strip() in cats_set
    ]
    same_cat.sort(key=lambda a: score_commerce_intent(a), reverse=True)
    for art in same_cat:
        if len(selected) >= target_count:
            break
        _add(art)

    if len(selected) < target_count:
        for art in all_articles:
            if len(selected) >= target_count:
                break
            if art.get("id") != lead.get("id"):
                _add(art)

    return selected


def _pick_lead_article(
    articles: List[Dict[str, Any]],
    history: List[Dict[str, Any]],
    channel_code: str,
    channel_cats: List[str],
) -> Optional[Dict[str, Any]]:
    posted_albums = {
        h.get("article_id")
        for h in history
        if h.get("channel") == channel_code and h.get("mode") == "lookbook_album"
    }
    cats_set = {c.lower().strip() for c in channel_cats if c}
    matching = [
        a
        for a in articles
        if a.get("id") not in posted_albums
        and str(a.get("category") or a.get("sub_category") or "").lower().strip() in cats_set
        and _to_absolute_image_url(a)
        and _resolve_article_url(a)
    ]
    if not matching:
        matching = [
            a
            for a in articles
            if a.get("id") not in posted_albums
            and _to_absolute_image_url(a)
            and _resolve_article_url(a)
        ]
    if not matching:
        return None
    matching.sort(key=lambda a: score_commerce_intent(a), reverse=True)
    return matching[0]


def _build_caption(lead: Dict[str, Any], channel_code: str, gemini: GeminiClient) -> str:
    cat = str(lead.get("category") or "fashion").lower().strip()
    tags = " ".join(NICHE_HASHTAGS.get(cat, NICHE_HASHTAGS["fashion"])[:4])
    title = str(lead.get("title") or "").strip()
    excerpt = str(lead.get("excerpt") or "").strip()

    if gemini.has_keys():
        prompt = f"""Write a chic, ultra-concise U.S. luxury fashion magazine Facebook Lookbook album caption (like a high-fashion editorial carousel).
Article title: {title}
Summary: {excerpt}
Channel: PickStyleGo ({channel_code})

Rules:
- 2 to 3 crisp, stylish lines max (under 240 chars total before hashtags).
- Invite readers to save/share or comment which look is their favorite.
- DO NOT include ANY URLs or links in the caption.
- DO NOT use clichés or spammy emojis.
Return strictly JSON: {{"caption": "..."}}"""
        try:
            res = gemini.generate_json(prompt, max_output_tokens=512, temperature=0.5)
            text = str(res.get("caption") or "").strip()
            text = re.sub(r"https?://\S+", "", text).strip()
            if text:
                return f"{text}\n\n{tags}".strip()
        except Exception as exc:
            print(f"[lookbook] Gemini caption fallback used: {exc}")

    return (
        f"{title}\n"
        f"Curated editorial frames from our latest edit — which look is your favorite?\n\n"
        f"{tags}"
    ).strip()


def _build_first_comment(lead: Dict[str, Any], channel_code: str) -> str:
    article_url = _resolve_article_url(lead)
    utm_url = build_utm_article_url(
        article_url, f"fb_lookbook_{channel_code}", "lookbook_album"
    )
    hay = f"{lead.get('id', '')} {lead.get('title', '')}".lower()
    if "herfantasybox" in hay or "her fantasy box" in hay:
        return (
            f"Read the full Clean Botanical Body Care Guide:\n{utm_url}\n\n"
            f"Explore the Her Fantasy Box edit (partner link):\n{HFB_URL}"
        )
    return (
        f"Read the full story & styling notes:\n{utm_url}\n\n"
        f"Shop the full curated edit on ShopMy:\n{SHOPMY_URL}"
    )


def run_lookbook_albums(force: bool = False, dry_run: bool = False) -> int:
    resp = requests.get(NEWS_FEED_JSON_URL, timeout=20)
    resp.raise_for_status()
    payload = resp.json()
    raw_articles = payload.get("articles", []) if isinstance(payload, dict) else []
    articles = [
        a
        for a in raw_articles
        if isinstance(a, dict) and _resolve_article_url(a).startswith(SITE_URL)
    ]
    if len(articles) < 3:
        print(f"[lookbook] Not enough articles from {NEWS_FEED_JSON_URL} ({len(articles)}).")
        return 0

    channels_cfg = load_json(CHANNELS_JSON, {}).get("channels", [])
    history: List[Dict[str, Any]] = load_json(POSTED_HISTORY_JSON, [])
    fb = ComposioFacebookClient()
    gemini = GeminiClient()

    if not dry_run and not fb.is_configured():
        print("[lookbook] COMPOSIO_API_KEY missing; skipping publish.")
        return 0

    published_count = 0
    for code in ACTIVE_LOOKBOOK_CHANNELS:
        ch = next((c for c in channels_cfg if c.get("code") == code), None)
        if not ch or not ch.get("enabled"):
            print(f"[lookbook] Channel {code} disabled; skipping.")
            continue

        page_id = os.environ.get(ch.get("page_id_env", ""), "").strip()
        if not dry_run and not page_id:
            print(f"[lookbook] Missing {ch.get('page_id_env')} for {code}; skipping.")
            continue

        if not force and not dry_run:
            allowed, reason = can_post_to_platform(history, "facebook", channel_code=code)
            if not allowed:
                print(f"[lookbook] Warmup/cooldown guard paused {code}: {reason}")
                continue

        channel_cats = list(ch.get("categories") or ["fashion", "beauty"])
        lead = _pick_lead_article(articles, history, code, channel_cats)
        if not lead:
            print(f"[lookbook] No unposted lookbook article for {code}.")
            continue

        image_urls = _build_album_images(lead, articles, channel_cats, ALBUM_TARGET_COUNT)
        if len(image_urls) < 3:
            print(f"[lookbook] Only {len(image_urls)} valid JPG/PNG images for {code}; skipping.")
            continue

        caption = _build_caption(lead, code, gemini)
        first_comment = _build_first_comment(lead, code)

        if dry_run:
            print(
                f"[lookbook][DRY_RUN] channel={code} lead={lead.get('id')} "
                f"title={lead.get('title')!r} photos={len(image_urls)}"
            )
            for idx, u in enumerate(image_urls, start=1):
                print(f"  IMG_{idx}: {u}")
            print(f"  CAPTION: {caption}")
            print(f"  COMMENT: {first_comment}")
            published_count += 1
            continue

        try:
            res = fb.publish_multi_photo_post(
                page_id=page_id,
                image_urls=image_urls,
                caption=caption,
            )
            composite_id = format_composite_post_id(page_id, str(res.get("post_id") or res.get("id") or ""))
            print(
                f"[lookbook] Published {res.get('media_count', len(image_urls))}-photo album "
                f"on {code} ({page_id}): {composite_id}"
            )

            human_jitter(14, 22)
            try:
                fb.post_first_comment_utm(page_id, composite_id, first_comment)
                print(f"[lookbook] Posted First Comment UTM on {composite_id}.")
            except Exception as c_exc:
                print(f"[lookbook] First Comment failed on {composite_id}: {c_exc}")

            history.append(
                {
                    "channel": code,
                    "mode": "lookbook_album",
                    "article_id": lead.get("id"),
                    "title": lead.get("title"),
                    "url": _resolve_article_url(lead),
                    "composite_post_id": composite_id,
                    "media_count": res.get("media_count", len(image_urls)),
                    "posted_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                }
            )
            save_json(POSTED_HISTORY_JSON, history)
            published_count += 1
            human_jitter(10, 18)
        except Exception as exc:
            print(f"[lookbook] Failed publishing album on {code}: {exc}")

    return published_count


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--force", action="store_true", help="Bypass daily cooldown for manual test")
    parser.add_argument("--dry-run", action="store_true", help="Preview selected album photos without posting")
    args = parser.parse_args()
    run_lookbook_albums(force=args.force, dry_run=args.dry_run)

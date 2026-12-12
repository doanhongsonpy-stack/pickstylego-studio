"""Telegram Channel Publisher: send 1200x675 cover photo + bold headline + inline CTA button."""

from __future__ import annotations

import hashlib
import html
import json
import os
from datetime import datetime, timezone
from typing import Any, Dict, List
from urllib.parse import urlencode

import requests

from config import (
    NEWS_FEED_JSON_URL,
    TELEGRAM_POSTED_JSON,
    WINNING_STRATEGY_JSON,
    load_json,
    save_json,
)
from post_bluesky import prepare_cover_jpeg, prioritize_articles, trim_complete_sentences


def post_telegram_batch(target_posts: int | None = None) -> int:
    if target_posts is None:
        target_posts = int(os.environ.get("TELEGRAM_POSTS_PER_RUN", "1"))

    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        print("[post_telegram] Missing TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID; skipping.")
        return 0

    posted: List[Dict[str, Any]] = load_json(TELEGRAM_POSTED_JSON, [])
    seen_md5 = {p.get("md5") for p in posted}
    articles = requests.get(NEWS_FEED_JSON_URL, timeout=20).json().get("articles", [])

    top_cats = load_json(WINNING_STRATEGY_JSON, {}).get("bluesky", {}).get("top_categories", [])
    ordered_articles = prioritize_articles(articles, seen_md5, top_cats)

    sent = 0
    for art in ordered_articles:
        if sent >= target_posts:
            break
        digest = hashlib.md5(art["url"].encode("utf-8")).hexdigest()
        if digest in seen_md5:
            continue

        cat = art.get("category", "pet")
        tg_utm_url = f"{art['url']}?{urlencode({'utm_source': 'telegram', 'utm_medium': 'channel', 'utm_campaign': cat})}"
        title_esc = html.escape((art.get("title") or "").strip())
        summary = trim_complete_sentences(art.get("excerpt") or art.get("title") or "", 320)
        summary_esc = html.escape(summary)
        caption = f"<b>{title_esc}</b>\n\n{summary_esc}"[:1024]

        reply_markup = {
            "inline_keyboard": [
                [{"text": "Read Full Dispatch →", "url": tg_utm_url}]
            ]
        }

        jpeg_bytes = prepare_cover_jpeg(art.get("image_url", ""))
        if jpeg_bytes:
            resp = requests.post(
                f"https://api.telegram.org/bot{token}/sendPhoto",
                data={
                    "chat_id": chat_id,
                    "caption": caption,
                    "parse_mode": "HTML",
                    "reply_markup": json.dumps(reply_markup),
                },
                files={"photo": ("cover.jpg", jpeg_bytes, "image/jpeg")},
                timeout=30,
            )
        else:
            resp = requests.post(
                f"https://api.telegram.org/bot{token}/sendMessage",
                json={
                    "chat_id": chat_id,
                    "text": caption,
                    "parse_mode": "HTML",
                    "reply_markup": reply_markup,
                    "disable_web_page_preview": False,
                },
                timeout=20,
            )

        if resp.ok and resp.json().get("ok"):
            msg_id = resp.json()["result"].get("message_id")
            now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            posted.append(
                {
                    "article_id": art["id"],
                    "category": cat,
                    "md5": digest,
                    "message_id": msg_id,
                    "has_photo": bool(jpeg_bytes),
                    "url": tg_utm_url,
                    "posted_at": now_iso,
                }
            )
            seen_md5.add(digest)
            sent += 1
        else:
            print(f"[post_telegram] Failed HTTP {resp.status_code}: {resp.text[:300]}")

    save_json(TELEGRAM_POSTED_JSON, posted[-2000:])
    print(f"[post_telegram] Posted {sent} article dispatches to Telegram.")
    return sent


if __name__ == "__main__":
    post_telegram_batch()

"""Automated 4h Page Comment Reply: paginated FACEBOOK_LIST_MANAGED_PAGES (limit=100) + channel filter + sentiment filter."""

from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Any, Dict, List, Set

from composio_fb import ComposioFacebookClient
from config import CHANNELS_JSON, DATA_DIR, load_json, save_json
from gemini_client import GeminiClient
from platform_guard import human_jitter

REPLIED_LOG_JSON = DATA_DIR / "replied_comments.json"
SHOPMY_URL = "https://shopmy.us/shop/doanhongson1593gmailcom"
HFB_URL = (
    "https://herfantasybox.com/?growi=sean1"
    "&utm_source=growi&utm_medium=affiliatedtc"
    "&utm_campaign=ambassador-program&utm_term=sean1"
)
SITE_URL = "https://pickstylego.com/"


def _allowed_page_ids() -> Set[str]:
    channels = load_json(CHANNELS_JSON, {}).get("channels", [])
    allowed: Set[str] = set()
    for ch in channels:
        if not ch.get("enabled"):
            continue
        env_name = ch.get("page_id_env", "")
        pid = os.environ.get(env_name, "").strip()
        if not pid and ch.get("code") == "chd":
            pid = os.environ.get("FB_PAGE_ID_PHD", "").strip()
        if pid:
            allowed.add(pid)
    return allowed


def run_auto_reply() -> int:
    fb = ComposioFacebookClient()
    gemini = GeminiClient()
    if not fb.is_configured() or not gemini.has_keys():
        print("[auto_reply] Missing COMPOSIO_API_KEY or Gemini API keys; skipping.")
        return 0

    allowed_ids = _allowed_page_ids()
    if not allowed_ids:
        print("[auto_reply] No enabled FB_PAGE_ID_* configured in environment; skipping safely.")
        return 0

    # Mandatory Guard: paginated call with limit=100 + after cursor loop, filtered to active system pages
    all_pages = fb.list_managed_pages_paginated()
    pages = [p for p in all_pages if str(p.get("id") or "") in allowed_ids]
    replied_ids: List[str] = load_json(REPLIED_LOG_JSON, [])
    seen = set(replied_ids)
    replies_sent = 0
    buying_replies = 0

    for page in pages:
        page_id = str(page.get("id") or "")
        page_name = page.get("name") or "PickStyleGo"
        if not page_id:
            continue

        try:
            posts = fb.get_page_posts(page_id=page_id, limit=10)
        except Exception as exc:
            print(f"[auto_reply] Failed listing posts for {page_id}: {exc}")
            continue

        for post in posts:
            post_id = str(post.get("id") or "")
            post_message = str(post.get("message") or post.get("story") or "")[:300].strip()
            if not post_id:
                continue
            try:
                comments = fb.get_post_comments(page_id=page_id, post_id=post_id, limit=25)
            except Exception:
                continue

            for comment in comments:
                cid = str(comment.get("id") or "")
                author_id = str((comment.get("from") or {}).get("id") or "")
                text = (comment.get("message") or "").strip()
                if not cid or cid in seen or author_id == page_id or not text:
                    continue

                prompt = f"""You manage the U.S. luxury fashion & beauty Facebook Page "{page_name}".
Post context: "{post_message}"
Reader comment: "{text}"

Official PickStyleGo links (ONLY use one when intent is "buying_question"):
- Her Fantasy Box clean botanical body care: {HFB_URL}
- Curated fashion & beauty storefront (ShopMy): {SHOPMY_URL}
- Full editorial magazine & buying guides: {SITE_URL}

Classify the comment intent into exactly one of:
- "buying_question": reader asks for a link, where to buy, brand name, price, or product recommendation.
- "engagement": compliment, emoji, fashion opinion, or friendly general comment (NO links allowed in reply).
- "negative": hostile, abusive, or complaint (MUST skip).
- "spam": promotional bot/link spam (MUST skip).

Rules:
- If "negative" or "spam": set should_reply to false.
- If "buying_question": reply warmly in 1-2 concise sentences as the Page and include the SINGLE most relevant official link above (use Her Fantasy Box URL only if the post or comment mentions Her Fantasy Box, botanical body wash, or body oil; use ShopMy URL for product/shopping requests; use {SITE_URL} for general style guide requests).
- If "engagement": reply warmly in 1 crisp editorial sentence with NO URLs.

Return strictly JSON:
{{
  "should_reply": true/false,
  "intent": "buying_question" | "engagement" | "negative" | "spam",
  "reply_text": "..."
}}"""
                try:
                    verdict = gemini.generate_json(prompt, max_output_tokens=1024, temperature=0.3)
                    seen.add(cid)
                    replied_ids.append(cid)

                    intent = str(verdict.get("intent") or "").strip().lower()
                    if not verdict.get("should_reply") or intent in ("negative", "spam"):
                        continue

                    reply_msg = (verdict.get("reply_text") or "").strip()
                    if reply_msg:
                        fb.reply_to_comment_as_page(page_id=page_id, comment_id=cid, message=reply_msg)
                        replies_sent += 1
                        if intent == "buying_question":
                            buying_replies += 1
                        human_jitter(3.0, 7.0)
                except Exception:
                    continue

    save_json(REPLIED_LOG_JSON, replied_ids[-5000:])
    print(
        f"[auto_reply] Scanned {len(pages)}/{len(all_pages)} active pages at {datetime.now(timezone.utc).isoformat()}; "
        f"sent {replies_sent} replies ({buying_replies} buying_question)."
    )
    return replies_sent


if __name__ == "__main__":
    run_auto_reply()

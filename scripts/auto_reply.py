"""Automated 4h Page Comment Reply: paginated FACEBOOK_LIST_MANAGED_PAGES (limit=100) + channel filter + sentiment filter."""

from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Any, Dict, List, Set

from composio_fb import ComposioFacebookClient
from config import CHANNELS_JSON, DATA_DIR, load_json, save_json
from gemini_client import GeminiClient

REPLIED_LOG_JSON = DATA_DIR / "replied_comments.json"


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

                prompt = f"""You manage the U.S. lifestyle Facebook Page "{page_name}".
Reader comment: "{text}"

Classify whether this comment is safe and friendly to reply to, or negative/hostile/spam (which MUST be skipped).
If safe, write a warm, concise 1-2 sentence reply as the Page.
Return JSON:
{{
  "should_reply": true/false,
  "sentiment": "positive" | "question" | "neutral" | "negative" | "spam",
  "reply_text": "..."
}}"""
                try:
                    verdict = gemini.generate_json(prompt, max_output_tokens=1024, temperature=0.3)
                    seen.add(cid)
                    replied_ids.append(cid)

                    if not verdict.get("should_reply") or verdict.get("sentiment") in ("negative", "spam"):
                        continue

                    reply_msg = (verdict.get("reply_text") or "").strip()
                    if reply_msg:
                        fb.reply_to_comment_as_page(page_id=page_id, comment_id=cid, message=reply_msg)
                        replies_sent += 1
                except Exception:
                    continue

    save_json(REPLIED_LOG_JSON, replied_ids[-5000:])
    print(
        f"[auto_reply] Scanned {len(pages)}/{len(all_pages)} active pages at {datetime.now(timezone.utc).isoformat()}; "
        f"sent {replies_sent} replies."
    )
    return replies_sent


if __name__ == "__main__":
    run_auto_reply()

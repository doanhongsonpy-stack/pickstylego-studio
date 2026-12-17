"""Every-2-days self-learning optimizer: Facebook Reels + EHD Photo + Bluesky -> data/winning_strategy.json."""

from __future__ import annotations

import os
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any, Dict, List

import requests

from composio_fb import ComposioFacebookClient
from config import (
    CHANNELS_JSON,
    POSTED_HISTORY_JSON,
    WINNING_STRATEGY_JSON,
    load_json,
    save_json,
)
from gemini_client import GeminiClient
from render_reel import LAYOUT_STYLES

BSKY_API = "https://bsky.social/xrpc"


def _resolve_page_id(ch: Dict[str, Any]) -> str:
    pid = os.environ.get(ch.get("page_id_env", ""), "").strip()
    if not pid and ch.get("code") == "chd":
        pid = os.environ.get("FB_PAGE_ID_PHD", "").strip()
    return pid


def _optimize_bluesky(strategy: Dict[str, Any], gemini: GeminiClient) -> None:
    handle = os.environ.get("BLUESKY_HANDLE", "").strip()
    app_password = os.environ.get("BLUESKY_APP_PASSWORD", "").strip()
    if not handle or not app_password:
        return

    cur_bsky = strategy.setdefault(
        "bluesky",
        {
            "updated_at": None,
            "winning_angles": ["actionable_tip", "safety_alert", "myth_buster"],
            "best_hashtags": ["#PetSafety", "#HomeTips", "#CleanHome"],
            "top_categories": ["pet", "home"],
            "hook_template": "Quick U.S. check: {hook_detail}",
            "avg_score": 0.0,
        },
    )

    try:
        sess_resp = requests.post(
            f"{BSKY_API}/com.atproto.server.createSession",
            json={"identifier": handle, "password": app_password},
            timeout=20,
        )
        sess_resp.raise_for_status()
        sess = sess_resp.json()
        feed_resp = requests.get(
            f"{BSKY_API}/app.bsky.feed.getAuthorFeed",
            params={"actor": sess["did"], "limit": 50},
            headers={"Authorization": f"Bearer {sess['accessJwt']}"},
            timeout=20,
        )
        feed_resp.raise_for_status()
        items = feed_resp.json().get("feed", [])
        if not items:
            return

        rows: List[Dict[str, Any]] = []
        for it in items:
            post = it.get("post", {})
            rec = post.get("record", {})
            likes = int(post.get("likeCount") or 0)
            reposts = int(post.get("repostCount") or 0)
            replies = int(post.get("replyCount") or 0)
            score = likes + 2 * reposts + 3 * replies
            rows.append(
                {
                    "text": (rec.get("text") or "")[:220],
                    "likes": likes,
                    "reposts": reposts,
                    "replies": replies,
                    "score": score,
                }
            )
        rows.sort(key=lambda r: r["score"], reverse=True)
        avg_score = round(sum(r["score"] for r in rows) / max(len(rows), 1), 2)
        cur_bsky["avg_score"] = avg_score

        if gemini.has_keys():
            rec = gemini.generate_json(
                f"Analyze top-performing Bluesky posts for PickStyleGo (fashion, beauty & style).\n"
                f"Top posts: {rows[:10]}\n"
                f"Bottom posts: {rows[-5:]}\n"
                f'Return JSON: {{"winning_angles": ["..."], "best_hashtags": ["#..."], '
                f'"top_categories": ["fashion", "beauty", "runway"], "hook_template": "..."}}',
                max_output_tokens=1024,
                temperature=0.2,
            )
            if isinstance(rec.get("winning_angles"), list) and rec["winning_angles"]:
                cur_bsky["winning_angles"] = [str(x).strip() for x in rec["winning_angles"][:4]]
            if isinstance(rec.get("best_hashtags"), list) and rec["best_hashtags"]:
                cur_bsky["best_hashtags"] = [str(x).strip() for x in rec["best_hashtags"][:4]]
            if isinstance(rec.get("top_categories"), list) and rec["top_categories"]:
                cur_bsky["top_categories"] = [
                    c for c in rec["top_categories"] if c in ("pet", "home")
                ] or ["pet", "home"]
            if rec.get("hook_template"):
                cur_bsky["hook_template"] = str(rec["hook_template"]).strip()

        cur_bsky["updated_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except Exception as exc:
        print(f"[analyze_top3] Bluesky self-learning skipped: {exc}")


def run_optimization() -> None:
    channels = load_json(CHANNELS_JSON, {}).get("channels", [])
    history: List[Dict[str, Any]] = load_json(POSTED_HISTORY_JSON, [])
    strategy = load_json(WINNING_STRATEGY_JSON, {"channels": {}})

    fb = ComposioFacebookClient()
    gemini = GeminiClient()

    by_channel: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for item in history:
        by_channel[item.get("channel", "")].append(item)

    for ch in channels:
        code = ch["code"]
        mode = ch.get("mode", "reel")
        if not ch.get("enabled"):
            continue

        page_id = _resolve_page_id(ch)
        recent = by_channel.get(code, [])[-15:]

        metrics_rows: List[Dict[str, Any]] = []
        if fb.is_configured() and page_id and recent:
            for item in recent[-6:]:
                post_id = item.get("composite_post_id", "")
                if not post_id:
                    continue
                try:
                    ins = fb.get_post_insights(
                        page_id=page_id,
                        post_id=post_id,
                        metrics="post_media_view" if mode == "reel" else "post_impressions",
                    )
                    comments = fb.get_post_comments(page_id=page_id, post_id=post_id, limit=20)
                    metrics_rows.append(
                        {
                            "title": item.get("article_title", ""),
                            "layout": item.get("layout", item.get("caption_style", "")),
                            "hook_style": item.get("hook_style", item.get("hook_angle", "")),
                            "posted_hour_utc": item.get("posted_hour_utc"),
                            "comment_count": len(comments),
                            "insights": ins,
                        }
                    )
                except Exception:
                    continue

        if mode == "photo_post":
            cur = strategy.setdefault("channels", {}).get(
                code,
                {
                    "caption_style": "practical_checklist",
                    "hook_angle": "relatable_question",
                    "best_hours_utc": [14, 22],
                    "winning_topics": ["daily routine", "cozy home", "pet care"],
                    "avg_engagement": 0.0,
                },
            )
            if gemini.has_keys() and metrics_rows:
                try:
                    rec = gemini.generate_json(
                        f"Analyze Photo Post engagement for {ch['name']} ({code}).\n"
                        f"Telemetry: {metrics_rows}\n"
                        f'Return JSON: {{"caption_style": "...", "hook_angle": "...", '
                        f'"best_hours_utc": [14, 22], "winning_topics": ["..."], "avg_engagement": 0.0}}',
                        max_output_tokens=1024,
                        temperature=0.2,
                    )
                    for k in ("caption_style", "hook_angle"):
                        if rec.get(k):
                            cur[k] = str(rec[k]).strip()
                    if isinstance(rec.get("best_hours_utc"), list) and rec["best_hours_utc"]:
                        cur["best_hours_utc"] = [int(h) % 24 for h in rec["best_hours_utc"][:4]]
                    if isinstance(rec.get("winning_topics"), list) and rec["winning_topics"]:
                        cur["winning_topics"] = [str(t).strip() for t in rec["winning_topics"][:5]]
                    cur["avg_engagement"] = float(rec.get("avg_engagement", cur.get("avg_engagement", 0.0)))
                except Exception:
                    pass
            strategy["channels"][code] = cur
            continue

        # Reel channels
        cur = strategy.setdefault("channels", {}).get(
            code,
            {
                "preferred_layout": "split_headline",
                "hook_style": "question",
                "best_hours_utc": [14, 18, 22, 2],
                "winning_topics": [],
                "avg_retention_pct": 0.0,
            },
        )
        if gemini.has_keys() and metrics_rows:
            try:
                rec = gemini.generate_json(
                    f"Analyze Reel performance telemetry for channel {ch['name']} ({code}).\n"
                    f"Available layouts: {', '.join(LAYOUT_STYLES)}.\n"
                    f"Telemetry: {metrics_rows}\n"
                    f'Return JSON: {{"preferred_layout": "...", "hook_style": "...", '
                    f'"best_hours_utc": [14, 18, 22, 2], "winning_topics": ["..."], "avg_retention_pct": 0.0}}',
                    max_output_tokens=1024,
                    temperature=0.2,
                )
                if rec.get("preferred_layout") in LAYOUT_STYLES:
                    cur["preferred_layout"] = rec["preferred_layout"]
                if rec.get("hook_style"):
                    cur["hook_style"] = str(rec["hook_style"]).strip()
                if isinstance(rec.get("best_hours_utc"), list) and rec["best_hours_utc"]:
                    cur["best_hours_utc"] = [int(h) % 24 for h in rec["best_hours_utc"][:4]]
                if isinstance(rec.get("winning_topics"), list) and rec["winning_topics"]:
                    cur["winning_topics"] = [str(t).strip() for t in rec["winning_topics"][:5]]
                cur["avg_retention_pct"] = float(
                    rec.get("avg_retention_pct", cur.get("avg_retention_pct", 0.0))
                )
            except Exception:
                pass
        strategy["channels"][code] = cur

    _optimize_bluesky(strategy, gemini)

    strategy["updated_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    save_json(WINNING_STRATEGY_JSON, strategy)
    print(f"[analyze_top3] Updated winning_strategy.json at {strategy['updated_at']}.")


if __name__ == "__main__":
    run_optimization()

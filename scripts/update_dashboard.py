"""Aggregate Studio & GA4 telemetry into data/dashboard_data.json + optional Telegram digest."""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List

from config import (
    BLUESKY_POSTED_JSON,
    CHANNELS_JSON,
    DASHBOARD_DATA_JSON,
    DATA_DIR,
    EHD_STATE_JSON,
    PINTEREST_POSTED_JSON,
    POSTED_HISTORY_JSON,
    VISUAL_AUDIT_JSON,
    WINNING_STRATEGY_JSON,
    load_json,
    save_json,
    send_telegram_alert,
)
from fetch_ga4_metrics import fetch_ga4_summary
from fetch_goatcounter import fetch_goatcounter_summary


def _extract_date(iso_str: Any) -> str:
    if not isinstance(iso_str, str):
        return ""
    s = iso_str.strip()
    if len(s) >= 10 and s[4] == "-" and s[7] == "-":
        return s[:10]
    return ""


def _build_daily_studio(
    history: List[Dict[str, Any]],
    pins: List[Dict[str, Any]],
    bsky: List[Dict[str, Any]],
    days: int = 14,
) -> List[Dict[str, Any]]:
    fb_by_day: Counter[str] = Counter()
    social_by_day: Counter[str] = Counter()

    for item in history:
        if isinstance(item, dict):
            d = _extract_date(item.get("posted_at"))
            if d:
                fb_by_day[d] += 1

    for item in pins:
        if isinstance(item, dict):
            d = _extract_date(item.get("posted_at"))
            if d:
                social_by_day[d] += 1

    for item in bsky:
        if isinstance(item, dict):
            d = _extract_date(item.get("posted_at"))
            if d:
                social_by_day[d] += 1

    today = datetime.now(timezone.utc).date()
    rows: List[Dict[str, Any]] = []
    for offset in range(days - 1, -1, -1):
        day_str = (today - timedelta(days=offset)).strftime("%Y-%m-%d")
        rows.append(
            {
                "date": day_str,
                "fb_posts": fb_by_day.get(day_str, 0),
                "social_posts": social_by_day.get(day_str, 0),
            }
        )
    return rows


def _build_recent_activity(
    history: List[Dict[str, Any]],
    pins: List[Dict[str, Any]],
    bsky: List[Dict[str, Any]],
    limit: int = 25,
) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []

    for h in history:
        if not isinstance(h, dict):
            continue
        post_id = str(h.get("composite_post_id") or "")
        url = f"https://www.facebook.com/{post_id}" if post_id else str(h.get("url") or "")
        title = str(h.get("title") or h.get("article_id") or h.get("mode") or "Facebook Post")
        items.append(
            {
                "platform": "facebook",
                "channel": str(h.get("channel") or "fb"),
                "title": title,
                "url": url,
                "posted_at": str(h.get("posted_at") or ""),
            }
        )

    for p in pins:
        if not isinstance(p, dict):
            continue
        pin_id = str(p.get("pin_id") or "")
        url = f"https://www.pinterest.com/pin/{pin_id}/" if pin_id else str(p.get("url") or "")
        title = str(p.get("title") or p.get("article_id") or "Pinterest Pin")
        items.append(
            {
                "platform": "pinterest",
                "channel": str(p.get("category") or "pinterest"),
                "title": title,
                "url": url,
                "posted_at": str(p.get("posted_at") or ""),
            }
        )

    for b in bsky:
        if not isinstance(b, dict):
            continue
        uri = str(b.get("uri") or "")
        url = str(b.get("url") or "")
        if not url and uri.startswith("at://"):
            parts = uri.replace("at://", "").split("/")
            if len(parts) >= 3:
                url = f"https://bsky.app/profile/{parts[0]}/post/{parts[-1]}"
        title = str(b.get("title") or b.get("article_id") or "Bluesky Post")
        items.append(
            {
                "platform": "bluesky",
                "channel": "bluesky",
                "title": title,
                "url": url,
                "posted_at": str(b.get("posted_at") or ""),
            }
        )

    items.sort(key=lambda x: x.get("posted_at", ""), reverse=True)
    return items[:limit]


def update_dashboard(notify: bool = False) -> Dict[str, Any]:
    channels = load_json(CHANNELS_JSON, {}).get("channels", [])
    history: List[Dict[str, Any]] = load_json(POSTED_HISTORY_JSON, [])
    pins: List[Dict[str, Any]] = load_json(PINTEREST_POSTED_JSON, [])
    bsky: List[Dict[str, Any]] = load_json(BLUESKY_POSTED_JSON, [])
    replied: List[str] = load_json(DATA_DIR / "replied_comments.json", [])
    strategy_full = load_json(WINNING_STRATEGY_JSON, {})
    strategy = strategy_full.get("channels", {}) if isinstance(strategy_full, dict) else {}
    ehd_state = load_json(EHD_STATE_JSON, {})

    counts = Counter(h.get("channel") for h in history if isinstance(h, dict))
    reels_total = sum(1 for h in history if isinstance(h, dict) and h.get("mode") == "reel")
    photos_total = sum(1 for h in history if isinstance(h, dict) and h.get("mode") == "photo_post")

    ch_rows = []
    for ch in channels:
        code = ch["code"]
        ch_rows.append(
            {
                "code": code,
                "name": ch["name"],
                "mode": ch["mode"],
                "voice": ch.get("voice"),
                "posts_count": counts.get(code, 0),
                "preferred_layout": strategy.get(code, {}).get("preferred_layout", "-"),
            }
        )

    ga4 = fetch_ga4_summary()
    gc = fetch_goatcounter_summary()
    visual_report = load_json(VISUAL_AUDIT_JSON, {})
    visual_qa = None
    if isinstance(visual_report, dict) and visual_report:
        totals = visual_report.get("totals") or {}
        visual_qa = {
            "checked_at": visual_report.get("checked_at", ""),
            "status": visual_report.get("status", "unknown"),
            "pages_audited": int(totals.get("pages_audited", 0)),
            "broken_images": int(totals.get("broken_images", 0)),
            "fallback_images": int(totals.get("fallback_images", 0)),
            "console_and_network_errors": int(totals.get("console_and_network_errors", 0)),
            "mobile_overflow_pages": int(totals.get("mobile_overflow_pages", 0)),
        }

    payload: Dict[str, Any] = {
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "summary": {
            "total_reels_posted": reels_total,
            "total_photo_posts": photos_total,
            "total_pins_posted": len(pins),
            "total_bluesky_posted": len(bsky),
            "total_replies_sent": len(replied),
        },
        "channels": ch_rows,
        "ga4": ga4,
        "goatcounter": gc,
        "ehd_state": ehd_state if isinstance(ehd_state, dict) else {},
        "strategy": strategy_full if isinstance(strategy_full, dict) else {},
        "daily_studio": _build_daily_studio(history, pins, bsky, days=14),
        "recent_activity": _build_recent_activity(history, pins, bsky, limit=25),
    }
    if visual_qa is not None:
        payload["visual_qa"] = visual_qa
    save_json(DASHBOARD_DATA_JSON, payload)

    if notify:
        send_telegram_alert(
            f"[PickStyleGo Studio]\n"
            f"Reels: {reels_total} | EHD Photos: {photos_total} | Pins: {len(pins)} | Bluesky: {len(bsky)}\n"
            f"GA4 7d: {ga4['sessions_7d']} sessions / {ga4['pageviews_7d']} views"
        )
    print(f"[update_dashboard] Updated {DASHBOARD_DATA_JSON.name}.")
    return payload


if __name__ == "__main__":
    update_dashboard(notify=False)

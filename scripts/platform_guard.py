"""Platform-aware algorithm optimization, warmup ramp, spacing, and anti-shadowban guards."""

from __future__ import annotations

import os
import random
import re
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

PLATFORM_ID_FIELD: Dict[str, str] = {
    "facebook": "composite_post_id",
    "instagram": "ig_media_id",
    "tiktok": "tiktok_publish_id",
    "youtube": "youtube_video_id",
    "pinterest": "pin_id",
}

RATE_LIMIT_MARKERS = (
    "429",
    "368",
    "rate limit",
    "ratelimit",
    "too many",
    "spam",
    "temporarily blocked",
    "action blocked",
    "checkpoint",
    "quotaexceeded",
    "quota exceeded",
)

NICHE_HASHTAGS: Dict[str, List[str]] = {
    "beauty": ["#BeautyEdit", "#SkincareRoutine", "#CleanBeauty", "#LuxuryBeauty"],
    "runway": ["#RunwayReport", "#FashionWeek", "#HauteCouture", "#StyleEdit"],
    "shopping": ["#ShopTheEdit", "#LuxuryFinds", "#DesignerBag", "#InvestmentPiece"],
    "style": ["#QuietLuxury", "#StreetStyle", "#CapsuleWardrobe", "#FashionEdit"],
    "culture": ["#FashionCulture", "#ArtAndStyle", "#EditorialEdit", "#ModernTaste"],
    "fashion": ["#FashionEdit", "#QuietLuxury", "#StreetStyle", "#LuxuryFashion"],
}


def _parse_iso_utc(iso_str: str) -> Optional[datetime]:
    raw = (iso_str or "").strip()
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


def get_account_age_days(
    history: List[Dict[str, Any]],
    platform: str,
    channel_code: Optional[str] = None,
    now_dt: Optional[datetime] = None,
) -> int:
    """Return days elapsed since the earliest successful post for (platform, channel_code)."""
    id_field = PLATFORM_ID_FIELD.get(platform.lower(), "")
    if not id_field:
        return 0
    now = now_dt or datetime.now(timezone.utc)
    earliest: Optional[datetime] = None
    for entry in history:
        if channel_code and entry.get("channel") != channel_code:
            continue
        if not entry.get(id_field):
            continue
        dt = _parse_iso_utc(str(entry.get("posted_at") or ""))
        if dt and (earliest is None or dt < earliest):
            earliest = dt
    if earliest is None:
        return 0
    return max(0, int((now - earliest).total_seconds() // 86400))


def get_platform_limits(platform: str, age_days: int) -> Tuple[int, float]:
    """Return (max_posts_per_day, min_hours_between_posts) tuned for account warmup safety."""
    p = platform.lower().strip()
    if p == "facebook":
        if age_days <= 2:
            return (2, 5.0)
        if age_days <= 6:
            return (2, 4.0)
        return (4, 3.0)
    if p in ("instagram", "tiktok"):
        if age_days <= 4:
            return (1, 8.0)
        if age_days <= 13:
            return (2, 5.0)
        return (3, 4.0)
    if p == "youtube":
        if age_days <= 6:
            return (2, 6.0)
        return (3, 4.0)
    if p == "pinterest":
        if age_days <= 4:
            return (4, 0.0)
        if age_days <= 13:
            return (6, 0.0)
        return (7, 0.0)
    return (2, 6.0)


def can_post_to_platform(
    history: List[Dict[str, Any]],
    platform: str,
    channel_code: Optional[str] = None,
    now_dt: Optional[datetime] = None,
    env_cap_override: Optional[int] = None,
) -> Tuple[bool, str]:
    """Enforce daily warmup cap and minimum cooldown spacing between posts."""
    p = platform.lower().strip()
    id_field = PLATFORM_ID_FIELD.get(p, "")
    if not id_field:
        return (False, f"unknown platform {platform}")

    now = now_dt or datetime.now(timezone.utc)
    age_days = get_account_age_days(history, p, channel_code=channel_code, now_dt=now)
    warmup_cap, min_hours = get_platform_limits(p, age_days)
    effective_cap = warmup_cap
    if env_cap_override is not None and env_cap_override > 0:
        effective_cap = min(warmup_cap, env_cap_override)

    today_utc = now.strftime("%Y-%m-%d")
    posted_today = 0
    latest_dt: Optional[datetime] = None
    for entry in history:
        if channel_code and entry.get("channel") != channel_code:
            continue
        if not entry.get(id_field):
            continue
        posted_at = str(entry.get("posted_at") or "")
        if posted_at.startswith(today_utc):
            posted_today += 1
        dt = _parse_iso_utc(posted_at)
        if dt and (latest_dt is None or dt > latest_dt):
            latest_dt = dt

    if posted_today >= effective_cap:
        return (
            False,
            f"{p} daily cap reached ({posted_today}/{effective_cap}, age={age_days}d)",
        )

    if min_hours > 0 and latest_dt is not None:
        elapsed_hours = (now - latest_dt).total_seconds() / 3600.0
        if elapsed_hours < min_hours:
            return (
                False,
                f"{p} cooldown active ({elapsed_hours:.1f}h < {min_hours:.1f}h)",
            )

    return (True, "ok")


def is_rate_limit_error(exc: Exception | str) -> bool:
    """Detect API rate-limit, spam block, checkpoint, or quota errors for circuit breaking."""
    msg = str(exc or "").lower()
    return any(marker in msg for marker in RATE_LIMIT_MARKERS)


def build_platform_caption(
    platform: str,
    base_caption: str,
    hook_text: str,
    category: str,
) -> str:
    """Format native, algorithm-safe caption copy per platform (no raw URLs in main caption)."""
    p = platform.lower().strip()
    clean = re.sub(r"https?://\S+", "", base_caption or "").strip()
    clean = re.sub(r"#\w+", "", clean)
    clean = re.sub(r"\s+", " ", clean).strip(" .-\n")
    tags = NICHE_HASHTAGS.get((category or "fashion").strip().lower(), NICHE_HASHTAGS["fashion"])

    if p == "facebook":
        tag_str = " ".join(tags[:3])
        body = clean or (hook_text or "Today's fashion edit from PickStyleGo.")
        return f"{body}\n\n{tag_str}".strip()

    if p == "instagram":
        tag_str = " ".join(tags[:4])
        body = clean or (hook_text or "Today's curated edit.")
        return f"{body}\n\nSave this edit for later ✨\nFull story & shop details via profile link.\n\n{tag_str}".strip()

    if p == "tiktok":
        tag_str = " ".join(tags[:4])
        lead = (hook_text or clean or "Would you wear this trend?").strip()
        if len(lead) > 120:
            lead = lead[:117].rstrip() + "..."
        return f"{lead} — Which look is your favorite? 👇\n\n{tag_str}".strip()

    return clean or (hook_text or "")


COMMERCE_INTENT_KEYWORDS = (
    "bag", "tote", "sneaker", "serum", "peptide", "led", "blush", "lip",
    "perfume", "fragrance", "skincare", "makeup", "coat", "cashmere", "jacket",
    "jogger", "legging", "gift", "edit", "worth buying", "routine", "wardrobe",
    "dior", "vuori", "lululemon", "rhode", "laneige", "currentbody", "niod",
    "misela", "adidas", "samba", "quiet luxury", "best", "shop",
)


def score_commerce_intent(article: Dict[str, Any]) -> int:
    """Rank articles by ShopMy affiliate conversion potential for Pinterest & Reels."""
    art_id = str(article.get("id") or "").strip().lower()
    cat = str(article.get("category") or "").strip().lower()
    hay = f"{article.get('title', '')} {article.get('excerpt', '')}".lower()

    score = 0
    if art_id.startswith("shopmy-"):
        score += 50
    if cat in ("shopping", "beauty"):
        score += 25
    elif cat in ("fashion", "style"):
        score += 15

    kw_points = 0
    for kw in COMMERCE_INTENT_KEYWORDS:
        if kw in hay:
            kw_points += 10
            if kw_points >= 60:
                break
    return score + kw_points


def human_jitter(min_s: float = 8.0, max_s: float = 16.0) -> None:
    """Random human-like delay between consecutive API actions (no-op if DISABLE_JITTER=1)."""
    if os.environ.get("DISABLE_JITTER", "").strip() == "1":
        return
    lo = max(0.0, float(min_s))
    hi = max(lo, float(max_s))
    if hi > 0:
        time.sleep(random.uniform(lo, hi))

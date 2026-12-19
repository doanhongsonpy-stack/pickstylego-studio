"""Daily Pinterest Publisher: 6-8 clean 1000x1500 Pin cards/day with ~480-char SEO descriptions."""

from __future__ import annotations

import base64
import io
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List
from urllib.parse import urlencode

import numpy as np
import requests
from PIL import Image, ImageDraw, ImageFont

MAX_PINS_PER_COMMERCE_ARTICLE = 3
REPIN_COOLDOWN_DAYS = 7

from composio_fb import ComposioFacebookClient
from config import (
    FONTS_DIR,
    NEWS_FEED_JSON_URL,
    PINTEREST_POSTED_JSON,
    load_json,
    save_json,
)
from gemini_client import GeminiClient
from platform_guard import (
    get_account_age_days,
    get_platform_limits,
    human_jitter,
    is_rate_limit_error,
    score_commerce_intent,
)

# PickStyleGo Monochrome Luxury Palette
NAVY = (0, 0, 0)              # #000000
TERRACOTTA = (196, 168, 114)  # #C4A872
CREAM = (255, 255, 255)       # #FFFFFF

DEFAULT_NEWS_FALLBACK_URL = (
    "https://raw.githubusercontent.com/doanhongsonpy-stack/pickstylego-web/main/data/news.json"
)
RAW_WEB_BASE_URL = "https://raw.githubusercontent.com/doanhongsonpy-stack/pickstylego-web/main/"

CATEGORY_BADGES: Dict[str, tuple[str, tuple[int, int, int]]] = {
    "beauty": ("BEAUTY & SKINCARE", TERRACOTTA),
    "shopping": ("SHOP THE EDIT", TERRACOTTA),
    "runway": ("RUNWAY", NAVY),
    "culture": ("CULTURE", NAVY),
    "style": ("STYLE GUIDE", NAVY),
    "fashion": ("FASHION & BAGS", NAVY),
}

FONT_CANDIDATES: Dict[str, List[str]] = {
    "serif": [
        str(FONTS_DIR / "Merriweather-Bold.ttf"),
        "/usr/share/fonts/truetype/liberation/LiberationSerif-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf",
        "C:/Windows/Fonts/georgiab.ttf",
        "C:/Windows/Fonts/timesbd.ttf",
    ],
    "sans": [
        str(FONTS_DIR / "Inter-Bold.ttf"),
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        "C:/Windows/Fonts/arialbd.ttf",
        "C:/Windows/Fonts/segoeuib.ttf",
    ],
}


def _load_font(style: str, size: int) -> ImageFont.FreeTypeFont:
    for path in FONT_CANDIDATES.get(style, FONT_CANDIDATES["sans"]):
        p = Path(path)
        if p.exists():
            try:
                return ImageFont.truetype(str(p), size=size)
            except Exception:
                continue
    raise RuntimeError(f"No valid TrueType font found for style '{style}'. Check assets/fonts/.")


def _wrap_text_px(
    draw: ImageDraw.ImageDraw,
    text: str,
    font: ImageFont.FreeTypeFont,
    max_width: int,
    max_lines: int = 4,
) -> List[str]:
    words = (text or "").strip().split()
    if not words:
        return []
    lines: List[str] = []
    cur = ""
    for word in words:
        candidate = f"{cur} {word}".strip() if cur else word
        bbox = draw.textbbox((0, 0), candidate, font=font)
        if (bbox[2] - bbox[0]) <= max_width:
            cur = candidate
        else:
            if cur:
                lines.append(cur)
                if len(lines) >= max_lines:
                    return lines
            cur = word
    if cur and len(lines) < max_lines:
        lines.append(cur)
    return lines[:max_lines]


def _crop_cover_image(photo_bytes: bytes, target_w: int, target_h: int) -> Image.Image:
    with Image.open(io.BytesIO(photo_bytes)) as photo:
        photo = photo.convert("RGB")
        scale = max(target_w / photo.width, target_h / photo.height)
        resized = photo.resize(
            (int(photo.width * scale) + 2, int(photo.height * scale) + 2),
            Image.Resampling.LANCZOS,
        )
        left = max(0, (resized.width - target_w) // 2)
        top = max(0, (resized.height - target_h) // 2)
        return resized.crop((left, top, left + target_w, top + target_h))


def _build_pin_card_bytes(
    photo_bytes: bytes,
    title: str,
    category: str,
    variant: int = 0,
) -> bytes:
    """Create crisp 1000x1500 vertical Pin card using 3 rotating PickStyleGo templates."""
    v = int(variant) % 3
    cat_key = (category or "fashion").strip().lower()
    badge_txt, badge_color = CATEGORY_BADGES.get(cat_key, ("FASHION & BAGS", NAVY))

    if v == 1:
        # Template 1: Full-Bleed Magazine Cover
        hero = _crop_cover_image(photo_bytes, 1000, 1500).convert("RGBA")
        arr = np.zeros((1500, 1000, 4), dtype=np.uint8)
        top_end = 260
        ys_top = np.arange(0, top_end, dtype=np.float32)
        arr[:top_end, :, 3] = np.clip(((1.0 - ys_top / top_end) ** 1.4) * 145.0, 0, 145).astype(np.uint8)[:, None]
        grad_start = 760
        ys = np.arange(grad_start, 1500, dtype=np.float32)
        t = (ys - grad_start) / float(1500 - grad_start)
        arr[grad_start:, :, 3] = np.clip((t ** 1.25) * 245.0, 0, 245).astype(np.uint8)[:, None]
        canvas = Image.alpha_composite(hero, Image.fromarray(arr, mode="RGBA")).convert("RGB")
        draw = ImageDraw.Draw(canvas)
        draw.rectangle([(34, 34), (966, 1466)], outline=TERRACOTTA, width=2)

        kicker_txt = "THE EDIT  •  PICKSTYLEGO"
        kicker_font = _load_font("sans", 24)
        kb = draw.textbbox((0, 0), kicker_txt, font=kicker_font)
        kw, kh = kb[2] - kb[0], kb[3] - kb[1]
        pw, ph = kw + 56, kh + 28
        px0 = (1000 - pw) // 2
        draw.rounded_rectangle([(px0, 74), (px0 + pw, 74 + ph)], radius=999, fill=NAVY, outline=TERRACOTTA, width=2)
        draw.text((px0 + 28, 74 + (ph - kh) // 2 - kb[1]), kicker_txt, fill=TERRACOTTA, font=kicker_font)

        title_font = _load_font("serif", 66)
        lines = _wrap_text_px(draw, title.upper(), title_font, 840, max_lines=4)
        if len(lines) > 3:
            title_font = _load_font("serif", 58)
            lines = _wrap_text_px(draw, title.upper(), title_font, 840, max_lines=4)
        step = (draw.textbbox((0, 0), "Ag", font=title_font)[3] - draw.textbbox((0, 0), "Ag", font=title_font)[1]) + 18
        y = 1350 - len(lines) * step
        draw.rounded_rectangle([(430, y - 34), (570, y - 28)], radius=3, fill=TERRACOTTA)
        for ln in lines:
            lb = draw.textbbox((0, 0), ln, font=title_font)
            draw.text(((1000 - (lb[2] - lb[0])) // 2, y), ln, fill=CREAM, font=title_font)
            y += step
        ft_font = _load_font("sans", 24)
        fb = draw.textbbox((0, 0), badge_txt, font=ft_font)
        draw.text(((1000 - (fb[2] - fb[0])) // 2, 1392), badge_txt, fill=TERRACOTTA, font=ft_font)
    elif v == 2:
        # Template 2: Dark Luxury Editorial Card
        canvas = Image.new("RGB", (1000, 1500), NAVY)
        hero = _crop_cover_image(photo_bytes, 880, 820)
        canvas.paste(hero, (60, 60))
        draw = ImageDraw.Draw(canvas)
        draw.rectangle([(56, 56), (944, 884)], outline=TERRACOTTA, width=2)
        draw.line([(60, 922), (940, 922)], fill=TERRACOTTA, width=3)
        draw.line([(60, 932), (940, 932)], fill=TERRACOTTA, width=1)

        title_font = _load_font("serif", 60)
        lines = _wrap_text_px(draw, title, title_font, 880, max_lines=4)
        if len(lines) > 3:
            title_font = _load_font("serif", 54)
            lines = _wrap_text_px(draw, title, title_font, 880, max_lines=4)
        step = (draw.textbbox((0, 0), "Ag", font=title_font)[3] - draw.textbbox((0, 0), "Ag", font=title_font)[1]) + 16
        y = 978
        for ln in lines[:4]:
            draw.text((60, y), ln, fill=CREAM, font=title_font)
            y += step

        pill_txt = "EDITOR'S PICK  •  PICKSTYLEGO.COM"
        pf = _load_font("sans", 24)
        pb = draw.textbbox((0, 0), pill_txt, font=pf)
        pw, ph = (pb[2] - pb[0]) + 52, (pb[3] - pb[1]) + 28
        draw.rounded_rectangle([(60, 1384), (60 + pw, 1384 + ph)], radius=999, fill=TERRACOTTA)
        draw.text((86, 1384 + (ph - (pb[3] - pb[1])) // 2 - pb[1]), pill_txt, fill=NAVY, font=pf)
    else:
        # Template 0: Classic White Editorial Card
        hero = _crop_cover_image(photo_bytes, 1000, 860)
        canvas = Image.new("RGB", (1000, 1500), CREAM)
        canvas.paste(hero, (0, 0))
        draw = ImageDraw.Draw(canvas)
        draw.rectangle([(0, 860), (1000, 872)], fill=TERRACOTTA)
        draw.rectangle([(0, 872), (1000, 1500)], fill=CREAM)

        badge_font = _load_font("sans", 30)
        b_box = draw.textbbox((0, 0), badge_txt, font=badge_font)
        pill_w = (b_box[2] - b_box[0]) + 48
        pill_h = 54
        pill_x, pill_y = 60, 908
        draw.rounded_rectangle(
            [(pill_x, pill_y), (pill_x + pill_w, pill_y + pill_h)],
            radius=12,
            fill=badge_color,
        )
        draw.text((pill_x + 24, pill_y + 11), badge_txt, fill=CREAM, font=badge_font)

        title_font = _load_font("serif", 64)
        lines = _wrap_text_px(draw, title, title_font, 880, max_lines=5)
        if len(lines) > 4:
            title_font = _load_font("serif", 58)
            lines = _wrap_text_px(draw, title, title_font, 880, max_lines=4)
        line_box = draw.textbbox((0, 0), "Ag", font=title_font)
        line_step = (line_box[3] - line_box[1]) + 16
        y = 994
        for ln in lines[:4]:
            draw.text((60, y), ln, fill=NAVY, font=title_font)
            y += line_step

        draw.line([(60, 1392), (940, 1392)], fill=NAVY, width=2)
        footer_font = _load_font("sans", 28)
        draw.text((60, 1418), "PICKSTYLEGO.COM", fill=TERRACOTTA, font=footer_font)

    buf = io.BytesIO()
    canvas.save(buf, format="JPEG", quality=90, optimize=True)
    return buf.getvalue()


def _fetch_articles() -> List[Dict[str, Any]]:
    """Fetch articles from NEWS_FEED_JSON_URL with GitHub raw fallback before DNS cutover."""
    fallback_url = os.environ.get("NEWS_FEED_FALLBACK_URL", DEFAULT_NEWS_FALLBACK_URL).strip()
    urls = [u for u in (NEWS_FEED_JSON_URL, fallback_url) if u]
    for url in dict.fromkeys(urls):
        try:
            resp = requests.get(url, timeout=20)
            if not resp.ok:
                continue
            data = resp.json()
            articles = data.get("articles", [])
            if isinstance(articles, list) and articles:
                return articles
        except Exception as exc:
            print(f"[publish_pinterest] Feed fetch warning ({url}): {exc}")
    return []


def _download_image_bytes(image_url: str) -> bytes:
    """Download hero image with GitHub raw fallback for pickstylego.com URLs."""
    candidates = [image_url]
    if image_url.startswith("https://pickstylego.com/"):
        candidates.append(
            image_url.replace("https://pickstylego.com/", RAW_WEB_BASE_URL, 1)
        )
    last_err: Exception | None = None
    for candidate in candidates:
        try:
            resp = requests.get(candidate, timeout=20)
            resp.raise_for_status()
            if resp.content:
                return resp.content
        except Exception as exc:
            last_err = exc
    raise RuntimeError(f"Failed to download Pin image from {image_url}: {last_err}")


def _parse_iso_dt(iso_str: str) -> datetime | None:
    raw = (iso_str or "").strip()
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
    except Exception:
        return None


def _select_pin_candidates(
    articles: List[Dict[str, Any]],
    posted: List[Dict[str, Any]],
    now_utc: datetime,
) -> List[tuple[Dict[str, Any], int]]:
    """Select eligible (article, variant) pairs: up to 3 variants spaced 7+ days for ShopMy/commerce articles."""
    prior: Dict[str, Dict[str, Any]] = {}
    for p in posted:
        aid = str(p.get("article_id") or "")
        if not aid:
            continue
        info = prior.setdefault(aid, {"count": 0, "latest_dt": None})
        info["count"] += 1
        dt = _parse_iso_dt(str(p.get("posted_at") or ""))
        if dt and (info["latest_dt"] is None or dt > info["latest_dt"]):
            info["latest_dt"] = dt

    candidates: List[tuple[int, int, int, Dict[str, Any], int]] = []
    for idx, art in enumerate(articles):
        aid = str(art.get("id") or "")
        if not aid:
            continue
        score = score_commerce_intent(art)
        info = prior.get(aid)
        if not info:
            variant = 0
        elif (
            score >= 50
            and info["count"] < MAX_PINS_PER_COMMERCE_ARTICLE
            and info["latest_dt"] is not None
            and (now_utc - info["latest_dt"]).days >= REPIN_COOLDOWN_DAYS
        ):
            variant = int(info["count"])
        else:
            continue
        candidates.append((score, 1 if variant == 0 else 0, -idx, art, variant))

    candidates.sort(key=lambda x: (x[0], x[1], x[2]), reverse=True)
    return [(art, variant) for _, _, _, art, variant in candidates]


def _build_pin_card_base64(image_url: str, title: str, category: str, variant: int = 0) -> str:
    """Download hero image and encode 1000x1500 vertical Pin card as base64."""
    img_bytes = _download_image_bytes(image_url)
    return base64.b64encode(_build_pin_card_bytes(img_bytes, title, category, variant=variant)).decode("ascii")


def publish_daily_pins(target_pins: int = 7) -> int:
    env_target = os.environ.get("PINTEREST_TARGET_PINS", "").strip()
    composio_account = os.environ.get("COMPOSIO_PINTEREST_ACCOUNT", "").strip()
    composio_client = ComposioFacebookClient()
    use_composio = bool(composio_account and composio_client.is_configured())
    token = os.environ.get("PINTEREST_ACCESS_TOKEN", "").strip()

    board_fashion = (
        os.environ.get("PINTEREST_BOARD_ID_FASHION", "").strip()
        or os.environ.get("PINTEREST_BOARD_ID_PET", "").strip()
    )
    board_beauty = (
        os.environ.get("PINTEREST_BOARD_ID_BEAUTY", "").strip()
        or os.environ.get("PINTEREST_BOARD_ID_HOME", "").strip()
    )
    if (not use_composio and not token) or (not board_fashion and not board_beauty):
        print(
            "[publish_pinterest] Missing Composio/Pinterest credentials or board IDs; skipping."
        )
        return 0

    posted: List[Dict[str, Any]] = load_json(PINTEREST_POSTED_JSON, [])
    now_utc = datetime.now(timezone.utc)
    today_utc = now_utc.strftime("%Y-%m-%d")
    age_days = get_account_age_days(posted, "pinterest", now_dt=now_utc)
    warmup_cap, _ = get_platform_limits("pinterest", age_days)
    requested_target = int(env_target) if env_target else target_pins
    daily_limit = min(warmup_cap, requested_target)
    posted_today = sum(1 for p in posted if p.get("pin_id") and str(p.get("posted_at") or "").startswith(today_utc))
    remaining_quota = max(0, daily_limit - posted_today)
    if remaining_quota <= 0:
        print(f"[publish_pinterest] Daily warmup quota reached ({posted_today}/{daily_limit}, age={age_days}d).")
        return 0

    articles = _fetch_articles()
    if not articles:
        print("[publish_pinterest] No articles fetched from primary or fallback feed.")
        return 0

    candidates = _select_pin_candidates(articles, posted, now_utc)
    if not candidates:
        print("[publish_pinterest] No eligible fresh or cooldown-ready articles to pin.")
        return 0
    print(
        f"[publish_pinterest] Selected {len(candidates)} Multi-Pin candidates "
        f"(top={candidates[0][0].get('id')} v{candidates[0][1] + 1} score={score_commerce_intent(candidates[0][0])})."
    )

    gemini = GeminiClient()
    created = 0
    for art, variant in candidates:
        if created >= remaining_quota:
            break

        cat = str(art.get("category") or "fashion").strip().lower()
        board_id = (board_beauty or board_fashion) if cat == "beauty" else (board_fashion or board_beauty)
        if not board_id:
            continue

        pin_title = art["title"]
        seo_desc = f"{art['title']} — {art.get('excerpt', '')}"
        if gemini.has_keys():
            try:
                if variant > 0:
                    res = gemini.generate_json(
                        f"Create a fresh alternative Pinterest hook title (max 88 chars) and SEO description (440-490 chars) for U.S. readers.\n"
                        f"Original Title: {art['title']}\nSummary: {art.get('excerpt', '')}\n"
                        f"Angle: Highlight a distinct search angle (variant #{variant + 1}, e.g. styling tip, gift edit, or quiet-luxury staple).\n"
                        f'Return JSON: {{"title": "...", "description": "..."}}',
                        max_output_tokens=1024,
                        temperature=0.6,
                    )
                    if res.get("title"):
                        pin_title = str(res["title"]).strip()[:95]
                    seo_desc = str(res.get("description") or seo_desc).strip()[:495]
                else:
                    res = gemini.generate_json(
                        f"Write a Pinterest SEO description between 440 and 490 characters for U.S. readers.\n"
                        f"Title: {art['title']}\nSummary: {art.get('excerpt', '')}\n"
                        f"Include 4 relevant keywords naturally and end with a gentle save-for-later call to action.\n"
                        f'Return JSON: {{"description": "..."}}',
                        max_output_tokens=1024,
                        temperature=0.4,
                    )
                    seo_desc = res["description"].strip()[:495]
            except Exception:
                pass

        sep = "&" if "?" in art["url"] else "?"
        utm_qs = urlencode({
            "utm_source": "pinterest",
            "utm_medium": "pin",
            "utm_campaign": cat,
            "utm_content": f"pin_v{variant + 1}",
        })
        utm_link = f"{art['url']}{sep}{utm_qs}"

        try:
            img_b64 = _build_pin_card_base64(art["image_url"], pin_title, cat, variant=variant)
            pin_payload: Dict[str, Any] = {
                "board_id": board_id,
                "title": pin_title[:100],
                "description": seo_desc[:800],
                "alt_text": pin_title[:500],
                "link": utm_link,
                "media_source": {
                    "source_type": "image_base64",
                    "content_type": "image/jpeg",
                    "data": img_b64,
                },
            }

            pin_id = ""
            if use_composio:
                res_data = composio_client.execute_action(
                    "PINTEREST_CREATE_PIN",
                    pin_payload,
                    account=composio_account,
                )
                pin_id = str(res_data.get("id") or res_data.get("pin_id") or "")
            else:
                resp = requests.post(
                    "https://api.pinterest.com/v5/pins",
                    headers={
                        "Authorization": f"Bearer {token}",
                        "Content-Type": "application/json",
                    },
                    json=pin_payload,
                    timeout=30,
                )
                if not resp.ok:
                    err_msg = f"API error {resp.status_code}: {resp.text[:200]}"
                    print(f"[publish_pinterest] {err_msg}")
                    if is_rate_limit_error(err_msg):
                        print("[platform_guard] Circuit breaker TRIPPED for pinterest; stopping run.")
                        break
                    continue
                pin_id = str(resp.json().get("id", ""))

            posted.append(
                {
                    "article_id": art["id"],
                    "pin_id": pin_id,
                    "board_id": board_id,
                    "category": cat,
                    "variant": variant,
                    "via": "composio" if use_composio else "pinterest_v5",
                    "posted_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                }
            )
            created += 1
            if created < remaining_quota:
                human_jitter(20, 40)
        except Exception as exc:
            print(f"[publish_pinterest] Failed to create Pin for {art.get('id')}: {exc}")
            if is_rate_limit_error(exc):
                print("[platform_guard] Circuit breaker TRIPPED for pinterest; stopping run.")
                break

    save_json(PINTEREST_POSTED_JSON, posted[-2000:])
    print(f"[publish_pinterest] Created {created} Pins.")
    return created


if __name__ == "__main__":
    publish_daily_pins()

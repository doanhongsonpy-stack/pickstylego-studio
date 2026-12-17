"""Daily Pinterest Publisher: 6-8 clean 1000x1500 Pin cards/day with ~480-char SEO descriptions."""

from __future__ import annotations

import base64
import io
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List
from urllib.parse import urlencode

import requests
from PIL import Image, ImageDraw, ImageFont

from config import (
    FONTS_DIR,
    NEWS_FEED_JSON_URL,
    PINTEREST_POSTED_JSON,
    load_json,
    save_json,
)
from gemini_client import GeminiClient

# PickStyleGo Monochrome Luxury Palette
NAVY = (0, 0, 0)           # #000000
TERRACOTTA = (196, 168, 114)  # #C4A872
CREAM = (255, 255, 255)    # #FFFFFF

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


def _build_pin_card_bytes(photo_bytes: bytes, title: str, category: str) -> bytes:
    """Create crisp 1000x1500 vertical Pin card in PickStyleGo palette."""
    with Image.open(io.BytesIO(photo_bytes)) as photo:
        photo = photo.convert("RGB")
        target_w, photo_h = 1000, 860
        scale = max(target_w / photo.width, photo_h / photo.height)
        resized = photo.resize(
            (int(photo.width * scale), int(photo.height * scale)),
            Image.Resampling.LANCZOS,
        )
        left = (resized.width - target_w) // 2
        top = (resized.height - photo_h) // 2
        hero = resized.crop((left, top, left + target_w, top + photo_h))

    canvas = Image.new("RGB", (1000, 1500), CREAM)
    canvas.paste(hero, (0, 0))

    draw = ImageDraw.Draw(canvas)
    # Terracotta divider strip between photo and Cream card
    draw.rectangle([(0, 860), (1000, 872)], fill=TERRACOTTA)
    draw.rectangle([(0, 872), (1000, 1500)], fill=CREAM)

    badge_font = _load_font("sans", 30)
    badge_txt = "PETS & VET CARE" if category == "pet" else "HOME & LIVING"
    badge_color = NAVY if category == "pet" else TERRACOTTA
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

    # Headline (58px-64px Merriweather Bold in Navy)
    max_text_w = 880  # x=60..940
    title_font = _load_font("serif", 64)
    lines = _wrap_text_px(draw, title, title_font, max_text_w, max_lines=5)
    if len(lines) > 4:
        title_font = _load_font("serif", 58)
        lines = _wrap_text_px(draw, title, title_font, max_text_w, max_lines=4)

    line_box = draw.textbbox((0, 0), "Ag", font=title_font)
    line_step = (line_box[3] - line_box[1]) + 16
    y = 994
    for ln in lines[:4]:
        draw.text((60, y), ln, fill=NAVY, font=title_font)
        y += line_step

    # Footer bar
    draw.line([(60, 1392), (940, 1392)], fill=NAVY, width=2)
    footer_font = _load_font("sans", 28)
    draw.text((60, 1418), "PICKSTYLEGO.COM", fill=TERRACOTTA, font=footer_font)

    buf = io.BytesIO()
    canvas.save(buf, format="JPEG", quality=90, optimize=True)
    return buf.getvalue()


def _build_pin_card_base64(image_url: str, title: str, category: str) -> str:
    """Download hero image and encode 1000x1500 vertical Pin card as base64."""
    resp = requests.get(image_url, timeout=20)
    resp.raise_for_status()
    return base64.b64encode(_build_pin_card_bytes(resp.content, title, category)).decode("ascii")


def publish_daily_pins(target_pins: int = 7) -> int:
    token = os.environ.get("PINTEREST_ACCESS_TOKEN", "").strip()
    board_fashion = (
        os.environ.get("PINTEREST_BOARD_ID_FASHION", "").strip()
        or os.environ.get("PINTEREST_BOARD_ID_PET", "").strip()
    )
    board_beauty = (
        os.environ.get("PINTEREST_BOARD_ID_BEAUTY", "").strip()
        or os.environ.get("PINTEREST_BOARD_ID_HOME", "").strip()
    )
    if not token or (not board_fashion and not board_beauty):
        print("[publish_pinterest] Missing PINTEREST_ACCESS_TOKEN or board IDs; skipping.")
        return 0

    posted: List[Dict[str, Any]] = load_json(PINTEREST_POSTED_JSON, [])
    posted_ids = {p.get("article_id") for p in posted}
    articles = requests.get(NEWS_FEED_JSON_URL, timeout=20).json().get("articles", [])
    gemini = GeminiClient()

    created = 0
    for art in articles:
        if created >= target_pins:
            break
        if art.get("id") in posted_ids:
            continue

        cat = art.get("category", "fashion")
        if cat == "beauty":
            board_id = board_beauty or board_fashion
        else:
            board_id = board_fashion or board_beauty
        if not board_id:
            continue

        seo_desc = f"{art['title']} — {art.get('excerpt', '')}"
        if gemini.has_keys():
            try:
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

        utm_link = f"{art['url']}?{urlencode({'utm_source': 'pinterest', 'utm_medium': 'pin', 'utm_campaign': cat})}"
        img_b64 = _build_pin_card_base64(art["image_url"], art["title"], cat)

        resp = requests.post(
            "https://api.pinterest.com/v5/pins",
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            },
            json={
                "board_id": board_id,
                "title": art["title"][:100],
                "description": seo_desc,
                "link": utm_link,
                "media_source": {
                    "source_type": "image_base64",
                    "content_type": "image/jpeg",
                    "data": img_b64,
                },
            },
            timeout=30,
        )
        if resp.ok:
            posted.append(
                {
                    "article_id": art["id"],
                    "pin_id": resp.json().get("id", ""),
                    "category": cat,
                    "posted_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                }
            )
            posted_ids.add(art["id"])
            created += 1
        else:
            print(f"[publish_pinterest] API error {resp.status_code}: {resp.text[:200]}")

    save_json(PINTEREST_POSTED_JSON, posted[-2000:])
    print(f"[publish_pinterest] Created {created} Pins.")
    return created


if __name__ == "__main__":
    publish_daily_pins()

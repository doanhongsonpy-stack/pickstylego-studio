"""Render 1080x1920 Editorial Full-Bleed Reels with 3-beat timing, dynamic keyword captions, and Kokoro audio."""

from __future__ import annotations

import io
import os
import re
import subprocess
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np
import requests
from PIL import Image, ImageDraw, ImageFont

from config import ASSETS_DIR, FONTS_DIR, TMP_DIR

HOOK_DURATION = 3.2
LUXURY_XFADES = ("smoothleft", "fadeblack", "wipeleft", "smoothright", "fade")
RAW_WEB_BASE_URL = "https://raw.githubusercontent.com/doanhongsonpy-stack/pickstylego-web/main/"

LAYOUT_STYLES = (
    "split_headline",
    "alert_banner",
    "caption_card",
    "checklist_overlay",
)

# PickStyleGo Monochrome Luxury Palette: Black #000000, Charcoal #141414, Champagne Gold #C4A872, White #FFFFFF
NAVY = (0, 0, 0)
TERRACOTTA = (20, 20, 20)
WARM_GOLD = (196, 168, 114)
CREAM = (255, 255, 255)
WHITE = (255, 255, 255)

STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "but", "by", "can", "do", "for",
    "from", "get", "has", "have", "how", "if", "in", "into", "is", "it", "its",
    "just", "more", "most", "not", "of", "on", "or", "out", "over", "so", "that",
    "the", "their", "them", "then", "there", "these", "this", "to", "up", "was",
    "what", "when", "which", "who", "why", "will", "with", "you", "your",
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
    max_lines: int = 3,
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


def _measure_line_height(draw: ImageDraw.ImageDraw, font: ImageFont.FreeTypeFont, spacing: int = 12) -> int:
    bbox = draw.textbbox((0, 0), "Ag", font=font)
    return (bbox[3] - bbox[1]) + spacing


CHANNEL_SUBLABELS: Dict[str, str] = {
    "PSG": "FASHION",
    "RUNWAY": "RUNWAY",
    "BEAUTY": "BEAUTY",
    "STYLE": "STYLE",
    "SHOP": "THE EDIT",
    "LOOKBOOK": "LOOKBOOK",
}


def _create_brand_seal(size: int) -> Image.Image:
    """Render 2x-supersampled monochrome PickStyleGo 'P' monogram seal with Champagne Gold border."""
    s = size * 2
    seal = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(seal)
    pad = max(2, s // 24)
    d.rounded_rectangle(
        [(pad, pad), (s - pad, s - pad)],
        radius=int(s * 0.20),
        fill=(*NAVY, 255),
        outline=(*WARM_GOLD, 245),
        width=max(3, s // 24),
    )
    inner_pad = pad + max(4, s // 14)
    d.rounded_rectangle(
        [(inner_pad, inner_pad), (s - inner_pad, s - inner_pad)],
        radius=int(s * 0.14),
        outline=(*WARM_GOLD, 110),
        width=max(1, s // 48),
    )
    mono_font = _load_font("serif", int(s * 0.56))
    lb = d.textbbox((0, 0), "P", font=mono_font)
    lw, lh = lb[2] - lb[0], lb[3] - lb[1]
    tx = (s - lw) / 2 - lb[0]
    ty = (s - lh) / 2 - lb[1] - s * 0.02
    d.text((tx, ty), "P", fill=(*WHITE, 255), font=mono_font)
    return seal.resize((size, size), Image.Resampling.LANCZOS)


def _create_watermark_png(channel_code: str, channel_name: str, out_png: Path) -> Path:
    """Top-left 2x-supersampled magazine broadcast bug (~88% opacity) inside safe zone."""
    label = (channel_code or "").strip().upper()
    if not label:
        words = [w[0] for w in (channel_name or "CHD").split() if w]
        label = "".join(words[:3]).upper() or "CHD"
    sub_label = CHANNEL_SUBLABELS.get(label, "JOURNAL")

    # Build at 2x resolution for crisp anti-aliased pill, seal & serif typography
    scale = 2
    h = 74 * scale
    seal_sz = 48 * scale
    seal = _create_brand_seal(seal_sz)

    mono_font = _load_font("serif", 25 * scale)
    sub_font = _load_font("sans", 11 * scale)

    tmp_draw = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
    mb = tmp_draw.textbbox((0, 0), label, font=mono_font)
    sb = tmp_draw.textbbox((0, 0), sub_label, font=sub_font)
    text_w = max(mb[2] - mb[0], sb[2] - sb[0])

    pad_l = 13 * scale
    gap = 12 * scale
    pad_r = 18 * scale
    w = pad_l + seal_sz + gap + text_w + pad_r

    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Frosted deep-navy pill with hairline cream border
    draw.rounded_rectangle(
        [(1, 1), (w - 2, h - 2)],
        radius=18 * scale,
        fill=(*NAVY, 204),
        outline=(*CREAM, 125),
        width=2,
    )

    seal_y = (h - seal_sz) // 2
    img.paste(seal, (pad_l, seal_y), seal)

    tx = pad_l + seal_sz + gap
    mh = mb[3] - mb[1]
    sh = sb[3] - sb[1]
    total_th = mh + (6 * scale) + sh
    ty = (h - total_th) // 2 - mb[1] - (1 * scale)
    draw.text((tx, ty), label, fill=(*CREAM, 245), font=mono_font)
    draw.text((tx, ty + mh + (6 * scale) + mb[1] - sb[1]), sub_label, fill=(232, 196, 168, 240), font=sub_font)

    final_img = img.resize((w // scale, h // scale), Image.Resampling.LANCZOS)
    out_png.parent.mkdir(parents=True, exist_ok=True)
    final_img.save(out_png, format="PNG")
    return out_png


def _create_hook_overlay_png(
    hook_text: str,
    channel_name: str,
    out_png: Path,
) -> Path:
    """Beat 1 (0.0s - 3.2s): Magazine cover framing with top editorial pill + Champagne Gold headline lockup."""
    w, h = 1080, 1920
    arr = np.zeros((h, w, 4), dtype=np.uint8)
    top_end = int(h * 0.22)
    ys_top = np.arange(0, top_end, dtype=np.float32)
    arr[:top_end, :, 3] = np.clip(((1.0 - ys_top / float(top_end)) ** 1.4) * 155.0, 0, 155).astype(np.uint8)[:, None]

    grad_start = int(h * 0.52)
    ys = np.arange(grad_start, h, dtype=np.float32)
    t = (ys - grad_start) / float(h - grad_start)
    arr[grad_start:, :, 3] = np.clip((t ** 1.3) * 242.0, 0, 242).astype(np.uint8)[:, None]

    img = Image.fromarray(arr, mode="RGBA")
    draw = ImageDraw.Draw(img)

    # Top centered luxury editorial pill ("THE EDIT • PICKSTYLEGO")
    kicker_txt = "THE EDIT  •  PICKSTYLEGO"
    kicker_font = _load_font("sans", 22)
    kb = draw.textbbox((0, 0), kicker_txt, font=kicker_font)
    kw, kh = kb[2] - kb[0], kb[3] - kb[1]
    kpill_w, kpill_h = kw + 56, kh + 26
    kx0 = (w - kpill_w) // 2
    ky0 = 230
    draw.rounded_rectangle(
        [(kx0, ky0), (kx0 + kpill_w, ky0 + kpill_h)],
        radius=999,
        fill=(0, 0, 0, 175),
        outline=(*WARM_GOLD, 235),
        width=2,
    )
    draw.text((kx0 + 28, ky0 + (kpill_h - kh) // 2 - kb[1]), kicker_txt, fill=(*WARM_GOLD, 255), font=kicker_font)

    safe_max_w = 880
    page_txt = (channel_name or "PICKSTYLEGO").strip().upper()
    page_font = _load_font("sans", 26)

    title_upper = (hook_text or "").strip().upper()
    hl_font = _load_font("serif", 68)
    lines = _wrap_text_px(draw, title_upper, hl_font, safe_max_w, max_lines=3)
    if len(lines) > 2:
        hl_font = _load_font("serif", 60)
        lines = _wrap_text_px(draw, title_upper, hl_font, safe_max_w, max_lines=3)

    hl_step = _measure_line_height(draw, hl_font, spacing=14)
    block_bottom = 1480
    hl_block_h = max(len(lines), 1) * hl_step
    title_top = block_bottom - hl_block_h
    rule_y = title_top - 24
    page_y = rule_y - 46

    pb = draw.textbbox((0, 0), page_txt, font=page_font)
    pw = pb[2] - pb[0]
    draw.text(((w - pw) // 2 + 2, page_y + 2), page_txt, fill=(0, 0, 0, 195), font=page_font)
    draw.text(((w - pw) // 2, page_y), page_txt, fill=(*CREAM, 248), font=page_font)

    rule_w = 140
    draw.rounded_rectangle(
        [((w - rule_w) // 2, rule_y), ((w + rule_w) // 2, rule_y + 5)],
        radius=3,
        fill=(*WARM_GOLD, 255),
    )

    cy = title_top
    for line in lines:
        lb = draw.textbbox((0, 0), line, font=hl_font)
        lw = lb[2] - lb[0]
        lx = (w - lw) // 2
        draw.text((lx + 3, cy + 3), line, fill=(0, 0, 0, 210), font=hl_font)
        draw.text((lx, cy), line, fill=(*WHITE, 255), font=hl_font)
        cy += hl_step

    bottom_rule_w = 220
    draw.rounded_rectangle(
        [((w - bottom_rule_w) // 2, cy + 16), ((w + bottom_rule_w) // 2, cy + 18)],
        radius=1,
        fill=(*WARM_GOLD, 180),
    )

    out_png.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_png, format="PNG")
    return out_png


def _chunk_caption_words(text: str, min_words: int = 2, max_words: int = 4) -> List[List[str]]:
    raw_words = [w for w in re.split(r"\s+", (text or "").strip()) if w]
    if not raw_words:
        return []
    chunks: List[List[str]] = []
    idx = 0
    n = len(raw_words)
    while idx < n:
        rem = n - idx
        if rem <= max_words:
            take = rem
        elif rem == max_words + 1:
            take = 3
        else:
            take = 3 if (len(chunks) % 2 == 0) else 4
            if take < min_words:
                take = min_words
        chunks.append(raw_words[idx : idx + take])
        idx += take
    return chunks


def _pick_keyword_index(words: List[str]) -> int:
    best_idx = 0
    best_score = -1
    for i, w in enumerate(words):
        clean = re.sub(r"[^A-Za-z0-9]", "", w).lower()
        score = len(clean)
        if any(ch.isdigit() for ch in clean):
            score += 8
        if clean in STOPWORDS or len(clean) <= 2:
            score -= 10
        if score > best_score:
            best_score = score
            best_idx = i
    return best_idx


def _render_subtitle_png(
    words: List[str],
    highlight_color: Tuple[int, int, int],
    out_png: Path,
) -> Path:
    """Render 1080x220 frosted dark pill caption with Champagne Gold keyword highlight."""
    w, h = 1080, 220
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    upper_words = [wd.upper() for wd in words]
    kw_idx = _pick_keyword_index(upper_words)

    font_size = 58
    font = _load_font("sans", font_size)
    space_w = 18
    pad_x = 16
    pad_y = 9
    max_line_w = 820

    while font_size > 36:
        font = _load_font("sans", font_size)
        widths = [draw.textbbox((0, 0), wd, font=font)[2] - draw.textbbox((0, 0), wd, font=font)[0] for wd in upper_words]
        total_w = sum(widths) + space_w * max(len(upper_words) - 1, 0) + pad_x * 2
        if total_w <= max_line_w:
            break
        font_size -= 4

    widths = [draw.textbbox((0, 0), wd, font=font)[2] - draw.textbbox((0, 0), wd, font=font)[0] for wd in upper_words]
    sample_box = draw.textbbox((0, 0), "AG", font=font)
    text_h = sample_box[3] - sample_box[1]
    total_w = sum(widths) + space_w * max(len(upper_words) - 1, 0)

    box_pad_x, box_pad_y = 32, 22
    bg_box = [
        ((w - total_w) // 2 - box_pad_x, (h - text_h) // 2 - box_pad_y),
        ((w + total_w) // 2 + box_pad_x, (h + text_h) // 2 + box_pad_y),
    ]
    draw.rounded_rectangle(
        bg_box,
        radius=24,
        fill=(0, 0, 0, 195),
        outline=(*WARM_GOLD, 165),
        width=2,
    )

    cur_x = (w - total_w) // 2
    text_y = (h - text_h) // 2 - sample_box[1]

    for i, wd in enumerate(upper_words):
        wd_w = widths[i]
        if i == kw_idx:
            pill_box = [
                (cur_x - pad_x, (h - text_h) // 2 - pad_y),
                (cur_x + wd_w + pad_x, (h + text_h) // 2 + pad_y),
            ]
            draw.rounded_rectangle(pill_box, radius=14, fill=(*WARM_GOLD, 255))
            draw.text(
                (cur_x, text_y),
                wd,
                fill=(*NAVY, 255),
                font=font,
            )
        else:
            draw.text(
                (cur_x, text_y),
                wd,
                fill=(*WHITE, 255),
                font=font,
                stroke_width=3,
                stroke_fill=(0, 0, 0, 220),
            )
        cur_x += wd_w + space_w

    out_png.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_png, format="PNG")
    return out_png


def _word_speech_weight(word: str) -> float:
    clean = re.sub(r"[^A-Za-z0-9]", "", word)
    w = max(3.0, len(clean) * 0.65)
    if word.endswith((".", "!", "?")):
        w += 6.5
    elif word.endswith((",", ";", ":")):
        w += 3.5
    return w


def _build_timed_subtitles(
    voiceover_script: str,
    caption_points: List[str],
    audio_duration: float,
    work_dir: Path,
) -> List[Tuple[Path, float, float]]:
    """Beat 2 (3.2s to audio_duration): split speech into 2-4 word punctuation-weighted chunks."""
    source_text = (voiceover_script or "").strip()
    if not source_text:
        source_text = ". ".join(str(p).strip() for p in (caption_points or []) if str(p).strip())
    chunks = _chunk_caption_words(source_text, min_words=2, max_words=4)
    if not chunks or audio_duration <= (HOOK_DURATION + 0.3):
        return []

    chunk_weights = [sum(_word_speech_weight(wd) for wd in c) for c in chunks]
    total_weight = sum(chunk_weights) or 1.0
    timed: List[Tuple[Path, float, float]] = []
    cur_t = 0.0
    sub_idx = 0
    for words, weight in zip(chunks, chunk_weights):
        dur = max(0.45, audio_duration * (weight / total_weight))
        start_t = cur_t
        end_t = min(audio_duration, cur_t + dur)
        cur_t = end_t
        if end_t <= (HOOK_DURATION + 0.05):
            continue
        adj_start = max(HOOK_DURATION, start_t)
        if end_t - adj_start < 0.35:
            continue
        highlight_color = TERRACOTTA if (sub_idx % 2 == 0) else WARM_GOLD
        sub_png = _render_subtitle_png(words, highlight_color, work_dir / f"sub_{sub_idx:03d}.png")
        timed.append((sub_png, adj_start, end_t))
        sub_idx += 1
    return timed


def _create_outro_card_png(
    channel_name: str,
    layout: str,
    out_png: Path,
) -> Path:
    """Beat 3 (final 2.5s): Deep Navy #1E2A38 brand card with Cream headline & white pill CTA."""
    w, h = 1080, 1920
    img = Image.new("RGB", (w, h), NAVY)
    draw = ImageDraw.Draw(img)

    title_lines = (
        ["FRONT ROW REPORT."]
        if layout == "alert_banner"
        else ["FASHION, BEAUTY", "& CULTURE."]
    )
    hl_font = _load_font("serif", 76)
    page_font = _load_font("sans", 34)
    btn_font = _load_font("sans", 28)

    # Centered Brand Seal + Champagne Gold accent line
    seal = _create_brand_seal(84)
    img.paste(seal, ((w - 84) // 2, 608), seal)
    rule_w = 120
    draw.rounded_rectangle([((w - rule_w) // 2, 720), ((w + rule_w) // 2, 726)], radius=3, fill=WARM_GOLD)

    # Large Cream headline
    cy = 770
    hl_step = _measure_line_height(draw, hl_font, spacing=16)
    for line in title_lines:
        lb = draw.textbbox((0, 0), line, font=hl_font)
        lw = lb[2] - lb[0]
        draw.text(((w - lw) // 2, cy), line, fill=CREAM, font=hl_font)
        cy += hl_step

    # Channel name
    page_txt = (channel_name or "PICKSTYLEGO").strip().upper()
    pb = draw.textbbox((0, 0), page_txt, font=page_font)
    pw = pb[2] - pb[0]
    page_y = cy + 22
    draw.text(((w - pw) // 2, page_y), page_txt, fill=(214, 206, 196), font=page_font)

    # Jet Black pill CTA button with Champagne Gold border
    btn_txt = "SHOP THE EDIT & FULL GUIDE IN COMMENTS"
    bb = draw.textbbox((0, 0), btn_txt, font=btn_font)
    bw, bh = bb[2] - bb[0], bb[3] - bb[1]
    btn_w = bw + 72
    btn_h = bh + 44
    bx0 = (w - btn_w) // 2
    by0 = page_y + 92
    draw.rounded_rectangle(
        [(bx0, by0), (bx0 + btn_w, by0 + btn_h)],
        radius=999,
        fill=NAVY,
        outline=WARM_GOLD,
        width=3,
    )
    draw.text((bx0 + 36, by0 + (btn_h - bh) // 2 - bb[1]), btn_txt, fill=WHITE, font=btn_font)

    out_png.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_png, format="PNG")
    return out_png


def _download_cover_bytes(cover_image_url: str) -> bytes:
    url = (cover_image_url or "").strip()
    if not url:
        return b""
    candidates = [url]
    if url.startswith("https://pickstylego.com/"):
        candidates.append(url.replace("https://pickstylego.com/", RAW_WEB_BASE_URL, 1))
    for candidate in candidates:
        try:
            resp = requests.get(candidate, timeout=20)
            if resp.ok and resp.content:
                return resp.content
        except Exception:
            continue
    return b""


def _build_cover_hook_clip(cover_image_url: str, work_dir: Path) -> Optional[Path]:
    """Create a 3.2s Ken Burns zoom-in editorial cover clip from the article's hero image."""
    raw = _download_cover_bytes(cover_image_url)
    if not raw:
        return None
    hi_png = work_dir / "cover_hi.png"
    cover_mp4 = work_dir / "norm_cover.mp4"
    try:
        with Image.open(io.BytesIO(raw)) as im:
            im = im.convert("RGB")
            tw, th = 1296, 2304
            scale = max(tw / im.width, th / im.height)
            resized = im.resize(
                (int(im.width * scale) + 2, int(im.height * scale) + 2),
                Image.Resampling.LANCZOS,
            )
            left = max(0, (resized.width - tw) // 2)
            top = max(0, (resized.height - th) // 2)
            resized.crop((left, top, left + tw, top + th)).save(hi_png, format="PNG")

        total_frames = int(round(HOOK_DURATION * 30))
        subprocess.run(
            [
                "ffmpeg", "-y",
                "-i", str(hi_png),
                "-vf", (
                    f"zoompan=z='min(1.0+0.14*on/{total_frames},1.14)':"
                    f"x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':"
                    f"d={total_frames}:s=1080x1920:fps=30,"
                    "eq=contrast=1.10:saturation=1.08:brightness=-0.02,"
                    "unsharp=5:5:0.45:3:3:0.0,vignette=PI/5,"
                    "settb=AVTB,setsar=1"
                ),
                "-t", str(HOOK_DURATION),
                "-r", "30",
                "-an",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-pix_fmt", "yuv420p",
                str(cover_mp4),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return cover_mp4
    except Exception as exc:
        print(f"[render_reel] Cover hook clip fallback to B-roll: {exc}")
        return None


def render_reel_mp4(
    job_id: str,
    broll_clips: List[Path],
    audio_wav: Path,
    audio_duration: float,
    hook_text: str,
    caption_points: List[str],
    channel_name: str,
    layout: str,
    cover_image_url: str = "",
    voiceover_script: str = "",
    channel_code: str = "",
) -> Path:
    """Render Editorial Full-Bleed 1080x1920 Reel: 0-3.2s animated Hook -> luxury transitions -> 2.5s Outro."""
    if len(broll_clips) < 1:
        raise ValueError("At least 1 B-roll clip is required (3 recommended).")

    work_dir = TMP_DIR / "renders" / job_id
    work_dir.mkdir(parents=True, exist_ok=True)

    # 1. Optional 3.2s Ken Burns article cover hook + 5 editorial color-graded B-roll clips
    xfade_dur = 0.35
    num_broll = 5
    clips_to_use = (broll_clips * num_broll)[:num_broll]
    cover_clip = _build_cover_hook_clip(cover_image_url, work_dir)

    norm_paths: List[Path] = []
    seg_durs: List[float] = []
    if cover_clip and cover_clip.is_file():
        norm_paths.append(cover_clip)
        seg_durs.append(HOOK_DURATION)
        broll_clip_dur = max(
            round((audio_duration + xfade_dur * num_broll - HOOK_DURATION) / num_broll, 2),
            2.5,
        )
    else:
        broll_clip_dur = max(
            round((audio_duration + xfade_dur * (num_broll - 1)) / num_broll, 2),
            2.5,
        )

    base_grade = (
        "scale=1080:1920:force_original_aspect_ratio=increase,crop=1080:1920,"
        "eq=contrast=1.10:saturation=1.08:brightness=-0.02,"
        "unsharp=5:5:0.45:3:3:0.0,vignette=PI/5,fps=30,settb=AVTB,setsar=1"
    )
    for idx, clip in enumerate(clips_to_use):
        norm_out = work_dir / f"norm_{idx}.mp4"
        subprocess.run(
            [
                "ffmpeg", "-y",
                "-stream_loop", "-1",
                "-i", str(clip),
                "-t", str(broll_clip_dur),
                "-vf", base_grade,
                "-r", "30",
                "-an",
                "-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-pix_fmt", "yuv420p",
                str(norm_out),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        norm_paths.append(norm_out)
        seg_durs.append(broll_clip_dur)

    broll_base = work_dir / "broll_base.mp4"
    xfade_cmd: List[str] = ["ffmpeg", "-y"]
    for p in norm_paths:
        xfade_cmd.extend(["-i", str(p)])
    xf_lines: List[str] = [f"[{i}:v]settb=AVTB[s{i}]" for i in range(len(norm_paths))]
    prev_xf = "s0"
    cum_dur = seg_durs[0]
    for i in range(1, len(norm_paths)):
        offset = round(max(0.1, cum_dur - xfade_dur), 3)
        tr = LUXURY_XFADES[(i - 1) % len(LUXURY_XFADES)]
        nxt = f"xf{i}"
        xf_lines.append(
            f"[{prev_xf}][s{i}]xfade=transition={tr}:duration={xfade_dur}:offset={offset}[{nxt}]"
        )
        cum_dur = offset + seg_durs[i]
        prev_xf = nxt
    subprocess.run(
        xfade_cmd
        + [
            "-filter_complex", ";".join(xf_lines),
            "-map", f"[{prev_xf}]",
            "-an",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-pix_fmt", "yuv420p",
            str(broll_base),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    broll_dur = max(audio_duration, cum_dur)

    # 2. Build PNG assets: Watermark + Hook (0-3.2s bright Frame 0 cover) + Dynamic Subtitles (3.2s+)
    watermark_png = _create_watermark_png(channel_code, channel_name, work_dir / "watermark.png")
    hook_png = _create_hook_overlay_png(hook_text, channel_name, work_dir / "hook.png")
    enable_subs = os.environ.get("ENABLE_VIDEO_SUBTITLES", "0").strip().lower() in ("1", "true", "yes")
    if enable_subs:
        sub_items = _build_timed_subtitles(voiceover_script, caption_points, audio_duration, work_dir)
        print(f"[render_reel] Built {len(sub_items)} timed subtitle cards for {job_id}.")
    else:
        sub_items = []
        print(f"[render_reel] Subtitles disabled (clean editorial visual mode) for {job_id}.")

    cmd_overlay: List[str] = ["ffmpeg", "-y", "-i", str(broll_base), "-i", str(watermark_png), "-i", str(hook_png)]
    for sub_png, _, _ in sub_items:
        cmd_overlay.extend(["-i", str(sub_png)])

    filter_lines: List[str] = [
        "[0:v][1:v]overlay=x=56:y=124:eof_action=repeat[v_wm]",
        f"[v_wm][2:v]overlay=x=0:y=0:eof_action=repeat:enable='between(t,0,{HOOK_DURATION:.1f})'[v_0]",
    ]
    prev_label = "v_0"
    for idx, (_, start_t, end_t) in enumerate(sub_items):
        inp_idx = 3 + idx
        next_label = f"v_{idx + 1}"
        filter_lines.append(
            f"[{prev_label}][{inp_idx}:v]overlay=x=0:y=1120:eof_action=repeat:enable='between(t,{start_t:.2f},{end_t:.2f})'[{next_label}]"
        )
        prev_label = next_label

    main_overlayed = work_dir / "main_overlayed.mp4"
    subprocess.run(
        cmd_overlay
        + [
            "-filter_complex", ";".join(filter_lines),
            "-map", f"[{prev_label}]",
            "-an",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-pix_fmt", "yuv420p",
            str(main_overlayed),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    # 3. Beat 3: 2.5s Outro Brand Card (#1E2A38)
    outro_dur = 2.5
    outro_png = _create_outro_card_png(channel_name, layout, work_dir / "outro.png")
    outro_mp4 = work_dir / "outro.mp4"
    subprocess.run(
        [
            "ffmpeg", "-y",
            "-loop", "1",
            "-i", str(outro_png),
            "-t", str(outro_dur),
            "-vf", "scale=1080:1920,fps=30,setsar=1",
            "-an",
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "22", "-pix_fmt", "yuv420p",
            str(outro_mp4),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    # 4. Concat main + outro, overlay top 6px #C85A32 progress bar, mux padded Kokoro audio
    joined_txt = work_dir / "concat_all.txt"
    joined_txt.write_text(
        f"file '{main_overlayed.resolve().as_posix()}'\nfile '{outro_mp4.resolve().as_posix()}'",
        encoding="utf-8",
    )
    joined_mp4 = work_dir / "joined.mp4"
    subprocess.run(
        ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(joined_txt), "-c", "copy", str(joined_mp4)],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    total_dur = broll_dur + outro_dur
    bgm_path = ASSETS_DIR / "music" / "editorial_bed.mp3"
    final_mp4 = work_dir / f"{job_id}_reel.mp4"

    if bgm_path.exists():
        fade_start = max(0.5, total_dur - 1.5)
        fc_final = (
            f"color=c=0xC4A872:s=1080x6:r=30:d={total_dur:.2f}[bar];"
            f"[0:v][bar]overlay=x='-W+(t/{total_dur:.2f})*W':y=0[v];"
            f"[1:a]apad=pad_dur={outro_dur}[vo];"
            f"[2:a]atrim=0:{total_dur:.2f},volume=0.10,afade=t=in:st=0:d=0.6,"
            f"afade=t=out:st={fade_start:.2f}:d=1.5[bgm];"
            f"[vo][bgm]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[aout]"
        )
        final_cmd = [
            "ffmpeg", "-y",
            "-i", str(joined_mp4),
            "-i", str(audio_wav),
            "-stream_loop", "-1", "-i", str(bgm_path),
            "-filter_complex", fc_final,
            "-map", "[v]",
            "-map", "[aout]",
            "-shortest",
            "-c:v", "libx264", "-preset", "medium", "-crf", "23", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "128k",
            str(final_mp4),
        ]
    else:
        final_cmd = [
            "ffmpeg", "-y",
            "-i", str(joined_mp4),
            "-i", str(audio_wav),
            "-filter_complex",
            f"color=c=0xC4A872:s=1080x6:r=30:d={total_dur:.2f}[bar];[0:v][bar]overlay=x='-W+(t/{total_dur:.2f})*W':y=0[v]",
            "-map", "[v]",
            "-map", "1:a",
            "-af", f"apad=pad_dur={outro_dur}",
            "-shortest",
            "-c:v", "libx264", "-preset", "medium", "-crf", "23", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "128k",
            str(final_mp4),
        ]

    subprocess.run(
        final_cmd,
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return final_mp4

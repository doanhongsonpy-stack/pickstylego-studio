"""4x/day Reels automation pipeline across enabled Kokoro-ONNX Facebook Fanpages."""

from __future__ import annotations

import hashlib
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

import requests

from composio_fb import (
    ComposioFacebookClient,
    build_utm_article_url,
    format_composite_post_id,
)
from composio_ig import ComposioInstagramClient, upload_temp_video_url
from composio_tiktok import ComposioTikTokClient
from composio_youtube import ComposioYouTubeClient
from config import (
    CHANNELS_JSON,
    NEWS_FEED_JSON_URL,
    POSTED_HISTORY_JSON,
    TMP_DIR,
    WINNING_STRATEGY_JSON,
    load_json,
    save_json,
)
from fetch_broll import download_broll_clips
from gemini_client import GeminiClient
from platform_guard import (
    build_platform_caption,
    can_post_to_platform,
    human_jitter,
    is_rate_limit_error,
    score_commerce_intent,
)
from render_reel import LAYOUT_STYLES, render_reel_mp4
from tts_kokoro import synthesize_voiceover


def _fetch_latest_news() -> List[Dict[str, Any]]:
    fallback_url = os.environ.get(
        "NEWS_FEED_FALLBACK_URL",
        "https://raw.githubusercontent.com/doanhongsonpy-stack/pickstylego-web/main/data/news.json",
    ).strip()
    urls = [u for u in (NEWS_FEED_JSON_URL, fallback_url) if u]
    last_exc: Optional[Exception] = None
    for url in urls:
        try:
            resp = requests.get(url, timeout=20)
            resp.raise_for_status()
            data = resp.json()
            articles = data.get("articles", [])
            if isinstance(articles, list):
                if url != NEWS_FEED_JSON_URL:
                    print(f"[auto_pipeline] Used fallback news feed: {url}")
                return articles
        except Exception as exc:
            last_exc = exc
            print(f"[auto_pipeline] Feed fetch warning ({url}): {exc}")
    if last_exc:
        raise last_exc
    return []


def _resolve_page_id(ch: Dict[str, Any]) -> str:
    env_name = ch.get("page_id_env", "")
    pid = os.environ.get(env_name, "").strip()
    if not pid and ch.get("code") == "chd":
        pid = os.environ.get("FB_PAGE_ID_PHD", "").strip()
    return pid


def _resolve_ig_account(ch: Dict[str, Any]) -> str:
    env_name = ch.get("ig_account_env", "")
    return os.environ.get(env_name, "").strip() if env_name else ""


def _resolve_tiktok_account(ch: Dict[str, Any]) -> str:
    env_name = ch.get("tiktok_account_env", "")
    return os.environ.get(env_name, "").strip() if env_name else ""


def _resolve_youtube_account(ch: Dict[str, Any]) -> str:
    env_name = ch.get("youtube_account_env", "")
    return os.environ.get(env_name, "").strip() if env_name else ""


def _build_ig_caption(post_caption: str) -> str:
    clean = re.sub(r"https?://\S+", "", post_caption or "").strip()
    clean = re.sub(r"[ \t]+\n", "\n", clean)
    if "bio" not in clean.lower():
        clean = f"{clean}\n\nFull story & shop links in bio!" if clean else "Full story & shop links in bio!"
    return clean


def _pick_candidate_article(
    articles: List[Dict[str, Any]],
    allowed_cats: set[str],
    posted_keys: set[tuple[Any, Any]],
    code: str,
    winning_topics: List[str],
    posted_today_articles: set[str] | None = None,
) -> Optional[Dict[str, Any]]:
    blocked_today = posted_today_articles or set()
    allowed_norm = {str(c).strip().lower() for c in allowed_cats}
    fresh = [
        a
        for a in articles
        if str(a.get("category") or "").strip().lower() in allowed_norm
        and str(a.get("url") or "").startswith("https://pickstylego.com/")
        and (code, a.get("id")) not in posted_keys
        and a.get("id") not in blocked_today
    ]
    if not fresh:
        return None
    topics_lower = [t.lower().strip() for t in (winning_topics or []) if str(t).strip()]
    scored: List[tuple[int, int, Dict[str, Any]]] = []
    for idx, art in enumerate(fresh):
        hay = f"{art.get('title', '')} {art.get('excerpt', '')}".lower()
        topic_hits = sum(1 for kw in topics_lower if kw in hay)
        total_score = score_commerce_intent(art) + topic_hits * 15
        scored.append((total_score, -idx, art))
    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
    return scored[0][2]


def run_reels_pipeline(max_channels_per_run: int | None = None) -> int:
    if max_channels_per_run is None:
        max_channels_per_run = int(os.environ.get("MAX_CHANNELS_PER_RUN", "4"))

    channels_cfg = load_json(CHANNELS_JSON, {}).get("channels", [])
    strategy = load_json(WINNING_STRATEGY_JSON, {}).get("channels", {})
    history: List[Dict[str, Any]] = load_json(POSTED_HISTORY_JSON, [])
    posted_keys = {(h.get("channel"), h.get("article_id")) for h in history}

    gemini = GeminiClient()
    fb = ComposioFacebookClient()
    ig = ComposioInstagramClient(fb)
    tt = ComposioTikTokClient(fb)
    yt = ComposioYouTubeClient(fb)
    if not gemini.has_keys():
        print("[auto_pipeline] Missing Gemini API keys; aborting.")
        return 0

    articles = _fetch_latest_news()
    if not articles:
        print("[auto_pipeline] No articles available from news.json.")
        return 0

    reel_channels = [c for c in channels_cfg if c.get("enabled") and c.get("mode") == "reel"]
    posted_count = 0
    today_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    posted_today_articles: set[str] = {
        str(h.get("article_id"))
        for h in history
        if h.get("article_id") and str(h.get("posted_at") or "").startswith(today_utc)
    }
    ig_max_per_day = int(os.environ.get("IG_MAX_POSTS_PER_DAY", "2"))
    tt_max_per_day = int(os.environ.get("TIKTOK_MAX_POSTS_PER_DAY", "2"))
    yt_max_per_day = int(os.environ.get("YT_MAX_POSTS_PER_DAY", "2"))
    tripped_platforms: set[str] = set()
    now_run = datetime.now(timezone.utc)

    for idx, ch in enumerate(reel_channels):
        if posted_count >= max_channels_per_run:
            break

        code = ch["code"]
        page_id = _resolve_page_id(ch)
        ig_account = _resolve_ig_account(ch)
        tiktok_account = _resolve_tiktok_account(ch)
        youtube_account = _resolve_youtube_account(ch)
        if not page_id and not ig_account and not tiktok_account and not youtube_account:
            print(
                f"[auto_pipeline] Skipping {code}: missing {ch.get('page_id_env')}, "
                f"{ch.get('ig_account_env')}, {ch.get('tiktok_account_env')}, "
                f"and {ch.get('youtube_account_env')} env vars."
            )
            continue

        reasons: list[str] = []
        can_post_fb = False
        if "facebook" not in tripped_platforms and fb.is_configured() and page_id:
            ok_fb, r_fb = can_post_to_platform(history, "facebook", channel_code=code, now_dt=now_run)
            can_post_fb = ok_fb
            if not ok_fb:
                reasons.append(r_fb)

        can_post_ig = False
        if "instagram" not in tripped_platforms and ig.is_configured() and ig_account:
            ok_ig, r_ig = can_post_to_platform(
                history, "instagram", channel_code=code, now_dt=now_run, env_cap_override=ig_max_per_day
            )
            can_post_ig = ok_ig
            if not ok_ig:
                reasons.append(r_ig)

        can_post_tt = False
        if "tiktok" not in tripped_platforms and tt.is_configured() and tiktok_account:
            ok_tt, r_tt = can_post_to_platform(
                history, "tiktok", channel_code=code, now_dt=now_run, env_cap_override=tt_max_per_day
            )
            can_post_tt = ok_tt
            if not ok_tt:
                reasons.append(r_tt)

        can_post_yt = False
        if "youtube" not in tripped_platforms and yt.is_configured() and youtube_account:
            ok_yt, r_yt = can_post_to_platform(
                history, "youtube", channel_code=code, now_dt=now_run, env_cap_override=yt_max_per_day
            )
            can_post_yt = ok_yt
            if not ok_yt:
                reasons.append(r_yt)

        if not (can_post_fb or can_post_ig or can_post_tt or can_post_yt):
            print(f"[auto_pipeline] Skipping {code} (warmup/cooldown/circuit guard): {', '.join(reasons) or 'none configured'}")
            continue

        ch_strat = strategy.get(code, {})
        preferred_layout = ch_strat.get("preferred_layout") or LAYOUT_STYLES[idx % len(LAYOUT_STYLES)]
        hook_style = ch_strat.get("hook_style", "question")
        winning_topics = ch_strat.get("winning_topics", [])

        allowed_cats = {str(c).strip().lower() for c in ch.get("categories", ["fashion", "style"])}
        candidate = _pick_candidate_article(
            articles,
            allowed_cats,
            posted_keys,
            code,
            winning_topics,
            posted_today_articles=posted_today_articles,
        )
        if not candidate:
            print(f"[auto_pipeline] No unposted article left for {code}.")
            continue
        cand_cat = str(candidate.get("category") or "").strip().lower()
        cand_url = str(candidate.get("url") or "")
        if cand_cat not in allowed_cats or not cand_url.startswith("https://pickstylego.com/"):
            raise RuntimeError(
                f"Niche/domain guard blocked {candidate.get('id')} for channel {code}: "
                f"cat={cand_cat}, url={cand_url}"
            )

        prompt = f"""Create a chic 35-second luxury fashion Reel script for "{ch['name']}" ({ch['niche']}), styled like ELLE and Vogue editorial video dispatches.
Hook style: {hook_style}
Winning topic angles for this page: {', '.join(winning_topics) if winning_topics else ch['niche']}
Article Title: {candidate['title']}
Article Summary: {candidate.get('excerpt', '')}

Rules:
- ALL 3 caption_points MUST come strictly from this specific fashion/beauty/culture article (never invent unrelated topics).
- Keep each caption_point concise (24-48 characters, poised magazine phrasing).
- broll_query must be a concrete 2-3 word editorial fashion/beauty stock video phrase matching this article.

Return strictly JSON:
{{
  "hook_text": "Punchy 5-9 word editorial headline",
  "voiceover_script": "Poised spoken U.S. English fashion narration (75-95 words), no hashtags, no URLs",
  "caption_points": ["Editorial takeaway 1", "Editorial takeaway 2", "Editorial takeaway 3"],
  "broll_query": "3-word fashion video query",
  "post_caption": "Chic magazine Reel caption (140-220 chars) + 3 fashion hashtags"
}}"""

        try:
            script_data = gemini.generate_json(prompt, max_output_tokens=1280, temperature=0.45)
            job_id = f"{code}-{hashlib.md5(candidate['id'].encode()).hexdigest()[:6]}"

            wav_path, dur = synthesize_voiceover(
                script_data["voiceover_script"],
                ch.get("voice", "af_heart"),
                TMP_DIR / "audio" / f"{job_id}.wav",
            )
            clips = download_broll_clips(
                script_data.get("broll_query", "editorial fashion street style"),
                job_id,
                5,
                category=candidate.get("category", "fashion"),
            )
            if not clips:
                print(f"[auto_pipeline] No B-roll clips found for {job_id}; skipping.")
                continue

            reel_mp4 = render_reel_mp4(
                job_id=job_id,
                broll_clips=clips,
                audio_wav=wav_path,
                audio_duration=dur,
                hook_text=script_data["hook_text"],
                caption_points=script_data.get("caption_points", []),
                channel_name=ch["name"],
                layout=preferred_layout,
                cover_image_url=candidate.get("image_url", ""),
                voiceover_script=script_data.get("voiceover_script", ""),
                channel_code=code,
            )

            if not Path(reel_mp4).name.startswith(f"{code}-"):
                raise RuntimeError(
                    f"Channel isolation guard blocked upload: {Path(reel_mp4).name} does not match '{code}-'"
                )

            post_id = ""
            video_id = ""
            permalink_url = ""
            comment_id = ""
            ig_media_id = ""
            ig_permalink = ""
            tiktok_publish_id = ""
            tiktok_status = ""
            youtube_video_id = ""
            youtube_url = ""
            posted_any_platform = False
            if can_post_fb:
                try:
                    fb_caption = build_platform_caption(
                        "facebook", script_data["post_caption"], script_data.get("hook_text", ""), cand_cat
                    )
                    upload_res = fb.upload_reel(
                        page_id,
                        str(reel_mp4),
                        fb_caption,
                        title=script_data.get("hook_text", ""),
                    )
                    video_id = str(upload_res.get("video_id") or "")
                    post_id = str(
                        upload_res.get("post_id")
                        or upload_res.get("data", {}).get("id")
                        or upload_res.get("id")
                        or ""
                    )
                    permalink_url = str(upload_res.get("permalink_url") or "")
                    posted_any_platform = True

                    if post_id:
                        human_jitter(12, 22)
                        utm_url = build_utm_article_url(
                            candidate["url"], ch["utm_source"], f"reel_{job_id}"
                        )
                        try:
                            c_res = fb.post_first_comment_utm(
                                page_id=page_id,
                                post_id=post_id,
                                message=f"Read the full editorial & shop guide here: {utm_url}",
                            )
                            comment_id = str(c_res.get("id") or c_res.get("comment_id") or "")
                        except Exception as c_exc:
                            print(f"[auto_pipeline] First comment warning for {code}: {c_exc}")
                        print(
                            f"[auto_pipeline] Published {code}: post={format_composite_post_id(page_id, post_id)} "
                            f"comment_id={comment_id or 'pending'}"
                        )
                except Exception as fb_exc:
                    if is_rate_limit_error(fb_exc):
                        tripped_platforms.add("facebook")
                        print(f"[platform_guard] Circuit breaker TRIPPED for facebook: {fb_exc}")
                    else:
                        print(f"[auto_pipeline] FB upload warning for {code}: {fb_exc}")

            shared_temp_video_url = ""
            if (can_post_ig or can_post_tt) and Path(reel_mp4).is_file():
                try:
                    shared_temp_video_url = upload_temp_video_url(Path(reel_mp4))
                except Exception as up_exc:
                    print(f"[auto_pipeline] Shared temp MP4 upload warning for {code}: {up_exc}")

            if can_post_ig and shared_temp_video_url:
                if posted_any_platform:
                    human_jitter(8, 16)
                try:
                    ig_caption = build_platform_caption(
                        "instagram", script_data["post_caption"], script_data.get("hook_text", ""), cand_cat
                    )
                    ig_res = ig.publish_reel(
                        ig_account,
                        shared_temp_video_url,
                        ig_caption,
                        share_to_feed=True,
                    )
                    ig_media_id = str(ig_res.get("id") or "")
                    ig_permalink = str(ig_res.get("permalink") or "")
                    posted_any_platform = True
                    print(
                        f"[auto_pipeline] Cross-posted IG {code} (@{ig_res.get('username') or ig_account}): "
                        f"id={ig_media_id} permalink={ig_permalink}"
                    )
                except Exception as ig_exc:
                    if is_rate_limit_error(ig_exc):
                        tripped_platforms.add("instagram")
                        print(f"[platform_guard] Circuit breaker TRIPPED for instagram: {ig_exc}")
                    else:
                        print(f"[auto_pipeline] IG cross-post warning for {code}: {ig_exc}")

            if can_post_tt and shared_temp_video_url:
                if posted_any_platform:
                    human_jitter(8, 16)
                try:
                    tt_caption = build_platform_caption(
                        "tiktok", script_data["post_caption"], script_data.get("hook_text", ""), cand_cat
                    )
                    tt_res = tt.publish_video_url(
                        tiktok_account,
                        shared_temp_video_url,
                        tt_caption,
                    )
                    tiktok_publish_id = str(tt_res.get("publish_id") or "")
                    tiktok_status = str(tt_res.get("status") or "")
                    posted_any_platform = True
                    print(
                        f"[auto_pipeline] Cross-posted TikTok {code} ({tiktok_account}): "
                        f"publish_id={tiktok_publish_id} status={tiktok_status} privacy={tt_res.get('privacy_level')}"
                    )
                except Exception as tt_exc:
                    if is_rate_limit_error(tt_exc):
                        tripped_platforms.add("tiktok")
                        print(f"[platform_guard] Circuit breaker TRIPPED for tiktok: {tt_exc}")
                    else:
                        print(f"[auto_pipeline] TikTok cross-post warning for {code}: {tt_exc}")

            if can_post_yt and Path(reel_mp4).is_file():
                if posted_any_platform:
                    human_jitter(8, 16)
                try:
                    yt_utm_url = build_utm_article_url(
                        candidate["url"], f"yt_{code}", f"short_{job_id}"
                    )
                    yt_title = f"{script_data['hook_text']} #Shorts"
                    yt_desc = (
                        f"{script_data['post_caption']}\n\n"
                        f"Read the full editorial & shop guide: {yt_utm_url}\n\n"
                        "#Shorts #Fashion #PickStyleGo"
                    )
                    yt_tags = [
                        "fashion",
                        "style",
                        "luxury",
                        "pickstylego",
                        "shorts",
                        str(candidate.get("category", "fashion")),
                    ]
                    yt_res = yt.publish_local_short(
                        youtube_account,
                        reel_mp4,
                        yt_title,
                        yt_desc,
                        tags=yt_tags,
                    )
                    youtube_video_id = str(yt_res.get("video_id") or "")
                    youtube_url = str(yt_res.get("url") or "")
                    posted_any_platform = True
                    print(
                        f"[auto_pipeline] Cross-posted YouTube Shorts {code} ({youtube_account}): "
                        f"id={youtube_video_id} url={youtube_url}"
                    )
                except Exception as yt_exc:
                    if is_rate_limit_error(yt_exc):
                        tripped_platforms.add("youtube")
                        print(f"[platform_guard] Circuit breaker TRIPPED for youtube: {yt_exc}")
                    else:
                        print(f"[auto_pipeline] YouTube Shorts warning for {code}: {yt_exc}")

            now_dt = datetime.now(timezone.utc)
            history.append(
                {
                    "channel": code,
                    "mode": "reel",
                    "article_id": candidate["id"],
                    "article_title": candidate.get("title", ""),
                    "layout": preferred_layout,
                    "hook_style": hook_style,
                    "posted_hour_utc": now_dt.hour,
                    "video_id": video_id,
                    "composite_post_id": format_composite_post_id(page_id, post_id) if post_id else "",
                    "comment_id": comment_id,
                    "permalink_url": permalink_url,
                    "ig_media_id": ig_media_id,
                    "ig_permalink": ig_permalink,
                    "tiktok_publish_id": tiktok_publish_id,
                    "tiktok_status": tiktok_status,
                    "youtube_video_id": youtube_video_id,
                    "youtube_url": youtube_url,
                    "posted_at": now_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
                }
            )
            posted_keys.add((code, candidate["id"]))
            posted_today_articles.add(str(candidate["id"]))
            posted_count += 1
        except Exception as exc:
            print(f"[auto_pipeline] Channel {code} failed: {exc}")

    save_json(POSTED_HISTORY_JSON, history[-2000:])
    print(f"[auto_pipeline] Completed run. Reels processed: {posted_count}")
    return posted_count


if __name__ == "__main__":
    run_reels_pipeline()

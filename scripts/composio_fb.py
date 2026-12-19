"""Composio Connect MCP & Facebook Graph API helper enforcing {page_id}_{post_id} and paginated page listing."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlencode

import requests

COMPOSIO_MCP_URL = os.environ.get("COMPOSIO_MCP_URL", "https://connect.composio.dev/mcp").strip()
FB_GRAPH_BASE = "https://graph.facebook.com/v21.0"
FB_GRAPH_VIDEO_BASE = "https://graph-video.facebook.com/v21.0"


def format_composite_post_id(page_id: str, post_id: str) -> str:
    """Mandatory Facebook Guard: return '{page_id}_{post_id}' without double-prefixing."""
    pid = str(page_id).strip()
    poid = str(post_id).strip()
    if not pid or not poid:
        return poid
    if poid.startswith(f"{pid}_"):
        return poid
    return f"{pid}_{poid}"


def build_utm_article_url(article_url: str, utm_source: str, campaign: str) -> str:
    sep = "&" if "?" in article_url else "?"
    qs = urlencode(
        {
            "utm_source": utm_source,
            "utm_medium": "facebook_comment",
            "utm_campaign": campaign,
        }
    )
    return f"{article_url}{sep}{qs}"


class ComposioFacebookClient:
    def __init__(self) -> None:
        self.api_key = os.environ.get("COMPOSIO_API_KEY", "").strip()
        self.mcp_url = os.environ.get("COMPOSIO_MCP_URL", COMPOSIO_MCP_URL).strip()
        self.fb_account = os.environ.get("COMPOSIO_FB_ACCOUNT", "YOUR_COMPOSIO_FB_ACCOUNT").strip()
        self._page_tokens: Dict[str, str] = {}
        self._pages_loaded = False

    def is_configured(self) -> bool:
        return bool(self.api_key)

    def _call_mcp(self, tool_name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        if not self.api_key:
            raise RuntimeError("COMPOSIO_API_KEY is missing from environment.")
        headers = {
            "x-consumer-api-key": self.api_key,
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        payload = {
            "jsonrpc": "2.0",
            "id": int(time.time() * 1000) % 1_000_000,
            "method": "tools/call",
            "params": {"name": tool_name, "arguments": arguments},
        }
        resp = requests.post(self.mcp_url, headers=headers, json=payload, timeout=300)
        resp.raise_for_status()

        raw_text = resp.text.strip()
        rpc_obj: Optional[Dict[str, Any]] = None
        if raw_text.startswith("{"):
            rpc_obj = json.loads(raw_text)
        else:
            for line in raw_text.splitlines():
                if line.startswith("data: "):
                    candidate = line[6:].strip()
                    if candidate:
                        rpc_obj = json.loads(candidate)
        if not rpc_obj:
            raise RuntimeError(f"Empty/unparseable Composio MCP response: {raw_text[:300]}")
        if "error" in rpc_obj and rpc_obj["error"]:
            raise RuntimeError(f"Composio MCP JSON-RPC error: {rpc_obj['error']}")
        return rpc_obj

    def execute_action(
        self, action_name: str, params: Dict[str, Any], account: Optional[str] = None
    ) -> Dict[str, Any]:
        tool_call: Dict[str, Any] = {
            "tool_slug": action_name,
            "arguments": params,
        }
        acct = account if account is not None else self.fb_account
        if acct:
            tool_call["account"] = acct

        rpc_obj = self._call_mcp("COMPOSIO_MULTI_EXECUTE_TOOL", {"tools": [tool_call]})
        content = rpc_obj.get("result", {}).get("content", [])
        text = content[0].get("text", "") if content else ""
        if not text:
            raise RuntimeError(f"Composio action {action_name} returned empty content.")
        parsed = json.loads(text)
        results = parsed.get("data", {}).get("results") or []
        if not results:
            raise RuntimeError(f"Composio action {action_name} returned no results: {text[:400]}")

        first = results[0]
        if first.get("error"):
            raise RuntimeError(f"Composio action {action_name} failed: {first['error']}")
        response = first.get("response", {})
        if response.get("successful") is False:
            raise RuntimeError(
                f"Composio action {action_name} unsuccessful: {response.get('error') or response}"
            )
        return response.get("data", {})

    def list_managed_pages_paginated(self) -> List[Dict[str, Any]]:
        """Mandatory Guard: call FACEBOOK_LIST_MANAGED_PAGES with limit=100 + 'after' cursor loop."""
        pages: List[Dict[str, Any]] = []
        seen_ids: set[str] = set()
        after_cursor: Optional[str] = None

        while True:
            params: Dict[str, Any] = {"limit": 100}
            if after_cursor:
                params["after"] = after_cursor

            data = self.execute_action("FACEBOOK_LIST_MANAGED_PAGES", params)
            batch = data.get("pages") or data.get("data") or []
            added_new = 0
            for page in batch:
                pid = str(page.get("id") or "").strip()
                if pid and pid not in seen_ids:
                    seen_ids.add(pid)
                    pages.append(page)
                    added_new += 1
                    tok = str(page.get("access_token") or "").strip()
                    if tok:
                        self._page_tokens[pid] = tok

            paging = data.get("paging", {})
            cursors = paging.get("cursors", {})
            next_cursor = cursors.get("after") or data.get("next_cursor")
            if not batch or added_new == 0 or not next_cursor or next_cursor == after_cursor:
                break
            after_cursor = next_cursor

        self._pages_loaded = True
        return pages

    def get_page_access_token(self, page_id: str) -> str:
        pid = str(page_id).strip()
        if not pid:
            return ""
        if not self._pages_loaded and pid not in self._page_tokens:
            self.list_managed_pages_paginated()
        return self._page_tokens.get(pid, "")

    def _upload_local_reel_graph(
        self, page_id: str, video_path: Path, description: str, title: str = ""
    ) -> Dict[str, Any]:
        page_token = self.get_page_access_token(page_id)
        if not page_token:
            raise RuntimeError(f"No Page access_token cached from Composio for page_id={page_id}.")

        file_size = video_path.stat().st_size
        video_id = ""

        # Primary: Meta Graph API v21.0 3-step Reels upload
        try:
            start_resp = requests.post(
                f"{FB_GRAPH_BASE}/{page_id}/video_reels",
                data={"upload_phase": "start", "access_token": page_token},
                timeout=30,
            )
            start_resp.raise_for_status()
            start_data = start_resp.json()
            video_id = str(start_data.get("video_id") or "")
            upload_url = str(start_data.get("upload_url") or "")
            if not video_id or not upload_url:
                raise RuntimeError(f"Reels start missing video_id/upload_url: {start_data}")

            with video_path.open("rb") as fh:
                up_resp = requests.post(
                    upload_url,
                    headers={
                        "Authorization": f"OAuth {page_token}",
                        "offset": "0",
                        "file_size": str(file_size),
                    },
                    data=fh,
                    timeout=180,
                )
            up_resp.raise_for_status()

            finish_payload: Dict[str, Any] = {
                "upload_phase": "finish",
                "video_id": video_id,
                "video_state": "PUBLISHED",
                "description": description,
                "access_token": page_token,
            }
            if title:
                finish_payload["title"] = title[:120]
            fin_resp = requests.post(
                f"{FB_GRAPH_BASE}/{page_id}/video_reels",
                data=finish_payload,
                timeout=60,
            )
            fin_resp.raise_for_status()
            fin_data = fin_resp.json()
            if not fin_data.get("success", True):
                raise RuntimeError(f"Reels finish returned failure: {fin_data}")
        except Exception as reel_exc:
            print(f"[composio_fb] /video_reels upload failed ({reel_exc}); trying /{page_id}/videos fallback.")
            with video_path.open("rb") as fh:
                fb_resp = requests.post(
                    f"{FB_GRAPH_VIDEO_BASE}/{page_id}/videos",
                    data={
                        "description": description,
                        "title": title[:120] if title else "",
                        "published": "true",
                        "access_token": page_token,
                    },
                    files={"source": (video_path.name, fh, "video/mp4")},
                    timeout=180,
                )
            if not fb_resp.ok:
                raise RuntimeError(
                    f"Both /video_reels and /videos failed: HTTP {fb_resp.status_code} {fb_resp.text[:300]}"
                )
            video_id = str(fb_resp.json().get("id") or "")

        post_id = ""
        permalink_url = ""
        for attempt in range(12):
            try:
                info = requests.get(
                    f"{FB_GRAPH_BASE}/{video_id}",
                    params={"fields": "post_id,permalink_url,status", "access_token": page_token},
                    timeout=20,
                )
                if info.ok:
                    ij = info.json()
                    post_id = str(ij.get("post_id") or post_id or "")
                    permalink_url = str(ij.get("permalink_url") or permalink_url or "")
                    pub_status = (
                        (ij.get("status") or {}).get("publishing_phase", {}).get("status", "")
                    )
                    if post_id and (pub_status == "complete" or (not pub_status and attempt >= 4)):
                        break
            except Exception:
                pass
            time.sleep(5)

        resolved_id = post_id or video_id
        return {
            "id": resolved_id,
            "video_id": video_id,
            "post_id": resolved_id,
            "permalink_url": permalink_url,
        }

    def upload_reel(
        self, page_id: str, video_url_or_path: str, description: str, title: str = ""
    ) -> Dict[str, Any]:
        p = Path(video_url_or_path)
        if p.is_file():
            return self._upload_local_reel_graph(page_id, p, description, title=title)
        payload: Dict[str, Any] = {
            "page_id": page_id,
            "file_url": video_url_or_path,
            "description": description,
            "published": True,
        }
        if title:
            payload["title"] = title[:120]
        return self.execute_action("FACEBOOK_CREATE_VIDEO_POST", payload)

    def post_first_comment_utm(
        self, page_id: str, post_id: str, message: str
    ) -> Dict[str, Any]:
        """Post first comment using composite '{page_id}_{post_id}' so Author badge & blue card render."""
        composite_id = format_composite_post_id(page_id, post_id)
        last_exc: Optional[Exception] = None
        for delay in (5, 10, 15, 20, 0):
            try:
                return self.execute_action(
                    "FACEBOOK_CREATE_COMMENT",
                    {
                        "object_id": composite_id,
                        "page_id": page_id,
                        "message": message,
                    },
                )
            except Exception as exc:
                last_exc = exc
                if delay:
                    time.sleep(delay)

        page_token = self.get_page_access_token(page_id)
        if page_token:
            resp = requests.post(
                f"{FB_GRAPH_BASE}/{composite_id}/comments",
                data={"message": message, "access_token": page_token},
                timeout=30,
            )
            if resp.ok:
                return resp.json()
            raise RuntimeError(
                f"FACEBOOK_CREATE_COMMENT failed ({last_exc}) & Graph fallback HTTP {resp.status_code}: {resp.text[:300]}"
            )
        raise RuntimeError(f"FACEBOOK_CREATE_COMMENT failed: {last_exc}")

    def reply_to_comment_as_page(
        self, page_id: str, comment_id: str, message: str
    ) -> Dict[str, Any]:
        return self.execute_action(
            "FACEBOOK_CREATE_COMMENT",
            {
                "object_id": comment_id,
                "page_id": page_id,
                "message": message,
            },
        )

    def publish_photo_post(
        self, page_id: str, image_url: str, caption: str
    ) -> Dict[str, Any]:
        return self.execute_action(
            "FACEBOOK_CREATE_PHOTO_POST",
            {
                "page_id": page_id,
                "url": image_url,
                "message": caption,
                "published": True,
            },
        )

    def publish_multi_photo_post(
        self, page_id: str, image_urls: List[str], caption: str
    ) -> Dict[str, Any]:
        """Upload 3-8 unpublished photos and publish them as one Facebook multi-photo grid album post."""
        page_token = self.get_page_access_token(page_id)
        if not page_token:
            raise RuntimeError(f"No Page access_token cached from Composio for page_id={page_id}.")

        media_fbids: List[str] = []
        for idx, img_url in enumerate(image_urls[:8], start=1):
            clean_url = str(img_url or "").strip()
            if not clean_url:
                continue
            try:
                resp = requests.post(
                    f"{FB_GRAPH_BASE}/{page_id}/photos",
                    data={
                        "url": clean_url,
                        "published": "false",
                        "access_token": page_token,
                    },
                    timeout=30,
                )
                if not resp.ok:
                    print(
                        f"[composio_fb] Photo {idx} upload failed HTTP {resp.status_code}: {resp.text[:200]}"
                    )
                    continue
                photo_id = str(resp.json().get("id") or "").strip()
                if photo_id:
                    media_fbids.append(photo_id)
            except Exception as exc:
                print(f"[composio_fb] Photo {idx} upload error ({clean_url}): {exc}")

        if len(media_fbids) < 3:
            raise RuntimeError(
                f"Need at least 3 uploaded photos for lookbook album, got {len(media_fbids)}."
            )

        feed_data: Dict[str, Any] = {
            "message": caption,
            "access_token": page_token,
        }
        for idx, mid in enumerate(media_fbids):
            feed_data[f"attached_media[{idx}]"] = json.dumps({"media_fbid": mid})

        feed_resp = requests.post(
            f"{FB_GRAPH_BASE}/{page_id}/feed",
            data=feed_data,
            timeout=60,
        )
        if not feed_resp.ok:
            raise RuntimeError(
                f"Multi-photo feed publish failed HTTP {feed_resp.status_code}: {feed_resp.text[:300]}"
            )
        raw_post_id = str(feed_resp.json().get("id") or "").strip()
        post_id = format_composite_post_id(page_id, raw_post_id) if raw_post_id else ""
        return {
            "id": post_id or raw_post_id,
            "post_id": post_id or raw_post_id,
            "media_count": len(media_fbids),
            "media_fbids": media_fbids,
        }

    def get_page_posts(self, page_id: str, limit: int = 10) -> List[Dict[str, Any]]:
        data = self.execute_action(
            "FACEBOOK_GET_PAGE_POSTS",
            {"page_id": page_id, "limit": limit},
        )
        return data.get("data") or data.get("posts") or []

    def get_post_comments(
        self, page_id: str, post_id: str, limit: int = 25
    ) -> List[Dict[str, Any]]:
        composite_id = format_composite_post_id(page_id, post_id)
        data = self.execute_action(
            "FACEBOOK_GET_COMMENTS",
            {
                "object_id": composite_id,
                "page_id": page_id,
                "limit": limit,
                "fields": "id,message,from,created_time",
            },
        )
        return data.get("data") or data.get("comments") or []

    def get_post_insights(
        self, page_id: str, post_id: str, metrics: str = "post_media_view"
    ) -> Dict[str, Any]:
        composite_id = format_composite_post_id(page_id, post_id)
        return self.execute_action(
            "FACEBOOK_GET_POST_INSIGHTS",
            {
                "post_id": composite_id,
                "page_id": page_id,
                "metrics": metrics,
            },
        )

    def get_video_source_url(
        self, page_id: str, video_id: str, retries: int = 4, delay: int = 5
    ) -> str:
        """Fetch public MP4 source URL for a published Facebook video."""
        vid = str(video_id).strip()
        if not page_id or not vid:
            return ""
        page_token = self.get_page_access_token(page_id)
        if not page_token:
            return ""

        attempts = max(1, int(retries))
        for attempt in range(attempts):
            try:
                resp = requests.get(
                    f"{FB_GRAPH_BASE}/{vid}",
                    params={"fields": "source", "access_token": page_token},
                    timeout=20,
                )
                if resp.ok:
                    src = str(resp.json().get("source") or "").strip()
                    if src:
                        return src
            except Exception as exc:
                print(f"[composio_fb] get_video_source_url attempt {attempt + 1} failed: {exc}")
            if attempt < attempts - 1 and delay > 0:
                time.sleep(delay)
        return ""


def unlock_page_website_graph_api(
    page_id: str, page_access_token: str, website_url: str
) -> bool:
    """Unlock Page website field via Meta Graph API once 7-day clean warmup completes."""
    if not page_id or not page_access_token:
        return False
    try:
        resp = requests.post(
            f"{FB_GRAPH_BASE}/{page_id}",
            data={"website": website_url, "access_token": page_access_token},
            timeout=20,
        )
        resp.raise_for_status()
        return bool(resp.json().get("success", True))
    except Exception as exc:
        print(f"[composio_fb] Graph API website unlock failed for {page_id}: {exc}")
        return False

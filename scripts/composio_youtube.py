"""Composio Connect MCP helper for publishing YouTube Shorts via resumable upload."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List

import requests

from composio_fb import ComposioFacebookClient

YOUTUBE_RESUMABLE_ENDPOINT = (
    "https://www.googleapis.com/upload/youtube/v3/videos"
    "?uploadType=resumable&part=snippet,status"
)


def _format_shorts_title(title: str) -> str:
    clean = " ".join((title or "PickStyleGo Dispatch").split()).strip()
    if "#shorts" in clean.lower():
        return clean[:100]
    suffix = " #Shorts"
    if len(clean) + len(suffix) <= 100:
        return f"{clean}{suffix}"
    return f"{clean[: 100 - len(suffix)].rstrip()}{suffix}"


def _format_shorts_description(description: str) -> str:
    clean = (description or "").strip()
    if "#shorts" not in clean.lower():
        clean = f"{clean}\n\n#Shorts" if clean else "#Shorts"
    return clean[:5000]


def _extract_location_header(proxy_data: Dict[str, Any]) -> str:
    headers = proxy_data.get("headers") or {}
    if isinstance(headers, dict):
        for k, v in headers.items():
            if str(k).lower() == "location" and v:
                return str(v).strip()
    return ""


class ComposioYouTubeClient:
    """Publish vertical 9:16 videos as YouTube Shorts via Composio YouTube proxy."""

    def __init__(self, composio_client: ComposioFacebookClient | None = None) -> None:
        self._client = composio_client or ComposioFacebookClient()

    def is_configured(self) -> bool:
        return self._client.is_configured()

    def publish_local_short(
        self,
        youtube_account: str,
        video_path: Path | str,
        title: str,
        description: str,
        tags: List[str] | None = None,
        privacy_status: str = "public",
    ) -> Dict[str, Any]:
        """Initiate a YouTube resumable upload via Composio and stream the local MP4."""
        p = Path(video_path)
        if not p.is_file():
            raise FileNotFoundError(f"Local video file not found: {p}")

        file_size = p.stat().st_size
        clean_tags = [str(t).strip()[:30] for t in (tags or []) if str(t).strip()][:15]
        if "shorts" not in [t.lower() for t in clean_tags]:
            clean_tags.append("Shorts")

        rpc_obj = self._client._call_mcp(
            "COMPOSIO_PROXY_EXECUTE",
            {
                "toolkit_slug": "youtube",
                "endpoint": YOUTUBE_RESUMABLE_ENDPOINT,
                "method": "POST",
                "parameters": [
                    {"name": "X-Upload-Content-Length", "value": str(file_size), "type": "header"},
                    {"name": "X-Upload-Content-Type", "value": "video/mp4", "type": "header"},
                ],
                "body": {
                    "snippet": {
                        "title": _format_shorts_title(title),
                        "description": _format_shorts_description(description),
                        "tags": clean_tags,
                        "categoryId": "26",
                    },
                    "status": {
                        "privacyStatus": privacy_status,
                        "selfDeclaredMadeForKids": False,
                    },
                },
            },
        )
        content = rpc_obj.get("result", {}).get("content", [])
        text = content[0].get("text", "") if content else ""
        parsed = json.loads(text) if text else {}
        if not parsed.get("successful"):
            raise RuntimeError(f"YouTube resumable init failed ({youtube_account}): {text[:400]}")

        proxy_data = parsed.get("data", {})
        upload_url = _extract_location_header(proxy_data)
        if not upload_url:
            raise RuntimeError(
                f"YouTube resumable init missing Location header ({youtube_account}): {text[:400]}"
            )

        with p.open("rb") as fh:
            put_resp = requests.put(
                upload_url,
                headers={
                    "Content-Type": "video/mp4",
                    "Content-Length": str(file_size),
                },
                data=fh,
                timeout=300,
            )
        put_resp.raise_for_status()
        up_json = put_resp.json()
        vid = str(up_json.get("id") or "").strip()
        if not vid:
            raise RuntimeError(f"YouTube upload response missing video id: {put_resp.text[:300]}")

        return {
            "video_id": vid,
            "url": f"https://www.youtube.com/shorts/{vid}",
            "privacy_status": privacy_status,
        }

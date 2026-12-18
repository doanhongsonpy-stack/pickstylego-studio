"""Composio Connect MCP helper for publishing TikTok vertical videos."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Dict

from composio_fb import ComposioFacebookClient
from composio_ig import upload_temp_video_url

TERMINAL_TIKTOK_STATUSES = {"PUBLISH_COMPLETE", "SEND_TO_USER_INBOX", "FAILED"}


def _extract_publish_id(res: Any) -> str:
    """Extract publish_id cleanly across nested Composio TikTok response shapes."""
    if not isinstance(res, dict):
        return ""
    for candidate in (
        res.get("publish_id"),
        res.get("id"),
        (res.get("data") or {}).get("publish_id") if isinstance(res.get("data"), dict) else None,
        ((res.get("data") or {}).get("data") or {}).get("publish_id")
        if isinstance(res.get("data"), dict) and isinstance(res["data"].get("data"), dict)
        else None,
    ):
        val = str(candidate or "").strip()
        if val:
            return val
    return ""


class ComposioTikTokClient:
    """Publish short vertical videos to TikTok accounts via Composio MCP."""

    def __init__(self, composio_client: ComposioFacebookClient | None = None) -> None:
        self._client = composio_client or ComposioFacebookClient()

    def is_configured(self) -> bool:
        return self._client.is_configured()

    def publish_video_url(
        self,
        tiktok_account: str,
        video_url: str,
        caption: str,
        privacy_level: str = "PUBLIC_TO_EVERYONE",
    ) -> Dict[str, Any]:
        """Publish a TikTok video from a public URL and poll publish status."""
        acct = str(tiktok_account).strip()
        if not acct:
            raise ValueError("tiktok_account is required.")

        used_privacy = privacy_level
        payload: Dict[str, Any] = {
            "video_url": video_url,
            "caption": (caption or "")[:2200],
            "privacy_level": used_privacy,
        }
        try:
            res = self._client.execute_action("TIKTOK_PUBLISH_VIDEO", payload, account=acct)
        except Exception as exc:
            err_lower = str(exc).lower()
            if used_privacy != "SELF_ONLY" and (
                "unaudited" in err_lower or "self_only" in err_lower or "privacy" in err_lower
            ):
                used_privacy = "SELF_ONLY"
                payload["privacy_level"] = used_privacy
                res = self._client.execute_action("TIKTOK_PUBLISH_VIDEO", payload, account=acct)
            else:
                raise

        publish_id = _extract_publish_id(res)
        status = "PROCESSING"
        has_real_publish_id = bool(publish_id)
        for wait_s in (5, 10, 15):
            if not has_real_publish_id:
                break
            time.sleep(wait_s)
            try:
                st_res = self._client.execute_action(
                    "TIKTOK_FETCH_PUBLISH_STATUS",
                    {"publish_id": publish_id},
                    account=acct,
                )
                status = str(
                    st_res.get("status")
                    or st_res.get("data", {}).get("status")
                    or status
                ).strip()
                if status in TERMINAL_TIKTOK_STATUSES:
                    break
            except Exception as poll_exc:
                print(f"[composio_tiktok] Status poll warning for {publish_id}: {poll_exc}")
                break

        if not publish_id:
            publish_id = f"tt-accepted-{int(time.time())}"

        return {
            "publish_id": publish_id,
            "status": status,
            "privacy_level": used_privacy,
        }

    def publish_local_video(
        self,
        tiktok_account: str,
        video_path: Path | str,
        caption: str,
        privacy_level: str = "PUBLIC_TO_EVERYONE",
    ) -> Dict[str, Any]:
        """Upload a local MP4 to temporary public storage and publish it to TikTok."""
        public_url = upload_temp_video_url(Path(video_path))
        return self.publish_video_url(
            tiktok_account=tiktok_account,
            video_url=public_url,
            caption=caption,
            privacy_level=privacy_level,
        )

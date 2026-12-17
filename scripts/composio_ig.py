"""Composio Connect MCP helper for publishing Instagram Reels and Photos."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

import requests

from composio_fb import ComposioFacebookClient

UGUU_API_URL = "https://uguu.se/upload"
CATBOX_API_URL = "https://catbox.moe/user/api.php"
LITTERBOX_API_URL = "https://litterbox.catbox.moe/resources/internals/api.php"
UPLOAD_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def _verify_direct_media_url(url: str, headers: Dict[str, str]) -> None:
    """Ensure the returned temporary URL serves raw media bytes rather than an HTML page."""
    head_resp = requests.head(url, headers=headers, allow_redirects=True, timeout=15)
    if head_resp.status_code >= 400:
        raise RuntimeError(f"HEAD verification failed ({head_resp.status_code}) for {url}")
    ctype = (head_resp.headers.get("Content-Type") or "").lower()
    if ctype.startswith("text/html"):
        raise RuntimeError(f"Temporary host returned HTML instead of media ({ctype}): {url}")


def _upload_uguu(p: Path, headers: Dict[str, str]) -> str:
    with p.open("rb") as fh:
        resp = requests.post(
            UGUU_API_URL,
            headers=headers,
            files={"files[]": (p.name, fh, "video/mp4")},
            timeout=120,
        )
    resp.raise_for_status()
    files_list = resp.json().get("files") or []
    url = str(files_list[0].get("url") or "").strip() if files_list else ""
    if not url.startswith("https://"):
        raise RuntimeError(f"Unexpected uguu.se payload: {resp.text[:200]}")
    return url


def _upload_catbox(p: Path, headers: Dict[str, str]) -> str:
    with p.open("rb") as fh:
        resp = requests.post(
            CATBOX_API_URL,
            headers=headers,
            data={"reqtype": "fileupload"},
            files={"fileToUpload": (p.name, fh, "video/mp4")},
            timeout=120,
        )
    resp.raise_for_status()
    url = resp.text.strip()
    if not url.startswith("https://"):
        raise RuntimeError(f"Unexpected catbox.moe response: {url[:200]}")
    return url


def _upload_litterbox(p: Path, headers: Dict[str, str], expiry: str) -> str:
    with p.open("rb") as fh:
        resp = requests.post(
            LITTERBOX_API_URL,
            headers=headers,
            data={"reqtype": "fileupload", "time": expiry},
            files={"fileToUpload": (p.name, fh, "video/mp4")},
            timeout=120,
        )
    resp.raise_for_status()
    url = resp.text.strip()
    if not url.startswith("https://"):
        raise RuntimeError(f"Unexpected Litterbox response: {url[:200]}")
    return url


def upload_temp_video_url(video_path: Path, expiry: str = "1h") -> str:
    """Upload a local MP4 to temporary public hosting with Content-Type verification."""
    p = Path(video_path)
    if not p.is_file():
        raise FileNotFoundError(f"Local video file not found: {p}")
    headers = {"User-Agent": UPLOAD_USER_AGENT}
    errors: list[str] = []
    for host_name, fn in (
        ("uguu.se", lambda: _upload_uguu(p, headers)),
        ("catbox.moe", lambda: _upload_catbox(p, headers)),
        ("litterbox.catbox.moe", lambda: _upload_litterbox(p, headers, expiry)),
    ):
        try:
            url = fn()
            _verify_direct_media_url(url, headers)
            print(f"[composio_ig] Uploaded verified temp MP4 via {host_name}: {url}")
            return url
        except Exception as exc:
            print(f"[composio_ig] Temp host {host_name} failed: {exc}")
            errors.append(f"{host_name}: {exc}")
    raise RuntimeError(f"All temporary video upload hosts failed: {' | '.join(errors)}")


class ComposioInstagramClient:
    """Publish media to Instagram Business/Creator accounts via Composio MCP."""

    def __init__(self, composio_client: ComposioFacebookClient | None = None) -> None:
        self._client = composio_client or ComposioFacebookClient()

    def is_configured(self) -> bool:
        return self._client.is_configured()

    def get_user_info(self, ig_account: str) -> Dict[str, Any]:
        acct = str(ig_account).strip()
        if not acct:
            raise ValueError("ig_account is required.")
        return self._client.execute_action(
            "INSTAGRAM_GET_USER_INFO",
            {"ig_user_id": "me"},
            account=acct,
        )

    def _create_and_publish(
        self,
        ig_account: str,
        media_params: Dict[str, Any],
        max_wait_seconds: int = 240,
        poll_interval_seconds: int = 5,
    ) -> Dict[str, Any]:
        acct = str(ig_account).strip()
        info = self.get_user_info(acct)
        ig_user_id = str(info.get("id") or "").strip()
        username = str(info.get("username") or "").strip()
        if not ig_user_id:
            raise RuntimeError(f"INSTAGRAM_GET_USER_INFO missing id for account={acct}: {info}")

        container_payload = {"ig_user_id": ig_user_id, **media_params}
        container_res = self._client.execute_action(
            "INSTAGRAM_POST_IG_USER_MEDIA",
            container_payload,
            account=acct,
        )
        creation_id = str(container_res.get("id") or "").strip()
        if not creation_id:
            raise RuntimeError(
                f"INSTAGRAM_POST_IG_USER_MEDIA missing creation id for account={acct}: {container_res}"
            )

        pub_res = self._client.execute_action(
            "INSTAGRAM_POST_IG_USER_MEDIA_PUBLISH",
            {
                "ig_user_id": ig_user_id,
                "creation_id": creation_id,
                "max_wait_seconds": max_wait_seconds,
                "poll_interval_seconds": poll_interval_seconds,
            },
            account=acct,
        )
        ig_media_id = str(pub_res.get("id") or "").strip()

        permalink = ""
        if ig_media_id:
            try:
                media_info = self._client.execute_action(
                    "INSTAGRAM_GET_IG_MEDIA",
                    {
                        "ig_media_id": ig_media_id,
                        "fields": "id,permalink,media_type,timestamp",
                    },
                    account=acct,
                )
                permalink = str(media_info.get("permalink") or "").strip()
            except Exception as exc:
                print(f"[composio_ig] Failed to fetch permalink for {ig_media_id}: {exc}")

        return {
            "ig_user_id": ig_user_id,
            "username": username,
            "creation_id": creation_id,
            "id": ig_media_id,
            "permalink": permalink,
        }

    def publish_reel(
        self,
        ig_account: str,
        video_url: str,
        caption: str,
        share_to_feed: bool = True,
        cover_url: str = "",
        max_wait_seconds: int = 240,
    ) -> Dict[str, Any]:
        """Create and publish an Instagram Reel container from a public video URL."""
        media_params: Dict[str, Any] = {
            "media_type": "REELS",
            "video_url": video_url,
            "caption": caption,
            "share_to_feed": share_to_feed,
        }
        if cover_url:
            media_params["cover_url"] = cover_url
        return self._create_and_publish(
            ig_account=ig_account,
            media_params=media_params,
            max_wait_seconds=max_wait_seconds,
            poll_interval_seconds=5,
        )

    def publish_local_reel(
        self,
        ig_account: str,
        video_path: Path | str,
        caption: str,
        share_to_feed: bool = True,
        cover_url: str = "",
        max_wait_seconds: int = 240,
    ) -> Dict[str, Any]:
        """Upload a local MP4 to temporary public storage and publish it as an IG Reel."""
        public_url = upload_temp_video_url(Path(video_path))
        return self.publish_reel(
            ig_account=ig_account,
            video_url=public_url,
            caption=caption,
            share_to_feed=share_to_feed,
            cover_url=cover_url,
            max_wait_seconds=max_wait_seconds,
        )

    def publish_photo(self, ig_account: str, image_url: str, caption: str) -> Dict[str, Any]:
        """Create and publish an Instagram single-image post from a public image URL."""
        return self._create_and_publish(
            ig_account=ig_account,
            media_params={"image_url": image_url, "caption": caption},
            max_wait_seconds=60,
            poll_interval_seconds=3,
        )

"""Central configuration & shared helpers for PickStyleGo Studio (Repo 2)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import requests
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

DATA_DIR = BASE_DIR / "data"
ASSETS_DIR = BASE_DIR / "assets"
FONTS_DIR = ASSETS_DIR / "fonts"
TMP_DIR = BASE_DIR / "tmp"
MODELS_DIR = BASE_DIR / "models"

DOMAIN = os.environ.get("DOMAIN", "pickstylego.com")
SITE_URL = os.environ.get("SITE_URL", f"https://{DOMAIN}").rstrip("/")
STORE_URL = os.environ.get("STORE_URL", "https://shop.pickstylego.com").rstrip("/")
NEWS_FEED_JSON_URL = os.environ.get("NEWS_FEED_JSON_URL", f"{SITE_URL}/data/news.json")

DEFAULT_GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3-flash-preview")

CHANNELS_JSON = DATA_DIR / "channels.json"
WINNING_STRATEGY_JSON = DATA_DIR / "winning_strategy.json"
POSTED_HISTORY_JSON = DATA_DIR / "posted_history.json"
BLUESKY_POSTED_JSON = DATA_DIR / "bluesky_posted.json"
TELEGRAM_POSTED_JSON = DATA_DIR / "telegram_posted.json"
PINTEREST_POSTED_JSON = DATA_DIR / "pinterest_posted.json"
DASHBOARD_DATA_JSON = DATA_DIR / "dashboard_data.json"
WEB_HEALTH_JSON = DATA_DIR / "web_health.json"
VISUAL_AUDIT_JSON = DATA_DIR / "visual_audit.json"
EHD_STATE_JSON = DATA_DIR / "ehd_state.json"
WEB_REPO_DIR = Path(
    os.environ.get("WEB_REPO_DIR", str(BASE_DIR.parent / "YOUR_GITHUB_USERNAME.github.io"))
)

for _d in (DATA_DIR, FONTS_DIR, TMP_DIR, MODELS_DIR):
    _d.mkdir(parents=True, exist_ok=True)


def load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def save_json(path: Path, data: Any) -> None:
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def send_telegram_alert(message: str) -> bool:
    """Send operational alert to Telegram if credentials are configured."""
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        return False
    try:
        resp = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": message, "disable_web_page_preview": True},
            timeout=15,
        )
        return resp.ok
    except Exception:
        return False

"""Fetch GoatCounter API v0 stats for PickStyleGo."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone
import os
from typing import Any, Dict, List

import requests


def _safe_int(val: Any) -> int:
    try:
        return int(float(val or 0))
    except (TypeError, ValueError):
        return 0


def fetch_goatcounter_summary() -> Dict[str, Any]:
    """Return 7d/30d GoatCounter summary, daily series, countries, devices, referrers, and top pages."""
    site = os.environ.get("GOATCOUNTER_SITE", "").strip() or ""
    token = os.environ.get("GOATCOUNTER_API_TOKEN", "").strip()
    base_url = f"https://{site}.goatcounter.com"

    default: Dict[str, Any] = {
        "status": "unconfigured",
        "site": site,
        "live_url": f"{base_url}/",
        "visits_7d": 0,
        "pageviews_7d": 0,
        "daily": [],
        "countries": [],
        "devices": [],
        "referrers": [],
        "top_pages": [],
    }
    if not token:
        return default

    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
    }

    now = datetime.now(timezone.utc)
    end_dt = (now + timedelta(days=1)).strftime("%Y-%m-%dT23:59:59Z")
    start_7d = (now - timedelta(days=6)).strftime("%Y-%m-%dT00:00:00Z")
    start_30d = (now - timedelta(days=29)).strftime("%Y-%m-%dT00:00:00Z")

    ok_any = False

    # 1. Total visits & pageviews (7d)
    try:
        r = requests.get(
            f"{base_url}/api/v0/stats/total",
            headers=headers,
            params={"start": start_7d, "end": end_dt},
            timeout=15,
        )
        if r.status_code == 404:
            ok_any = True
        else:
            r.raise_for_status()
            data = r.json() if r.content else {}
            total = _safe_int(data.get("total"))
            events = _safe_int(data.get("total_events"))
            default["visits_7d"] = total
            default["pageviews_7d"] = total + events if events > 0 else total
            ok_any = True
    except Exception as exc:
        print(f"[fetch_goatcounter] total query failed: {exc}")

    # 2. Top pages (7d) & daily series (30d)
    try:
        r_hits_7d = requests.get(
            f"{base_url}/api/v0/stats/hits",
            headers=headers,
            params={"start": start_7d, "end": end_dt, "limit": 20},
            timeout=15,
        )
        r_hits_7d.raise_for_status()
        hits_7d = (r_hits_7d.json() or {}).get("hits") or []
        top_pages: List[Dict[str, Any]] = []
        for h in hits_7d:
            if not isinstance(h, dict):
                continue
            top_pages.append(
                {
                    "path": str(h.get("path") or "/"),
                    "title": str(h.get("title") or ""),
                    "views": _safe_int(h.get("count")),
                }
            )
        default["top_pages"] = top_pages
        ok_any = True
    except Exception as exc:
        print(f"[fetch_goatcounter] hits (7d) query failed: {exc}")

    try:
        r_hits_30d = requests.get(
            f"{base_url}/api/v0/stats/hits",
            headers=headers,
            params={"start": start_30d, "end": end_dt, "daily": "true", "limit": 50},
            timeout=15,
        )
        r_hits_30d.raise_for_status()
        hits_30d = (r_hits_30d.json() or {}).get("hits") or []
        by_day: Dict[str, int] = defaultdict(int)
        for h in hits_30d:
            if not isinstance(h, dict):
                continue
            for st in h.get("stats") or []:
                if not isinstance(st, dict):
                    continue
                day = str(st.get("day") or "")[:10]
                if day:
                    by_day[day] += _safe_int(st.get("daily"))
        default["daily"] = [
            {"date": day, "visits": cnt, "views": cnt}
            for day, cnt in sorted(by_day.items())
        ]
        ok_any = True
    except Exception as exc:
        print(f"[fetch_goatcounter] hits (30d daily) query failed: {exc}")

    # 3. Countries (7d)
    try:
        r_loc = requests.get(
            f"{base_url}/api/v0/stats/locations",
            headers=headers,
            params={"start": start_7d, "end": end_dt, "limit": 15},
            timeout=15,
        )
        r_loc.raise_for_status()
        stats = (r_loc.json() or {}).get("stats") or []
        default["countries"] = [
            {
                "country": str(item.get("name") or item.get("id") or "Unknown"),
                "code": str(item.get("id") or ""),
                "count": _safe_int(item.get("count")),
            }
            for item in stats
            if isinstance(item, dict)
        ]
        ok_any = True
    except Exception as exc:
        print(f"[fetch_goatcounter] locations query failed: {exc}")

    # 4. Referrers (7d)
    try:
        r_ref = requests.get(
            f"{base_url}/api/v0/stats/toprefs",
            headers=headers,
            params={"start": start_7d, "end": end_dt, "limit": 12},
            timeout=15,
        )
        r_ref.raise_for_status()
        stats = (r_ref.json() or {}).get("stats") or []
        default["referrers"] = [
            {
                "name": str(item.get("name") or "(direct)"),
                "count": _safe_int(item.get("count")),
            }
            for item in stats
            if isinstance(item, dict)
        ]
        ok_any = True
    except Exception as exc:
        print(f"[fetch_goatcounter] toprefs query failed: {exc}")

    # 5. Devices / screen sizes (7d)
    try:
        r_sz = requests.get(
            f"{base_url}/api/v0/stats/sizes",
            headers=headers,
            params={"start": start_7d, "end": end_dt},
            timeout=15,
        )
        r_sz.raise_for_status()
        stats = (r_sz.json() or {}).get("stats") or []
        dev_totals: Dict[str, int] = defaultdict(int)
        for item in stats:
            if not isinstance(item, dict):
                continue
            raw_id = str(item.get("id") or item.get("name") or "").lower()
            cnt = _safe_int(item.get("count"))
            if "phone" in raw_id or "mobile" in raw_id:
                dev_totals["Mobile"] += cnt
            elif "tablet" in raw_id:
                dev_totals["Tablet"] += cnt
            elif "desktop" in raw_id or "computer" in raw_id:
                dev_totals["Desktop"] += cnt
            else:
                dev_totals[str(item.get("name") or raw_id or "Other")] += cnt
        default["devices"] = [
            {"device": k, "count": v}
            for k, v in sorted(dev_totals.items(), key=lambda x: x[1], reverse=True)
            if v > 0
        ]
        ok_any = True
    except Exception as exc:
        print(f"[fetch_goatcounter] sizes query failed: {exc}")

    default["status"] = "ok" if ok_any else "error"
    return default

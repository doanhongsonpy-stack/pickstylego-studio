"""Monitor pickstylego.com endpoints + headless Visual QA and send Telegram alert on failure."""

from __future__ import annotations

import argparse
import shutil
import subprocess
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import requests

from config import (
    SITE_URL,
    VISUAL_AUDIT_JSON,
    WEB_HEALTH_JSON,
    WEB_REPO_DIR,
    load_json,
    save_json,
    send_telegram_alert,
)

ENDPOINTS = (
    "/",
    "/pet.html",
    "/home.html",
    "/sitemap.xml",
    "/news-sitemap.xml",
    "/feed.xml",
    "/data/news.json",
)


def _summarize_visual_report(report: Dict[str, Any]) -> Dict[str, Any]:
    totals = report.get("totals") or {}
    return {
        "checked_at": report.get("checked_at", ""),
        "mode": report.get("mode", ""),
        "status": report.get("status", "unknown"),
        "pages_audited": int(totals.get("pages_audited", 0)),
        "broken_images": int(totals.get("broken_images", 0)),
        "same_page_duplicate_images": int(totals.get("same_page_duplicate_images", 0)),
        "cross_page_duplicate_images": int(totals.get("cross_page_duplicate_images", 0)),
        "fallback_images": int(totals.get("fallback_images", 0)),
        "console_and_network_errors": int(totals.get("console_and_network_errors", 0)),
        "mobile_overflow_pages": int(totals.get("mobile_overflow_pages", 0)),
    }


def run_visual_audit(local: bool = False) -> Optional[Dict[str, Any]]:
    """Run headless_visual_audit.mjs in WEB_REPO_DIR and return parsed JSON report."""
    script_path = WEB_REPO_DIR / "scripts" / "headless_visual_audit.mjs"
    if not script_path.exists() or not shutil.which("node"):
        return None
    cmd = ["node", str(script_path)]
    if local:
        cmd.append("--local")
    else:
        cmd.extend(["--base-url", SITE_URL])
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(WEB_REPO_DIR),
            capture_output=True,
            text=True,
            timeout=180,
        )
        if proc.returncode != 0:
            print(f"[update_web_health] Visual audit exited {proc.returncode}: {proc.stderr[:250]}")
        report_file = WEB_REPO_DIR / "tmp" / "visual_audit" / "report.json"
        if report_file.exists():
            report = load_json(report_file, {})
            if isinstance(report, dict) and report:
                save_json(VISUAL_AUDIT_JSON, report)
                return report
    except Exception as exc:
        print(f"[update_web_health] Visual audit error: {exc}")
    return None


def _ingest_existing_visual_audit() -> Optional[Dict[str, Any]]:
    report_file = WEB_REPO_DIR / "tmp" / "visual_audit" / "report.json"
    if report_file.exists():
        report = load_json(report_file, {})
        if isinstance(report, dict) and report:
            save_json(VISUAL_AUDIT_JSON, report)
            return report
    existing = load_json(VISUAL_AUDIT_JSON, {})
    return existing if isinstance(existing, dict) and existing else None


def check_web_health(
    with_visual_audit: bool = False, local_visual_audit: bool = False
) -> Dict[str, Any]:
    results: List[Dict[str, Any]] = []
    failures: List[str] = []

    for path in ENDPOINTS:
        url = f"{SITE_URL}{path}"
        start = time.perf_counter()
        try:
            resp = requests.get(url, timeout=15)
            latency_ms = int((time.perf_counter() - start) * 1000)
            ok = resp.status_code == 200 and len(resp.content) > 50
            results.append(
                {
                    "url": url,
                    "status_code": resp.status_code,
                    "latency_ms": latency_ms,
                    "ok": ok,
                }
            )
            if not ok:
                failures.append(f"{url} -> HTTP {resp.status_code}")
        except Exception as exc:
            latency_ms = int((time.perf_counter() - start) * 1000)
            results.append(
                {
                    "url": url,
                    "status_code": 0,
                    "latency_ms": latency_ms,
                    "ok": False,
                    "error": str(exc)[:150],
                }
            )
            failures.append(f"{url} -> {exc}")

    visual_report = (
        run_visual_audit(local=local_visual_audit)
        if with_visual_audit
        else _ingest_existing_visual_audit()
    )
    visual_summary = _summarize_visual_report(visual_report) if visual_report else None
    if visual_summary:
        if visual_summary["broken_images"] > 0:
            failures.append(f"Visual QA: {visual_summary['broken_images']} broken image(s)")
        if visual_summary["console_and_network_errors"] > 0:
            failures.append(
                f"Visual QA: {visual_summary['console_and_network_errors']} console/network error(s)"
            )
        if visual_summary["mobile_overflow_pages"] > 0:
            failures.append(
                f"Visual QA: {visual_summary['mobile_overflow_pages']} page(s) with mobile horizontal overflow"
            )

    overall = "healthy" if not failures else "degraded"
    payload: Dict[str, Any] = {
        "checked_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "overall_status": overall,
        "endpoints": results,
    }
    if visual_summary:
        payload["visual_qa"] = visual_summary
    save_json(WEB_HEALTH_JSON, payload)

    if failures:
        send_telegram_alert(
            "[ALERT] PickStyleGo Web Health Degraded:\n" + "\n".join(failures)
        )
    print(f"[update_web_health] Status: {overall} ({len(results)} endpoints checked).")
    return payload


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Check PickStyleGo web health & Visual QA.")
    parser.add_argument(
        "--with-visual-audit",
        action="store_true",
        help="Run scripts/headless_visual_audit.mjs in the web repo before updating health JSON.",
    )
    parser.add_argument(
        "--local-visual-audit",
        action="store_true",
        help="When --with-visual-audit is set, audit the local build instead of live site.",
    )
    args = parser.parse_args()
    check_web_health(
        with_visual_audit=args.with_visual_audit,
        local_visual_audit=args.local_visual_audit,
    )

"""Fetch GA4 telemetry via Google Analytics Data API for PickStyleGo."""

from __future__ import annotations

import json
import os
from typing import Any, Dict, List


def _safe_int(val: Any) -> int:
    try:
        return int(float(val or 0))
    except (TypeError, ValueError):
        return 0


def _safe_float(val: Any, digits: int = 1) -> float:
    try:
        return round(float(val or 0.0), digits)
    except (TypeError, ValueError):
        return 0.0


def _format_ga_date(raw: str) -> str:
    s = (raw or "").strip()
    if len(s) == 8 and s.isdigit():
        return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
    return s


def fetch_ga4_summary() -> Dict[str, Any]:
    """Return 7d/30d GA4 summary, daily series, breakdowns, and top pages."""
    default: Dict[str, Any] = {
        "ga4_status": "unconfigured",
        "sessions_7d": 0,
        "users_7d": 0,
        "pageviews_7d": 0,
        "engaged_sessions_7d": 0,
        "avg_session_duration_sec": 0.0,
        "engagement_rate_pct": 0.0,
        "promo_clicks_7d": 0,
        "top_pages": [],
        "daily": [],
        "channels": [],
        "devices": [],
        "countries": [],
        "us_states": [],
        "utm_channels": [],
    }
    property_id = os.environ.get("GA4_PROPERTY_ID", "").strip()
    sa_raw = os.environ.get("GA4_SERVICE_ACCOUNT_JSON", "").strip()
    if not property_id or not sa_raw:
        return default

    try:
        from google.analytics.data_v1beta import BetaAnalyticsDataClient
        from google.analytics.data_v1beta.types import (
            DateRange,
            Dimension,
            Filter,
            FilterExpression,
            Metric,
            OrderBy,
            RunReportRequest,
        )
        from google.oauth2 import service_account

        creds = service_account.Credentials.from_service_account_info(json.loads(sa_raw))
        client = BetaAnalyticsDataClient(credentials=creds)
        prop = f"properties/{property_id}"
    except Exception as exc:
        print(f"[fetch_ga4_metrics] Skipped GA4 client init: {exc}")
        default["ga4_status"] = "error"
        return default

    ok_any = False

    # 1. 7d totals
    try:
        totals_req = RunReportRequest(
            property=prop,
            date_ranges=[DateRange(start_date="7daysAgo", end_date="today")],
            metrics=[
                Metric(name="sessions"),
                Metric(name="totalUsers"),
                Metric(name="screenPageViews"),
                Metric(name="engagedSessions"),
                Metric(name="averageSessionDuration"),
                Metric(name="engagementRate"),
            ],
        )
        totals_res = client.run_report(totals_req)
        ok_any = True
        if totals_res.rows:
            vals = totals_res.rows[0].metric_values
            default["sessions_7d"] = _safe_int(vals[0].value)
            default["users_7d"] = _safe_int(vals[1].value)
            default["pageviews_7d"] = _safe_int(vals[2].value)
            default["engaged_sessions_7d"] = _safe_int(vals[3].value)
            default["avg_session_duration_sec"] = _safe_float(vals[4].value, 1)
            raw_rate = float(vals[5].value or 0.0)
            pct = raw_rate * 100.0 if raw_rate <= 1.0 else raw_rate
            default["engagement_rate_pct"] = round(pct, 1)
    except Exception as exc:
        print(f"[fetch_ga4_metrics] Totals query failed: {exc}")

    # 2. Promo clicks (7d eventCount filtered to promo_click)
    try:
        promo_req = RunReportRequest(
            property=prop,
            date_ranges=[DateRange(start_date="7daysAgo", end_date="today")],
            metrics=[Metric(name="eventCount")],
            dimension_filter=FilterExpression(
                filter=Filter(
                    field_name="eventName",
                    string_filter=Filter.StringFilter(value="promo_click"),
                )
            ),
        )
        promo_res = client.run_report(promo_req)
        ok_any = True
        if promo_res.rows:
            default["promo_clicks_7d"] = _safe_int(promo_res.rows[0].metric_values[0].value)
    except Exception as exc:
        print(f"[fetch_ga4_metrics] Promo click query failed: {exc}")

    # 3. Top pages (7d)
    try:
        pages_req = RunReportRequest(
            property=prop,
            date_ranges=[DateRange(start_date="7daysAgo", end_date="today")],
            dimensions=[Dimension(name="pagePath")],
            metrics=[Metric(name="screenPageViews"), Metric(name="sessions")],
            order_bys=[
                OrderBy(
                    metric=OrderBy.MetricOrderBy(metric_name="screenPageViews"),
                    desc=True,
                )
            ],
            limit=10,
        )
        pages_res = client.run_report(pages_req)
        ok_any = True
        top_pages: List[Dict[str, Any]] = []
        for row in pages_res.rows:
            top_pages.append(
                {
                    "path": row.dimension_values[0].value,
                    "views": _safe_int(row.metric_values[0].value),
                    "sessions": _safe_int(row.metric_values[1].value),
                }
            )
        default["top_pages"] = top_pages
    except Exception as exc:
        print(f"[fetch_ga4_metrics] Top pages query failed: {exc}")

    # 4. Daily series (last 30 days)
    try:
        daily_req = RunReportRequest(
            property=prop,
            date_ranges=[DateRange(start_date="30daysAgo", end_date="today")],
            dimensions=[Dimension(name="date")],
            metrics=[
                Metric(name="totalUsers"),
                Metric(name="sessions"),
                Metric(name="screenPageViews"),
            ],
            order_bys=[
                OrderBy(
                    dimension=OrderBy.DimensionOrderBy(dimension_name="date"),
                    desc=False,
                )
            ],
            limit=35,
        )
        daily_res = client.run_report(daily_req)
        ok_any = True
        daily: List[Dict[str, Any]] = []
        for row in daily_res.rows:
            daily.append(
                {
                    "date": _format_ga_date(row.dimension_values[0].value),
                    "users": _safe_int(row.metric_values[0].value),
                    "sessions": _safe_int(row.metric_values[1].value),
                    "views": _safe_int(row.metric_values[2].value),
                }
            )
        daily.sort(key=lambda d: d["date"])
        default["daily"] = daily
    except Exception as exc:
        print(f"[fetch_ga4_metrics] Daily query failed: {exc}")

    # 5. Channels (7d)
    try:
        ch_req = RunReportRequest(
            property=prop,
            date_ranges=[DateRange(start_date="7daysAgo", end_date="today")],
            dimensions=[Dimension(name="sessionDefaultChannelGroup")],
            metrics=[
                Metric(name="sessions"),
                Metric(name="totalUsers"),
                Metric(name="screenPageViews"),
            ],
            order_bys=[
                OrderBy(
                    metric=OrderBy.MetricOrderBy(metric_name="sessions"),
                    desc=True,
                )
            ],
            limit=10,
        )
        ch_res = client.run_report(ch_req)
        ok_any = True
        default["channels"] = [
            {
                "channel": row.dimension_values[0].value,
                "sessions": _safe_int(row.metric_values[0].value),
                "users": _safe_int(row.metric_values[1].value),
                "views": _safe_int(row.metric_values[2].value),
            }
            for row in ch_res.rows
        ]
    except Exception as exc:
        print(f"[fetch_ga4_metrics] Channels query failed: {exc}")

    # 6. Devices (7d)
    try:
        dev_req = RunReportRequest(
            property=prop,
            date_ranges=[DateRange(start_date="7daysAgo", end_date="today")],
            dimensions=[Dimension(name="deviceCategory")],
            metrics=[Metric(name="sessions"), Metric(name="totalUsers")],
            order_bys=[
                OrderBy(
                    metric=OrderBy.MetricOrderBy(metric_name="sessions"),
                    desc=True,
                )
            ],
            limit=5,
        )
        dev_res = client.run_report(dev_req)
        ok_any = True
        default["devices"] = [
            {
                "device": row.dimension_values[0].value,
                "sessions": _safe_int(row.metric_values[0].value),
                "users": _safe_int(row.metric_values[1].value),
            }
            for row in dev_res.rows
        ]
    except Exception as exc:
        print(f"[fetch_ga4_metrics] Devices query failed: {exc}")

    # 7. Countries (7d)
    try:
        cty_req = RunReportRequest(
            property=prop,
            date_ranges=[DateRange(start_date="7daysAgo", end_date="today")],
            dimensions=[Dimension(name="country")],
            metrics=[
                Metric(name="sessions"),
                Metric(name="totalUsers"),
                Metric(name="screenPageViews"),
            ],
            order_bys=[
                OrderBy(
                    metric=OrderBy.MetricOrderBy(metric_name="sessions"),
                    desc=True,
                )
            ],
            limit=15,
        )
        cty_res = client.run_report(cty_req)
        ok_any = True
        default["countries"] = [
            {
                "country": row.dimension_values[0].value,
                "sessions": _safe_int(row.metric_values[0].value),
                "users": _safe_int(row.metric_values[1].value),
                "views": _safe_int(row.metric_values[2].value),
            }
            for row in cty_res.rows
        ]
    except Exception as exc:
        print(f"[fetch_ga4_metrics] Countries query failed: {exc}")

    # 8. US States (7d)
    try:
        us_req = RunReportRequest(
            property=prop,
            date_ranges=[DateRange(start_date="7daysAgo", end_date="today")],
            dimensions=[Dimension(name="region")],
            metrics=[Metric(name="sessions"), Metric(name="totalUsers")],
            dimension_filter=FilterExpression(
                filter=Filter(
                    field_name="country",
                    string_filter=Filter.StringFilter(value="United States"),
                )
            ),
            order_bys=[
                OrderBy(
                    metric=OrderBy.MetricOrderBy(metric_name="sessions"),
                    desc=True,
                )
            ],
            limit=12,
        )
        us_res = client.run_report(us_req)
        ok_any = True
        default["us_states"] = [
            {
                "region": row.dimension_values[0].value,
                "sessions": _safe_int(row.metric_values[0].value),
                "users": _safe_int(row.metric_values[1].value),
            }
            for row in us_res.rows
        ]
    except Exception as exc:
        print(f"[fetch_ga4_metrics] US states query failed: {exc}")

    # 9. UTM / Session Source (7d)
    try:
        utm_req = RunReportRequest(
            property=prop,
            date_ranges=[DateRange(start_date="7daysAgo", end_date="today")],
            dimensions=[Dimension(name="sessionSource")],
            metrics=[
                Metric(name="sessions"),
                Metric(name="engagedSessions"),
                Metric(name="screenPageViews"),
                Metric(name="averageSessionDuration"),
            ],
            order_bys=[
                OrderBy(
                    metric=OrderBy.MetricOrderBy(metric_name="sessions"),
                    desc=True,
                )
            ],
            limit=10,
        )
        utm_res = client.run_report(utm_req)
        ok_any = True
        default["utm_channels"] = [
            {
                "source": row.dimension_values[0].value,
                "sessions": _safe_int(row.metric_values[0].value),
                "engaged_sessions": _safe_int(row.metric_values[1].value),
                "views": _safe_int(row.metric_values[2].value),
                "avg_duration_sec": _safe_float(row.metric_values[3].value, 1),
            }
            for row in utm_res.rows
        ]
    except Exception as exc:
        print(f"[fetch_ga4_metrics] UTM channels query failed: {exc}")

    default["ga4_status"] = "ok" if ok_any else "error"
    return default

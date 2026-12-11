"""Preemptive catalog health sweep across all Paper Boy News feeds.

Fetches every source in ``web/src/data/feed-catalog.yaml`` (including
unsubscribed feeds) with ``include_images=False`` to verify RSS availability
and article extraction health before silent source deaths affect readers.

Usage:
  python scripts/check_catalog_health.py                # Full sweep + DB upsert + alert
  python scripts/check_catalog_health.py --dry-run      # No DB writes, no email
  python scripts/check_catalog_health.py --limit 5      # Quick check on first 5 feeds
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from datetime import datetime
from html import escape as _escape
from pathlib import Path
from zoneinfo import ZoneInfo

import resend
import yaml

_REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_REPO_ROOT / "src"))
sys.path.insert(0, str(_REPO_ROOT))

from paper_boy.cache import ContentCache
from paper_boy.config import Config, DeliveryConfig, FeedConfig, NewspaperConfig
from paper_boy.feeds import FeedObservation, fetch_feeds, get_feed_observations
from scripts.build_for_users import (
    _make_feed_observation,
    compute_feed_health,
    get_supabase,
    upsert_feed_stats,
)

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
logger = logging.getLogger(__name__)

CATALOG_PATH = _REPO_ROOT / "web" / "src" / "data" / "feed-catalog.yaml"

_STATUS_SORT_ORDER = {
    "broken": 0,
    "degraded": 1,
    "unknown": 2,
    "quiet": 3,
    "healthy": 4,
}


def load_catalog_feeds(catalog_path: Path = CATALOG_PATH) -> list[FeedConfig]:
    """Load all unique feeds from feed-catalog.yaml in catalog order."""
    with open(catalog_path, encoding="utf-8") as f:
        catalog = yaml.safe_load(f) or {}

    feeds: list[FeedConfig] = []
    seen_urls: set[str] = set()

    for category in catalog.get("categories", []) or []:
        cat_name = category.get("name", "")
        for feed in category.get("feeds", []) or []:
            url = (feed.get("url") or "").strip()
            name = (feed.get("name") or "").strip()
            if not url or url in seen_urls:
                continue
            seen_urls.add(url)
            feeds.append(FeedConfig(name=name or url, url=url, category=cat_name))

    return feeds


def run_health_fetch(
    feeds: list[FeedConfig],
    *,
    cache: ContentCache | None = None,
) -> list[FeedObservation]:
    """Run a lightweight fetch_feeds() pass with include_images=False.

    Ensures every requested catalog feed produces a FeedObservation (marking
    missing feeds as failed so silent exceptions never hide dead sources).
    """
    if not feeds:
        return []

    config = Config(
        newspaper=NewspaperConfig(
            title="Catalog Health Check",
            language="en",
            total_article_budget=0,
            reading_time_minutes=0,
            include_images=False,
        ),
        feeds=feeds,
        delivery=DeliveryConfig(method="local"),
    )

    shared_cache = cache if cache is not None else ContentCache()
    fetch_feeds(config, cache=shared_cache)
    observations = list(get_feed_observations())

    # Guarantee coverage even if an unexpected error skipped observation recording
    observed_urls = {obs.feed_url for obs in observations}
    for feed_cfg in feeds:
        if feed_cfg.url not in observed_urls:
            observations.append(
                _make_feed_observation(
                    feed_url=feed_cfg.url,
                    feed_name=feed_cfg.name,
                    total_entries=0,
                    fresh_24h=0,
                    fresh_48h=0,
                    attempted=0,
                    extracted=0,
                    avg_word_count=0.0,
                    median_word_count=0.0,
                    avg_images=0.0,
                    failed=True,
                    error="No observation recorded during fetch",
                )
            )

    return observations


def evaluate_observations_local(
    observations: list[FeedObservation],
    *,
    today: str | None = None,
) -> list[dict]:
    """Evaluate single-run health locally (used in --dry-run or without DB)."""
    run_date = today or datetime.now(ZoneInfo("UTC")).date().isoformat()
    results: list[dict] = []

    for obs in observations:
        obs_failed = bool(getattr(obs, "failed", False))
        obs_error = getattr(obs, "error", None)
        entry = {
            "date": run_date,
            "fresh_24h": obs.fresh_24h,
            "attempted": obs.attempted,
            "extracted": obs.extracted,
            "avg_words": round(obs.avg_word_count, 1),
            "median_words": round(obs.median_word_count, 1),
            "failed": obs_failed,
        }
        health = compute_feed_health([entry], float(obs.fresh_24h), latest_failed=obs_failed)
        results.append(
            {
                **health,
                "feed_url": obs.feed_url,
                "feed_name": obs.feed_name,
                "fresh_24h": obs.fresh_24h,
                "attempted": obs.attempted,
                "extracted": obs.extracted,
                "failed": obs_failed,
                "last_error": str(obs_error)[:500] if (obs_failed and obs_error) else None,
            }
        )

    return results


def format_markdown_summary(
    results: list[dict],
    *,
    run_date: str | None = None,
) -> str:
    """Format catalog health results as a crisp Markdown summary table."""
    date_label = run_date or datetime.now(ZoneInfo("UTC")).date().isoformat()
    counts: dict[str, int] = {
        "healthy": 0,
        "quiet": 0,
        "degraded": 0,
        "broken": 0,
        "unknown": 0,
    }
    for r in results:
        status = r.get("health_status", "unknown")
        counts[status] = counts.get(status, 0) + 1

    sorted_rows = sorted(
        results,
        key=lambda r: (
            _STATUS_SORT_ORDER.get(r.get("health_status", "unknown"), 99),
            (r.get("feed_name") or "").lower(),
        ),
    )

    lines = [
        f"## Catalog Health Sweep ({date_label})",
        "",
        (
            f"Summary: **{counts['healthy']} healthy**, "
            f"**{counts['quiet']} quiet**, "
            f"**{counts['degraded']} degraded**, "
            f"**{counts['broken']} broken**, "
            f"**{counts['unknown']} unknown** "
            f"(total {len(results)} feeds)"
        ),
        "",
        "| Feed | Status | Fresh 24h | Attempted | Extracted | Rate | Zero Days | Error |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | --- |",
    ]

    for r in sorted_rows:
        name = str(r.get("feed_name") or r.get("feed_url") or "").replace("|", "\\|")
        status = r.get("health_status", "unknown")
        fresh = r.get("fresh_24h", 0)
        attempted = r.get("attempted", 0)
        extracted = r.get("extracted", 0)
        rate = r.get("extraction_rate")
        rate_str = f"{rate * 100:.0f}%" if rate is not None else "—"
        zero_days = r.get("consecutive_zero_days", 0)
        raw_err = (r.get("last_error") or "").replace("\n", " ").replace("|", "\\|")
        err_str = raw_err[:80] + ("…" if len(raw_err) > 80 else "") if raw_err else "—"
        lines.append(
            f"| {name} | {status} | {fresh} | {attempted} | {extracted} | {rate_str} | {zero_days} | {err_str} |"
        )

    return "\n".join(lines)


def format_alert_email(
    unhealthy: list[dict],
    *,
    run_date: str | None = None,
) -> tuple[str, str]:
    """Build (subject, html) for a concise catalog health digest alert email."""
    date_label = run_date or datetime.now(ZoneInfo("UTC")).date().isoformat()
    sorted_items = sorted(
        unhealthy,
        key=lambda r: (
            _STATUS_SORT_ORDER.get(r.get("health_status", "unknown"), 99),
            (r.get("feed_name") or "").lower(),
        ),
    )
    n_broken = sum(1 for r in sorted_items if r.get("health_status") == "broken")
    n_degraded = sum(1 for r in sorted_items if r.get("health_status") == "degraded")

    parts = []
    if n_broken:
        parts.append(f"{n_broken} broken")
    if n_degraded:
        parts.append(f"{n_degraded} degraded")
    summary_part = ", ".join(parts) or f"{len(sorted_items)} unhealthy"
    subject = f"[Paper Boy] Catalog Health Alert: {summary_part} ({date_label})"

    rows_html = []
    for r in sorted_items:
        status = r.get("health_status", "unknown")
        badge_color = "#8B2500" if status == "broken" else "#9a5b00"
        rate = r.get("extraction_rate")
        rate_str = f"{rate * 100:.0f}%" if rate is not None else "—"
        err = r.get("last_error") or "—"
        rows_html.append(
            "<tr>"
            f'<td style="padding:6px 8px;border-bottom:1px solid #ddd5c0;">'
            f'<strong>{_escape(str(r.get("feed_name", "")))}</strong><br>'
            f'<span style="font-size:11px;color:#6b5e50;">{_escape(str(r.get("feed_url", "")))}</span>'
            "</td>"
            f'<td style="padding:6px 8px;border-bottom:1px solid #ddd5c0;color:{badge_color};font-weight:700;text-transform:uppercase;font-size:12px;">'
            f"{_escape(status)}</td>"
            f'<td style="padding:6px 8px;border-bottom:1px solid #ddd5c0;text-align:right;">'
            f'{r.get("extracted", 0)}/{r.get("attempted", 0)} ({rate_str})</td>'
            f'<td style="padding:6px 8px;border-bottom:1px solid #ddd5c0;text-align:right;">'
            f'{r.get("consecutive_zero_days", 0)}d</td>'
            f'<td style="padding:6px 8px;border-bottom:1px solid #ddd5c0;font-size:12px;color:#6b5e50;">'
            f"{_escape(str(err)[:120])}</td>"
            "</tr>"
        )

    html = (
        "<!DOCTYPE html><html lang=\"en\"><head><meta charset=\"utf-8\"></head>"
        "<body style=\"margin:0;padding:24px;background-color:#f0e8d0;color:#1a1008;font-family:Georgia,serif;\">"
        "<div style=\"max-width:680px;margin:0 auto;\">"
        f"<h2 style=\"margin:0 0 8px;border-bottom:2px solid #1a1008;padding-bottom:8px;\">"
        f"Paper Boy News — Catalog Health Alert ({_escape(date_label)})</h2>"
        f"<p style=\"margin:8px 0 16px;font-size:14px;color:#6b5e50;\">"
        f"The weekly preemptive catalog sweep detected <strong>{_escape(summary_part)}</strong> "
        f"source(s) needing attention.</p>"
        "<table width=\"100%\" cellpadding=\"0\" cellspacing=\"0\" style=\"border-collapse:collapse;font-size:13px;\">"
        "<thead><tr style=\"text-align:left;border-bottom:2px solid #1a1008;\">"
        "<th style=\"padding:6px 8px;\">Feed</th>"
        "<th style=\"padding:6px 8px;\">Status</th>"
        "<th style=\"padding:6px 8px;text-align:right;\">Extraction</th>"
        "<th style=\"padding:6px 8px;text-align:right;\">Zero Days</th>"
        "<th style=\"padding:6px 8px;\">Last Error</th>"
        "</tr></thead>"
        f"<tbody>{''.join(rows_html)}</tbody>"
        "</table>"
        "</div></body></html>"
    )
    return subject, html


def send_health_alert(
    results: list[dict],
    *,
    dry_run: bool = False,
    run_date: str | None = None,
) -> bool:
    """Send ONE digest email if any feed is broken or degraded.

    Returns True if an alert email was sent, False otherwise.
    Never logs secrets or recipient addresses.
    """
    unhealthy = [
        r for r in results if r.get("health_status") in ("broken", "degraded")
    ]
    if not unhealthy or dry_run:
        return False

    api_key = os.environ.get("RESEND_API_KEY")
    admin_email = os.environ.get("ADMIN_ALERT_EMAIL")
    if not api_key or not admin_email:
        logger.info(
            "Skipping health alert email (%d unhealthy feeds): RESEND_API_KEY or ADMIN_ALERT_EMAIL not set",
            len(unhealthy),
        )
        return False

    subject, html = format_alert_email(unhealthy, run_date=run_date)
    try:
        resend.api_key = api_key
        resend.Emails.send(
            {
                "from": "Paper Boy News <delivery@paper-boy-news.com>",
                "to": [admin_email],
                "subject": subject,
                "html": html,
            }
        )
        logger.info(
            "Sent catalog health digest alert covering %d unhealthy feed(s)",
            len(unhealthy),
        )
        return True
    except Exception as e:
        logger.warning("Failed to send catalog health alert email: %s", e)
        return False


def run_sweep(
    *,
    dry_run: bool = False,
    limit: int | None = None,
    catalog_path: Path = CATALOG_PATH,
) -> list[dict]:
    """Execute the full catalog health sweep and return per-feed health results."""
    feeds = load_catalog_feeds(catalog_path)
    if limit is not None and limit > 0:
        feeds = feeds[:limit]

    logger.info(
        "Starting catalog health sweep for %d feed(s) (dry_run=%s)",
        len(feeds),
        dry_run,
    )

    observations = run_health_fetch(feeds)
    run_date = datetime.now(ZoneInfo("UTC")).date().isoformat()

    has_supabase_env = bool(
        os.environ.get("SUPABASE_URL") and os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
    )
    if not dry_run and has_supabase_env:
        sb = get_supabase()
        health_by_url = upsert_feed_stats(sb, observations)
        results = list(health_by_url.values())
    else:
        if not dry_run and not has_supabase_env:
            logger.info("Supabase env vars not set — skipping feed_stats upsert")
        results = evaluate_observations_local(observations, today=run_date)

    summary = format_markdown_summary(results, run_date=run_date)
    print(summary)

    send_health_alert(results, dry_run=dry_run, run_date=run_date)
    return results


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Check RSS & extraction health for all catalog feeds."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Run health checks without writing to Supabase or sending emails.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Check only the first N catalog feeds.",
    )
    parser.add_argument(
        "--catalog",
        type=Path,
        default=CATALOG_PATH,
        help="Path to feed-catalog.yaml.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    run_sweep(dry_run=args.dry_run, limit=args.limit, catalog_path=args.catalog)


if __name__ == "__main__":
    main()

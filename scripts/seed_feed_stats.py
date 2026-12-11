"""Seed feed_stats table with feed observation data.

Two modes:
  1. RSS scan (default): Fetches each catalog RSS feed, counts entries and
     freshness. Fast but no extraction stats (word counts, images).
  2. From build (--from-build): Reads feed observations saved by a local
     `paper-boy build` run. Full extraction stats including real word counts,
     extraction rates, and image counts.

Usage:
  python scripts/seed_feed_stats.py                 # RSS scan only
  python scripts/seed_feed_stats.py --from-build    # From local build data

Requires SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY environment variables.
"""

from __future__ import annotations

import calendar
import json
import logging
import os
import signal
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

import feedparser
import yaml

_REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(_REPO_ROOT / "src"))
sys.path.insert(0, str(_REPO_ROOT))

from supabase import create_client

from paper_boy.feeds import FeedObservation
from scripts.build_for_users import (
    _make_feed_observation,
    compute_feed_health,
    upsert_feed_stats,
)

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
logger = logging.getLogger(__name__)

CATALOG_PATH = _REPO_ROOT / "web" / "src" / "data" / "feed-catalog.yaml"
OBSERVATIONS_PATH = _REPO_ROOT / "audit" / "feed-observations.json"
FEED_TIMEOUT = 30

# Domain-specific feeds that don't use standard RSS
SKIP_DOMAINS = {
    "bloomberg.com",
    "reuters.com",
    "scientificamerican.com",
    "ft.com",
    "businessoffashion.com",
}


def entry_age_hours(entry) -> float | None:
    """Return entry age in hours, or None if no date."""
    date_tuple = entry.get("published_parsed") or entry.get("updated_parsed")
    if not date_tuple:
        return None
    try:
        entry_ts = calendar.timegm(date_tuple[:9])
        return (time.time() - entry_ts) / 3600
    except (TypeError, OverflowError, ValueError):
        return None


def scan_feed(url: str, name: str) -> FeedObservation | None:
    """Fetch a single RSS feed and compute entry-level stats as a FeedObservation."""
    domain = urlparse(url).netloc
    if any(skip in domain for skip in SKIP_DOMAINS):
        logger.info("Skipping domain-specific feed: %s (%s)", name, domain)
        return None

    def _timeout_handler(signum, frame):
        raise TimeoutError(f"Feed fetch timed out after {FEED_TIMEOUT}s")

    old_handler = signal.signal(signal.SIGALRM, _timeout_handler)
    signal.alarm(FEED_TIMEOUT)
    try:
        feed = feedparser.parse(url)
    except TimeoutError as e:
        logger.warning("Timeout fetching %s", name)
        return _make_feed_observation(
            feed_url=url,
            feed_name=name,
            total_entries=0,
            fresh_24h=0,
            fresh_48h=0,
            attempted=0,
            extracted=0,
            avg_word_count=0.0,
            median_word_count=0.0,
            avg_images=0.0,
            failed=True,
            error=str(e),
        )
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, old_handler)

    if feed.bozo and not feed.entries:
        err = str(getattr(feed, "bozo_exception", "RSS parse error"))
        logger.warning("Failed to parse %s: %s", name, err)
        return _make_feed_observation(
            feed_url=url,
            feed_name=name,
            total_entries=0,
            fresh_24h=0,
            fresh_48h=0,
            attempted=0,
            extracted=0,
            avg_word_count=0.0,
            median_word_count=0.0,
            avg_images=0.0,
            failed=True,
            error=err,
        )

    entries = feed.entries[:20]  # Match _FETCH_CAP_PER_FEED
    total = len(entries)

    fresh_24h = 0
    fresh_48h = 0
    for e in entries:
        age = entry_age_hours(e)
        if age is not None:
            if age <= 24:
                fresh_24h += 1
            if age <= 48:
                fresh_48h += 1
        else:
            fresh_24h += 1
            fresh_48h += 1

    return _make_feed_observation(
        feed_url=url,
        feed_name=name,
        total_entries=total,
        fresh_24h=fresh_24h,
        fresh_48h=fresh_48h,
        attempted=0,
        extracted=0,
        avg_word_count=0.0,
        median_word_count=0.0,
        avg_images=0.0,
    )


def observation_from_dict(obs: dict) -> FeedObservation:
    """Convert a FeedObservation dict (from JSON) into a FeedObservation."""
    return _make_feed_observation(
        feed_url=obs["feed_url"],
        feed_name=obs["feed_name"],
        total_entries=int(obs.get("total_entries", 0) or 0),
        fresh_24h=int(obs.get("fresh_24h", 0) or 0),
        fresh_48h=int(obs.get("fresh_48h", 0) or 0),
        attempted=int(obs.get("attempted", 0) or 0),
        extracted=int(obs.get("extracted", 0) or 0),
        avg_word_count=float(obs.get("avg_word_count", 0.0) or 0.0),
        median_word_count=float(obs.get("median_word_count", 0.0) or 0.0),
        avg_images=float(obs.get("avg_images", 0.0) or 0.0),
        failed=bool(obs.get("failed", False)),
        error=obs.get("error"),
    )


def run_scan(sb) -> None:
    """Mode 1: RSS scan of all catalog feeds."""
    with open(CATALOG_PATH) as f:
        catalog = yaml.safe_load(f)

    feeds: list[tuple[str, str]] = []
    for category in catalog.get("categories", []):
        for feed in category.get("feeds", []):
            feeds.append((feed["url"], feed["name"]))

    logger.info("Scanning %d catalog feeds...", len(feeds))

    observations: list[FeedObservation] = []
    for url, name in feeds:
        obs = scan_feed(url, name)
        if obs is not None:
            observations.append(obs)

    health_by_url = upsert_feed_stats(sb, observations)
    for obs in observations:
        health = health_by_url.get(obs.feed_url, {})
        logger.info(
            "  %s: %d entries, %d fresh (24h), status=%s",
            obs.feed_name,
            obs.total_entries,
            obs.fresh_24h,
            health.get("health_status", "unknown"),
        )

    logger.info("Seeded feed stats for %d/%d feeds", len(observations), len(feeds))


def run_from_build(sb) -> None:
    """Mode 2: Push observations from a local build."""
    if not OBSERVATIONS_PATH.exists():
        logger.error(
            "No observations file found at %s\n"
            "Run 'paper-boy build' first to generate observations.",
            OBSERVATIONS_PATH,
        )
        sys.exit(1)

    with open(OBSERVATIONS_PATH) as f:
        raw_observations = json.load(f)

    logger.info(
        "Loading %d feed observations from %s",
        len(raw_observations),
        OBSERVATIONS_PATH,
    )

    observations = [observation_from_dict(obs) for obs in raw_observations]
    health_by_url = upsert_feed_stats(sb, observations)

    for obs in observations:
        health = health_by_url.get(obs.feed_url, {})
        logger.info(
            "  %s: %d/%d extracted, median %.0f words, ~%.1f min/day, status=%s",
            obs.feed_name,
            obs.extracted,
            obs.attempted,
            obs.median_word_count,
            health.get("daily_read_min", 0.0),
            health.get("health_status", "unknown"),
        )

    logger.info("Pushed feed stats for %d feeds from build data", len(observations))


def main():
    sb_url = os.environ.get("SUPABASE_URL")
    sb_key = os.environ.get("SUPABASE_SERVICE_ROLE_KEY")
    if not sb_url or not sb_key:
        logger.error("Set SUPABASE_URL and SUPABASE_SERVICE_ROLE_KEY")
        sys.exit(1)

    sb = create_client(sb_url, sb_key)

    if "--from-build" in sys.argv:
        run_from_build(sb)
    else:
        run_scan(sb)


if __name__ == "__main__":
    main()

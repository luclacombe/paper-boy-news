"""Build and deliver newspapers for web app users via Supabase.

Four modes:
  1. On-demand: BUILD_RECORD_ID set — build (or deliver) for a single record
  2. Build:     BUILD_MODE=build — build users whose local time is midnight–5 AM
  3. Deliver:   BUILD_MODE=deliver — deliver pre-built papers once due (self-healing)
  4. Cleanup:   BUILD_MODE=cleanup — purge expired web editions and old EPUBs

Six build windows run every 4 hours (03:45, 07:45, 11:45, 15:45, 19:45, 23:45 UTC).
Each window builds only users where it's currently midnight–5 AM local time.
Edition date = today's calendar date in the user's timezone (no rollover).

Environment variables:
  SUPABASE_URL              — Supabase project URL
  SUPABASE_SERVICE_ROLE_KEY — Service role key (bypasses RLS)
  GOOGLE_CLIENT_ID          — For OAuth token refresh
  GOOGLE_CLIENT_SECRET      — For OAuth token refresh
  WEB_APP_URL               — Base URL for web reader links
  BUILD_RECORD_ID           — (optional) Specific delivery_history record ID
  BUILD_MODE                — (optional) "build", "deliver", or "cleanup"
"""

from __future__ import annotations

import json
import logging
import os
import secrets
import sys
import tempfile
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

# Ensure src/ is importable
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from supabase import create_client

from paper_boy.config import (
    Config,
    DeliveryConfig,
    EmailConfig,
    FeedConfig,
    GoogleDriveConfig,
    NewspaperConfig,
)
import resend

from paper_boy.cache import ContentCache
from paper_boy.delivery import deliver, deliver_resend_web_link

from paper_boy.email_template import (
    render_admin_alert_email,
    render_empty_edition_email,
    render_failure_email,
)
from paper_boy.feeds import FeedObservation, get_feed_observations
from paper_boy.main import EmptyEditionError, build_newspaper

logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
logger = logging.getLogger(__name__)

EDITION_ROLLOVER_HOUR = 5

# Average reading speed (words per minute) for reading time estimation
_READING_WPM = 238

# Web reader & storage retention constants
WEB_APP_URL = os.environ.get("WEB_APP_URL", "https://www.paper-boy-news.com").rstrip("/")
WEB_EDITION_UNOPENED_TTL_DAYS = 7
WEB_EDITION_PURGED_RETENTION_DAYS = 30
EPUB_STORAGE_RETENTION_DAYS = 14

# New health columns added in migration 20261210203100 (stripped on PGRST204 schema drift)
_FEED_STATS_HEALTH_COLUMNS = (
    "extractable_per_day",
    "extraction_rate",
    "consecutive_zero_days",
    "health_status",
    "last_error",
)


def _make_feed_observation(
    *,
    feed_url: str,
    feed_name: str,
    total_entries: int,
    fresh_24h: int,
    fresh_48h: int,
    attempted: int,
    extracted: int,
    avg_word_count: float,
    median_word_count: float,
    avg_images: float,
    failed: bool = False,
    error: str | None = None,
) -> FeedObservation:
    """Construct a FeedObservation compatible with both pre- and post-health schemas."""
    try:
        return FeedObservation(
            feed_url=feed_url,
            feed_name=feed_name,
            total_entries=total_entries,
            fresh_24h=fresh_24h,
            fresh_48h=fresh_48h,
            attempted=attempted,
            extracted=extracted,
            avg_word_count=avg_word_count,
            median_word_count=median_word_count,
            avg_images=avg_images,
            failed=failed,
            error=error,
        )
    except TypeError:
        obs = FeedObservation(
            feed_url=feed_url,
            feed_name=feed_name,
            total_entries=total_entries,
            fresh_24h=fresh_24h,
            fresh_48h=fresh_48h,
            attempted=attempted,
            extracted=extracted,
            avg_word_count=avg_word_count,
            median_word_count=median_word_count,
            avg_images=avg_images,
        )
        obs.failed = failed  # type: ignore[attr-defined]
        obs.error = error  # type: ignore[attr-defined]
        return obs


def compute_feed_health(
    history: list[dict],
    articles_per_day: float = 0.0,
    latest_failed: bool = False,
    *,
    previous_estimated_read_min: float = 0.0,
) -> dict:
    """Compute rolling volume, read time, extraction rate, and health status.

    Inspects a rolling 30-day list of history entries
    (``{date, fresh_24h, attempted, extracted, avg_words, median_words, failed?}``)
    and returns derived metrics without clobbering ``estimated_read_min`` to 0 on
    quiet/failed days or misclassifying scarce weekly feeds as broken.
    """
    ordered = sorted(history, key=lambda h: h.get("date", ""))

    if ordered:
        rolling_apd = sum((h.get("fresh_24h", 0) or 0) for h in ordered) / len(ordered)
        extractable_per_day = round(
            sum((h.get("extracted", 0) or 0) for h in ordered) / len(ordered),
            2,
        )
    else:
        rolling_apd = float(articles_per_day or 0.0)
        extractable_per_day = 0.0

    computed_apd = round(rolling_apd, 2)
    # Use rolling average when positive; otherwise respect historical baseline
    # passed by caller so a suddenly-empty daily feed isn't mistaken for quiet.
    baseline_apd = rolling_apd if rolling_apd > 0 else float(articles_per_day or 0.0)

    # 30-day rolling median of word count ONLY across entries with extracted > 0
    positive_word_samples: list[float] = []
    for h in ordered:
        if (h.get("extracted", 0) or 0) > 0:
            words = h.get("median_words") or h.get("avg_words") or 0
            if words and words > 0:
                positive_word_samples.append(float(words))

    if positive_word_samples:
        sorted_w = sorted(positive_word_samples)
        mid = len(sorted_w) // 2
        if len(sorted_w) % 2 == 0:
            rolling_words = (sorted_w[mid - 1] + sorted_w[mid]) / 2.0
        else:
            rolling_words = sorted_w[mid]
        estimated_read_min = round(rolling_words / float(_READING_WPM), 2)
    else:
        estimated_read_min = round(float(previous_estimated_read_min or 0.0), 2)

    daily_read_min = round(extractable_per_day * estimated_read_min, 2)

    # Extraction rate over the last 7 observed days with attempted > 0
    attempted_days = [h for h in ordered if (h.get("attempted", 0) or 0) > 0][-7:]
    sum_attempted_7d = sum((h.get("attempted", 0) or 0) for h in attempted_days)
    sum_extracted_7d = sum((h.get("extracted", 0) or 0) for h in attempted_days)
    extraction_rate: float | None = (
        round(sum_extracted_7d / sum_attempted_7d, 3) if sum_attempted_7d > 0 else None
    )

    # Trailing consecutive zero-extraction days (excluding normal quiet scarce feeds)
    consecutive_zero_days = 0
    for idx, h in enumerate(reversed(ordered)):
        extracted = h.get("extracted", 0) or 0
        attempted = h.get("attempted", 0) or 0
        fresh_24h = h.get("fresh_24h", 0) or 0
        is_failed = bool(h.get("failed", False)) or (idx == 0 and latest_failed)
        if extracted == 0 and (
            attempted > 0
            or is_failed
            or (fresh_24h == 0 and baseline_apd >= 1.0)
        ):
            consecutive_zero_days += 1
        else:
            break

    def _day_hard_failed(entry: dict, is_latest: bool = False) -> bool:
        att = entry.get("attempted", 0) or 0
        ext = entry.get("extracted", 0) or 0
        failed = bool(entry.get("failed", False)) or (is_latest and latest_failed)
        return failed or (att >= 3 and ext == 0)

    if not ordered:
        health_status = "broken" if latest_failed else "unknown"
    else:
        latest = ordered[-1]
        latest_is_failed = bool(latest.get("failed", False)) or latest_failed
        last_two_hard_failed = (
            len(ordered) >= 2
            and _day_hard_failed(ordered[-1], is_latest=True)
            and _day_hard_failed(ordered[-2], is_latest=False)
        )
        recent_window = ordered[-7:]
        has_recent_extracted = any((h.get("extracted", 0) or 0) > 0 for h in recent_window)

        if consecutive_zero_days >= 3 or last_two_hard_failed:
            health_status = "broken"
        elif consecutive_zero_days == 2 or (
            extraction_rate is not None
            and extraction_rate < 0.30
            and sum_attempted_7d >= 5
        ):
            health_status = "degraded"
        elif (
            baseline_apd < 0.5
            and (latest.get("fresh_24h", 0) or 0) == 0
            and not latest_is_failed
        ):
            health_status = "quiet"
        elif has_recent_extracted:
            health_status = "healthy"
        else:
            health_status = "unknown"

    return {
        "articles_per_day": computed_apd,
        "extractable_per_day": extractable_per_day,
        "estimated_read_min": estimated_read_min,
        "daily_read_min": daily_read_min,
        "extraction_rate": extraction_rate,
        "consecutive_zero_days": consecutive_zero_days,
        "health_status": health_status,
    }


def aggregate_feed_observations(
    batches: list[tuple[bool, list[FeedObservation]]],
) -> list[FeedObservation]:
    """Merge feed observations across multiple user builds in one window.

    Each batch is ``(include_images, observations)``. Merging rules per URL:
      - Keep max ``total_entries``, ``fresh_24h``, ``fresh_48h``, ``attempted``, ``extracted``.
      - Prefer word counts from the observation with the highest ``extracted`` count.
      - Prefer ``avg_images`` from builds with ``include_images=True``.
      - Mark ``failed=True`` only if every observation for the URL failed.
    """
    merged: dict[str, dict] = {}

    for include_images, observations in batches:
        for obs in observations or []:
            obs_failed = bool(getattr(obs, "failed", False))
            obs_error = getattr(obs, "error", None)
            existing = merged.get(obs.feed_url)

            if existing is None:
                merged[obs.feed_url] = {
                    "feed_url": obs.feed_url,
                    "feed_name": obs.feed_name,
                    "total_entries": obs.total_entries,
                    "fresh_24h": obs.fresh_24h,
                    "fresh_48h": obs.fresh_48h,
                    "attempted": obs.attempted,
                    "extracted": obs.extracted,
                    "best_extracted_for_words": obs.extracted,
                    "avg_word_count": obs.avg_word_count,
                    "median_word_count": obs.median_word_count,
                    "avg_images": obs.avg_images,
                    "has_images_source": include_images,
                    "failed": obs_failed,
                    "error": obs_error if obs_failed else None,
                }
                continue

            existing["total_entries"] = max(existing["total_entries"], obs.total_entries)
            existing["fresh_24h"] = max(existing["fresh_24h"], obs.fresh_24h)
            existing["fresh_48h"] = max(existing["fresh_48h"], obs.fresh_48h)
            existing["attempted"] = max(existing["attempted"], obs.attempted)
            existing["extracted"] = max(existing["extracted"], obs.extracted)

            # Prefer word counts from the richest extraction sample
            if obs.extracted > existing["best_extracted_for_words"] or (
                obs.extracted == existing["best_extracted_for_words"]
                and obs.median_word_count > existing["median_word_count"]
            ):
                existing["best_extracted_for_words"] = obs.extracted
                existing["avg_word_count"] = obs.avg_word_count
                existing["median_word_count"] = obs.median_word_count

            # Prefer avg_images from builds with include_images=True
            if include_images and not existing["has_images_source"]:
                existing["avg_images"] = obs.avg_images
                existing["has_images_source"] = True
            elif include_images == existing["has_images_source"]:
                existing["avg_images"] = max(existing["avg_images"], obs.avg_images)

            # Failed only if all builds for this URL failed
            existing["failed"] = existing["failed"] and obs_failed
            if not existing["failed"]:
                existing["error"] = None
            elif not existing["error"] and obs_error:
                existing["error"] = obs_error

    return [
        _make_feed_observation(
            feed_url=d["feed_url"],
            feed_name=d["feed_name"],
            total_entries=d["total_entries"],
            fresh_24h=d["fresh_24h"],
            fresh_48h=d["fresh_48h"],
            attempted=d["attempted"],
            extracted=d["extracted"],
            avg_word_count=d["avg_word_count"],
            median_word_count=d["median_word_count"],
            avg_images=d["avg_images"],
            failed=d["failed"],
            error=d["error"],
        )
        for d in merged.values()
    ]


def upsert_feed_stats(sb, observations: list[FeedObservation]) -> dict[str, dict]:
    """Upsert feed observations into the feed_stats table.

    Maintains a 30-day rolling history, increments ``sample_count`` at most
    once per unique UTC date, computes feed health metrics, and retries
    without the new health columns on PGRST204 schema drift.

    Returns a URL-keyed dict of computed health summaries.
    """
    if not observations:
        return {}

    now_utc = datetime.now(ZoneInfo("UTC"))
    today = now_utc.date().isoformat()
    cutoff = (now_utc.date() - timedelta(days=30)).isoformat()
    results: dict[str, dict] = {}

    for obs in observations:
        obs_failed = bool(getattr(obs, "failed", False))
        obs_error = getattr(obs, "error", None)

        # Fetch existing record (only original columns — safe against drift)
        existing = (
            sb.table("feed_stats")
            .select("sample_count, history, estimated_read_min, articles_per_day")
            .eq("url", obs.feed_url)
            .limit(1)
            .execute()
        )

        if existing.data:
            row = existing.data[0]
            existing_sample_count = row.get("sample_count") or 0
            history = list(row.get("history") or [])
            prev_read_min = float(row.get("estimated_read_min") or 0.0)
            prev_apd = float(row.get("articles_per_day") or 0.0)
        else:
            existing_sample_count = 0
            history = []
            prev_read_min = 0.0
            prev_apd = 0.0

        # Build today's history entry
        today_entry = {
            "date": today,
            "fresh_24h": obs.fresh_24h,
            "attempted": obs.attempted,
            "extracted": obs.extracted,
            "avg_words": round(obs.avg_word_count, 1),
            "median_words": round(obs.median_word_count, 1),
            "failed": obs_failed,
        }

        # Update or append today's entry in history; increment sample_count
        # ONLY once per unique UTC date.
        updated = False
        for i, h in enumerate(history):
            if h.get("date") == today:
                prev_ext = h.get("extracted", 0) or 0
                prev_words_avg = h.get("avg_words", 0) or 0
                prev_words_med = h.get("median_words", 0) or 0
                merged_ext = max(prev_ext, obs.extracted)
                if obs.extracted > 0 and obs.extracted >= prev_ext:
                    merged_avg_w = round(obs.avg_word_count, 1)
                    merged_med_w = round(obs.median_word_count, 1)
                else:
                    merged_avg_w = prev_words_avg
                    merged_med_w = prev_words_med
                history[i] = {
                    "date": today,
                    "fresh_24h": max(h.get("fresh_24h", 0) or 0, obs.fresh_24h),
                    "attempted": max(h.get("attempted", 0) or 0, obs.attempted),
                    "extracted": merged_ext,
                    "avg_words": merged_avg_w,
                    "median_words": merged_med_w,
                    "failed": bool(h.get("failed", False)) and obs_failed,
                }
                updated = True
                break

        if not updated:
            history.append(today_entry)
            sample_count = existing_sample_count + 1
        else:
            sample_count = max(existing_sample_count, 1)

        # Prune entries older than 30 days
        history = [h for h in history if h.get("date", "") >= cutoff]

        health = compute_feed_health(
            history,
            articles_per_day=prev_apd,
            latest_failed=obs_failed,
            previous_estimated_read_min=prev_read_min,
        )

        last_error = str(obs_error)[:500] if (obs_failed and obs_error) else None

        row_data = {
            "url": obs.feed_url,
            "name": obs.feed_name,
            "observed_at": now_utc.isoformat(),
            "sample_count": sample_count,
            "total_entries": obs.total_entries,
            "fresh_24h": obs.fresh_24h,
            "fresh_48h": obs.fresh_48h,
            "attempted": obs.attempted,
            "extracted": obs.extracted,
            "avg_word_count": obs.avg_word_count,
            "median_word_count": obs.median_word_count,
            "avg_images": obs.avg_images,
            "articles_per_day": health["articles_per_day"],
            "extractable_per_day": health["extractable_per_day"],
            "estimated_read_min": health["estimated_read_min"],
            "daily_read_min": health["daily_read_min"],
            "extraction_rate": health["extraction_rate"],
            "consecutive_zero_days": health["consecutive_zero_days"],
            "health_status": health["health_status"],
            "last_error": last_error,
            "history": history,
        }

        try:
            sb.table("feed_stats").upsert(row_data, on_conflict="url").execute()
        except Exception as e:
            msg = str(e)
            if "PGRST204" in msg or "schema cache" in msg:
                logger.warning(
                    "Schema-drift on feed_stats upsert for %s: %s. "
                    "Retrying without health columns.",
                    obs.feed_url, msg,
                )
                cleaned = {
                    k: v for k, v in row_data.items()
                    if k not in _FEED_STATS_HEALTH_COLUMNS
                }
                sb.table("feed_stats").upsert(cleaned, on_conflict="url").execute()
            else:
                raise

        results[obs.feed_url] = {
            **health,
            "feed_url": obs.feed_url,
            "feed_name": obs.feed_name,
            "fresh_24h": obs.fresh_24h,
            "attempted": obs.attempted,
            "extracted": obs.extracted,
            "failed": obs_failed,
            "last_error": last_error,
        }

    logger.info("Upserted feed stats for %d feeds", len(observations))
    return results


def get_supabase():
    """Create Supabase client with service role key."""
    url = os.environ["SUPABASE_URL"]
    key = os.environ["SUPABASE_SERVICE_ROLE_KEY"]
    return create_client(url, key)


def fetch_feed_stats_map(sb) -> dict[str, dict]:
    """Batch-query all feed_stats rows into a URL-keyed dict.

    Returns {url: {"articles_per_day": float, "estimated_read_min": float}},
    preferring ``extractable_per_day`` over raw ``articles_per_day`` when > 0
    for scarcity & freshness calculations. Falls back cleanly on schema drift.
    """
    try:
        try:
            resp = (
                sb.table("feed_stats")
                .select("url, articles_per_day, extractable_per_day, estimated_read_min")
                .execute()
            )
        except Exception as e:
            msg = str(e)
            if "PGRST204" in msg or "schema cache" in msg or "extractable_per_day" in msg:
                logger.warning(
                    "Schema-drift on fetch_feed_stats_map (%s); falling back without extractable_per_day",
                    msg,
                )
                resp = (
                    sb.table("feed_stats")
                    .select("url, articles_per_day, estimated_read_min")
                    .execute()
                )
            else:
                raise

        stats_map: dict[str, dict] = {}
        data = getattr(resp, "data", None)
        if isinstance(data, list):
            for row in data:
                if not isinstance(row, dict) or "url" not in row:
                    continue
                raw_apd = float(row.get("articles_per_day") or 0.0)
                ext_apd = float(row.get("extractable_per_day") or 0.0)
                effective_apd = ext_apd if ext_apd > 0 else raw_apd
                stats_map[row["url"]] = {
                    "articles_per_day": effective_apd,
                    "estimated_read_min": float(row.get("estimated_read_min") or 0.0),
                }
        return stats_map
    except Exception as e:
        logger.warning("Failed to fetch feed_stats (non-critical): %s", e)
        return {}


def _fetch_recent_article_urls(sb, user_id: str, days: int = 14) -> set[str]:
    """Fetch article URLs already built/delivered to this user in the past `days` days.

    Used for cross-day deduplication so scarce feeds don't repeat articles across
    editions. Gracefully returns an empty set on schema drift or query error.
    """
    cutoff = (datetime.now(ZoneInfo("UTC")) - timedelta(days=days)).isoformat()
    try:
        resp = (
            sb.table("delivery_history")
            .select("article_urls")
            .eq("user_id", user_id)
            .in_("status", ["built", "delivered"])
            .gte("created_at", cutoff)
            .execute()
        )
    except Exception as e:
        logger.warning(
            "Failed to fetch recent article_urls for user %s (non-critical): %s",
            user_id, e,
        )
        return set()

    urls: set[str] = set()
    data = getattr(resp, "data", None)
    if isinstance(data, list):
        for row in data:
            if not isinstance(row, dict):
                continue
            row_urls = row.get("article_urls")
            if isinstance(row_urls, list):
                for u in row_urls:
                    if isinstance(u, str) and u:
                        urls.add(u)
    return urls


def get_edition_date(timezone: str) -> str:
    """Get today's calendar date in the user's timezone.

    Edition date = today's date, always. No rollover.
    Matches web/src/lib/edition-date.ts logic exactly.
    """
    try:
        tz = ZoneInfo(timezone)
    except (KeyError, Exception):
        tz = ZoneInfo("UTC")

    return datetime.now(tz).date().isoformat()


def build_config_from_profile(
    profile: dict, feeds: list[dict],
    feed_stats_map: dict[str, dict] | None = None,
) -> Config:
    """Construct a paper_boy Config from Supabase profile + feeds data.

    feed_stats_map: optional URL-keyed dict of feed_stats rows. When provided,
    populates articles_per_day and estimated_read_min on each FeedConfig for
    frequency-aware freshness windows and budget allocation.
    """
    stats = feed_stats_map or {}
    feed_configs = [
        FeedConfig(
            name=f["name"],
            url=f["url"],
            category=f.get("category", ""),
            articles_per_day=stats.get(f["url"], {}).get("articles_per_day", 0.0),
            estimated_read_min=stats.get(f["url"], {}).get("estimated_read_min", 0.0),
        )
        for f in feeds
    ]

    # Parse reading_time_minutes from DB text field (e.g. "20 min" → 20)
    reading_time_str = profile.get("reading_time", "")
    reading_time_minutes = 0
    if reading_time_str:
        try:
            reading_time_minutes = int(reading_time_str.split()[0])
        except (ValueError, IndexError):
            reading_time_minutes = 0

    newspaper = NewspaperConfig(
        title=profile.get("title", "Morning Digest"),
        language=profile.get("language", "en"),
        total_article_budget=profile.get("total_article_budget", 7),
        reading_time_minutes=reading_time_minutes,
        include_images=profile.get("include_images", True),
    )

    delivery = DeliveryConfig(
        method=profile.get("delivery_method", "local"),
        device=profile.get("device", "kobo"),
        google_drive=GoogleDriveConfig(
            folder_name=profile.get("google_drive_folder", "Rakuten Kobo"),
        ),
        email=EmailConfig(
            recipient=profile.get("recipient_email", ""),
        ),
        keep_days=30,
    )

    return Config(newspaper=newspaper, feeds=feed_configs, delivery=delivery)


def get_token_data(profile: dict) -> dict | None:
    """Extract Google OAuth token data from profile, injecting client credentials from env."""
    google_tokens = profile.get("google_tokens")
    if not google_tokens or not google_tokens.get("refreshToken"):
        return None

    return {
        "token": google_tokens.get("token", ""),
        "refresh_token": google_tokens["refreshToken"],
        "token_uri": google_tokens.get("tokenUri", "https://oauth2.googleapis.com/token"),
        "client_id": os.environ["GOOGLE_CLIENT_ID"],
        "client_secret": os.environ["GOOGLE_CLIENT_SECRET"],
        "scopes": google_tokens.get("scopes", []),
        "expiry": google_tokens.get("expiry"),
    }


def _format_file_size(size_bytes: int) -> str:
    """Format byte count as human-readable size string."""
    if size_bytes >= 1_048_576:
        return f"{size_bytes / 1_048_576:.1f} MB"
    return f"{size_bytes / 1024:.0f} KB"


def _epub_filename(title: str, edition_date_str: str) -> str:
    """Generate a title-based EPUB filename like 'My-Paper-2026-03-09.epub'."""
    return f"{title.replace(' ', '-')}-{edition_date_str}.epub"


def _format_edition_date(edition_date_str: str) -> str:
    """Convert ISO YYYY-MM-DD date string to human-readable format (e.g. 'May 3, 2026')."""
    try:
        return datetime.strptime(edition_date_str, "%Y-%m-%d").strftime("%B %-d, %Y")
    except (ValueError, IndexError, TypeError):
        return edition_date_str


def _get_result_article_count(result) -> int:
    """Return article count from BuildResult (supports both total_articles and article_count)."""
    val = getattr(result, "total_articles", None)
    if isinstance(val, int):
        return val
    val = getattr(result, "article_count", None)
    if isinstance(val, int):
        return val
    return sum(
        len(getattr(s, "articles", []) or [])
        for s in (getattr(result, "sections", None) or [])
    )


def _get_result_article_urls(result) -> list[str]:
    """Extract delivered article URLs from BuildResult, web_edition, or sections."""
    urls = getattr(result, "article_urls", None)
    if isinstance(urls, list):
        return [u for u in urls if isinstance(u, str) and u]
    web_edition = getattr(result, "web_edition", None)
    if web_edition is not None:
        we_urls = getattr(web_edition, "article_urls", None)
        if isinstance(we_urls, list):
            return [u for u in we_urls if isinstance(u, str) and u]
    extracted: list[str] = []
    for s in getattr(result, "sections", None) or []:
        for a in getattr(s, "articles", None) or []:
            url = getattr(a, "url", None)
            if isinstance(url, str) and url:
                extracted.append(url)
    return extracted


def _compute_web_bundle_size(web_edition) -> tuple[int, str]:
    """Compute byte size and formatted size label for a WebEditionBundle."""
    try:
        json_bytes = len(json.dumps(web_edition.content_json).encode("utf-8"))
    except (TypeError, ValueError):
        json_bytes = 0
    img_bytes = sum(len(data) for _, data in (getattr(web_edition, "images", None) or []))
    total_bytes = json_bytes + img_bytes
    return total_bytes, _format_file_size(total_bytes)


def _generate_delivery_message(config: Config) -> str:
    """Generate a human-readable delivery success message."""
    method = config.delivery.method
    if method == "google_drive":
        return f"Uploaded to Google Drive ({config.delivery.google_drive.folder_name})"
    elif method == "email":
        return f"Emailed to {config.delivery.email.recipient}"
    elif method == "web":
        recipient = config.delivery.email.recipient
        if recipient:
            return f"Emailed web edition link to {recipient}"
        return "Available in web reader"
    elif method == "koreader":
        return "Available via wireless sync"
    return "Available for download"


def _upload_web_edition(
    sb,
    *,
    auth_id: str,
    user_id: str,
    record_id: str,
    web_edition,
) -> str:
    """Upload web edition images to private Storage and persist web_editions row.

    Returns the generated opaque access token (never logged).
    """
    token = secrets.token_hex(32)
    storage_prefix = f"{auth_id}/{record_id}"
    image_paths: list[str] = []

    for filename, img_bytes in (getattr(web_edition, "images", None) or []):
        img_path = f"{storage_prefix}/{filename}"
        try:
            sb.storage.from_("web-editions").upload(
                img_path,
                img_bytes,
                {"content-type": "image/jpeg", "upsert": "true"},
            )
            image_paths.append(img_path)
        except Exception as e:
            logger.warning(
                "Web edition image upload failed for record %s (%s): %s",
                record_id, filename, e,
            )

    expires_at = (
        datetime.now(ZoneInfo("UTC")) + timedelta(days=WEB_EDITION_UNOPENED_TTL_DAYS)
    ).isoformat()

    sb.table("web_editions").upsert(
        {
            "delivery_id": record_id,
            "user_id": user_id,
            "token": token,
            "storage_prefix": storage_prefix,
            "image_paths": image_paths,
            "content_json": web_edition.content_json,
            "expires_at": expires_at,
        },
        on_conflict="delivery_id",
    ).execute()

    return token


def _resolve_web_recipient(sb, profile: dict) -> str:
    """Resolve recipient email for web edition link delivery.

    Uses profile.recipient_email when non-empty; otherwise falls back to the
    user's Supabase Auth account email. Returns "" if neither is available.
    """
    recipient = (profile.get("recipient_email") or "").strip()
    if recipient:
        return recipient

    auth_id = profile.get("auth_id")
    if not auth_id:
        return ""

    try:
        auth_user = sb.auth.admin.get_user_by_id(auth_id)
        email = getattr(getattr(auth_user, "user", None), "email", None)
        return (email or "").strip()
    except Exception as e:
        logger.warning(
            "Could not look up account email for user %s: %s",
            profile.get("id", "unknown"), e,
        )
        return ""


def _extract_read_minutes_from_content(content_json: dict | None) -> int | None:
    """Extract estimated reading time (minutes) from stored web edition JSON."""
    if not isinstance(content_json, dict):
        return None
    raw = (
        content_json.get("totalReadMinutes")
        or content_json.get("total_read_minutes")
        or content_json.get("estimated_read_min")
    )
    if isinstance(raw, (int, float)) and raw > 0:
        return int(round(raw))
    return None


def _get_web_app_url() -> str:
    """Return configured web app base URL without trailing slash."""
    return (os.environ.get("WEB_APP_URL") or WEB_APP_URL).rstrip("/")


def cleanup_expired_editions(sb) -> dict[str, int]:
    """Purge expired web editions, hard-delete old tombstones, and prune old EPUBs.

    Step A: Expired web_editions (purged_at IS NULL AND expires_at < now, limit 200)
            — remove images from 'web-editions' bucket in chunks of 100 and clear
              content_json / image_paths with purged_at = now.
    Step B: Hard-delete web_editions rows where purged_at < now - 30 days.
    Step C: Old EPUBs in delivery_history (epub_storage_path IS NOT NULL AND
            created_at < now - 14 days, limit 200) — remove from 'epubs' bucket
            in chunks of 100 and set epub_storage_path = None.
    """
    now_utc = datetime.now(ZoneInfo("UTC"))
    now_iso = now_utc.isoformat()
    stats = {
        "web_editions_purged": 0,
        "web_images_removed": 0,
        "web_editions_deleted": 0,
        "epubs_removed": 0,
    }

    # Step A: Purge expired web editions
    try:
        expired = (
            sb.table("web_editions")
            .select("id, image_paths")
            .is_("purged_at", "null")
            .lt("expires_at", now_iso)
            .limit(200)
            .execute()
        )
        expired_rows = expired.data if isinstance(getattr(expired, "data", None), list) else []
    except Exception as e:
        logger.warning("Cleanup Step A (query expired web_editions) skipped: %s", e)
        expired_rows = []

    if expired_rows:
        image_paths = [
            p
            for row in expired_rows
            for p in (row.get("image_paths") or [])
            if isinstance(p, str) and p
        ]
        for i in range(0, len(image_paths), 100):
            chunk = image_paths[i : i + 100]
            try:
                sb.storage.from_("web-editions").remove(chunk)
                stats["web_images_removed"] += len(chunk)
            except Exception as e:
                logger.warning("Failed to remove %d web-edition images: %s", len(chunk), e)

        row_ids = [row["id"] for row in expired_rows if row.get("id")]
        if row_ids:
            try:
                sb.table("web_editions").update({
                    "content_json": None,
                    "image_paths": [],
                    "purged_at": now_iso,
                }).in_("id", row_ids).execute()
                stats["web_editions_purged"] = len(row_ids)
            except Exception as e:
                logger.warning("Failed to mark %d web editions purged: %s", len(row_ids), e)

    # Step B: Hard-delete web_editions tombstones older than 30 days
    delete_cutoff = (
        now_utc - timedelta(days=WEB_EDITION_PURGED_RETENTION_DAYS)
    ).isoformat()
    try:
        deleted = (
            sb.table("web_editions")
            .delete()
            .lt("purged_at", delete_cutoff)
            .execute()
        )
        deleted_data = getattr(deleted, "data", None)
        if isinstance(deleted_data, list):
            stats["web_editions_deleted"] = len(deleted_data)
    except Exception as e:
        logger.warning("Cleanup Step B (delete old purged web_editions) skipped: %s", e)

    # Step C: Clean up old EPUBs in 'epubs' bucket (> 14 days)
    epub_cutoff = (
        now_utc - timedelta(days=EPUB_STORAGE_RETENTION_DAYS)
    ).isoformat()
    try:
        old_epubs = (
            sb.table("delivery_history")
            .select("id, epub_storage_path")
            .not_.is_("epub_storage_path", "null")
            .lt("created_at", epub_cutoff)
            .limit(200)
            .execute()
        )
        epub_rows = old_epubs.data if isinstance(getattr(old_epubs, "data", None), list) else []
    except Exception as e:
        logger.warning("Cleanup Step C (query old EPUBs) skipped: %s", e)
        epub_rows = []

    if epub_rows:
        epub_paths = [
            row["epub_storage_path"]
            for row in epub_rows
            if isinstance(row.get("epub_storage_path"), str) and row["epub_storage_path"]
        ]
        for i in range(0, len(epub_paths), 100):
            chunk = epub_paths[i : i + 100]
            try:
                sb.storage.from_("epubs").remove(chunk)
                stats["epubs_removed"] += len(chunk)
            except Exception as e:
                logger.warning("Failed to remove %d old EPUBs from storage: %s", len(chunk), e)

        epub_ids = [row["id"] for row in epub_rows if row.get("id")]
        if epub_ids:
            try:
                sb.table("delivery_history").update({
                    "epub_storage_path": None,
                }).in_("id", epub_ids).execute()
            except Exception as e:
                logger.warning(
                    "Failed to clear epub_storage_path on %d records: %s",
                    len(epub_ids), e,
                )

    logger.info(
        "Storage cleanup complete: %d web editions purged (%d images removed), "
        "%d purged rows deleted, %d old EPUBs removed",
        stats["web_editions_purged"],
        stats["web_images_removed"],
        stats["web_editions_deleted"],
        stats["epubs_removed"],
    )
    return stats


def _write_back_tokens(sb, prof: dict, user_id: str, token_data: dict | None) -> None:
    """Write refreshed OAuth tokens back to the DB if they changed."""
    if not token_data:
        return
    old_token = (prof.get("google_tokens") or {}).get("token")
    if token_data.get("token") != old_token:
        updated_tokens = dict(prof.get("google_tokens", {}))
        updated_tokens["token"] = token_data["token"]
        if token_data.get("expiry"):
            updated_tokens["expiry"] = token_data["expiry"]
        sb.table("user_profiles").update(
            {"google_tokens": updated_tokens}
        ).eq("id", user_id).execute()


def _safe_update_delivery_history(
    sb,
    record_id: str,
    payload: dict,
    *,
    on_drift_remove: tuple[str, ...] = (),
) -> bool:
    """Update delivery_history with a PGRST204 schema-drift fallback.

    Designed for post-send bookkeeping where the email has already left
    the building. A failure here must NOT raise — the broad upstream
    `except` would treat a successful send as a failure and trigger a
    phantom failure-notification email to the user (real incident on
    2026-05-04: a missing migration produced a column-not-in-schema-cache
    error AFTER 5 users had already received their paper).

    If the write fails because of a missing column (PGRST204 / "schema
    cache" — i.e. an unapplied migration), retry without the keys listed
    in ``on_drift_remove``. Returns True on success, False otherwise.
    Never raises.
    """
    try:
        sb.table("delivery_history").update(payload).eq("id", record_id).execute()
        return True
    except Exception as e:
        msg = str(e)
        is_drift = "PGRST204" in msg or "schema cache" in msg
        if on_drift_remove and is_drift:
            logger.error(
                "Schema-drift on delivery_history update for record %s: %s. "
                "Retrying without keys: %s. Apply the missing migration ASAP.",
                record_id, msg, list(on_drift_remove),
            )
            cleaned = {k: v for k, v in payload.items() if k not in on_drift_remove}
            try:
                sb.table("delivery_history").update(cleaned).eq("id", record_id).execute()
                return True
            except Exception as e2:
                logger.exception(
                    "Schema-drift retry also failed for record %s: %s",
                    record_id, e2,
                )
                return False
        logger.exception(
            "delivery_history update failed for record %s: %s", record_id, msg,
        )
        return False


def _send_failure_notifications(
    sb,
    *,
    record_id: str,
    prof: dict,
    error_message: str,
    edition_date_str: str,
    delivery_method: str,
) -> None:
    """Send failure notification emails to the user and admin.

    Never raises — all errors are logged and swallowed so that the main
    failure-handling flow is never disrupted.
    """
    try:
        api_key = os.environ.get("RESEND_API_KEY")
        if not api_key:
            return
        resend.api_key = api_key

        # Look up user's account email from Supabase auth
        account_email = None
        try:
            auth_user = sb.auth.admin.get_user_by_id(prof["auth_id"])
            account_email = auth_user.user.email
        except Exception:
            logger.warning("Could not look up account email for user %s", prof.get("id"))

        # Send user notification (skip for local/koreader — they see it on dashboard)
        if delivery_method not in ("local", "koreader") and account_email:
            title = prof.get("title", "Morning Digest")
            # Convert ISO date to human-readable
            try:
                from datetime import datetime as dt
                readable_date = dt.strptime(edition_date_str, "%Y-%m-%d").strftime("%B %-d, %Y")
            except (ValueError, IndexError):
                readable_date = edition_date_str

            html = render_failure_email(title=title, edition_date=readable_date)
            resend.Emails.send({
                "from": "Paper Boy News <delivery@paper-boy-news.com>",
                "to": [account_email],
                "subject": f"{title} | delivery issue",
                "html": html,
            })
            logger.info("Sent failure notification for record %s", record_id)

        # Send admin alert
        admin_email = os.environ.get("ADMIN_ALERT_EMAIL")
        if admin_email:
            admin_html = render_admin_alert_email(
                record_id=record_id,
                user_id=prof.get("id", "unknown"),
                delivery_method=delivery_method,
                edition_date=edition_date_str,
                error_message=error_message,
            )
            resend.Emails.send({
                "from": "Paper Boy News <delivery@paper-boy-news.com>",
                "to": [admin_email],
                "subject": f"[Paper Boy] Failure | {edition_date_str}",
                "html": admin_html,
            })
            logger.info("Sent admin alert for record %s", record_id)

    except Exception as e:
        logger.warning("Failed to send failure notifications: %s", e)


def _send_empty_edition_email(
    sb,
    *,
    prof: dict,
    edition_date_str: str,
    feed_names: list[str],
    delivery_method: str,
) -> None:
    """Send the "your sources were quiet today" email to the user.

    Distinct from `_send_failure_notifications`: empty editions are user-side
    (their feeds were quiet), not a system bug. Skip the admin alert and
    skip sending entirely for local/koreader users (they see the empty
    state on the dashboard).

    Never raises — all errors are logged and swallowed so the empty-path
    flow can never disrupt the build run.
    """
    if delivery_method in ("local", "koreader"):
        return

    try:
        api_key = os.environ.get("RESEND_API_KEY")
        if not api_key:
            return
        resend.api_key = api_key

        account_email = None
        try:
            auth_user = sb.auth.admin.get_user_by_id(prof["auth_id"])
            account_email = auth_user.user.email
        except Exception:
            logger.warning(
                "Could not look up account email for user %s", prof.get("id")
            )

        if not account_email:
            return

        title = prof.get("title", "Morning Digest")
        try:
            from datetime import datetime as dt
            readable_date = dt.strptime(edition_date_str, "%Y-%m-%d").strftime("%B %-d, %Y")
        except (ValueError, IndexError):
            readable_date = edition_date_str

        html = render_empty_edition_email(
            title=title,
            edition_date=readable_date,
            feed_names=feed_names,
        )
        resend.Emails.send({
            "from": "Paper Boy News <delivery@paper-boy-news.com>",
            "to": [account_email],
            "subject": f"{title} | sources were quiet today",
            "html": html,
        })
        logger.info("Sent empty-edition notification for user %s", prof.get("id", "unknown"))
    except Exception as e:
        logger.warning("Failed to send empty-edition email: %s", e)


def _record_observations(
    sb,
    observations: list[FeedObservation],
    *,
    include_images: bool,
    collect_observations: list[tuple[bool, list[FeedObservation]]] | None,
) -> None:
    """Either append observations to the build-window batch or upsert directly."""
    if not observations:
        return
    if collect_observations is not None:
        collect_observations.append((include_images, observations))
        return
    try:
        upsert_feed_stats(sb, observations)
    except Exception as e:
        logger.warning("Feed stats upsert failed (non-critical): %s", e)


def _build_for_user(
    sb,
    prof: dict,
    feed_list: list[dict],
    record_id: str,
    edition_date: date,
    cache: ContentCache | None = None,
    record_delivery_method: str | None = None,
    feed_stats_map: dict[str, dict] | None = None,
    *,
    collect_observations: list[tuple[bool, list[FeedObservation]]] | None = None,
) -> None:
    """Build EPUB or web edition for a user and update the delivery_history record.

    Sets status to "built" (for auto-delivery users, including "web") or
    "delivered" (for local/koreader). On-demand callers should use
    build_and_deliver_for_record() instead.

    Uses record_delivery_method (from when the build was requested) instead of the
    live profile, so settings changes mid-build don't break delivery.
    """
    edition_date_str = edition_date.isoformat()
    delivery_method = record_delivery_method or prof.get("delivery_method", "local")
    is_local = delivery_method in ("local", "koreader")
    is_web = delivery_method == "web"
    include_images = bool(prof.get("include_images", True))

    try:
        prof_snapshot = dict(prof)
        prof_snapshot["delivery_method"] = delivery_method
        config = build_config_from_profile(
            prof_snapshot, feed_list, feed_stats_map=feed_stats_map
        )
        exclude_urls = _fetch_recent_article_urls(sb, prof["id"], days=14)

        if is_web:
            result = build_newspaper(
                config,
                issue_date=edition_date,
                cache=cache,
                exclude_urls=exclude_urls or None,
                build_epub_file=False,
                build_web_bundle=True,
            )
            if result.web_edition is None:
                raise RuntimeError("Web edition bundle was not generated")

            _upload_web_edition(
                sb,
                auth_id=prof["auth_id"],
                user_id=prof["id"],
                record_id=record_id,
                web_edition=result.web_edition,
            )

            file_size_bytes, file_size = _compute_web_bundle_size(result.web_edition)
            article_count = _get_result_article_count(result)
            article_urls = _get_result_article_urls(result)
            sections = [
                {"name": s.name, "headlines": [a.title for a in s.articles[:5]]}
                for s in result.sections
            ]

            update_data: dict = {
                "status": "built",
                "article_count": article_count,
                "source_count": len(feed_list),
                "file_size": file_size,
                "file_size_bytes": file_size_bytes,
                "epub_storage_path": None,
                "sections": sections,
                "article_urls": article_urls,
            }
            _safe_update_delivery_history(
                sb, record_id, update_data,
                on_drift_remove=("resend_message_id", "article_urls"),
            )

            logger.info(
                "Built web edition %s for user %s: %d articles, %s [built]",
                edition_date_str,
                prof["id"],
                article_count,
                file_size,
            )

            _record_observations(
                sb,
                result.feed_observations,
                include_images=include_images,
                collect_observations=collect_observations,
            )
            return

        with tempfile.TemporaryDirectory(prefix="paperboy_") as tmp_dir:
            filename = _epub_filename(prof["title"], edition_date_str)
            output_path = os.path.join(tmp_dir, filename)

            result = build_newspaper(
                config,
                output_path=output_path,
                issue_date=edition_date,
                cache=cache,
                exclude_urls=exclude_urls or None,
            )

            # Read EPUB for size + storage upload
            epub_bytes = Path(result.epub_path).read_bytes()
            file_size_bytes = len(epub_bytes)
            file_size = _format_file_size(file_size_bytes)
            article_count = _get_result_article_count(result)
            article_urls = _get_result_article_urls(result)

            # Extract sections summary
            sections = [
                {"name": s.name, "headlines": [a.title for a in s.articles[:5]]}
                for s in result.sections
            ]

            # Upload EPUB to Supabase Storage
            epub_storage_path = None
            try:
                storage_path = f"{prof['auth_id']}/{filename}"
                sb.storage.from_("epubs").upload(
                    storage_path,
                    epub_bytes,
                    {"content-type": "application/epub+zip", "upsert": "true"},
                )
                epub_storage_path = storage_path
            except Exception as e:
                logger.warning("Storage upload failed (non-critical): %s", e)

            # Local/koreader users go straight to "delivered" — no delivery step
            # Auto-delivery users get "built" — delivery happens in run_deliver()
            if is_local:
                final_status = "delivered"
                delivery_message = _generate_delivery_message(config)
            else:
                final_status = "built"
                delivery_message = None

            update_data = {
                "status": final_status,
                "article_count": article_count,
                "source_count": len(feed_list),
                "file_size": file_size,
                "file_size_bytes": file_size_bytes,
                "epub_storage_path": epub_storage_path,
                "sections": sections,
                "article_urls": article_urls,
            }
            if delivery_message:
                update_data["delivery_message"] = delivery_message

            _safe_update_delivery_history(
                sb, record_id, update_data,
                on_drift_remove=("resend_message_id", "article_urls"),
            )

            logger.info(
                "Built edition %s for user %s: %d articles, %s [%s]",
                edition_date_str,
                prof["id"],
                article_count,
                file_size,
                final_status,
            )

            _record_observations(
                sb,
                result.feed_observations,
                include_images=include_images,
                collect_observations=collect_observations,
            )

    except EmptyEditionError as e:
        logger.info(
            "Empty edition for record %s — feeds were quiet (%d configured)",
            record_id, len(e.feed_names),
        )
        sb.table("delivery_history").update({
            "status": "empty",
            "source_count": len(feed_list),
            "delivery_message": "Your sources were quiet today",
        }).eq("id", record_id).execute()
        _send_empty_edition_email(
            sb,
            prof=prof,
            edition_date_str=edition_date_str,
            feed_names=e.feed_names or [f.get("name", "") for f in feed_list],
            delivery_method=delivery_method,
        )
        # Still record feed observations on empty editions so broken/quiet
        # sources are tracked accurately in feed_stats.
        _record_observations(
            sb,
            get_feed_observations(),
            include_images=include_images,
            collect_observations=collect_observations,
        )
    except Exception as e:
        logger.exception("Build failed for record %s", record_id)
        sb.table("delivery_history").update({
            "status": "failed",
            "error_message": str(e)[:500],
        }).eq("id", record_id).execute()
        _send_failure_notifications(
            sb,
            record_id=record_id,
            prof=prof,
            error_message=str(e)[:500],
            edition_date_str=edition_date_str,
            delivery_method=delivery_method,
        )


def _deliver_record(sb, rec: dict, prof: dict) -> None:
    """Deliver a pre-built EPUB or web edition and update the record.

    Idempotent: if `resend_message_id` is already populated, the email was
    already sent in a previous run — we just mark the record as delivered
    and return without resending. The Resend SDK's idempotency_key (the
    record UUID) provides 24h server-side dedupe as defense-in-depth.

    Three phases, with deliberate failure boundaries:
      1. Setup (config, token data, storage download or web_editions lookup).
         Failure here is a real failure — record→failed and notify the user.
      2. Send (the call to deliver() / deliver_resend_web_link()). Failure
         here is a real failure too.
      3. Post-send bookkeeping (token writeback + status update). The email
         is OUT THE DOOR. Failures from here on MUST NOT trigger a
         user-facing failure notification — they get logged only.
    """
    record_id = rec["id"]
    user_id = rec["user_id"]
    epub_storage_path = rec.get("epub_storage_path")
    edition_date_str = rec.get("edition_date", "unknown")
    record_delivery_method_raw = rec.get("delivery_method")
    effective_method = record_delivery_method_raw or prof.get("delivery_method", "local")
    delivery_method_for_notify = (
        record_delivery_method_raw or prof.get("delivery_method", "unknown")
    )

    # Idempotency guard: if we already have a Resend message id, the email
    # was sent in a previous run. Don't send a second one.
    if rec.get("resend_message_id"):
        logger.info(
            "Record %s already has resend_message_id — marking delivered without resending",
            record_id,
        )
        _safe_update_delivery_history(
            sb, record_id,
            {"status": "delivered", "delivery_message": "Already delivered"},
            on_drift_remove=("resend_message_id", "article_urls"),
        )
        return

    # ── Web reader delivery path (no EPUB required) ──
    if effective_method == "web":
        # Phase 1: setup (pre-send)
        try:
            web_resp = (
                sb.table("web_editions")
                .select("token, content_json")
                .eq("delivery_id", record_id)
                .limit(1)
                .execute()
            )
            web_rows = web_resp.data if isinstance(getattr(web_resp, "data", None), list) else []
            if not web_rows or not web_rows[0].get("token"):
                raise RuntimeError("No web edition found in web_editions for delivery")

            web_row = web_rows[0]
            token = web_row["token"]
            estimated_read_min = _extract_read_minutes_from_content(web_row.get("content_json"))

            recipient = _resolve_web_recipient(sb, prof)
            if not recipient:
                raise ValueError(
                    "Web edition delivery requires a recipient email address."
                )

            prof_snapshot = dict(prof)
            prof_snapshot["delivery_method"] = "web"
            prof_snapshot["recipient_email"] = recipient
            config = build_config_from_profile(prof_snapshot, [])
            read_url = f"{_get_web_app_url()}/read/{token}"
            formatted_date = (
                _format_edition_date(edition_date_str)
                if edition_date_str and edition_date_str != "unknown"
                else None
            )
            if deliver_resend_web_link is None:
                raise RuntimeError("deliver_resend_web_link is not available")
        except Exception as e:
            logger.exception("Pre-delivery setup failed for web record %s", record_id)
            err = f"Delivery failed: {str(e)[:480]}"
            sb.table("delivery_history").update({
                "status": "failed", "error_message": err,
            }).eq("id", record_id).execute()
            _send_failure_notifications(
                sb,
                record_id=record_id,
                prof=prof,
                error_message=err,
                edition_date_str=edition_date_str,
                delivery_method=delivery_method_for_notify,
            )
            return

        # Phase 2: send
        try:
            message_id = deliver_resend_web_link(
                read_url,
                config,
                edition_date=formatted_date,
                article_count=rec.get("article_count", 0) or 0,
                source_count=rec.get("source_count", 0) or 0,
                sections=rec.get("sections"),
                estimated_read_min=estimated_read_min,
                idempotency_key=record_id,
            )
        except Exception as e:
            logger.exception("Web link delivery send failed for record %s", record_id)
            err = f"Delivery failed: {str(e)[:480]}"
            sb.table("delivery_history").update({
                "status": "failed", "error_message": err,
            }).eq("id", record_id).execute()
            _send_failure_notifications(
                sb,
                record_id=record_id,
                prof=prof,
                error_message=err,
                edition_date_str=edition_date_str,
                delivery_method=delivery_method_for_notify,
            )
            return

        # Phase 3: post-send bookkeeping. Email is OUT THE DOOR.
        delivery_message = _generate_delivery_message(config)
        update_payload: dict = {
            "status": "delivered",
            "delivery_message": delivery_message,
        }
        if message_id:
            update_payload["resend_message_id"] = message_id

        _safe_update_delivery_history(
            sb, record_id, update_payload,
            on_drift_remove=("resend_message_id", "article_urls"),
        )
        logger.info("Delivered record %s via web", record_id)
        return

    if not epub_storage_path:
        sb.table("delivery_history").update({
            "status": "failed",
            "error_message": "No EPUB file in storage",
        }).eq("id", record_id).execute()
        _send_failure_notifications(
            sb,
            record_id=record_id,
            prof=prof,
            error_message="No EPUB file in storage",
            edition_date_str=edition_date_str,
            delivery_method=delivery_method_for_notify,
        )
        return

    # ── Phase 1: setup (pre-send). Failure here = real delivery failure. ──
    try:
        prof_snapshot = dict(prof)
        if record_delivery_method_raw:
            prof_snapshot["delivery_method"] = record_delivery_method_raw
        config = build_config_from_profile(prof_snapshot, [])  # feeds not needed for delivery
        token_data = get_token_data(prof)
        epub_bytes = sb.storage.from_("epubs").download(epub_storage_path)
    except Exception as e:
        logger.exception("Pre-delivery setup failed for record %s", record_id)
        err = f"Delivery failed: {str(e)[:480]}"
        sb.table("delivery_history").update({
            "status": "failed", "error_message": err,
        }).eq("id", record_id).execute()
        _send_failure_notifications(
            sb,
            record_id=record_id,
            prof=prof,
            error_message=err,
            edition_date_str=edition_date_str,
            delivery_method=delivery_method_for_notify,
        )
        return

    # ── Phase 2: send. The point of no return. ──
    with tempfile.TemporaryDirectory(prefix="paperboy_deliver_") as tmp_dir:
        deliver_filename = os.path.basename(epub_storage_path)
        epub_path = os.path.join(tmp_dir, deliver_filename)
        Path(epub_path).write_bytes(epub_bytes)

        try:
            message_id = deliver(
                Path(epub_path), config, token_data=token_data,
                article_count=rec.get("article_count", 0) or 0,
                source_count=rec.get("source_count", 0) or 0,
                idempotency_key=record_id,
            )
        except Exception as e:
            logger.exception("Delivery send failed for record %s", record_id)
            err = f"Delivery failed: {str(e)[:480]}"
            sb.table("delivery_history").update({
                "status": "failed", "error_message": err,
            }).eq("id", record_id).execute()
            _send_failure_notifications(
                sb,
                record_id=record_id,
                prof=prof,
                error_message=err,
                edition_date_str=edition_date_str,
                delivery_method=delivery_method_for_notify,
            )
            return

    # ── Phase 3: post-send bookkeeping. Email is sent. ──
    # Failures past this line MUST NOT trigger a user-facing failure email.
    delivery_message = _generate_delivery_message(config)

    try:
        _write_back_tokens(sb, prof, user_id, token_data)
    except Exception:
        logger.exception(
            "Token writeback failed for record %s (delivery still successful)",
            record_id,
        )

    update_payload = {
        "status": "delivered",
        "delivery_message": delivery_message,
    }
    if message_id:
        update_payload["resend_message_id"] = message_id

    _safe_update_delivery_history(
        sb, record_id, update_payload,
        on_drift_remove=("resend_message_id", "article_urls"),
    )

    logger.info("Delivered record %s via %s", record_id, config.delivery.method)


def build_and_deliver_for_record(
    record_id: str, cache: ContentCache | None = None
) -> None:
    """On-demand mode: build and/or deliver for a specific delivery_history record.

    If the record is already "built" (EPUB in Storage or web edition), skips to
    delivery. Otherwise builds + delivers in one step.
    """
    sb = get_supabase()

    # Fetch the record
    record = sb.table("delivery_history").select("*").eq("id", record_id).single().execute()
    if not record.data:
        logger.error("Record %s not found", record_id)
        return

    rec = record.data
    user_id = rec["user_id"]

    # Fetch user profile
    profile = sb.table("user_profiles").select("*").eq("id", user_id).single().execute()
    if not profile.data:
        logger.error("Profile not found for user %s", user_id)
        sb.table("delivery_history").update(
            {"status": "failed", "error_message": "User profile not found"}
        ).eq("id", record_id).execute()
        return

    prof = profile.data

    # Use the delivery_method from the record (snapshot from when build was requested)
    # so settings changes mid-build don't break delivery
    record_delivery_method = rec.get("delivery_method") or prof.get("delivery_method", "local")

    # If record is already "built", skip to delivery-only
    if rec["status"] == "built" and (
        rec.get("epub_storage_path") or record_delivery_method == "web"
    ):
        logger.info("Record %s already built — delivering", record_id)
        _deliver_record(sb, rec, prof)
        return

    # Fetch user feeds
    feeds = (
        sb.table("user_feeds")
        .select("*")
        .eq("user_id", user_id)
        .order("position")
        .execute()
    )
    feed_list = feeds.data or []

    if not feed_list:
        sb.table("delivery_history").update(
            {"status": "failed", "error_message": "No feeds configured"}
        ).eq("id", record_id).execute()
        return

    edition_date_str = rec["edition_date"]
    edition_date = date.fromisoformat(edition_date_str)

    # Fetch feed stats for frequency-aware freshness and budget + recent URLs for dedup
    feed_stats_map = fetch_feed_stats_map(sb)
    exclude_urls = _fetch_recent_article_urls(sb, user_id, days=14)

    try:
        # Override delivery method with the snapshot from the record
        prof_snapshot = dict(prof)
        prof_snapshot["delivery_method"] = record_delivery_method
        config = build_config_from_profile(prof_snapshot, feed_list, feed_stats_map=feed_stats_map)

        if record_delivery_method == "web":
            result = build_newspaper(
                config,
                issue_date=edition_date,
                cache=cache,
                exclude_urls=exclude_urls or None,
                build_epub_file=False,
                build_web_bundle=True,
            )
            if result.web_edition is None:
                raise RuntimeError("Web edition bundle was not generated")

            token = _upload_web_edition(
                sb,
                auth_id=prof["auth_id"],
                user_id=user_id,
                record_id=record_id,
                web_edition=result.web_edition,
            )

            file_size_bytes, file_size = _compute_web_bundle_size(result.web_edition)
            article_count = _get_result_article_count(result)
            article_urls = _get_result_article_urls(result)
            sections = [
                {"name": s.name, "headlines": [a.title for a in s.articles[:5]]}
                for s in result.sections
            ]
            estimated_read_min = getattr(result.web_edition, "estimated_read_min", None)
            if not isinstance(estimated_read_min, int):
                estimated_read_min = _extract_read_minutes_from_content(
                    getattr(result.web_edition, "content_json", None)
                )

            message_id: str | None = None
            try:
                recipient = _resolve_web_recipient(sb, prof)
                if not recipient:
                    raise ValueError(
                        "Web edition delivery requires a recipient email address."
                    )
                config.delivery.email.recipient = recipient
                if deliver_resend_web_link is None:
                    raise RuntimeError("deliver_resend_web_link is not available")
                read_url = f"{_get_web_app_url()}/read/{token}"
                message_id = deliver_resend_web_link(
                    read_url,
                    config,
                    edition_date=_format_edition_date(edition_date_str),
                    article_count=article_count,
                    source_count=len(feed_list),
                    sections=sections,
                    estimated_read_min=estimated_read_min,
                    idempotency_key=record_id,
                )
                delivery_message = _generate_delivery_message(config)
            except Exception as e:
                delivery_message = f"Delivery failed: {e}"
                logger.error("Web delivery failed for record %s: %s", record_id, e)

            delivery_failed = delivery_message.startswith("Delivery failed:")
            final_status = "failed" if delivery_failed else "delivered"

            update_data: dict = {
                "status": final_status,
                "article_count": article_count,
                "source_count": len(feed_list),
                "file_size": file_size,
                "file_size_bytes": file_size_bytes,
                "epub_storage_path": None,
                "sections": sections,
                "article_urls": article_urls,
            }
            if delivery_failed:
                update_data["error_message"] = delivery_message[:500]
            else:
                update_data["delivery_message"] = delivery_message
                if message_id:
                    update_data["resend_message_id"] = message_id

            _safe_update_delivery_history(
                sb, record_id, update_data,
                on_drift_remove=("resend_message_id", "article_urls"),
            )

            if delivery_failed:
                _send_failure_notifications(
                    sb,
                    record_id=record_id,
                    prof=prof,
                    error_message=delivery_message[:500],
                    edition_date_str=edition_date_str,
                    delivery_method=record_delivery_method,
                )

            logger.info(
                "Built and delivered web edition %s: %d articles, %s [%s]",
                edition_date_str,
                article_count,
                file_size,
                final_status,
            )

            try:
                upsert_feed_stats(sb, result.feed_observations)
            except Exception as e:
                logger.warning("Feed stats upsert failed (non-critical): %s", e)
            return

        with tempfile.TemporaryDirectory(prefix="paperboy_") as tmp_dir:
            filename = _epub_filename(prof["title"], edition_date_str)
            output_path = os.path.join(tmp_dir, filename)

            result = build_newspaper(
                config,
                output_path=output_path,
                issue_date=edition_date,
                cache=cache,
                exclude_urls=exclude_urls or None,
            )

            # Read EPUB for size + storage upload
            epub_bytes = Path(result.epub_path).read_bytes()
            file_size_bytes = len(epub_bytes)
            file_size = _format_file_size(file_size_bytes)
            article_count = _get_result_article_count(result)
            article_urls = _get_result_article_urls(result)

            # Extract sections
            sections = [
                {"name": s.name, "headlines": [a.title for a in s.articles[:5]]}
                for s in result.sections
            ]

            # Upload EPUB to Supabase Storage
            epub_storage_path = None
            try:
                storage_path = f"{prof['auth_id']}/{filename}"
                sb.storage.from_("epubs").upload(
                    storage_path,
                    epub_bytes,
                    {"content-type": "application/epub+zip", "upsert": "true"},
                )
                epub_storage_path = storage_path
            except Exception as e:
                logger.warning("Storage upload failed (non-critical): %s", e)

            # Deliver if not local/koreader — use the record's delivery method, not live profile
            delivery_message = _generate_delivery_message(config)
            token_data = get_token_data(prof)
            message_id = None

            if record_delivery_method not in ("local", "koreader"):
                try:
                    message_id = deliver(
                        result.epub_path, config, token_data=token_data,
                        article_count=article_count,
                        source_count=len(feed_list),
                        idempotency_key=record_id,
                    )
                    delivery_message = _generate_delivery_message(config)
                except Exception as e:
                    delivery_message = f"Delivery failed: {e}"
                    logger.error("Delivery failed: %s", e)
                else:
                    # Email is OUT THE DOOR. Token writeback failure must
                    # NOT taint delivery_message — that would mark the
                    # record failed and email the user a phantom failure.
                    try:
                        _write_back_tokens(sb, prof, user_id, token_data)
                    except Exception:
                        logger.exception(
                            "Token writeback failed for record %s (delivery still successful)",
                            record_id,
                        )

            # Determine final status based on delivery outcome
            delivery_failed = delivery_message.startswith("Delivery failed:")
            final_status = "failed" if delivery_failed else "delivered"

            update_data = {
                "status": final_status,
                "article_count": article_count,
                "source_count": len(feed_list),
                "file_size": file_size,
                "file_size_bytes": file_size_bytes,
                "epub_storage_path": epub_storage_path,
                "sections": sections,
                "article_urls": article_urls,
            }
            if delivery_failed:
                update_data["error_message"] = delivery_message[:500]
            else:
                update_data["delivery_message"] = delivery_message
                if message_id:
                    update_data["resend_message_id"] = message_id

            # Use the safe helper so a missing-column failure on a
            # SUCCESSFUL delivery won't be caught by the outer except
            # and re-flipped to "failed" with a phantom failure email.
            _safe_update_delivery_history(
                sb, record_id, update_data,
                on_drift_remove=("resend_message_id", "article_urls"),
            )

            if delivery_failed:
                _send_failure_notifications(
                    sb,
                    record_id=record_id,
                    prof=prof,
                    error_message=delivery_message[:500],
                    edition_date_str=edition_date_str,
                    delivery_method=record_delivery_method,
                )

            logger.info(
                "Built and delivered edition %s: %d articles, %s",
                edition_date_str,
                article_count,
                file_size,
            )

            # Upsert feed stats from build observations
            try:
                upsert_feed_stats(sb, result.feed_observations)
            except Exception as e:
                logger.warning("Feed stats upsert failed (non-critical): %s", e)

    except EmptyEditionError as e:
        logger.info(
            "Empty edition for on-demand record %s — feeds were quiet", record_id,
        )
        sb.table("delivery_history").update({
            "status": "empty",
            "source_count": len(feed_list),
            "delivery_message": "Your sources were quiet today",
        }).eq("id", record_id).execute()
        _send_empty_edition_email(
            sb,
            prof=prof,
            edition_date_str=edition_date_str,
            feed_names=e.feed_names or [f.get("name", "") for f in feed_list],
            delivery_method=record_delivery_method,
        )
        try:
            upsert_feed_stats(sb, get_feed_observations())
        except Exception as stats_err:
            logger.warning("Feed stats upsert failed on empty edition (non-critical): %s", stats_err)
    except Exception as e:
        logger.exception("Build failed for record %s", record_id)
        sb.table("delivery_history").update({
            "status": "failed",
            "error_message": str(e)[:500],
        }).eq("id", record_id).execute()
        _send_failure_notifications(
            sb,
            record_id=record_id,
            prof=prof,
            error_message=str(e)[:500],
            edition_date_str=edition_date_str,
            delivery_method=record_delivery_method,
        )


# ─── Build mode: build users in midnight–5 AM window ─────────────────────

def run_build_all() -> None:
    """Build papers for users whose local time is midnight–5 AM.

    Called 6 times daily (every 4 hours). Only builds users whose local hour
    is in [0, 5). Others are skipped — they'll be caught by the next window.

    Uses a shared ContentCache to deduplicate RSS fetches, article extraction,
    and image downloads across all users in this window. Aggregates feed
    observations once per window and runs expired-edition storage cleanup.
    """
    sb = get_supabase()

    users = (
        sb.table("user_profiles")
        .select("*")
        .eq("onboarding_complete", True)
        .execute()
    )

    if not users.data:
        logger.info("No onboarded users found")
        try:
            cleanup_expired_editions(sb)
        except Exception as e:
            logger.warning("Storage cleanup failed (non-critical): %s", e)
        return

    cache = ContentCache()
    feed_stats_map = fetch_feed_stats_map(sb)
    collected_batches: list[tuple[bool, list[FeedObservation]]] = []
    built_count = 0

    for prof in users.data:
        user_id = prof["id"]
        timezone = prof.get("timezone", "UTC")

        # Only build users whose local time is midnight–5 AM
        try:
            tz = ZoneInfo(timezone)
        except (KeyError, Exception):
            tz = ZoneInfo("UTC")

        user_now = datetime.now(tz)
        if not (0 <= user_now.hour < EDITION_ROLLOVER_HOUR):
            continue

        edition_date_str = get_edition_date(timezone)

        # Skip if already built for today
        existing = (
            sb.table("delivery_history")
            .select("id, status")
            .eq("user_id", user_id)
            .eq("edition_date", edition_date_str)
            .neq("status", "failed")
            .limit(1)
            .execute()
        )
        if existing.data:
            continue

        # Fetch feeds
        feeds = (
            sb.table("user_feeds")
            .select("*")
            .eq("user_id", user_id)
            .order("position")
            .execute()
        )
        if not feeds.data:
            continue

        logger.info("Building for user %s (edition %s)", user_id, edition_date_str)

        # Count existing editions for edition number
        count_resp = (
            sb.table("delivery_history")
            .select("id", count="exact")
            .eq("user_id", user_id)
            .execute()
        )
        edition_number = (count_resp.count or 0) + 1

        # Create delivery_history record
        record = (
            sb.table("delivery_history")
            .insert({
                "user_id": user_id,
                "status": "building",
                "edition_number": edition_number,
                "edition_date": edition_date_str,
                "source_count": len(feeds.data),
                "delivery_method": prof.get("delivery_method", "local"),
            })
            .execute()
        )

        if record.data:
            record_id = record.data[0]["id"]
            edition_date = date.fromisoformat(edition_date_str)
            _build_for_user(
                sb, prof, feeds.data, record_id, edition_date,
                cache=cache,
                record_delivery_method=prof.get("delivery_method", "local"),
                feed_stats_map=feed_stats_map,
                collect_observations=collected_batches,
            )
            built_count += 1

    # Batch-aggregate and upsert feed stats ONCE per window
    if collected_batches:
        try:
            aggregated = aggregate_feed_observations(collected_batches)
            upsert_feed_stats(sb, aggregated)
        except Exception as e:
            logger.warning("Batched feed stats upsert failed (non-critical): %s", e)

    cache.log_stats()
    logger.info("Build phase complete: %d papers built", built_count)

    # Clean up expired web editions and old EPUBs
    try:
        cleanup_expired_editions(sb)
    except Exception as e:
        logger.warning("Storage cleanup failed (non-critical): %s", e)


# ─── Deliver mode: deliver pre-built papers at each user's time ──────────

def _is_due_for_delivery(
    user_now: datetime,
    edition_date_str: str | None,
    delivery_time_str: str,
) -> bool:
    """Return True if a built record is due (or overdue) for delivery.

    Self-healing window: delivers once local time reaches ``target - 15 min``
    on ``edition_date`` (including delayed cron runs later the same day OR
    late-night catch-up on ``local_date > edition_date``, bounded upstream by
    the 36h recency cap). Combined with ``resend_message_id`` idempotency,
    delayed runs self-heal automatically and duplicate dispatches are no-ops.
    """
    delivery_hour, delivery_minute = map(int, delivery_time_str.split(":"))
    if edition_date_str:
        try:
            ed_date = date.fromisoformat(edition_date_str)
            target_dt = datetime(
                ed_date.year,
                ed_date.month,
                ed_date.day,
                delivery_hour,
                delivery_minute,
                tzinfo=user_now.tzinfo,
            )
            utc = ZoneInfo("UTC")
            return user_now.astimezone(utc) >= (
                target_dt.astimezone(utc) - timedelta(minutes=15)
            )
        except ValueError:
            pass

    target_minutes = delivery_hour * 60 + delivery_minute
    current_minutes = user_now.hour * 60 + user_now.minute
    return current_minutes >= target_minutes - 15


def run_deliver() -> None:
    """Deliver pre-built papers once their delivery time has arrived.

    Scans for records with status="built" created within the last 36h and
    delivers any whose user-local time is >= target_time - 15 min on
    edition_date (or local_date > edition_date for late-night catch-up).

    The 36h recency cap stops "burst delivery" — if the deliver cron has been
    failing for days and finally fires, we don't drain the entire backlog as a
    flurry of emails. Anything older is left for the one-time rescue script.
    """
    sb = get_supabase()

    cutoff = (datetime.now(ZoneInfo("UTC")) - timedelta(hours=36)).isoformat()

    # Fetch recent "built" records (not yet delivered, ≤36h old)
    built_records = (
        sb.table("delivery_history")
        .select("*")
        .eq("status", "built")
        .gte("created_at", cutoff)
        .execute()
    )

    if not built_records.data:
        logger.info("No papers awaiting delivery")
        return

    now_utc = datetime.now(ZoneInfo("UTC"))
    delivered_count = 0

    for rec in built_records.data:
        user_id = rec["user_id"]

        # Fetch user profile for timezone + delivery_time
        profile = (
            sb.table("user_profiles")
            .select("*")
            .eq("id", user_id)
            .single()
            .execute()
        )
        if not profile.data:
            continue

        prof = profile.data
        timezone = prof.get("timezone", "UTC")
        delivery_time_str = prof.get("delivery_time", "06:00")

        try:
            tz = ZoneInfo(timezone)
        except (KeyError, Exception):
            tz = ZoneInfo("UTC")

        user_now = now_utc.astimezone(tz)
        if not _is_due_for_delivery(user_now, rec.get("edition_date"), delivery_time_str):
            continue

        logger.info("Delivering for user %s (record %s)", user_id, rec["id"])
        _deliver_record(sb, rec, prof)
        delivered_count += 1

    logger.info("Deliver phase complete: %d papers delivered", delivered_count)


# ─── Legacy: combined build + deliver (kept for backward compat) ─────────

def run_scheduled() -> None:
    """Legacy scheduled mode: build + deliver in one step if within delivery window."""
    sb = get_supabase()

    users = (
        sb.table("user_profiles")
        .select("*")
        .eq("onboarding_complete", True)
        .execute()
    )

    if not users.data:
        logger.info("No onboarded users found")
        return

    cache = ContentCache()
    now_utc = datetime.now(ZoneInfo("UTC"))

    for prof in users.data:
        user_id = prof["id"]
        timezone = prof.get("timezone", "UTC")
        delivery_time_str = prof.get("delivery_time", "06:00")

        edition_date_str = get_edition_date(timezone)

        existing = (
            sb.table("delivery_history")
            .select("id, status")
            .eq("user_id", user_id)
            .eq("edition_date", edition_date_str)
            .neq("status", "failed")
            .limit(1)
            .execute()
        )
        if existing.data:
            continue

        try:
            tz = ZoneInfo(timezone)
        except (KeyError, Exception):
            tz = ZoneInfo("UTC")

        user_now = now_utc.astimezone(tz)
        delivery_hour, delivery_minute = map(int, delivery_time_str.split(":"))
        delivery_minutes = delivery_hour * 60 + delivery_minute
        current_minutes = user_now.hour * 60 + user_now.minute

        diff = abs(current_minutes - delivery_minutes)
        if diff > 15 and diff < (24 * 60 - 15):
            continue

        logger.info("Building for user %s (edition %s)", user_id, edition_date_str)

        feeds = (
            sb.table("user_feeds")
            .select("*")
            .eq("user_id", user_id)
            .order("position")
            .execute()
        )
        if not feeds.data:
            continue

        count_resp = (
            sb.table("delivery_history")
            .select("id", count="exact")
            .eq("user_id", user_id)
            .execute()
        )
        edition_number = (count_resp.count or 0) + 1

        record = (
            sb.table("delivery_history")
            .insert({
                "user_id": user_id,
                "status": "building",
                "edition_number": edition_number,
                "edition_date": edition_date_str,
                "source_count": len(feeds.data),
                "delivery_method": prof.get("delivery_method", "local"),
            })
            .execute()
        )

        if record.data:
            record_id = record.data[0]["id"]
            build_and_deliver_for_record(record_id, cache=cache)

    cache.log_stats()


# ─── Entry point ─────────────────────────────────────────────────────────

def main():
    record_id = os.environ.get("BUILD_RECORD_ID")
    build_mode = os.environ.get("BUILD_MODE", "")

    if record_id:
        logger.info("On-demand mode: building record %s", record_id)
        build_and_deliver_for_record(record_id)
    elif build_mode == "build":
        logger.info("Build mode: building all papers")
        run_build_all()
    elif build_mode == "deliver":
        logger.info("Deliver mode: checking delivery windows")
        run_deliver()
    elif build_mode == "cleanup":
        logger.info("Cleanup mode: purging expired editions and old storage objects")
        cleanup_expired_editions(get_supabase())
    else:
        logger.info("Scheduled mode (legacy): scanning all users")
        run_scheduled()


if __name__ == "__main__":
    main()

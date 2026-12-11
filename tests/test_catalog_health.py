"""Tests for scripts/check_catalog_health.py and catalog health CI workflows."""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import yaml

os.environ.setdefault("SUPABASE_URL", "http://localhost:54321")
os.environ.setdefault("SUPABASE_SERVICE_ROLE_KEY", "test-key")
sys.modules.setdefault("supabase", MagicMock())

from scripts.build_for_users import _make_feed_observation
from scripts.check_catalog_health import (
    CATALOG_PATH,
    evaluate_observations_local,
    format_alert_email,
    format_markdown_summary,
    load_catalog_feeds,
    run_health_fetch,
    run_sweep,
    send_health_alert,
)

WORKFLOWS_DIR = Path(__file__).resolve().parent.parent / ".github" / "workflows"


# ─── Catalog loader ──────────────────────────────────────────────────


class TestLoadCatalogFeeds:
    def test_loads_real_feed_catalog(self):
        feeds = load_catalog_feeds(CATALOG_PATH)
        assert len(feeds) >= 20, "expected full catalog of feeds"
        urls = [f.url for f in feeds]
        assert len(urls) == len(set(urls)), "catalog loader must deduplicate URLs"
        assert all(f.name and f.url for f in feeds)
        assert any(f.category for f in feeds)

    def test_deduplicates_urls_and_preserves_order(self, tmp_path):
        cat_file = tmp_path / "catalog.yaml"
        cat_file.write_text(
            yaml.safe_dump(
                {
                    "categories": [
                        {
                            "name": "World",
                            "feeds": [
                                {"name": "Feed A", "url": "https://a.com/rss"},
                                {"name": "Feed B", "url": "https://b.com/rss"},
                            ],
                        },
                        {
                            "name": "Tech",
                            "feeds": [
                                {"name": "Feed A Dup", "url": "https://a.com/rss"},
                                {"name": "Feed C", "url": "https://c.com/rss"},
                            ],
                        },
                    ]
                }
            ),
            encoding="utf-8",
        )
        feeds = load_catalog_feeds(cat_file)
        assert [f.url for f in feeds] == [
            "https://a.com/rss",
            "https://b.com/rss",
            "https://c.com/rss",
        ]
        assert feeds[0].name == "Feed A"
        assert feeds[0].category == "World"
        assert feeds[2].category == "Tech"


# ─── Lightweight fetch pass ──────────────────────────────────────────


class TestRunHealthFetch:
    @patch("scripts.check_catalog_health.get_feed_observations")
    @patch("scripts.check_catalog_health.fetch_feeds")
    def test_disables_images_and_synthesizes_missing_feed_observation(
        self, mock_fetch, mock_get_obs
    ):
        from paper_boy.config import FeedConfig

        feeds = [
            FeedConfig(name="Good Feed", url="https://good.com/rss", category="News"),
            FeedConfig(name="Crashed Feed", url="https://bad.com/rss", category="News"),
        ]
        good_obs = _make_feed_observation(
            feed_url="https://good.com/rss",
            feed_name="Good Feed",
            total_entries=10,
            fresh_24h=4,
            fresh_48h=6,
            attempted=4,
            extracted=4,
            avg_word_count=600.0,
            median_word_count=600.0,
            avg_images=0.0,
        )
        mock_get_obs.return_value = [good_obs]

        obs = run_health_fetch(feeds)

        # fetch_feeds called with include_images=False and no article budget cap
        cfg_arg = mock_fetch.call_args[0][0]
        assert cfg_arg.newspaper.include_images is False
        assert cfg_arg.newspaper.total_article_budget == 0
        assert mock_fetch.call_args.kwargs["cache"] is not None

        # Both feeds represented — missing feed synthesized as failed
        assert len(obs) == 2
        by_url = {o.feed_url: o for o in obs}
        assert by_url["https://good.com/rss"].extracted == 4
        assert getattr(by_url["https://bad.com/rss"], "failed", False) is True
        assert getattr(by_url["https://bad.com/rss"], "error", None)


# ─── Formatting & alert email ────────────────────────────────────────


class TestFormattingAndAlerts:
    def _sample_results(self):
        return [
            {
                "feed_name": "Healthy News",
                "feed_url": "https://healthy.com/rss",
                "health_status": "healthy",
                "fresh_24h": 8,
                "attempted": 8,
                "extracted": 7,
                "extraction_rate": 0.875,
                "consecutive_zero_days": 0,
                "last_error": None,
            },
            {
                "feed_name": "Broken Wire",
                "feed_url": "https://broken.com/rss",
                "health_status": "broken",
                "fresh_24h": 0,
                "attempted": 5,
                "extracted": 0,
                "extraction_rate": 0.0,
                "consecutive_zero_days": 4,
                "last_error": "HTTP 403 <Forbidden>",
            },
            {
                "feed_name": "Degraded Daily",
                "feed_url": "https://degraded.com/rss",
                "health_status": "degraded",
                "fresh_24h": 6,
                "attempted": 6,
                "extracted": 1,
                "extraction_rate": 0.167,
                "consecutive_zero_days": 0,
                "last_error": None,
            },
            {
                "feed_name": "Quiet Weekly",
                "feed_url": "https://quiet.com/rss",
                "health_status": "quiet",
                "fresh_24h": 0,
                "attempted": 0,
                "extracted": 0,
                "extraction_rate": None,
                "consecutive_zero_days": 0,
                "last_error": None,
            },
        ]

    def test_markdown_summary_sorts_broken_first_and_includes_counts(self):
        md = format_markdown_summary(self._sample_results(), run_date="2026-05-10")
        assert "Catalog Health Sweep (2026-05-10)" in md
        assert "**1 healthy**" in md
        assert "**1 quiet**" in md
        assert "**1 degraded**" in md
        assert "**1 broken**" in md
        assert "(total 4 feeds)" in md

        # Broken appears before degraded, which appears before quiet and healthy
        assert md.index("Broken Wire") < md.index("Degraded Daily")
        assert md.index("Degraded Daily") < md.index("Quiet Weekly")
        assert md.index("Quiet Weekly") < md.index("Healthy News")

    def test_format_alert_email_escapes_html_and_summarizes_counts(self):
        unhealthy = [
            r for r in self._sample_results()
            if r["health_status"] in ("broken", "degraded")
        ]
        subject, html = format_alert_email(unhealthy, run_date="2026-05-10")
        assert subject == "[Paper Boy] Catalog Health Alert: 1 broken, 1 degraded (2026-05-10)"
        assert "Broken Wire" in html
        assert "Degraded Daily" in html
        assert "Healthy News" not in html
        assert "HTTP 403 &lt;Forbidden&gt;" in html

    @patch("scripts.check_catalog_health.resend")
    def test_send_health_alert_sends_single_digest_email(self, mock_resend, monkeypatch):
        monkeypatch.setenv("RESEND_API_KEY", "re_test_key")
        monkeypatch.setenv("ADMIN_ALERT_EMAIL", "admin@example.com")

        sent = send_health_alert(self._sample_results(), dry_run=False, run_date="2026-05-10")
        assert sent is True
        mock_resend.Emails.send.assert_called_once()
        payload = mock_resend.Emails.send.call_args[0][0]
        assert payload["to"] == ["admin@example.com"]
        assert "1 broken, 1 degraded" in payload["subject"]
        assert "Broken Wire" in payload["html"]
        assert "Degraded Daily" in payload["html"]

    @patch("scripts.check_catalog_health.resend")
    def test_send_health_alert_skips_in_dry_run_and_when_all_healthy(
        self, mock_resend, monkeypatch
    ):
        monkeypatch.setenv("RESEND_API_KEY", "re_test_key")
        monkeypatch.setenv("ADMIN_ALERT_EMAIL", "admin@example.com")

        # Dry run skips sending
        assert send_health_alert(self._sample_results(), dry_run=True) is False
        mock_resend.Emails.send.assert_not_called()

        # All healthy/quiet skips sending
        healthy_only = [
            r for r in self._sample_results()
            if r["health_status"] in ("healthy", "quiet")
        ]
        assert send_health_alert(healthy_only, dry_run=False) is False
        mock_resend.Emails.send.assert_not_called()

    def test_evaluate_observations_local(self):
        obs = [
            _make_feed_observation(
                feed_url="https://ok.com/rss",
                feed_name="OK",
                total_entries=5,
                fresh_24h=5,
                fresh_48h=5,
                attempted=5,
                extracted=5,
                avg_word_count=714.0,
                median_word_count=714.0,
                avg_images=0.0,
            ),
            _make_feed_observation(
                feed_url="https://bad.com/rss",
                feed_name="Bad",
                total_entries=6,
                fresh_24h=6,
                fresh_48h=6,
                attempted=6,
                extracted=1,
                avg_word_count=400.0,
                median_word_count=400.0,
                avg_images=0.0,
            ),
        ]
        res = evaluate_observations_local(obs, today="2026-05-10")
        by_name = {r["feed_name"]: r for r in res}
        assert by_name["OK"]["health_status"] == "healthy"
        assert by_name["Bad"]["health_status"] == "degraded"


# ─── End-to-end run_sweep ────────────────────────────────────────────


class TestRunSweep:
    @patch("scripts.check_catalog_health.send_health_alert")
    @patch("scripts.check_catalog_health.upsert_feed_stats")
    @patch("scripts.check_catalog_health.get_supabase")
    @patch("scripts.check_catalog_health.run_health_fetch")
    def test_dry_run_with_limit_skips_db_and_email(
        self, mock_fetch, mock_get_sb, mock_upsert, mock_alert, capsys
    ):
        mock_fetch.return_value = [
            _make_feed_observation(
                feed_url="https://a.com/rss",
                feed_name="Feed A",
                total_entries=4,
                fresh_24h=2,
                fresh_48h=3,
                attempted=2,
                extracted=2,
                avg_word_count=500.0,
                median_word_count=500.0,
                avg_images=0.0,
            )
        ]

        results = run_sweep(dry_run=True, limit=2)

        assert len(mock_fetch.call_args[0][0]) == 2
        mock_get_sb.assert_not_called()
        mock_upsert.assert_not_called()
        mock_alert.assert_called_once()
        assert mock_alert.call_args.kwargs["dry_run"] is True
        assert len(results) == 1

        stdout = capsys.readouterr().out
        assert "Catalog Health Sweep" in stdout
        assert "Feed A" in stdout


# ─── Workflow structural invariants ──────────────────────────────────


class TestCatalogHealthAndBuildWorkflows:
    def _load(self, filename: str) -> dict:
        return yaml.safe_load((WORKFLOWS_DIR / filename).read_text(encoding="utf-8"))

    def test_catalog_health_workflow_schedule_and_pinned_shas(self):
        wf_path = WORKFLOWS_DIR / "catalog-health.yml"
        assert wf_path.exists(), "catalog-health.yml must exist"
        raw_text = wf_path.read_text(encoding="utf-8")
        data = self._load("catalog-health.yml")
        on_block = data.get("on") or data.get(True)
        crons = [entry["cron"] for entry in on_block["schedule"]]
        assert "0 6 * * 0" in crons
        assert "workflow_dispatch" in on_block

        # All GitHub Actions references must be 40-char SHA pinned
        uses_refs = re.findall(r"uses:\s*([^\s#]+)", raw_text)
        assert len(uses_refs) >= 2
        for ref in uses_refs:
            assert "@" in ref
            sha = ref.split("@", 1)[1]
            assert re.fullmatch(r"[0-9a-f]{40}", sha), f"unpinned action: {ref}"

        # Runs scripts/check_catalog_health.py
        steps = data["jobs"]["catalog-health"]["steps"]
        assert any("scripts/check_catalog_health.py" in s.get("run", "") for s in steps)

    def test_build_newspaper_workflow_logs_visible_web_url_and_daily_cleanup_window(self):
        data = self._load("build-newspaper.yml")
        steps = data["jobs"]["build"]["steps"]

        build_step = next(s for s in steps if s.get("name") == "Build newspaper")
        assert "/dev/null" not in build_step["run"], (
            "build_for_users.py output must not be silenced to /dev/null"
        )
        assert build_step["env"].get("WEB_APP_URL") == "https://www.paper-boy-news.com"

        precheck_step = next(s for s in steps if s.get("id") == "precheck")
        assert "UTC_HOUR" in precheck_step["run"]
        assert "-eq 3" in precheck_step["run"]

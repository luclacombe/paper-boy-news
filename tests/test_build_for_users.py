"""Tests for build_for_users.py — delivery method snapshotting and mid-build safety.

These tests verify that the build script uses the delivery_method from the
delivery_history record (snapshot from when the build was requested), not the
live profile, so that settings changes mid-build don't corrupt delivery.
"""

from __future__ import annotations

import os
import sys
import tempfile
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock, patch, call

import pytest

# We need to set env vars before importing the module
os.environ.setdefault("SUPABASE_URL", "http://localhost:54321")
os.environ.setdefault("SUPABASE_SERVICE_ROLE_KEY", "test-key")
os.environ.setdefault("GOOGLE_CLIENT_ID", "test-client-id")
os.environ.setdefault("GOOGLE_CLIENT_SECRET", "test-client-secret")

# Mock supabase before import (it's only needed for create_client at module level)
sys.modules.setdefault("supabase", MagicMock())

from scripts.build_for_users import (
    build_config_from_profile,
    get_token_data,
    _build_for_user,
    _deliver_record,
    _send_failure_notifications,
    build_and_deliver_for_record,
    run_deliver,
    _epub_filename,
    _format_file_size,
    _generate_delivery_message,
)

# ─── Fixtures ───────────────────────────────────────────────────────


def _make_profile(**overrides) -> dict:
    """Create a test user profile dict."""
    base = {
        "id": "user-1",
        "auth_id": "auth-1",
        "title": "Morning Digest",
        "language": "en",
        "total_article_budget": 7,
        "reading_time": "20 min",
        "include_images": True,
        "device": "kobo",
        "delivery_method": "google_drive",
        "google_drive_folder": "Rakuten Kobo",
        "recipient_email": "",
        "delivery_time": "06:00",
        "timezone": "UTC",
        "google_tokens": {
            "token": "access-token",
            "refreshToken": "refresh-token",
            "tokenUri": "https://oauth2.googleapis.com/token",
            "clientId": "web-client-id",
            "clientSecret": "web-client-secret",
            "scopes": ["https://www.googleapis.com/auth/drive.file"],
        },
        "onboarding_complete": True,
    }
    base.update(overrides)
    return base


def _make_feed_list(count=2) -> list[dict]:
    """Create a test feed list."""
    return [
        {
            "id": f"feed-{i}",
            "user_id": "user-1",
            "name": f"Feed {i + 1}",
            "url": f"https://example.com/feed{i + 1}/rss",
            "category": "News",
            "position": i,
        }
        for i in range(count)
    ]


def _make_record(**overrides) -> dict:
    """Create a test delivery_history record."""
    base = {
        "id": "record-1",
        "user_id": "user-1",
        "status": "building",
        "edition_number": 1,
        "edition_date": "2026-03-09",
        "article_count": 0,
        "source_count": 2,
        "delivery_method": "google_drive",
        "delivery_message": "",
        "error_message": None,
        "epub_storage_path": None,
        "sections": None,
    }
    base.update(overrides)
    return base


def _make_epub(tmp_path: Path) -> Path:
    """Create a fake EPUB file."""
    epub = tmp_path / "Morning-Digest-2026-03-09.epub"
    epub.write_bytes(b"PK\x03\x04fake epub content " * 100)
    return epub


# ─── build_config_from_profile ──────────────────────────────────────


class TestBuildConfigFromProfile:
    def test_basic_config_building(self):
        prof = _make_profile()
        feeds = _make_feed_list()
        config = build_config_from_profile(prof, feeds)

        assert config.newspaper.title == "Morning Digest"
        assert config.delivery.method == "google_drive"
        assert len(config.feeds) == 2

    def test_local_delivery_method(self):
        prof = _make_profile(delivery_method="local")
        config = build_config_from_profile(prof, _make_feed_list())
        assert config.delivery.method == "local"

    def test_email_delivery_method(self):
        """Email method creates config with method='email' (no gmail_api sniffing)."""
        prof = _make_profile(
            delivery_method="email",
            recipient_email="kindle@kindle.com",
        )
        config = build_config_from_profile(prof, _make_feed_list())
        assert config.delivery.method == "email"
        assert config.delivery.email.recipient == "kindle@kindle.com"

    def test_email_without_tokens(self):
        """Email method without any Google tokens still works (uses Resend, not Gmail)."""
        prof = _make_profile(delivery_method="email", google_tokens=None)
        config = build_config_from_profile(prof, _make_feed_list())
        assert config.delivery.method == "email"

    def test_overridden_delivery_method(self):
        """Verifying that overriding delivery_method in the profile dict works."""
        prof = _make_profile(delivery_method="google_drive")
        # Simulate the snapshot override
        prof_snapshot = dict(prof)
        prof_snapshot["delivery_method"] = "local"

        config = build_config_from_profile(prof_snapshot, _make_feed_list())
        assert config.delivery.method == "local"

    def test_feed_categories_preserved(self):
        feeds = [
            {"name": "Tech", "url": "https://example.com/tech", "category": "Technology"},
            {"name": "World", "url": "https://example.com/world"},  # no category key
        ]
        config = build_config_from_profile(_make_profile(), feeds)
        assert config.feeds[0].category == "Technology"
        assert config.feeds[1].category == ""

    def test_reading_time_minutes_parsed(self):
        """reading_time text field is parsed into reading_time_minutes."""
        prof = _make_profile(reading_time="30 min")
        config = build_config_from_profile(prof, _make_feed_list())
        assert config.newspaper.reading_time_minutes == 30

    def test_reading_time_default(self):
        """Default reading_time from fixture is 20 min."""
        config = build_config_from_profile(_make_profile(), _make_feed_list())
        assert config.newspaper.reading_time_minutes == 20

    def test_reading_time_missing(self):
        """Missing reading_time falls back to 0 (article budget used instead)."""
        prof = _make_profile()
        del prof["reading_time"]
        config = build_config_from_profile(prof, _make_feed_list())
        assert config.newspaper.reading_time_minutes == 0

    def test_reading_time_invalid(self):
        """Invalid reading_time text falls back to 0."""
        prof = _make_profile(reading_time="invalid")
        config = build_config_from_profile(prof, _make_feed_list())
        assert config.newspaper.reading_time_minutes == 0

    def test_feed_stats_map_populates_frequency(self):
        """feed_stats_map populates articles_per_day and estimated_read_min."""
        feeds = _make_feed_list()
        stats_map = {
            feeds[0]["url"]: {"articles_per_day": 5.0, "estimated_read_min": 3.5},
            feeds[1]["url"]: {"articles_per_day": 0.3, "estimated_read_min": 8.0},
        }
        config = build_config_from_profile(_make_profile(), feeds, feed_stats_map=stats_map)
        assert config.feeds[0].articles_per_day == 5.0
        assert config.feeds[0].estimated_read_min == 3.5
        assert config.feeds[1].articles_per_day == 0.3
        assert config.feeds[1].estimated_read_min == 8.0

    def test_feed_stats_map_missing_feed(self):
        """Feeds not in feed_stats_map get default 0.0 values."""
        feeds = _make_feed_list()
        stats_map = {
            feeds[0]["url"]: {"articles_per_day": 5.0, "estimated_read_min": 3.5},
            # feeds[1] not in map
        }
        config = build_config_from_profile(_make_profile(), feeds, feed_stats_map=stats_map)
        assert config.feeds[1].articles_per_day == 0.0
        assert config.feeds[1].estimated_read_min == 0.0

    def test_feed_stats_map_none(self):
        """No feed_stats_map (None) preserves backward compat — all defaults."""
        config = build_config_from_profile(_make_profile(), _make_feed_list(), feed_stats_map=None)
        for fc in config.feeds:
            assert fc.articles_per_day == 0.0
            assert fc.estimated_read_min == 0.0


# ─── _build_for_user — delivery method snapshotting ─────────────────


class TestBuildForUserDeliverySnapshot:
    """Verify that _build_for_user uses record_delivery_method, not live profile."""

    @patch("scripts.build_for_users.build_newspaper")
    def test_local_delivery_method_sets_delivered(self, mock_build, tmp_path):
        """When record_delivery_method is 'local', status goes straight to 'delivered'."""
        mock_result = MagicMock()
        mock_result.epub_path = str(_make_epub(tmp_path))
        mock_result.total_articles = 5
        mock_result.sections = []
        mock_build.return_value = mock_result

        sb = MagicMock()
        sb.storage.from_().upload.return_value = None

        prof = _make_profile(delivery_method="google_drive")  # live profile says Drive
        feeds = _make_feed_list()

        _build_for_user(
            sb, prof, feeds, "record-1", date(2026, 3, 9),
            record_delivery_method="local",  # but record snapshot says local
        )

        # Should set status to "delivered" (not "built")
        update_call = sb.table("delivery_history").update.call_args
        assert update_call is not None
        update_data = update_call[0][0]
        assert update_data["status"] == "delivered"

    @patch("scripts.build_for_users.build_newspaper")
    def test_drive_delivery_method_sets_built(self, mock_build, tmp_path):
        """When record_delivery_method is 'google_drive', status is 'built' (awaiting delivery)."""
        mock_result = MagicMock()
        mock_result.epub_path = str(_make_epub(tmp_path))
        mock_result.total_articles = 5
        mock_result.sections = []
        mock_build.return_value = mock_result

        sb = MagicMock()
        sb.storage.from_().upload.return_value = None

        prof = _make_profile(delivery_method="local")  # live profile says local
        feeds = _make_feed_list()

        _build_for_user(
            sb, prof, feeds, "record-1", date(2026, 3, 9),
            record_delivery_method="google_drive",  # but record snapshot says Drive
        )

        update_call = sb.table("delivery_history").update.call_args
        assert update_call is not None
        update_data = update_call[0][0]
        assert update_data["status"] == "built"

    @patch("scripts.build_for_users.build_newspaper")
    def test_no_record_delivery_method_falls_back_to_profile(self, mock_build, tmp_path):
        """When record_delivery_method is None, falls back to live profile."""
        mock_result = MagicMock()
        mock_result.epub_path = str(_make_epub(tmp_path))
        mock_result.total_articles = 5
        mock_result.sections = []
        mock_build.return_value = mock_result

        sb = MagicMock()
        sb.storage.from_().upload.return_value = None

        prof = _make_profile(delivery_method="local")
        feeds = _make_feed_list()

        _build_for_user(
            sb, prof, feeds, "record-1", date(2026, 3, 9),
            # record_delivery_method not passed — defaults to None
        )

        update_call = sb.table("delivery_history").update.call_args
        assert update_call is not None
        update_data = update_call[0][0]
        assert update_data["status"] == "delivered"  # local → delivered

    @patch("scripts.build_for_users.build_newspaper")
    def test_build_failure_marks_failed(self, mock_build):
        """Build exceptions should mark the record as failed regardless of delivery method."""
        mock_build.side_effect = Exception("Feed parsing error")

        sb = MagicMock()
        prof = _make_profile()
        feeds = _make_feed_list()

        _build_for_user(
            sb, prof, feeds, "record-1", date(2026, 3, 9),
            record_delivery_method="google_drive",
        )

        update_call = sb.table("delivery_history").update.call_args
        assert update_call is not None
        update_data = update_call[0][0]
        assert update_data["status"] == "failed"
        assert "Feed parsing error" in update_data["error_message"]


# ─── _deliver_record — delivery method snapshotting ─────────────────


class TestDeliverRecordSnapshot:
    """Verify that _deliver_record uses the record's delivery_method snapshot."""

    @patch("scripts.build_for_users.deliver")
    @patch("scripts.build_for_users.get_token_data")
    def test_uses_record_delivery_method_not_profile(self, mock_tokens, mock_deliver):
        """Delivery should use the method from the record, not the live profile."""
        mock_tokens.return_value = {"token": "t", "refresh_token": "r"}

        sb = MagicMock()
        sb.storage.from_().download.return_value = b"PK\x03\x04fake epub"

        rec = _make_record(
            status="built",
            delivery_method="google_drive",  # record says Drive
            epub_storage_path="auth-1/Morning-Digest-2026-03-09.epub",
        )
        prof = _make_profile(delivery_method="local")  # but profile now says local

        _deliver_record(sb, rec, prof)

        # deliver() should have been called
        mock_deliver.assert_called_once()
        config_arg = mock_deliver.call_args[0][1]
        # The config should reflect google_drive, not local
        assert config_arg.delivery.method == "google_drive"

    @patch("scripts.build_for_users.deliver")
    @patch("scripts.build_for_users.get_token_data")
    def test_fallback_to_profile_when_record_has_no_method(self, mock_tokens, mock_deliver):
        """If record has no delivery_method, fall back to live profile."""
        mock_tokens.return_value = None

        sb = MagicMock()
        sb.storage.from_().download.return_value = b"PK\x03\x04fake epub"

        rec = _make_record(
            status="built",
            delivery_method="",  # empty/falsy
            epub_storage_path="auth-1/Morning-Digest-2026-03-09.epub",
        )
        prof = _make_profile(delivery_method="local")

        _deliver_record(sb, rec, prof)

        # With local delivery, deliver() is still called (it handles "local" as a no-op log)
        config_arg = mock_deliver.call_args[0][1]
        assert config_arg.delivery.method == "local"

    def test_no_epub_path_marks_failed(self):
        """Missing epub_storage_path should mark the record as failed."""
        sb = MagicMock()
        rec = _make_record(status="built", epub_storage_path=None)
        prof = _make_profile()

        _deliver_record(sb, rec, prof)

        update_call = sb.table("delivery_history").update.call_args
        assert update_call is not None
        update_data = update_call[0][0]
        assert update_data["status"] == "failed"
        assert "No EPUB" in update_data["error_message"]

    @patch("scripts.build_for_users.deliver")
    @patch("scripts.build_for_users.get_token_data")
    def test_delivery_exception_marks_failed(self, mock_tokens, mock_deliver):
        """Delivery exceptions should mark the record as failed."""
        mock_tokens.return_value = {"token": "t", "refresh_token": "r"}
        mock_deliver.side_effect = Exception("Google Drive API error")

        sb = MagicMock()
        sb.storage.from_().download.return_value = b"PK\x03\x04fake epub"

        rec = _make_record(
            status="built",
            delivery_method="google_drive",
            epub_storage_path="auth-1/Morning-Digest-2026-03-09.epub",
        )
        prof = _make_profile()

        _deliver_record(sb, rec, prof)

        update_call = sb.table("delivery_history").update.call_args
        assert update_call is not None
        update_data = update_call[0][0]
        assert update_data["status"] == "failed"
        assert "Delivery failed" in update_data["error_message"]

    @patch("scripts.build_for_users.deliver")
    @patch("scripts.build_for_users.get_token_data")
    def test_successful_delivery_updates_status(self, mock_tokens, mock_deliver):
        """Successful delivery should set status to 'delivered' with message."""
        mock_tokens.return_value = {"token": "t", "refresh_token": "r"}

        sb = MagicMock()
        sb.storage.from_().download.return_value = b"PK\x03\x04fake epub"

        rec = _make_record(
            status="built",
            delivery_method="google_drive",
            epub_storage_path="auth-1/Morning-Digest-2026-03-09.epub",
        )
        prof = _make_profile()

        _deliver_record(sb, rec, prof)

        update_call = sb.table("delivery_history").update.call_args
        assert update_call is not None
        update_data = update_call[0][0]
        assert update_data["status"] == "delivered"
        assert "Google Drive" in update_data["delivery_message"]


# ─── build_and_deliver_for_record — on-demand flow ──────────────────


def _setup_sb_for_on_demand(sb, rec, prof, feed_list=None):
    """Configure a MagicMock Supabase client for build_and_deliver_for_record tests.

    The Supabase Python client uses a chained builder pattern:
        sb.table("x").select("*").eq("k", "v").single().execute()
    MagicMock auto-creates intermediate returns, but each chained call
    returns a NEW MagicMock. To make .execute().data return our fixture,
    we must set up the chain so the final .execute() is deterministic.

    We use side_effect on sb.table() to route different table names to
    different mock chains.
    """
    # Build the record chain
    record_chain = MagicMock()
    record_chain.select.return_value.eq.return_value.single.return_value.execute.return_value = (
        MagicMock(data=rec)
    )

    # Build the profile chain
    profile_chain = MagicMock()
    profile_chain.select.return_value.eq.return_value.single.return_value.execute.return_value = (
        MagicMock(data=prof)
    )

    # Build the feeds chain
    feeds_chain = MagicMock()
    feeds_chain.select.return_value.eq.return_value.order.return_value.execute.return_value = (
        MagicMock(data=feed_list if feed_list is not None else _make_feed_list())
    )

    # Update chain (for status updates)
    update_chain = MagicMock()

    def table_router(name):
        if name == "delivery_history":
            # Return a mock that supports both .select() and .update()
            mock = MagicMock()
            mock.select = record_chain.select
            mock.update = update_chain.update
            return mock
        elif name == "user_profiles":
            return profile_chain
        elif name == "user_feeds":
            return feeds_chain
        return MagicMock()

    sb.table.side_effect = table_router

    # Return the update chain so tests can inspect calls
    return update_chain


class TestBuildAndDeliverForRecord:
    """Test the on-demand build flow with delivery method snapshotting."""

    @patch("scripts.build_for_users.deliver")
    @patch("scripts.build_for_users.build_newspaper")
    @patch("scripts.build_for_users.get_supabase")
    def test_uses_record_delivery_method_for_build_and_deliver(
        self, mock_get_sb, mock_build, mock_deliver, tmp_path
    ):
        """On-demand build should use delivery_method from the record, not profile."""
        epub_path = _make_epub(tmp_path)

        mock_result = MagicMock()
        mock_result.epub_path = str(epub_path)
        mock_result.total_articles = 5
        mock_result.sections = []
        mock_build.return_value = mock_result

        sb = MagicMock()
        mock_get_sb.return_value = sb

        rec = _make_record(delivery_method="google_drive")
        prof = _make_profile(delivery_method="local")  # profile changed to local!

        _setup_sb_for_on_demand(sb, rec, prof)
        sb.storage.from_().upload.return_value = None

        build_and_deliver_for_record("record-1")

        # deliver() should be called because record says google_drive (not local)
        mock_deliver.assert_called_once()
        config_arg = mock_deliver.call_args[0][1]
        assert config_arg.delivery.method == "google_drive"

    @patch("scripts.build_for_users._deliver_record")
    @patch("scripts.build_for_users.get_supabase")
    def test_already_built_skips_to_delivery(self, mock_get_sb, mock_deliver_record):
        """If record is already 'built', should skip to delivery-only."""
        sb = MagicMock()
        mock_get_sb.return_value = sb

        rec = _make_record(
            status="built",
            delivery_method="google_drive",
            epub_storage_path="auth-1/Morning-Digest-2026-03-09.epub",
        )
        prof = _make_profile()

        _setup_sb_for_on_demand(sb, rec, prof)

        build_and_deliver_for_record("record-1")

        mock_deliver_record.assert_called_once_with(sb, rec, prof)

    @patch("scripts.build_for_users.get_supabase")
    def test_no_feeds_marks_failed(self, mock_get_sb):
        """On-demand build with no feeds should mark record as failed."""
        sb = MagicMock()
        mock_get_sb.return_value = sb

        rec = _make_record()
        prof = _make_profile()

        update_chain = _setup_sb_for_on_demand(sb, rec, prof, feed_list=[])

        build_and_deliver_for_record("record-1")

        update_call = update_chain.update.call_args
        assert update_call is not None
        update_data = update_call[0][0]
        assert update_data["status"] == "failed"
        assert "No feeds" in update_data["error_message"]

    @patch("scripts.build_for_users.get_supabase")
    def test_missing_record_logs_error(self, mock_get_sb):
        """Missing record should log error and return without crashing."""
        sb = MagicMock()
        mock_get_sb.return_value = sb

        _setup_sb_for_on_demand(sb, None, _make_profile())

        # Should not raise
        build_and_deliver_for_record("missing")

    @patch("scripts.build_for_users.get_supabase")
    def test_missing_profile_marks_failed(self, mock_get_sb):
        """Missing user profile should mark record as failed."""
        sb = MagicMock()
        mock_get_sb.return_value = sb

        rec = _make_record()
        update_chain = _setup_sb_for_on_demand(sb, rec, None)

        build_and_deliver_for_record("record-1")

        update_call = update_chain.update.call_args
        assert update_call is not None
        update_data = update_call[0][0]
        assert update_data["status"] == "failed"
        assert "profile not found" in update_data["error_message"].lower()


# ─── Delivery method mid-build scenarios ────────────────────────────


class TestMidBuildSettingsChange:
    """
    Simulate the user changing settings mid-build.

    These tests verify the invariant: the build/delivery pipeline uses
    the delivery_method that was in effect when the build was requested,
    not the current profile settings.
    """

    @patch("scripts.build_for_users.deliver")
    @patch("scripts.build_for_users.build_newspaper")
    @patch("scripts.build_for_users.get_supabase")
    def test_user_switches_drive_to_local_mid_build(
        self, mock_get_sb, mock_build, mock_deliver, tmp_path
    ):
        """User clicked 'Get it now' with Google Drive, then switched to local download.

        Build should still deliver to Google Drive because that's what was in effect.
        """
        epub_path = _make_epub(tmp_path)
        mock_result = MagicMock()
        mock_result.epub_path = str(epub_path)
        mock_result.total_articles = 5
        mock_result.sections = []
        mock_build.return_value = mock_result

        sb = MagicMock()
        mock_get_sb.return_value = sb

        # Record was created with google_drive
        rec = _make_record(delivery_method="google_drive")
        # But profile NOW says local (user changed it)
        prof = _make_profile(delivery_method="local")

        _setup_sb_for_on_demand(sb, rec, prof)
        sb.storage.from_().upload.return_value = None

        build_and_deliver_for_record("record-1")

        # Should still deliver via google_drive
        mock_deliver.assert_called_once()
        config_arg = mock_deliver.call_args[0][1]
        assert config_arg.delivery.method == "google_drive"

    @patch("scripts.build_for_users.deliver")
    @patch("scripts.build_for_users.build_newspaper")
    @patch("scripts.build_for_users.get_supabase")
    def test_user_switches_local_to_drive_mid_build(
        self, mock_get_sb, mock_build, mock_deliver, tmp_path
    ):
        """User clicked 'Get it now' with local, then switched to Google Drive.

        Build should NOT attempt Google Drive delivery — it was local originally.
        """
        epub_path = _make_epub(tmp_path)
        mock_result = MagicMock()
        mock_result.epub_path = str(epub_path)
        mock_result.total_articles = 5
        mock_result.sections = []
        mock_build.return_value = mock_result

        sb = MagicMock()
        mock_get_sb.return_value = sb

        # Record was created with local
        rec = _make_record(delivery_method="local")
        # But profile NOW says google_drive (user changed it)
        prof = _make_profile(delivery_method="google_drive")

        _setup_sb_for_on_demand(sb, rec, prof)
        sb.storage.from_().upload.return_value = None

        build_and_deliver_for_record("record-1")

        # Should NOT call deliver() since record says local
        mock_deliver.assert_not_called()

    @patch("scripts.build_for_users.deliver")
    @patch("scripts.build_for_users.build_newspaper")
    @patch("scripts.build_for_users.get_supabase")
    def test_user_switches_drive_to_email_mid_build(
        self, mock_get_sb, mock_build, mock_deliver, tmp_path
    ):
        """User clicked 'Get it now' with Drive, then switched to email.

        Build should still deliver to Google Drive, not email.
        """
        epub_path = _make_epub(tmp_path)
        mock_result = MagicMock()
        mock_result.epub_path = str(epub_path)
        mock_result.total_articles = 5
        mock_result.sections = []
        mock_build.return_value = mock_result

        sb = MagicMock()
        mock_get_sb.return_value = sb

        rec = _make_record(delivery_method="google_drive")
        prof = _make_profile(
            delivery_method="email",
            recipient_email="kindle@kindle.com",
        )

        _setup_sb_for_on_demand(sb, rec, prof)
        sb.storage.from_().upload.return_value = None

        build_and_deliver_for_record("record-1")

        mock_deliver.assert_called_once()
        config_arg = mock_deliver.call_args[0][1]
        assert config_arg.delivery.method == "google_drive"
        # Not email
        assert config_arg.delivery.method != "email"


# ─── Helper function tests ──────────────────────────────────────────


class TestHelperFunctions:
    def test_epub_filename(self):
        assert _epub_filename("Morning Digest", "2026-03-09") == "Morning-Digest-2026-03-09.epub"
        assert _epub_filename("My Paper", "2026-01-01") == "My-Paper-2026-01-01.epub"

    def test_format_file_size_kb(self):
        assert _format_file_size(50000) == "49 KB"
        assert _format_file_size(1024) == "1 KB"

    def test_format_file_size_mb(self):
        assert _format_file_size(1_048_576) == "1.0 MB"
        assert _format_file_size(2_500_000) == "2.4 MB"

    def test_generate_delivery_message_google_drive(self):
        from paper_boy.config import Config, DeliveryConfig, GoogleDriveConfig, EmailConfig, NewspaperConfig

        config = Config(
            newspaper=NewspaperConfig(title="Test"),
            feeds=[],
            delivery=DeliveryConfig(
                method="google_drive",
                device="kobo",
                google_drive=GoogleDriveConfig(folder_name="Test Folder"),
                email=EmailConfig(),
                keep_days=30,
            ),
        )
        assert "Google Drive" in _generate_delivery_message(config)
        assert "Test Folder" in _generate_delivery_message(config)

    def test_generate_delivery_message_email(self):
        from paper_boy.config import Config, DeliveryConfig, GoogleDriveConfig, EmailConfig, NewspaperConfig

        config = Config(
            newspaper=NewspaperConfig(title="Test"),
            feeds=[],
            delivery=DeliveryConfig(
                method="email",
                device="kobo",
                google_drive=GoogleDriveConfig(),
                email=EmailConfig(recipient="user@example.com"),
                keep_days=30,
            ),
        )
        msg = _generate_delivery_message(config)
        assert "Emailed to" in msg
        assert "user@example.com" in msg

    def test_get_token_data_with_tokens(self):
        prof = _make_profile()
        token_data = get_token_data(prof)
        assert token_data is not None
        assert token_data["refresh_token"] == "refresh-token"
        # Should inject env var credentials
        assert token_data["client_id"] == "test-client-id"
        assert token_data["client_secret"] == "test-client-secret"

    def test_get_token_data_without_tokens(self):
        prof = _make_profile(google_tokens=None)
        assert get_token_data(prof) is None

    def test_get_token_data_without_refresh_token(self):
        prof = _make_profile(google_tokens={"token": "t"})
        assert get_token_data(prof) is None


# ─── Failure notification tests ──────────────────────────────────────


class TestSendFailureNotifications:
    """Verify failure notification emails are sent correctly."""

    @patch("scripts.build_for_users.resend")
    def test_sends_user_and_admin_emails(self, mock_resend):
        """Both user and admin emails should be sent on delivery failure."""
        sb = MagicMock()
        auth_user = MagicMock()
        auth_user.user.email = "user@example.com"
        sb.auth.admin.get_user_by_id.return_value = auth_user

        prof = _make_profile(delivery_method="email")

        with patch.dict(os.environ, {
            "RESEND_API_KEY": "test-key",
            "ADMIN_ALERT_EMAIL": "admin@example.com",
        }):
            _send_failure_notifications(
                sb,
                record_id="rec-1",
                prof=prof,
                error_message="'str' has no attribute 'stem'",
                edition_date_str="2026-03-22",
                delivery_method="email",
            )

        assert mock_resend.Emails.send.call_count == 2
        # First call = user email
        user_call = mock_resend.Emails.send.call_args_list[0][0][0]
        assert user_call["to"] == ["user@example.com"]
        assert "delivery issue" in user_call["subject"]
        # Second call = admin email
        admin_call = mock_resend.Emails.send.call_args_list[1][0][0]
        assert admin_call["to"] == ["admin@example.com"]
        assert "[Paper Boy]" in admin_call["subject"]

    @patch("scripts.build_for_users.resend")
    def test_skips_user_email_for_local_delivery(self, mock_resend):
        """Local/koreader users see failures on dashboard — no email needed."""
        sb = MagicMock()
        auth_user = MagicMock()
        auth_user.user.email = "user@example.com"
        sb.auth.admin.get_user_by_id.return_value = auth_user

        prof = _make_profile(delivery_method="local")

        with patch.dict(os.environ, {
            "RESEND_API_KEY": "test-key",
            "ADMIN_ALERT_EMAIL": "admin@example.com",
        }):
            _send_failure_notifications(
                sb,
                record_id="rec-1",
                prof=prof,
                error_message="Build failed",
                edition_date_str="2026-03-22",
                delivery_method="local",
            )

        # Only admin email, no user email
        assert mock_resend.Emails.send.call_count == 1
        admin_call = mock_resend.Emails.send.call_args_list[0][0][0]
        assert admin_call["to"] == ["admin@example.com"]

    @patch("scripts.build_for_users.resend")
    def test_skips_user_email_for_koreader_delivery(self, mock_resend):
        """KOReader users see failures on dashboard — no email needed."""
        sb = MagicMock()
        auth_user = MagicMock()
        auth_user.user.email = "user@example.com"
        sb.auth.admin.get_user_by_id.return_value = auth_user

        prof = _make_profile(delivery_method="koreader")

        with patch.dict(os.environ, {
            "RESEND_API_KEY": "test-key",
            "ADMIN_ALERT_EMAIL": "admin@example.com",
        }):
            _send_failure_notifications(
                sb,
                record_id="rec-1",
                prof=prof,
                error_message="Build failed",
                edition_date_str="2026-03-22",
                delivery_method="koreader",
            )

        # Only admin email
        assert mock_resend.Emails.send.call_count == 1

    @patch("scripts.build_for_users.resend")
    def test_no_admin_email_when_env_var_unset(self, mock_resend):
        """Without ADMIN_ALERT_EMAIL, only user email is sent."""
        sb = MagicMock()
        auth_user = MagicMock()
        auth_user.user.email = "user@example.com"
        sb.auth.admin.get_user_by_id.return_value = auth_user

        prof = _make_profile(delivery_method="email")

        env = {"RESEND_API_KEY": "test-key"}
        with patch.dict(os.environ, env, clear=False):
            os.environ.pop("ADMIN_ALERT_EMAIL", None)
            _send_failure_notifications(
                sb,
                record_id="rec-1",
                prof=prof,
                error_message="Some error",
                edition_date_str="2026-03-22",
                delivery_method="email",
            )

        # Only user email
        assert mock_resend.Emails.send.call_count == 1
        user_call = mock_resend.Emails.send.call_args_list[0][0][0]
        assert user_call["to"] == ["user@example.com"]

    @patch("scripts.build_for_users.resend")
    def test_notification_failure_does_not_propagate(self, mock_resend):
        """Notification errors must be swallowed — never disrupt the main flow."""
        mock_resend.Emails.send.side_effect = Exception("Resend API down")

        sb = MagicMock()
        auth_user = MagicMock()
        auth_user.user.email = "user@example.com"
        sb.auth.admin.get_user_by_id.return_value = auth_user

        prof = _make_profile(delivery_method="email")

        with patch.dict(os.environ, {
            "RESEND_API_KEY": "test-key",
            "ADMIN_ALERT_EMAIL": "admin@example.com",
        }):
            # Should not raise
            _send_failure_notifications(
                sb,
                record_id="rec-1",
                prof=prof,
                error_message="Original error",
                edition_date_str="2026-03-22",
                delivery_method="email",
            )

    @patch("scripts.build_for_users.resend")
    def test_auth_lookup_failure_still_sends_admin_email(self, mock_resend):
        """If auth email lookup fails, admin alert should still be sent."""
        sb = MagicMock()
        sb.auth.admin.get_user_by_id.side_effect = Exception("Auth service down")

        prof = _make_profile(delivery_method="email")

        with patch.dict(os.environ, {
            "RESEND_API_KEY": "test-key",
            "ADMIN_ALERT_EMAIL": "admin@example.com",
        }):
            _send_failure_notifications(
                sb,
                record_id="rec-1",
                prof=prof,
                error_message="Some error",
                edition_date_str="2026-03-22",
                delivery_method="email",
            )

        # User email skipped (no account_email), but admin email should still send
        assert mock_resend.Emails.send.call_count == 1
        admin_call = mock_resend.Emails.send.call_args_list[0][0][0]
        assert admin_call["to"] == ["admin@example.com"]

    @patch("scripts.build_for_users.resend")
    def test_no_resend_api_key_skips_everything(self, mock_resend):
        """Without RESEND_API_KEY, no emails are sent at all."""
        sb = MagicMock()
        prof = _make_profile()

        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("RESEND_API_KEY", None)
            os.environ.pop("ADMIN_ALERT_EMAIL", None)
            _send_failure_notifications(
                sb,
                record_id="rec-1",
                prof=prof,
                error_message="Error",
                edition_date_str="2026-03-22",
                delivery_method="email",
            )

        mock_resend.Emails.send.assert_not_called()

    @patch("scripts.build_for_users.resend")
    def test_admin_email_contains_debug_context(self, mock_resend):
        """Admin alert email should contain all debug fields."""
        sb = MagicMock()
        auth_user = MagicMock()
        auth_user.user.email = "user@example.com"
        sb.auth.admin.get_user_by_id.return_value = auth_user

        prof = _make_profile(delivery_method="email")

        with patch.dict(os.environ, {
            "RESEND_API_KEY": "test-key",
            "ADMIN_ALERT_EMAIL": "admin@example.com",
        }):
            _send_failure_notifications(
                sb,
                record_id="rec-123",
                prof=prof,
                error_message="'str' has no attribute 'stem'",
                edition_date_str="2026-03-22",
                delivery_method="email",
            )

        # Admin email is the second call
        admin_call = mock_resend.Emails.send.call_args_list[1][0][0]
        html = admin_call["html"]
        assert "rec-123" in html
        assert "user-1" in html
        assert "email" in html
        assert "2026-03-22" in html
        assert "&#x27;str&#x27; has no attribute &#x27;stem&#x27;" in html


# ─── run_deliver — recency cap (Outcome 1) ──────────────────────────


class TestRunDeliverRecencyCap:
    """Verify run_deliver() never picks up records older than ~36h.

    Stops burst delivery: if the rare on-time deliver cron fires after
    the build cron has been failing for days, only fresh records get sent.
    """

    @patch("scripts.build_for_users._deliver_record")
    @patch("scripts.build_for_users.get_supabase")
    def test_skips_records_older_than_36h(self, mock_get_sb, mock_deliver_record):
        """Three records (2h, 24h, 48h old) — only the first two are eligible."""
        from datetime import datetime, timedelta, timezone as _tz

        now = datetime.now(_tz.utc)
        rec_2h = _make_record(
            id="rec-2h",
            user_id="user-1",
            status="built",
            created_at=(now - timedelta(hours=2)).isoformat(),
            edition_date=now.date().isoformat(),
        )
        rec_24h = _make_record(
            id="rec-24h",
            user_id="user-1",
            status="built",
            created_at=(now - timedelta(hours=24)).isoformat(),
            edition_date=(now - timedelta(days=1)).date().isoformat(),
        )
        rec_48h = _make_record(
            id="rec-48h",
            user_id="user-1",
            status="built",
            created_at=(now - timedelta(hours=48)).isoformat(),
            edition_date=(now - timedelta(days=2)).date().isoformat(),
        )

        # The Supabase Python client filters server-side, so to faithfully
        # exercise the filter we capture the .gte() call AND only return
        # records that satisfy it.
        sb = MagicMock()
        mock_get_sb.return_value = sb

        captured = {}

        def gte_side_effect(column, value):
            captured["column"] = column
            captured["value"] = value
            chain = MagicMock()
            cutoff = datetime.fromisoformat(value)
            filtered = [
                r for r in [rec_2h, rec_24h, rec_48h]
                if datetime.fromisoformat(r["created_at"]) >= cutoff
            ]
            chain.execute.return_value = MagicMock(data=filtered)
            return chain

        # status=built chain → .gte("created_at", cutoff) → .execute()
        built_chain = MagicMock()
        built_chain.select.return_value.eq.return_value.gte.side_effect = (
            gte_side_effect
        )

        # Profile chain — return a UTC user with delivery_time matching now
        prof = _make_profile(
            timezone="UTC",
            delivery_time=now.strftime("%H:%M"),
        )
        profile_chain = MagicMock()
        profile_chain.select.return_value.eq.return_value.single.return_value.execute.return_value = (
            MagicMock(data=prof)
        )

        def table_router(name):
            if name == "delivery_history":
                return built_chain
            if name == "user_profiles":
                return profile_chain
            return MagicMock()

        sb.table.side_effect = table_router

        run_deliver()

        # The cutoff filter must be on created_at and ~36h ago
        assert captured["column"] == "created_at", (
            f"expected gte on 'created_at', got {captured.get('column')!r}"
        )
        cutoff = datetime.fromisoformat(captured["value"])
        age = now - cutoff
        # 36h ± a small fudge factor for execution time
        assert timedelta(hours=35, minutes=55) <= age <= timedelta(hours=36, minutes=5), (
            f"cutoff age was {age}, expected ~36h"
        )

        # Only records 2h and 24h old should be delivered; 48h must be skipped
        delivered_ids = [
            call_args[0][1]["id"]
            for call_args in mock_deliver_record.call_args_list
        ]
        assert "rec-2h" in delivered_ids
        assert "rec-24h" in delivered_ids
        assert "rec-48h" not in delivered_ids
        assert len(delivered_ids) == 2


# ─── _deliver_record — Resend idempotency (Outcome 3) ───────────────


class TestDeliverRecordIdempotency:
    """A record can never produce more than one email to the recipient.

    Defense-in-depth against future retry paths (PR 3 catch-up sweep,
    manual re-runs, etc.). The DB column `resend_message_id` is the
    durable proof-of-send; passing the record UUID as Resend's
    idempotency_key gives 24h server-side dedupe on top.
    """

    @patch("scripts.build_for_users.deliver")
    @patch("scripts.build_for_users.get_token_data")
    def test_skips_send_if_message_id_already_present(
        self, mock_tokens, mock_deliver
    ):
        """When resend_message_id is set, deliver() must not be called."""
        sb = MagicMock()
        sb.storage.from_().download.return_value = b"PK\x03\x04fake"

        rec = _make_record(
            status="built",
            delivery_method="email",
            epub_storage_path="auth-1/Morning-Digest-2026-05-03.epub",
            resend_message_id="msg_already_sent",
        )
        prof = _make_profile(delivery_method="email", recipient_email="x@x.com")

        _deliver_record(sb, rec, prof)

        # Email must NOT be sent again
        mock_deliver.assert_not_called()

        # Status must still flip to delivered (the email was already sent
        # in a previous run; we just need to mark this record done)
        update_call = sb.table("delivery_history").update.call_args
        assert update_call is not None
        update_data = update_call[0][0]
        assert update_data["status"] == "delivered"

    @patch("scripts.build_for_users.deliver")
    @patch("scripts.build_for_users.get_token_data")
    def test_captures_message_id_after_email_send(
        self, mock_tokens, mock_deliver
    ):
        """Successful email delivery must store the Resend message id."""
        mock_tokens.return_value = None
        mock_deliver.return_value = "msg_xyz"

        sb = MagicMock()
        sb.storage.from_().download.return_value = b"PK\x03\x04fake"

        rec = _make_record(
            status="built",
            delivery_method="email",
            epub_storage_path="auth-1/Morning-Digest-2026-05-03.epub",
            resend_message_id=None,
        )
        prof = _make_profile(delivery_method="email", recipient_email="x@x.com")

        _deliver_record(sb, rec, prof)

        # The update payload must include the captured message id
        update_call = sb.table("delivery_history").update.call_args
        update_data = update_call[0][0]
        assert update_data.get("resend_message_id") == "msg_xyz"
        assert update_data["status"] == "delivered"

    @patch("scripts.build_for_users.deliver")
    @patch("scripts.build_for_users.get_token_data")
    def test_passes_record_id_as_idempotency_key(
        self, mock_tokens, mock_deliver
    ):
        """deliver() is called with idempotency_key=record_id."""
        mock_tokens.return_value = None
        mock_deliver.return_value = "msg_abc"

        sb = MagicMock()
        sb.storage.from_().download.return_value = b"PK\x03\x04fake"

        rec = _make_record(
            id="rec-uuid-1",
            status="built",
            delivery_method="email",
            epub_storage_path="auth-1/Morning-Digest-2026-05-03.epub",
            resend_message_id=None,
        )
        prof = _make_profile(delivery_method="email", recipient_email="x@x.com")

        _deliver_record(sb, rec, prof)

        kwargs = mock_deliver.call_args.kwargs
        assert kwargs.get("idempotency_key") == "rec-uuid-1"

    @patch("scripts.build_for_users.deliver")
    @patch("scripts.build_for_users.get_token_data")
    def test_calling_twice_only_sends_once(self, mock_tokens, mock_deliver):
        """End-to-end: two _deliver_record calls on the same record = one send.

        Simulates a crash + retry: first call sends and writes message id;
        second call sees the message id and short-circuits.
        """
        mock_tokens.return_value = None
        mock_deliver.return_value = "msg_first"

        sb = MagicMock()
        sb.storage.from_().download.return_value = b"PK\x03\x04fake"

        rec = _make_record(
            id="rec-uuid-2",
            status="built",
            delivery_method="email",
            epub_storage_path="auth-1/Morning-Digest-2026-05-03.epub",
            resend_message_id=None,
        )
        prof = _make_profile(delivery_method="email", recipient_email="x@x.com")

        # First call — sends
        _deliver_record(sb, rec, prof)
        assert mock_deliver.call_count == 1

        # Mutate the record to reflect the first call's writeback
        rec_after = dict(rec)
        rec_after["resend_message_id"] = "msg_first"
        rec_after["status"] = "delivered"

        # Second call — short-circuits
        _deliver_record(sb, rec_after, prof)
        assert mock_deliver.call_count == 1, (
            "deliver() was called twice — idempotency guard failed"
        )


# ─── _safe_update_delivery_history — schema-drift safety (2026-05-04) ──


class TestSafeUpdateDeliveryHistory:
    """A successful Resend send must never produce a phantom failure email.

    The 2026-05-04 incident: PR #43's `resend_message_id` migration was
    never applied to prod. After deliver() sent the email, the post-send
    UPDATE threw PGRST204 ("column not found in schema cache"), the broad
    except in _deliver_record caught it, flipped the row to status=failed
    and emailed 5 users telling them their paper failed — minutes after
    they'd already received it.

    Two invariants the helper must enforce:
      1. PGRST204 on a key listed in `on_drift_remove` retries without it
         and still succeeds. The user-visible state is `delivered`.
      2. Other DB errors do NOT raise — the email is already out the
         door, so the caller must never see an exception that would
         trigger a user-facing failure notification.
    """

    def setup_method(self):
        from scripts.build_for_users import _safe_update_delivery_history
        self.fn = _safe_update_delivery_history

    def test_happy_path_returns_true(self):
        sb = MagicMock()
        sb.table().update().eq().execute.return_value = MagicMock()

        ok = self.fn(sb, "rec-1", {"status": "delivered"})

        assert ok is True

    def test_pgrst204_retries_without_drifted_key(self):
        """First call raises PGRST204; second call (without the listed key)
        succeeds. Final write must NOT contain `resend_message_id`."""
        sb = MagicMock()
        executed = []

        def update_side_effect(payload):
            update_obj = MagicMock()

            def execute():
                executed.append(dict(payload))
                if "resend_message_id" in payload:
                    raise Exception(
                        "{'message': \"Could not find the 'resend_message_id' "
                        "column of 'delivery_history' in the schema cache\", "
                        "'code': 'PGRST204', 'hint': None, 'details': None}"
                    )
                return MagicMock()

            update_obj.eq().execute.side_effect = execute
            return update_obj

        sb.table().update.side_effect = update_side_effect

        ok = self.fn(
            sb, "rec-1",
            {"status": "delivered", "delivery_message": "x", "resend_message_id": "msg_1"},
            on_drift_remove=("resend_message_id",),
        )

        assert ok is True, "fallback retry should have succeeded"
        # First attempt with the drifted key, then retry without
        assert any("resend_message_id" in p for p in executed), "first call must include the drifted key"
        assert any("resend_message_id" not in p for p in executed), "retry must drop the drifted key"
        # The retry's payload must still mark the record delivered
        retry_payload = next(p for p in executed if "resend_message_id" not in p)
        assert retry_payload["status"] == "delivered"

    def test_non_drift_error_does_not_raise(self):
        """Non-drift DB errors are logged + swallowed. Caller never sees an
        exception, so the broad upstream except can't flip the row to failed."""
        sb = MagicMock()
        sb.table().update().eq().execute.side_effect = Exception("connection reset")

        # Must NOT raise — that's the whole point of this helper.
        ok = self.fn(sb, "rec-1", {"status": "delivered"})

        assert ok is False

    def test_drift_retry_failure_does_not_raise(self):
        """If both the original and the retry fail, caller still doesn't see
        an exception."""
        sb = MagicMock()
        sb.table().update().eq().execute.side_effect = Exception(
            "PGRST204: schema cache: column missing"
        )

        ok = self.fn(
            sb, "rec-1",
            {"status": "delivered", "resend_message_id": "msg_1"},
            on_drift_remove=("resend_message_id",),
        )

        assert ok is False

    def test_drift_without_on_drift_remove_does_not_raise(self):
        """If `on_drift_remove` is empty, a PGRST204 is just logged + swallowed
        (no retry). The caller must still not see an exception."""
        sb = MagicMock()
        sb.table().update().eq().execute.side_effect = Exception(
            "PGRST204: schema cache: column missing"
        )

        ok = self.fn(sb, "rec-1", {"status": "delivered"})  # no drift_remove

        assert ok is False


class TestDeliverRecordPhantomFailureRegression:
    """Regression tests for the 2026-05-04 phantom-failure incident.

    Once deliver() returns successfully, NOTHING that happens after may
    trigger a user-facing failure-notification email — the user already
    has their paper. Any post-send error gets logged and (when admin
    alerts are wired) admin-alerted, but the record stays `delivered` so
    the dashboard reflects reality.
    """

    @patch("scripts.build_for_users._send_failure_notifications")
    @patch("scripts.build_for_users.deliver")
    @patch("scripts.build_for_users.get_token_data")
    def test_pgrst204_after_send_does_not_notify_user(
        self, mock_tokens, mock_deliver, mock_failure_notify
    ):
        """The smoking gun: simulate PGRST204 on the post-send UPDATE.

        Expected behavior: record ends up `delivered` (via fallback retry
        without resend_message_id), and _send_failure_notifications is
        NEVER called. This is the exact scenario from 2026-05-04."""
        mock_tokens.return_value = None
        mock_deliver.return_value = "msg_resend_id"

        sb = MagicMock()
        sb.storage.from_().download.return_value = b"PK\x03\x04fake"

        # Make ONLY the update including resend_message_id raise PGRST204.
        # Other update calls (without that key) succeed.
        executed_payloads = []

        def update_side_effect(payload):
            update_obj = MagicMock()

            def execute():
                executed_payloads.append(dict(payload))
                if "resend_message_id" in payload:
                    raise Exception(
                        "{'code': 'PGRST204', 'message': \"Could not find the "
                        "'resend_message_id' column of 'delivery_history' in "
                        "the schema cache\"}"
                    )
                return MagicMock()

            update_obj.eq().execute.side_effect = execute
            return update_obj

        sb.table().update.side_effect = update_side_effect

        rec = _make_record(
            status="built",
            delivery_method="email",
            epub_storage_path="auth-1/Morning-Digest-2026-05-04.epub",
            resend_message_id=None,
        )
        prof = _make_profile(delivery_method="email", recipient_email="x@x.com")

        # MUST NOT raise — bookkeeping failure must not propagate.
        _deliver_record(sb, rec, prof)

        # Email was sent exactly once
        mock_deliver.assert_called_once()
        # No phantom failure email sent to the user
        mock_failure_notify.assert_not_called(), (
            "post-send PGRST204 must NOT trigger user-facing failure notification — "
            "this is exactly the 2026-05-04 incident"
        )
        # And the record should have ended up delivered (via the drift-retry path)
        assert any(
            p.get("status") == "delivered" and "resend_message_id" not in p
            for p in executed_payloads
        ), f"expected a fallback `status=delivered` write without resend_message_id; saw {executed_payloads}"

    @patch("scripts.build_for_users._send_failure_notifications")
    @patch("scripts.build_for_users.deliver")
    @patch("scripts.build_for_users.get_token_data")
    def test_token_writeback_failure_does_not_notify_user(
        self, mock_tokens, mock_deliver, mock_failure_notify
    ):
        """Token writeback is post-send bookkeeping — its failure also must
        never produce a user-facing failure notification."""
        mock_tokens.return_value = {"token": "new-token", "refresh_token": "r"}
        mock_deliver.return_value = "msg_xyz"

        sb = MagicMock()
        sb.storage.from_().download.return_value = b"PK\x03\x04fake"

        # user_profiles UPDATE (token writeback) raises; delivery_history
        # UPDATE succeeds. Use the table name to discriminate.
        original_table = sb.table

        def table_side_effect(name):
            t = original_table(name)
            if name == "user_profiles":
                t.update().eq().execute.side_effect = Exception("connection reset")
            return t

        sb.table = MagicMock(side_effect=table_side_effect)

        # google_tokens needs a different access token so writeback runs
        rec = _make_record(
            status="built",
            delivery_method="email",
            epub_storage_path="auth-1/Morning-Digest-2026-05-04.epub",
            resend_message_id=None,
        )
        prof = _make_profile(
            delivery_method="email",
            recipient_email="x@x.com",
            google_tokens={"token": "old-token"},
        )

        _deliver_record(sb, rec, prof)

        mock_deliver.assert_called_once()
        mock_failure_notify.assert_not_called(), (
            "token writeback failure (post-send) must not trigger user-facing failure"
        )

    @patch("scripts.build_for_users._send_failure_notifications")
    @patch("scripts.build_for_users.deliver")
    @patch("scripts.build_for_users.get_token_data")
    def test_real_send_failure_still_notifies_user(
        self, mock_tokens, mock_deliver, mock_failure_notify
    ):
        """Negative control: if deliver() itself raises, the user-facing
        failure notification SHOULD still fire. We're not gagging real
        failures — only the post-send phantom variety."""
        mock_tokens.return_value = None
        mock_deliver.side_effect = Exception("Resend API 500")

        sb = MagicMock()
        sb.storage.from_().download.return_value = b"PK\x03\x04fake"

        rec = _make_record(
            status="built",
            delivery_method="email",
            epub_storage_path="auth-1/Morning-Digest-2026-05-04.epub",
            resend_message_id=None,
        )
        prof = _make_profile(delivery_method="email", recipient_email="x@x.com")

        _deliver_record(sb, rec, prof)

        mock_failure_notify.assert_called_once()
        kwargs = mock_failure_notify.call_args.kwargs
        assert "Delivery failed" in kwargs["error_message"]

    @patch("scripts.build_for_users._send_failure_notifications")
    @patch("scripts.build_for_users.deliver")
    @patch("scripts.build_for_users.get_token_data")
    def test_pre_send_setup_failure_still_notifies_user(
        self, mock_tokens, mock_deliver, mock_failure_notify
    ):
        """Negative control: a pre-send failure (e.g. storage download
        error) is a real delivery failure and SHOULD fire the user
        notification — the email never went out."""
        mock_tokens.return_value = None

        sb = MagicMock()
        sb.storage.from_().download.side_effect = Exception("Storage 404")

        rec = _make_record(
            status="built",
            delivery_method="email",
            epub_storage_path="auth-1/missing.epub",
            resend_message_id=None,
        )
        prof = _make_profile(delivery_method="email", recipient_email="x@x.com")

        _deliver_record(sb, rec, prof)

        # deliver() never called because download blew up first
        mock_deliver.assert_not_called()
        # User SHOULD be notified — the email never went out
        mock_failure_notify.assert_called_once()


# ─── _build_for_user — empty edition path (Outcome 4) ───────────────


class TestBuildForUserEmptyEdition:
    """Empty edition has its own user-facing path.

    When the user's feeds yielded zero articles we send an explanatory
    "your sources were quiet today" email — NOT the generic failure email.
    Different failure mode, different UX.
    """

    @patch("scripts.build_for_users.resend")
    @patch("scripts.build_for_users._send_failure_notifications")
    @patch("scripts.build_for_users.build_newspaper")
    def test_empty_edition_sets_status_empty(
        self, mock_build, mock_failure, mock_resend, tmp_path, monkeypatch
    ):
        """All feeds quiet → status='empty' (not 'failed')."""
        from paper_boy.main import EmptyEditionError

        mock_build.side_effect = EmptyEditionError(feed_names=["Feed 1", "Feed 2"])
        monkeypatch.setenv("RESEND_API_KEY", "re_test")

        sb = MagicMock()
        prof = _make_profile(delivery_method="email", recipient_email="x@x.com")
        # auth admin lookup for account email
        sb.auth.admin.get_user_by_id.return_value = MagicMock(
            user=MagicMock(email="x@x.com")
        )

        feeds = _make_feed_list()

        _build_for_user(
            sb, prof, feeds, "rec-1", date(2026, 5, 3),
            record_delivery_method="email",
        )

        update_call = sb.table("delivery_history").update.call_args
        update_data = update_call[0][0]
        assert update_data["status"] == "empty"
        # Should NOT be marked failed
        assert update_data["status"] != "failed"

        # Generic failure path must NOT have run
        mock_failure.assert_not_called()

    @patch("scripts.build_for_users.resend")
    @patch("scripts.build_for_users._send_failure_notifications")
    @patch("scripts.build_for_users.build_newspaper")
    def test_empty_edition_sends_explanatory_email(
        self, mock_build, mock_failure, mock_resend, tmp_path, monkeypatch
    ):
        """The empty-edition email — not the failure email — is sent to the user."""
        from paper_boy.main import EmptyEditionError

        mock_build.side_effect = EmptyEditionError(
            feed_names=["The Verge", "Hacker News"]
        )
        monkeypatch.setenv("RESEND_API_KEY", "re_test")

        sb = MagicMock()
        prof = _make_profile(delivery_method="email", recipient_email="user@x.com")
        sb.auth.admin.get_user_by_id.return_value = MagicMock(
            user=MagicMock(email="user@x.com")
        )

        feeds = _make_feed_list()

        _build_for_user(
            sb, prof, feeds, "rec-1", date(2026, 5, 3),
            record_delivery_method="email",
        )

        # Resend was called exactly once with the empty-edition copy
        mock_resend.Emails.send.assert_called_once()
        params = mock_resend.Emails.send.call_args[0][0]
        html = params["html"]
        assert "quiet" in html.lower()
        assert "The Verge" in html
        assert "Hacker News" in html
        # Must NOT contain failure-email phrasing
        assert "we weren't able to deliver" not in html.lower()

    @patch("scripts.build_for_users.resend")
    @patch("scripts.build_for_users._send_failure_notifications")
    @patch("scripts.build_for_users.build_newspaper")
    def test_empty_edition_no_admin_alert(
        self, mock_build, mock_failure, mock_resend, tmp_path, monkeypatch
    ):
        """Empty editions are user-side, not system bugs — no admin spam."""
        from paper_boy.main import EmptyEditionError

        mock_build.side_effect = EmptyEditionError(feed_names=["Feed 1"])
        monkeypatch.setenv("RESEND_API_KEY", "re_test")
        monkeypatch.setenv("ADMIN_ALERT_EMAIL", "admin@x.com")

        sb = MagicMock()
        prof = _make_profile(delivery_method="email", recipient_email="x@x.com")
        sb.auth.admin.get_user_by_id.return_value = MagicMock(
            user=MagicMock(email="x@x.com")
        )

        feeds = _make_feed_list()

        _build_for_user(
            sb, prof, feeds, "rec-1", date(2026, 5, 3),
            record_delivery_method="email",
        )

        # Only the user email — never the admin alert template
        for call_args in mock_resend.Emails.send.call_args_list:
            params = call_args[0][0]
            assert "admin@x.com" not in params.get("to", []), (
                "Admin alert must not fire for empty editions"
            )

    @patch("scripts.build_for_users.resend")
    @patch("scripts.build_for_users.build_newspaper")
    def test_empty_edition_local_user_skips_email(
        self, mock_build, mock_resend, tmp_path, monkeypatch
    ):
        """Local/koreader users see empty state on the dashboard — no email."""
        from paper_boy.main import EmptyEditionError

        mock_build.side_effect = EmptyEditionError(feed_names=["Feed 1"])
        monkeypatch.setenv("RESEND_API_KEY", "re_test")

        sb = MagicMock()
        prof = _make_profile(delivery_method="local")

        feeds = _make_feed_list()

        _build_for_user(
            sb, prof, feeds, "rec-1", date(2026, 5, 3),
            record_delivery_method="local",
        )

        # Status still flips to empty
        update_call = sb.table("delivery_history").update.call_args
        update_data = update_call[0][0]
        assert update_data["status"] == "empty"

        # No email goes out
        mock_resend.Emails.send.assert_not_called()

    def test_skip_already_built_check_uses_neq_failed(self):
        """Sanity: an "empty" record blocks rebuild today (same as built/delivered).

        The partial unique index on (user_id, edition_date) WHERE status != 'failed'
        also includes 'empty' — so a quiet-feed morning won't trigger a rebuild
        loop. Verify by source inspection rather than a runtime mock.
        """
        import inspect
        import scripts.build_for_users as mod

        source = inspect.getsource(mod.run_build_all)
        # The dedup check must use .neq("status", "failed") so "empty" counts
        # as terminal-for-today (no rebuild).
        assert '.neq("status", "failed")' in source, (
            "run_build_all skip-check must include 'empty' in the rebuild guard"
        )


# ─── Web edition build & delivery ────────────────────────────────────


class TestWebEditionBuildAndDelivery:
    """Verify delivery_method='web' across scheduled build, delivery, and on-demand."""

    def _make_web_bundle(self):
        from paper_boy.web_edition import WebEditionBundle

        return WebEditionBundle(
            content_json={
                "version": 1,
                "title": "Morning Digest",
                "editionDate": "2026-05-10",
                "articleCount": 2,
                "sourceCount": 1,
                "totalReadMinutes": 8,
                "categories": [],
            },
            images=[
                ("img_000.jpg", b"\xff\xd8\xffimage0"),
                ("img_001.jpg", b"\xff\xd8\xffimage1"),
            ],
            article_urls=[
                "https://example.com/article-1",
                "https://example.com/article-2",
            ],
            estimated_read_min=8,
        )

    @patch("scripts.build_for_users.build_newspaper")
    def test_web_build_skips_epub_uploads_web_bundle_and_stores_article_urls(
        self, mock_build
    ):
        """Scheduled web build disables EPUB, uploads web images, upserts web_editions."""
        bundle = self._make_web_bundle()
        mock_section = MagicMock()
        mock_section.name = "News"
        art1 = MagicMock(title="Headline One", url="https://example.com/article-1")
        art2 = MagicMock(title="Headline Two", url="https://example.com/article-2")
        mock_section.articles = [art1, art2]

        mock_result = MagicMock()
        mock_result.epub_path = None
        mock_result.total_articles = 2
        mock_result.sections = [mock_section]
        mock_result.article_urls = list(bundle.article_urls)
        mock_result.web_edition = bundle
        mock_result.feed_observations = []
        mock_build.return_value = mock_result

        sb = MagicMock()
        # Recent article_urls query returns empty
        sb.table.return_value.select.return_value.eq.return_value.in_.return_value.gte.return_value.execute.return_value = MagicMock(data=[])

        prof = _make_profile(delivery_method="web", recipient_email="reader@example.com")
        feeds = _make_feed_list()

        _build_for_user(
            sb, prof, feeds, "rec-web-1", date(2026, 5, 10),
            record_delivery_method="web",
        )

        # build_newspaper called with build_epub_file=False, build_web_bundle=True
        kwargs = mock_build.call_args.kwargs
        assert kwargs["build_epub_file"] is False
        assert kwargs["build_web_bundle"] is True

        # Storage: uploaded to 'web-editions' bucket, NOT 'epubs'
        bucket_names = [c[0][0] for c in sb.storage.from_.call_args_list]
        assert "web-editions" in bucket_names
        assert "epubs" not in bucket_names

        upload_calls = sb.storage.from_("web-editions").upload.call_args_list
        assert len(upload_calls) == 2
        assert upload_calls[0][0][0] == "auth-1/rec-web-1/img_000.jpg"
        assert upload_calls[0][0][1] == b"\xff\xd8\xffimage0"
        assert upload_calls[0][0][2]["content-type"] == "image/jpeg"
        assert upload_calls[1][0][0] == "auth-1/rec-web-1/img_001.jpg"

        # Upserted into web_editions with 64-hex token and expires_at
        upsert_call = sb.table("web_editions").upsert.call_args
        assert upsert_call is not None
        we_row = upsert_call[0][0]
        assert we_row["delivery_id"] == "rec-web-1"
        assert we_row["user_id"] == "user-1"
        assert len(we_row["token"]) == 64
        assert we_row["storage_prefix"] == "auth-1/rec-web-1"
        assert we_row["image_paths"] == [
            "auth-1/rec-web-1/img_000.jpg",
            "auth-1/rec-web-1/img_001.jpg",
        ]
        assert we_row["content_json"] == bundle.content_json
        assert "expires_at" in we_row

        # delivery_history updated with status="built", epub_storage_path=None, article_urls
        dh_update = sb.table("delivery_history").update.call_args[0][0]
        assert dh_update["status"] == "built"
        assert dh_update["epub_storage_path"] is None
        assert dh_update["article_count"] == 2
        assert dh_update["article_urls"] == [
            "https://example.com/article-1",
            "https://example.com/article-2",
        ]

    @patch("scripts.build_for_users.deliver_resend_web_link")
    @patch("scripts.build_for_users.deliver")
    def test_web_deliver_record_skips_epub_and_resolves_fallback_account_email(
        self, mock_deliver, mock_web_deliver, monkeypatch
    ):
        """Web delivery does NOT require/download EPUB and falls back to auth email."""
        monkeypatch.setenv("WEB_APP_URL", "https://www.paper-boy-news.com")
        mock_web_deliver.return_value = "msg_web_123"

        sb = MagicMock()
        # web_editions lookup returns token + content_json
        web_table = MagicMock()
        web_table.select.return_value.eq.return_value.limit.return_value.execute.return_value = MagicMock(
            data=[{
                "token": "tok_secret_abc",
                "content_json": {"totalReadMinutes": 11},
            }]
        )
        dh_table = MagicMock()

        def table_router(name):
            if name == "web_editions":
                return web_table
            if name == "delivery_history":
                return dh_table
            return MagicMock()

        sb.table.side_effect = table_router
        sb.auth.admin.get_user_by_id.return_value = MagicMock(
            user=MagicMock(email="account@example.com")
        )

        rec = _make_record(
            id="rec-web-2",
            status="built",
            delivery_method="web",
            epub_storage_path=None,
            edition_date="2026-05-10",
            article_count=6,
            source_count=3,
            sections=[{"name": "World", "headlines": ["H1"]}],
        )
        # recipient_email is empty — must fall back to auth account email
        prof = _make_profile(delivery_method="web", recipient_email="")

        _deliver_record(sb, rec, prof)

        # No EPUB download and no legacy deliver() call
        sb.storage.from_.assert_not_called()
        mock_deliver.assert_not_called()

        # deliver_resend_web_link called with correct URL, config, and metadata
        mock_web_deliver.assert_called_once()
        args, kwargs = mock_web_deliver.call_args
        assert args[0] == "https://www.paper-boy-news.com/read/tok_secret_abc"
        assert args[1].delivery.method == "web"
        assert args[1].delivery.email.recipient == "account@example.com"
        assert kwargs["article_count"] == 6
        assert kwargs["source_count"] == 3
        assert kwargs["estimated_read_min"] == 11
        assert kwargs["sections"] == [{"name": "World", "headlines": ["H1"]}]
        assert kwargs["idempotency_key"] == "rec-web-2"

        # delivery_history marked delivered with web message + resend_message_id
        dh_payload = dh_table.update.call_args[0][0]
        assert dh_payload["status"] == "delivered"
        assert dh_payload["delivery_message"] == "Emailed web edition link to account@example.com"
        assert dh_payload["resend_message_id"] == "msg_web_123"

    @patch("scripts.build_for_users._send_failure_notifications")
    @patch("scripts.build_for_users.deliver_resend_web_link")
    def test_web_deliver_missing_web_edition_marks_failed(
        self, mock_web_deliver, mock_notify
    ):
        """Missing web_editions row marks delivery failed and notifies user."""
        sb = MagicMock()
        web_table = MagicMock()
        web_table.select.return_value.eq.return_value.limit.return_value.execute.return_value = MagicMock(
            data=[]
        )
        dh_table = MagicMock()

        sb.table.side_effect = lambda name: web_table if name == "web_editions" else dh_table

        rec = _make_record(id="rec-web-missing", status="built", delivery_method="web", epub_storage_path=None)
        prof = _make_profile(delivery_method="web", recipient_email="reader@example.com")

        _deliver_record(sb, rec, prof)

        mock_web_deliver.assert_not_called()
        dh_payload = dh_table.update.call_args[0][0]
        assert dh_payload["status"] == "failed"
        assert "web edition" in dh_payload["error_message"].lower()
        mock_notify.assert_called_once()

    @patch("scripts.build_for_users.deliver_resend_web_link")
    @patch("scripts.build_for_users.build_newspaper")
    @patch("scripts.build_for_users.get_supabase")
    def test_on_demand_web_build_and_deliver(
        self, mock_get_sb, mock_build, mock_web_deliver, monkeypatch
    ):
        """On-demand web build creates web_editions and immediately emails link."""
        monkeypatch.setenv("WEB_APP_URL", "https://www.paper-boy-news.com")
        mock_web_deliver.return_value = "msg_ondemand_web"

        bundle = self._make_web_bundle()
        mock_result = MagicMock()
        mock_result.epub_path = None
        mock_result.total_articles = 2
        mock_result.sections = []
        mock_result.article_urls = list(bundle.article_urls)
        mock_result.web_edition = bundle
        mock_result.feed_observations = []
        mock_build.return_value = mock_result

        sb = MagicMock()
        mock_get_sb.return_value = sb
        rec = _make_record(id="rec-web-od", delivery_method="web")
        prof = _make_profile(delivery_method="web", recipient_email="od@example.com")
        update_chain = _setup_sb_for_on_demand(sb, rec, prof)

        build_and_deliver_for_record("rec-web-od")

        mock_web_deliver.assert_called_once()
        read_url = mock_web_deliver.call_args[0][0]
        assert read_url.startswith("https://www.paper-boy-news.com/read/")

        update_payload = update_chain.update.call_args[0][0]
        assert update_payload["status"] == "delivered"
        assert update_payload["epub_storage_path"] is None
        assert update_payload["delivery_message"] == "Emailed web edition link to od@example.com"
        assert update_payload["resend_message_id"] == "msg_ondemand_web"
        assert update_payload["article_urls"] == bundle.article_urls

    @patch("scripts.build_for_users._deliver_record")
    @patch("scripts.build_for_users.get_supabase")
    def test_on_demand_already_built_web_record_skips_to_delivery(
        self, mock_get_sb, mock_deliver_record
    ):
        """Already-built web record (epub_storage_path=None) skips straight to delivery."""
        sb = MagicMock()
        mock_get_sb.return_value = sb
        rec = _make_record(status="built", delivery_method="web", epub_storage_path=None)
        prof = _make_profile(delivery_method="web")
        _setup_sb_for_on_demand(sb, rec, prof)

        build_and_deliver_for_record("record-1")
        mock_deliver_record.assert_called_once_with(sb, rec, prof)

    @patch("scripts.build_for_users.build_newspaper")
    def test_koreader_build_sets_wireless_sync_message(self, mock_build, tmp_path):
        """KOReader builds must set 'Available via wireless sync', not 'Available for download'."""
        mock_result = MagicMock()
        mock_result.epub_path = str(_make_epub(tmp_path))
        mock_result.total_articles = 4
        mock_result.sections = []
        mock_result.article_urls = []
        mock_result.feed_observations = []
        mock_build.return_value = mock_result

        sb = MagicMock()
        sb.table.return_value.select.return_value.eq.return_value.in_.return_value.gte.return_value.execute.return_value = MagicMock(data=[])
        prof = _make_profile(delivery_method="koreader")

        _build_for_user(
            sb, prof, _make_feed_list(), "rec-ko", date(2026, 5, 10),
            record_delivery_method="koreader",
        )

        dh_update = sb.table("delivery_history").update.call_args[0][0]
        assert dh_update["status"] == "delivered"
        assert dh_update["delivery_message"] == "Available via wireless sync"

    def test_generate_delivery_message_web_and_koreader(self):
        """_generate_delivery_message returns accurate copy for web and koreader."""
        from paper_boy.config import Config, DeliveryConfig, EmailConfig, NewspaperConfig

        web_cfg = Config(
            newspaper=NewspaperConfig(title="Test"),
            feeds=[],
            delivery=DeliveryConfig(
                method="web",
                email=EmailConfig(recipient="reader@example.com"),
            ),
        )
        assert _generate_delivery_message(web_cfg) == "Emailed web edition link to reader@example.com"

        ko_cfg = Config(
            newspaper=NewspaperConfig(title="Test"),
            feeds=[],
            delivery=DeliveryConfig(method="koreader"),
        )
        assert _generate_delivery_message(ko_cfg) == "Available via wireless sync"


# ─── cleanup_expired_editions ────────────────────────────────────────


class TestCleanupExpiredEditions:
    """Verify automatic storage cleanup for expired web editions and old EPUBs."""

    def test_purges_expired_web_editions_deletes_old_tombstones_and_prunes_epubs(self):
        from scripts.build_for_users import cleanup_expired_editions

        sb = MagicMock()

        # Step A: 2 expired web editions with 120 images total (tests chunking of 100!)
        imgs_a = [f"auth-1/rec-a/img_{i:03d}.jpg" for i in range(60)]
        imgs_b = [f"auth-2/rec-b/img_{i:03d}.jpg" for i in range(60)]
        expired_web_rows = [
            {"id": "we-1", "image_paths": imgs_a},
            {"id": "we-2", "image_paths": imgs_b},
        ]

        # Step C: 2 old EPUBs (> 14 days)
        old_epub_rows = [
            {"id": "dh-1", "epub_storage_path": "auth-1/Old-1.epub"},
            {"id": "dh-2", "epub_storage_path": "auth-2/Old-2.epub"},
        ]

        we_table = MagicMock()
        we_table.select.return_value.is_.return_value.lt.return_value.limit.return_value.execute.return_value = MagicMock(
            data=expired_web_rows
        )
        we_table.delete.return_value.lt.return_value.execute.return_value = MagicMock(
            data=[{"id": "we-ancient-1"}]
        )

        dh_table = MagicMock()
        dh_table.select.return_value.not_.is_.return_value.lt.return_value.limit.return_value.execute.return_value = MagicMock(
            data=old_epub_rows
        )

        def table_router(name):
            if name == "web_editions":
                return we_table
            if name == "delivery_history":
                return dh_table
            return MagicMock()

        sb.table.side_effect = table_router

        web_bucket = MagicMock()
        epub_bucket = MagicMock()
        sb.storage.from_.side_effect = lambda b: web_bucket if b == "web-editions" else epub_bucket

        stats = cleanup_expired_editions(sb)

        assert stats["web_editions_purged"] == 2
        assert stats["web_images_removed"] == 120
        assert stats["web_editions_deleted"] == 1
        assert stats["epubs_removed"] == 2

        # Step A: web-editions storage removed in chunks of 100 (100 + 20)
        remove_calls = web_bucket.remove.call_args_list
        assert len(remove_calls) == 2
        assert len(remove_calls[0][0][0]) == 100
        assert len(remove_calls[1][0][0]) == 20

        # Step A: web_editions rows nulled out + purged_at stamped
        we_update = we_table.update.call_args[0][0]
        assert we_update["content_json"] is None
        assert we_update["image_paths"] == []
        assert we_update["purged_at"] is not None
        we_table.update.return_value.in_.assert_called_once_with("id", ["we-1", "we-2"])

        # Step B: hard-delete invoked with purged_at < cutoff
        we_table.delete.return_value.lt.assert_called_once()
        assert we_table.delete.return_value.lt.call_args[0][0] == "purged_at"

        # Step C: old EPUBs removed from 'epubs' bucket and path nulled on delivery_history
        epub_bucket.remove.assert_called_once_with([
            "auth-1/Old-1.epub",
            "auth-2/Old-2.epub",
        ])
        dh_update = dh_table.update.call_args[0][0]
        assert dh_update == {"epub_storage_path": None}
        dh_table.update.return_value.in_.assert_called_once_with("id", ["dh-1", "dh-2"])

    @patch("scripts.build_for_users.cleanup_expired_editions")
    @patch("scripts.build_for_users.get_supabase")
    def test_build_mode_cleanup_invokes_cleanup(self, mock_get_sb, mock_cleanup, monkeypatch):
        """BUILD_MODE=cleanup invokes cleanup_expired_editions directly."""
        from scripts.build_for_users import main

        monkeypatch.delenv("BUILD_RECORD_ID", raising=False)
        monkeypatch.setenv("BUILD_MODE", "cleanup")
        sb = MagicMock()
        mock_get_sb.return_value = sb

        main()

        mock_cleanup.assert_called_once_with(sb)


# ─── Self-healing delivery window ────────────────────────────────────


class TestSelfHealingDeliveryWindow:
    """Verify run_deliver() catches up after delayed cron runs (no missed editions)."""

    def test_is_due_for_delivery_window_cases(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from scripts.build_for_users import _is_due_for_delivery

        utc = ZoneInfo("UTC")

        # Too early: 05:30 for 06:00 target on same edition_date
        assert _is_due_for_delivery(datetime(2026, 5, 10, 5, 30, tzinfo=utc), "2026-05-10", "06:00") is False

        # Exactly 15 min early: 05:45 for 06:00 target -> due
        assert _is_due_for_delivery(datetime(2026, 5, 10, 5, 45, tzinfo=utc), "2026-05-10", "06:00") is True

        # Delayed cron: 06:45 (45 min late!) for 06:00 target -> self-heals!
        assert _is_due_for_delivery(datetime(2026, 5, 10, 6, 45, tzinfo=utc), "2026-05-10", "06:00") is True

        # Severely delayed cron: 14:00 same day -> still self-heals!
        assert _is_due_for_delivery(datetime(2026, 5, 10, 14, 0, tzinfo=utc), "2026-05-10", "06:00") is True

        # Late-night catch-up: 00:10 next day for 23:30 edition -> self-heals!
        assert _is_due_for_delivery(datetime(2026, 5, 11, 0, 10, tzinfo=utc), "2026-05-10", "23:30") is True

        # Midnight boundary: 23:55 for 00:05 next-day edition (10 min early) -> due
        assert _is_due_for_delivery(datetime(2026, 5, 10, 23, 55, tzinfo=utc), "2026-05-11", "00:05") is True

        # Future edition date: 23:55 for 06:00 tomorrow -> NOT due
        assert _is_due_for_delivery(datetime(2026, 5, 10, 23, 55, tzinfo=utc), "2026-05-11", "06:00") is False

    @patch("scripts.build_for_users._deliver_record")
    @patch("scripts.build_for_users.get_supabase")
    def test_run_deliver_delivers_delayed_built_record(self, mock_get_sb, mock_deliver_record):
        """A built record whose target time passed 90 min ago is still delivered."""
        from datetime import datetime, timedelta, timezone as _tz

        now = datetime.now(_tz.utc)
        target_90m_ago = now - timedelta(minutes=90)
        rec = _make_record(
            id="rec-late",
            status="built",
            created_at=(now - timedelta(hours=3)).isoformat(),
            edition_date=target_90m_ago.date().isoformat(),
        )
        prof = _make_profile(
            timezone="UTC",
            delivery_time=target_90m_ago.strftime("%H:%M"),
        )

        sb = MagicMock()
        mock_get_sb.return_value = sb

        built_chain = MagicMock()
        built_chain.select.return_value.eq.return_value.gte.return_value.execute.return_value = MagicMock(
            data=[rec]
        )
        prof_chain = MagicMock()
        prof_chain.select.return_value.eq.return_value.single.return_value.execute.return_value = MagicMock(
            data=prof
        )

        sb.table.side_effect = lambda name: built_chain if name == "delivery_history" else prof_chain

        run_deliver()

        mock_deliver_record.assert_called_once_with(sb, rec, prof)


# ─── Cross-day deduplication & schema-drift fallback ─────────────────


class TestCrossDayDeduplication:
    """Verify _fetch_recent_article_urls() and exclude_urls plumbing."""

    def test_fetch_recent_article_urls_collects_unique_urls(self):
        from scripts.build_for_users import _fetch_recent_article_urls

        sb = MagicMock()
        sb.table.return_value.select.return_value.eq.return_value.in_.return_value.gte.return_value.execute.return_value = MagicMock(
            data=[
                {"article_urls": ["https://a.com/1", "https://a.com/2"]},
                {"article_urls": ["https://a.com/2", "https://b.com/3"]},
                {"article_urls": None},
            ]
        )

        urls = _fetch_recent_article_urls(sb, "user-1", days=14)
        assert urls == {"https://a.com/1", "https://a.com/2", "https://b.com/3"}

    def test_fetch_recent_article_urls_handles_pgrst204_gracefully(self):
        """Missing article_urls column returns empty set instead of crashing."""
        from scripts.build_for_users import _fetch_recent_article_urls

        sb = MagicMock()
        sb.table.return_value.select.return_value.eq.return_value.in_.return_value.gte.return_value.execute.side_effect = Exception(
            "PGRST204: Could not find the 'article_urls' column in the schema cache"
        )

        assert _fetch_recent_article_urls(sb, "user-1", days=14) == set()

    @patch("scripts.build_for_users.build_newspaper")
    def test_build_for_user_passes_exclude_urls_to_build_newspaper(self, mock_build, tmp_path):
        mock_result = MagicMock()
        mock_result.epub_path = str(_make_epub(tmp_path))
        mock_result.total_articles = 3
        mock_result.sections = []
        mock_result.article_urls = ["https://example.com/new-1"]
        mock_result.feed_observations = []
        mock_build.return_value = mock_result

        sb = MagicMock()
        sb.table.return_value.select.return_value.eq.return_value.in_.return_value.gte.return_value.execute.return_value = MagicMock(
            data=[{"article_urls": ["https://example.com/old-1"]}]
        )

        _build_for_user(
            sb, _make_profile(delivery_method="local"), _make_feed_list(),
            "rec-dedup", date(2026, 5, 10), record_delivery_method="local",
        )

        assert mock_build.call_args.kwargs["exclude_urls"] == {"https://example.com/old-1"}
        dh_update = sb.table("delivery_history").update.call_args[0][0]
        assert dh_update["article_urls"] == ["https://example.com/new-1"]


# ─── Feed health engine & batched stats ──────────────────────────────


class TestFeedHealthEngine:
    """Verify compute_feed_health(), aggregation, upsert_feed_stats(), and fetch_feed_stats_map()."""

    def test_healthy_daily_feed(self):
        from scripts.build_for_users import compute_feed_health

        history = [
            {"date": f"2026-05-0{d}", "fresh_24h": 5, "attempted": 5, "extracted": 4, "median_words": 714}
            for d in range(1, 6)
        ]
        health = compute_feed_health(history, articles_per_day=5.0)
        assert health["health_status"] == "healthy"
        assert health["articles_per_day"] == 5.0
        assert health["extractable_per_day"] == 4.0
        assert health["estimated_read_min"] == 3.0
        assert health["daily_read_min"] == 12.0
        assert health["extraction_rate"] == 0.8
        assert health["consecutive_zero_days"] == 0

    def test_quiet_weekly_feed_not_marked_broken_and_preserves_read_time(self):
        """Scarce weekly feeds with quiet days stay 'quiet' and NEVER clobber read time to 0."""
        from scripts.build_for_users import compute_feed_health

        history = [
            {"date": "2026-05-01", "fresh_24h": 2, "attempted": 2, "extracted": 2, "median_words": 1904},
            {"date": "2026-05-02", "fresh_24h": 0, "attempted": 0, "extracted": 0, "median_words": 0},
            {"date": "2026-05-03", "fresh_24h": 0, "attempted": 0, "extracted": 0, "median_words": 0},
            {"date": "2026-05-04", "fresh_24h": 0, "attempted": 0, "extracted": 0, "median_words": 0},
            {"date": "2026-05-05", "fresh_24h": 0, "attempted": 0, "extracted": 0, "median_words": 0},
            {"date": "2026-05-06", "fresh_24h": 0, "attempted": 0, "extracted": 0, "median_words": 0},
        ]
        health = compute_feed_health(history, articles_per_day=0.33)
        assert health["health_status"] == "quiet"
        assert health["consecutive_zero_days"] == 0
        # 1904 / 238 = 8.0 min — NOT clobbered to 0 on quiet days!
        assert health["estimated_read_min"] == 8.0

    def test_rolling_read_time_preserves_previous_when_all_history_zero(self):
        from scripts.build_for_users import compute_feed_health

        history = [
            {"date": "2026-05-01", "fresh_24h": 0, "attempted": 0, "extracted": 0, "median_words": 0},
        ]
        health = compute_feed_health(
            history, articles_per_day=0.2, previous_estimated_read_min=6.5
        )
        assert health["estimated_read_min"] == 6.5

    def test_degraded_low_extraction_rate(self):
        from scripts.build_for_users import compute_feed_health

        history = [
            {"date": f"2026-05-0{d}", "fresh_24h": 4, "attempted": 4, "extracted": 1, "median_words": 500}
            for d in range(1, 5)
        ]
        health = compute_feed_health(history, articles_per_day=4.0)
        assert health["extraction_rate"] == 0.25
        assert health["health_status"] == "degraded"

    def test_broken_three_consecutive_zero_days_on_daily_feed(self):
        from scripts.build_for_users import compute_feed_health

        history = [
            {"date": "2026-05-01", "fresh_24h": 5, "attempted": 5, "extracted": 5, "median_words": 714},
            {"date": "2026-05-02", "fresh_24h": 5, "attempted": 5, "extracted": 5, "median_words": 714},
            {"date": "2026-05-03", "fresh_24h": 0, "attempted": 0, "extracted": 0, "median_words": 0},
            {"date": "2026-05-04", "fresh_24h": 0, "attempted": 0, "extracted": 0, "median_words": 0},
            {"date": "2026-05-05", "fresh_24h": 0, "attempted": 0, "extracted": 0, "median_words": 0},
        ]
        health = compute_feed_health(history, articles_per_day=2.0)
        assert health["consecutive_zero_days"] == 3
        assert health["health_status"] == "broken"
        # Read time still preserved from days 1-2!
        assert health["estimated_read_min"] == 3.0

    def test_broken_two_days_hard_extraction_failure(self):
        from scripts.build_for_users import compute_feed_health

        history = [
            {"date": "2026-05-01", "fresh_24h": 4, "attempted": 4, "extracted": 0, "median_words": 0},
            {"date": "2026-05-02", "fresh_24h": 4, "attempted": 4, "extracted": 0, "median_words": 0},
        ]
        health = compute_feed_health(history, articles_per_day=4.0)
        assert health["health_status"] == "broken"

    def test_broken_two_days_rss_failed(self):
        from scripts.build_for_users import compute_feed_health

        history = [
            {"date": "2026-05-01", "fresh_24h": 0, "attempted": 0, "extracted": 0, "failed": True},
            {"date": "2026-05-02", "fresh_24h": 0, "attempted": 0, "extracted": 0, "failed": True},
        ]
        health = compute_feed_health(history, articles_per_day=0.0, latest_failed=True)
        assert health["health_status"] == "broken"

    def test_aggregate_feed_observations_prefers_images_and_max_counts(self):
        from scripts.build_for_users import (
            _make_feed_observation,
            aggregate_feed_observations,
        )

        obs_no_img = _make_feed_observation(
            feed_url="https://example.com/rss",
            feed_name="Example",
            total_entries=10,
            fresh_24h=4,
            fresh_48h=6,
            attempted=4,
            extracted=3,
            avg_word_count=600.0,
            median_word_count=550.0,
            avg_images=0.0,
            failed=False,
        )
        obs_with_img = _make_feed_observation(
            feed_url="https://example.com/rss",
            feed_name="Example",
            total_entries=12,
            fresh_24h=5,
            fresh_48h=7,
            attempted=5,
            extracted=4,
            avg_word_count=800.0,
            median_word_count=750.0,
            avg_images=2.5,
            failed=False,
        )
        obs_failed = _make_feed_observation(
            feed_url="https://example.com/rss",
            feed_name="Example",
            total_entries=0,
            fresh_24h=0,
            fresh_48h=0,
            attempted=0,
            extracted=0,
            avg_word_count=0.0,
            median_word_count=0.0,
            avg_images=0.0,
            failed=True,
            error="timeout",
        )

        merged = aggregate_feed_observations([
            (False, [obs_no_img]),
            (True, [obs_with_img]),
            (False, [obs_failed]),
        ])
        assert len(merged) == 1
        m = merged[0]
        assert m.total_entries == 12
        assert m.fresh_24h == 5
        assert m.extracted == 4
        assert m.avg_images == 2.5
        assert m.median_word_count == 750.0
        assert getattr(m, "failed", False) is False

    def test_upsert_feed_stats_increments_sample_count_once_per_utc_day_and_handles_drift(self):
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from scripts.build_for_users import _make_feed_observation, upsert_feed_stats

        today = datetime.now(ZoneInfo("UTC")).date().isoformat()
        obs = _make_feed_observation(
            feed_url="https://example.com/rss",
            feed_name="Example",
            total_entries=10,
            fresh_24h=5,
            fresh_48h=8,
            attempted=5,
            extracted=4,
            avg_word_count=700.0,
            median_word_count=714.0,
            avg_images=1.5,
        )

        sb = MagicMock()
        # Simulate existing row already observed today (sample_count=10)
        sb.table.return_value.select.return_value.eq.return_value.limit.return_value.execute.return_value = MagicMock(
            data=[{
                "sample_count": 10,
                "estimated_read_min": 3.0,
                "articles_per_day": 5.0,
                "history": [{"date": today, "fresh_24h": 3, "attempted": 3, "extracted": 2, "avg_words": 500}],
            }]
        )

        upsert_payloads = []

        def upsert_side_effect(payload, **kwargs):
            obj = MagicMock()

            def execute():
                upsert_payloads.append(dict(payload))
                if "health_status" in payload:
                    raise Exception("PGRST204: column 'health_status' not found in schema cache")
                return MagicMock()

            obj.execute.side_effect = execute
            return obj

        sb.table.return_value.upsert.side_effect = upsert_side_effect

        results = upsert_feed_stats(sb, [obs])

        assert results["https://example.com/rss"]["health_status"] == "healthy"
        # First attempt had health columns; second stripped them on PGRST204
        assert len(upsert_payloads) == 2
        assert "health_status" in upsert_payloads[0]
        assert upsert_payloads[0]["sample_count"] == 10  # NOT incremented again today!
        assert "health_status" not in upsert_payloads[1]
        assert "extractable_per_day" not in upsert_payloads[1]

    def test_fetch_feed_stats_map_prefers_extractable_and_falls_back_on_drift(self):
        from scripts.build_for_users import fetch_feed_stats_map

        # Case 1: prefers extractable_per_day when > 0
        sb = MagicMock()
        sb.table.return_value.select.return_value.execute.return_value = MagicMock(
            data=[
                {"url": "https://a.com/rss", "articles_per_day": 10.0, "extractable_per_day": 2.5, "estimated_read_min": 4.0},
                {"url": "https://b.com/rss", "articles_per_day": 3.0, "extractable_per_day": 0.0, "estimated_read_min": 2.0},
            ]
        )
        m = fetch_feed_stats_map(sb)
        assert m["https://a.com/rss"]["articles_per_day"] == 2.5
        assert m["https://b.com/rss"]["articles_per_day"] == 3.0

        # Case 2: PGRST204 schema drift retries without extractable_per_day
        sb2 = MagicMock()
        calls = []

        def select_side_effect(cols):
            calls.append(cols)
            obj = MagicMock()
            if "extractable_per_day" in cols:
                obj.execute.side_effect = Exception("PGRST204: extractable_per_day not in schema cache")
            else:
                obj.execute.return_value = MagicMock(
                    data=[{"url": "https://c.com/rss", "articles_per_day": 4.0, "estimated_read_min": 3.0}]
                )
            return obj

        sb2.table.return_value.select.side_effect = select_side_effect
        m2 = fetch_feed_stats_map(sb2)
        assert len(calls) == 2
        assert m2["https://c.com/rss"]["articles_per_day"] == 4.0

    @patch("scripts.build_for_users.cleanup_expired_editions")
    @patch("scripts.build_for_users.upsert_feed_stats")
    @patch("scripts.build_for_users.get_feed_observations")
    @patch("scripts.build_for_users.build_newspaper")
    @patch("scripts.build_for_users.get_supabase")
    def test_run_build_all_batches_observations_once_including_empty_editions_and_cleans_up(
        self,
        mock_get_sb,
        mock_build,
        mock_get_obs,
        mock_upsert_stats,
        mock_cleanup,
        tmp_path,
    ):
        """run_build_all calls upsert_feed_stats ONCE after all users (including EmptyEditionError) and runs cleanup."""
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from paper_boy.main import EmptyEditionError
        from scripts.build_for_users import _make_feed_observation, run_build_all

        # Pick a timezone whose current local hour is guaranteed to be in [0, 5)
        now_utc = datetime.now(ZoneInfo("UTC"))
        offset_hours = (2 - now_utc.hour) % 24
        if offset_hours > 12:
            offset_hours -= 24
        # POSIX Etc/GMT signs are inverted: Etc/GMT-X is UTC+X
        if offset_hours == 0:
            tz_name = "UTC"
        elif offset_hours > 0:
            tz_name = f"Etc/GMT-{offset_hours}"
        else:
            tz_name = f"Etc/GMT+{abs(offset_hours)}"

        prof1 = _make_profile(id="user-1", auth_id="auth-1", timezone=tz_name, delivery_method="local", include_images=True)
        prof2 = _make_profile(id="user-2", auth_id="auth-2", timezone=tz_name, delivery_method="local", include_images=False)

        obs1 = _make_feed_observation(
            feed_url="https://example.com/feed1/rss",
            feed_name="Feed 1",
            total_entries=5, fresh_24h=3, fresh_48h=4,
            attempted=3, extracted=3,
            avg_word_count=700.0, median_word_count=700.0, avg_images=2.0,
        )
        obs2 = _make_feed_observation(
            feed_url="https://example.com/feed2/rss",
            feed_name="Feed 2",
            total_entries=2, fresh_24h=0, fresh_48h=0,
            attempted=0, extracted=0,
            avg_word_count=0.0, median_word_count=0.0, avg_images=0.0,
            failed=True, error="HTTP 503",
        )

        mock_result = MagicMock()
        mock_result.epub_path = str(_make_epub(tmp_path))
        mock_result.total_articles = 3
        mock_result.sections = []
        mock_result.article_urls = []
        mock_result.feed_observations = [obs1]

        # User 1 succeeds, User 2 raises EmptyEditionError
        mock_build.side_effect = [mock_result, EmptyEditionError(feed_names=["Feed 2"])]
        mock_get_obs.return_value = [obs2]

        sb = MagicMock()
        mock_get_sb.return_value = sb

        users_table = MagicMock()
        users_table.select.return_value.eq.return_value.execute.return_value = MagicMock(data=[prof1, prof2])

        feeds_table = MagicMock()
        feeds_table.select.return_value.eq.return_value.order.return_value.execute.return_value = MagicMock(
            data=_make_feed_list(1)
        )

        dh_table = MagicMock()
        # No existing edition today
        dh_table.select.return_value.eq.return_value.eq.return_value.neq.return_value.limit.return_value.execute.return_value = MagicMock(data=[])
        # Edition count
        dh_table.select.return_value.eq.return_value.execute.return_value = MagicMock(count=0, data=[])
        # Recent article_urls
        dh_table.select.return_value.eq.return_value.in_.return_value.gte.return_value.execute.return_value = MagicMock(data=[])
        # Insert new records
        dh_table.insert.return_value.execute.side_effect = [
            MagicMock(data=[{"id": "rec-u1"}]),
            MagicMock(data=[{"id": "rec-u2"}]),
        ]

        fs_table = MagicMock()
        fs_table.select.return_value.execute.return_value = MagicMock(data=[])

        def table_router(name):
            if name == "user_profiles":
                return users_table
            if name == "user_feeds":
                return feeds_table
            if name == "delivery_history":
                return dh_table
            if name == "feed_stats":
                return fs_table
            return MagicMock()

        sb.table.side_effect = table_router

        run_build_all()

        # Upserted ONCE with BOTH obs1 (success) and obs2 (EmptyEditionError)!
        mock_upsert_stats.assert_called_once()
        upserted_obs = mock_upsert_stats.call_args[0][1]
        upserted_urls = {o.feed_url for o in upserted_obs}
        assert upserted_urls == {
            "https://example.com/feed1/rss",
            "https://example.com/feed2/rss",
        }

        # Cleanup runs at the end of the build window
        mock_cleanup.assert_called_once_with(sb)



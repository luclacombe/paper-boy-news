# tests — Python Test Suite

pytest tests for the core Python library.

## Run

```bash
pytest                           # Run all tests
pytest tests/ -v --tb=short      # Verbose with short tracebacks (CI mode)
pytest tests/test_epub.py        # Single file
pytest -k "test_build"           # By name pattern
```

## Organization

### Core Library Tests
- `test_cache.py` — In-memory content cache (ContentCache)
- `test_config.py` — YAML config loading + validation
- `test_cover.py` — Cover image generation
- `test_epub.py` — EPUB creation, HTML metadata escaping, SHA-256 image dedup, dark-mode CSS
- `test_web_edition.py` — Web reader JSON bundle builder, SHA-256 image dedup, web HTML sanitization
- `test_feeds.py` — RSS/API fetching (ESPN Core API, WP REST API, RSS-first fast path), extraction, skip sentinel, reading-time budget, `exclude_urls`
- `test_filters.py` — Post-extraction content filters (`lxml` junk stripping, paywall, quality, `sanitize_html`, `sanitize_html_for_web`)
- `test_images.py` — Image optimization (EXIF, white-bg alpha compositing, sizing, caps)
- `test_main.py` — Build pipeline orchestration + cache/exclude_urls/web bundle threading
- `test_delivery.py` — Delivery backends (Drive, Resend EPUB, Resend web link, local)
- `test_email_template.py` — Email template rendering (EPUB delivery, web link delivery, failure notification, admin alert)
- `test_cli.py` — CLI commands

### Build Pipeline & Health Tests
- `test_build_for_users.py` — Build script delivery method snapshotting, `"web"` build/deliver/cleanup, self-healing delivery window, 14d `exclude_urls`, rolling `compute_feed_health()` / `upsert_feed_stats()`, failure notifications
- `test_catalog_health.py` — Weekly catalog health sweep, catalog loader, Markdown summary, admin digest alerts

## Test Patterns

- **Parametrized tests**: `test_filters.py` and `test_feeds.py` use `@pytest.mark.parametrize` for pattern-based tests (junk text removal, normalization rules, caption artifacts). Adding a test case = appending one string to the parametrize list.
- **Section/trailing junk tests**: `TestStripSectionJunk` (20 tests) and `TestStripTrailingJunk` (16 tests) verify structural junk removal patterns (headings + lists, trailing tip-lines, AP section links, Rolling Stone credits, Electrek comments, bounded `next_N` scope, HTML comment handling, SciAm subscription nag, ICN donation block, Morning Brew CTA, Kiplinger subscription, FT recommended newsletters, wire bylines, image credits, author bios, correction notes, BoF bylines with editorial content preservation).
- **Content dedup tests**: `TestStripLedeDupe` (6 tests) and `TestStripFigcaptionParagraphDupe` (4 tests) verify lede and figcaption deduplication.
- **Stale entry tests**: `TestIsStaleEntry` (9 tests) verifies feed freshness gate (old/recent/no-date/boundary/invalid entries, custom `max_age_days` parameter, integration with `_fetch_single_feed`).
- **Freshness window tests**: `TestFreshnessWindowDays` (8 tests) verifies per-feed freshness tiers (prolific/moderate/scarce-short/scarce-medium/scarce-long/unknown, boundary conditions at 3/day and 0.5/day).
- **Image recovery tests**: `TestRecoverImagesFromHtml` (11 tests) + `TestDomainSpecificImageRecovery` (4 tests) verifies raw HTML image recovery (already-has-images passthrough, container detection, ad filtering, dedup, lazy-loading, URL validation, cap, AP- and ABC News-specific xpaths). `TestExtractVergeImages` (6 tests) and `TestExtractCondeNastImages` (6 tests) verify JSON-based image extraction from `__NEXT_DATA__` (Verge) and `__PRELOADED_STATE__` (Wired/New Yorker). `TestRecoverImagesFromJson` (7 tests) verifies domain routing, dedup, and integration with the main recovery pipeline.
- **Junk figcaption tests**: `TestJunkFigcaption` (9 tests) verifies detection of UI labels, ALL-CAPS bylines, single-word labels, and preservation of real captions.
- **Bloomberg normalize tests**: `TestBloombergNormalize` (3 tests) verifies ad div removal (with `\xa0`), duplicate figcaption div stripping, and standalone caption div removal.
- **Bloomberg API tests**: `TestBloombergExtraction` verifies story/section/Businessweek parsing and that `_fetch_bloomberg_api()` sends the Android app UA (`_BLOOMBERG_API_UA`).
- **FT handler tests**: Verify Playwright graceful degradation (ImportError → empty list), cache integration (hit skips browser), consecutive-failure abort (stops after `_MAX_CONSECUTIVE_FAILURES` page-load failures), and filter pipeline on extracted HTML. Uses mocked Playwright to avoid real browser dependency in CI. `TestCleanFtHtml` (9 tests) covers CMS element removal (video, iframe, button), picture unwrapping, n-content-layout flattening, Flourish container removal, figcaption deduplication, and empty li cleanup.
- **BoF handler tests**: Verify Fusion.globalContent JSON parsing, homepage link scraping, image extraction from Fusion JSON (including `additional_properties.originalUrl` fallback), and filter pipeline on extracted HTML. Uses mocked `_fetch_page` to avoid real network calls.

## Notes

- `conftest.py` has shared fixtures
- `test_feeds.py` uses `_LONG_CONTENT` (250 words) for mock extraction results — content must pass the 200-word quality gate in `filters.py`
- Legacy FastAPI API tests are in `legacy/api/tests/`
- Next.js tests are separate — they live in `web/src/__tests__/` and use Vitest (300 tests across 24 files, including `web-reader.test.ts`, `api/read-open.test.ts`, `api/feed-validate.test.ts`, `api/auth-confirm.test.ts`, `reading-time.test.ts`, `budget-bar.test.ts`, `feed-badges.test.ts`, `feed-chip-grid.test.ts`, `lib/feed-catalog.test.ts`)

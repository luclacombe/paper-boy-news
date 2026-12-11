# Paper Boy News

Automated morning newspaper generator for e-readers (Kobo, Kindle, reMarkable).

## Project Overview

Paper Boy News fetches news from RSS feeds and official public news APIs, compiles them into an e-ink EPUB or private web edition, and delivers them via expiring Web Reader email links, email attachments (Kindle/Resend from `delivery@paper-boy-news.com`), wireless sync (KOReader/OPDS), Google Drive (Kobo), or direct download.

The project has two main components:

1. **Core Python library** (`src/paper_boy/`) — RSS fetching, EPUB generation, delivery backends, CLI
2. **Next.js web app** (`web/`) — Full-stack web UI with Supabase auth, deployed on Vercel

EPUB builds run in **GitHub Actions** via `repository_dispatch` (on-demand) and cron (scheduled delivery).

Legacy code is archived in `legacy/` (Streamlit prototype and former FastAPI backend).

## Architecture

```
┌─────────────────────┐     ┌─────────────────────┐     ┌─────────────────────┐
│   Next.js (Vercel)  │     │  GitHub Actions      │     │  Core Python lib    │
│   web/              │     │  .github/workflows/  │     │  src/paper_boy/     │
│                     │     │                      │     │                     │
│  Supabase Auth      │     │  repository_dispatch │     │  feedparser         │
│  Drizzle ORM        │────▶│  (on-demand builds)  │────▶│  trafilatura        │
│  Server Actions     │     │                      │     │  ebooklib           │
│  API Routes         │     │  cron (scheduled)    │     │  Pillow (covers)    │
│  App Router         │     │                      │     │                     │
└─────────────────────┘     └─────────────────────┘     └─────────────────────┘
         │                           │                            │
         ▼                           ▼                            ▼
┌─────────────────────┐     ┌─────────────────────┐   ┌─────────────────────┐
│  Supabase           │     │  scripts/            │   │  CLI (paper-boy)    │
│  PostgreSQL + Auth  │◀────│  build_for_users.py  │   │  Local dev/testing  │
│  Storage (EPUBs)    │     │  (reads/writes DB)   │   │                     │
└─────────────────────┘     └─────────────────────┘   └─────────────────────┘
```

## Build Pipeline

Two-phase scheduled pipeline (6 build windows + delivery checks):

**Build phase** (6 windows every 4 hours at :45 — 03:45, 07:45, 11:45, 15:45, 19:45, 23:45 UTC):
1. GitHub Actions cron triggers `BUILD_MODE=build`
2. Pre-check queries Supabase for user timezones; skips Python setup if no users are in midnight–5 AM window
3. `build_for_users.py` builds only users whose local time is midnight–5 AM (others caught by next window)
3b. If any user has FT feeds, Playwright + Chromium are conditionally installed (~15-20s)
4. `fetch_feed_stats_map()` batch-queries `feed_stats` once per window — populates `FeedConfig.articles_per_day` and `estimated_read_min` for frequency-aware freshness windows and budget allocation
5. Shared `ContentCache` deduplicates RSS fetches, article extraction, and image downloads across users in the window. Per-user 14-day `article_urls` history prevents scarce/weekly articles from repeating across consecutive days
6. EPUBs uploaded to Supabase Storage (`epubs` bucket) or web bundles uploaded to `web_editions` + `web-editions` Storage bucket (for `"web"` delivery); records set to `status: "built"` (or `"delivered"` for local/koreader users)
7. Feed observations (pre-budget per-feed stats, including `EmptyEditionError` and failed feeds) are aggregated once per window and upserted to `feed_stats` — computing rolling 30-day `articles_per_day`, `extractable_per_day`, `estimated_read_min`, `extraction_rate`, `consecutive_zero_days`, and `health_status`
8. `cleanup_expired_editions()` purges expired `web_editions` (24h post-open / 7d unopened) + Storage images, hard-deletes purged metadata >30d old, and cleans EPUB files >14d old (guaranteed daily at `03:45 UTC`)

**Deliver phase** (every 30 min at :00/:30):
1. GitHub Actions cron triggers `BUILD_MODE=deliver`
2. `build_for_users.py` scans for `status: "built"` records ≤36h old whose local delivery time has been reached (within -15 min ahead, or catch-up if a prior run was delayed)
3. Delivers via Resend web link (no attachment, for `"web"`), Resend EPUB attachment (`"email"`), or Google Drive, then updates to `status: "delivered"`

**"Get it now" flow** (on-demand):
1. Next.js server action creates `delivery_history` record with `status: "building"` + snapshots `delivery_method`
2. If a `"built"` record already exists, dispatches delivery-only instead of rebuilding
3. Fires `repository_dispatch` to GitHub Actions with `{ record_id }` (no PII)
4. Returns immediately — dashboard polls Supabase every 5s for completion
5. Dashboard detects `status: "delivered"`, `"built"`, or `"failed"` and transitions state
6. Settings locks Sources/Delivery/Schedule sections during active builds to prevent mid-build changes

**Failure notifications:**
- On any build or delivery failure, `_send_failure_notifications()` sends two emails via Resend:
  1. **User email** — branded notification to user's account email (skipped for local/koreader). No error details exposed.
  2. **Admin alert** — debug email to `ADMIN_ALERT_EMAIL` with record ID, user ID, delivery method, error message.
- Wrapped in try/except — notification failures never disrupt the main flow.

**Status lifecycle:** `building → built → delivered` (or `→ failed` at any step)

## Project Structure

```
src/paper_boy/           # Core Python library + CLI (see src/paper_boy/CLAUDE.md)
  cache.py               # In-memory content cache (feeds, articles, images)
  email_template.py      # Branded HTML email templates (delivery + failure notification)
  feeds.py               # RSS/API fetching (ESPN Core API, WP REST API, RSS-first fast path), article extraction, image optimization, domain handlers
  filters.py             # Post-extraction content filters (lxml junk stripping, paywall, quality, EPUB & web XSS sanitizers)
  web_edition.py         # Structured web edition JSON + SHA-256-deduped image bundle generator for `/read/[token]`
web/                     # Next.js web app (see web/CLAUDE.md)
  src/app/read/[token]/  # Private expiring web reader (no login required, 24h post-open / 7d unopened TTL)
  src/app/api/read/      # Bot-safe first-open beacon (`/api/read/[token]/open`)
  src/app/api/opds/      # OPDS feed + EPUB download proxy (token-based auth)
scripts/                 # Build + utility scripts for GitHub Actions
  build_for_users.py     # Build runner (4 modes: build, deliver, cleanup, on-demand) + feed health upsert + storage cleanup + failure notifications
  check_catalog_health.py # Weekly full-catalog health sweep (updates feed_stats + sends admin digest on broken/degraded feeds)
  seed_feed_stats.py     # Seed/update feed_stats table (RSS scan or --from-build for full stats)
legacy/streamlit/        # Archived Streamlit prototype
legacy/api/              # Archived FastAPI backend (replaced by GitHub Actions)
tests/                   # Python tests for core lib
.github/workflows/       # CI + build-newspaper + keepalive (weekly re-enable of scheduled workflows)
```

## Source Audit Workflow

Two-skill workflow for auditing EPUB output quality across all sources:

1. **`/build-audit`** — runs a full `--no-limit` build, extracts the EPUB, updates `BUILD-INFO.md` with per-source stats (article counts, timing, strategies, failures)
2. **`/source-audit [Category]`** — deep quality audit of one category at a time against the extracted EPUB

**Source audit process** (5 phases per category):
1. Bootstrap — reads `SOURCE-AUDIT-DISCOVERIES.md` (check library) + `SOURCE-AUDIT-ISSUES.md` (tracker) + `BUILD-INFO.md`
2. Automated sweep — Python script checks all articles for 11+ patterns (title dup, junk, figcaption quality, word count outliers, etc.)
3. Build log analysis — strategy efficiency, timing, failure patterns per source
4. RSS feed analysis — live fetch to check category metadata, date formats, content richness
5. Deep read — 3 sampled articles per source, exploratory checks, cross-article comparison

**Key files** (all in `audit/`, gitignored — local working files):
- `audit/SOURCE-AUDIT-DISCOVERIES.md` — growing library of "what to check for" (DISC-* IDs)
- `audit/SOURCE-AUDIT-ISSUES.md` — issue tracker with cross-source (XSRC-*) and per-source (SRC-*) issues + audit progress table
- `audit/BUILD-INFO.md` — latest build stats baseline
- `audit/STRATEGY-MAP.md` — per-source optimal extraction strategy profiles
- `audit/build-audit.log` — verbose build output for log analysis
- `audit/feed-observations.json` — feed stats from last local build (auto-saved by CLI)

Run one category per session. Findings persist across sessions via the two tracker files.

## Tech Stack

| Component | Stack |
|-----------|-------|
| Core library | Python 3.9+, feedparser, trafilatura, ebooklib, Pillow, click, resend, playwright (optional, for FT) |
| Build runner | GitHub Actions, `scripts/build_for_users.py`, Supabase Python client |
| Web app | Next.js 16, React 19, TypeScript (strict), Tailwind CSS v4, shadcn/ui |
| Auth | Supabase Auth (Google OAuth + email/password) |
| Database | Supabase PostgreSQL via Drizzle ORM |
| Package manager | pnpm (web), pip (Python) |
| Testing | Vitest (web), pytest (Python) |
| CI | GitHub Actions — Python tests + Next.js lint/test/build |

## Commands

```bash
# ── Core library ──
pip install -e ".[dev]"           # Install in dev mode
pip install -e ".[browser]"       # With Playwright (FT extraction)
playwright install chromium        # Download Chromium browser
paper-boy build                   # CLI: build newspaper
paper-boy build --no-limit        # Full build (all articles, no budget trim)
paper-boy deliver                 # CLI: build + deliver
pytest                            # Run Python tests

# ── Next.js web app ──
cd web
pnpm install                      # Install dependencies
pnpm dev                          # Dev server (port 3000)
pnpm build                        # Production build
pnpm lint                         # ESLint
pnpm test                         # Vitest
pnpm db:push                      # Push Drizzle schema to DB
pnpm db:studio                    # Open Drizzle Studio

# ── Local Supabase (Docker required) ──
supabase start                    # Start local Postgres + Auth + Studio + Inbucket
supabase stop                     # Stop local Supabase
supabase db reset                 # Reset DB, re-run migrations + seed data

# ── Dev helpers (from web/) ──
pnpm env:local                    # Switch to local Supabase
pnpm env:cloud                    # Switch to cloud Supabase
pnpm dev:reset                    # Reset all users to pre-onboarding state (DB only)
pnpm dev:reset -- --email X       # Reset specific user by email
# After dev:reset, visit /dev/reset in browser to clear localStorage + sign out

# ── Feed stats ──
# Requires SUPABASE_URL + SUPABASE_SERVICE_ROLE_KEY env vars (from .env.local.cloud)
python scripts/seed_feed_stats.py              # RSS scan: entry counts only (fast, ~2 min)
python scripts/seed_feed_stats.py --from-build # Push local build observations (full stats)

# ── Migrations ──
python scripts/check_migrations.py                       # Safety check (run before pushing a PR)
python scripts/check_migrations.py --diff origin/main..HEAD   # PR mode (only changed files)
# Migrations auto-deploy on merge to main via .github/workflows/supabase-migrate.yml
```

## Local Development (Supabase)

For testing auth flows (onboarding, sign-up, login, delivery) without touching production:

1. **Prerequisites**: Docker Desktop running, Supabase CLI installed
2. **First-time setup**:
   ```bash
   supabase start                                  # From project root — starts all services
   cd web
   cp .env.local .env.local.cloud                  # Save cloud credentials
   cp .env.local.example .env.local.dev            # Local credentials template (pre-filled)
   pnpm env:local                                  # Activate local env
   pnpm install                                    # Install deps (adds tsx)
   pnpm dev                                        # Start Next.js
   ```
3. **Seeded test accounts** (password: `password123`):
   - `dev@paperboy.local` — fresh user, onboarding not complete
   - `onboarded@paperboy.local` — onboarded with feeds + delivery history
4. **Re-test onboarding**: `pnpm dev:reset` then visit `/dev/reset` in browser (clears localStorage + signs out)
5. **Full DB reset**: `supabase db reset` — drops everything, re-runs migrations + seed

**Local services**:
| Service | URL |
|---------|-----|
| Studio (DB browser) | http://localhost:54323 |
| Inbucket (email catcher) | http://localhost:54324 |
| Auth API | http://localhost:54321/auth/v1 |
| REST API | http://localhost:54321/rest/v1 |

**Note**: Google OAuth sign-in doesn't work locally — use email/password instead (no email confirmation required). Google Drive delivery testing still requires real OAuth tokens.

## Documentation Rules

When making code changes, keep documentation in sync automatically — no user reminder needed:
- **Update** the relevant CLAUDE.md file(s) when changes affect documented architecture, features, conventions, or status
- **Remove** documented items that no longer exist (deleted features, renamed files, removed modules)
- **Add** documentation for new features, modules, or patterns that are on par with what's already documented
- **Create** a new CLAUDE.md if a new significant subdirectory emerges that warrants its own docs
- **Delete** a CLAUDE.md if its directory is removed or archived

Each subdirectory has its own CLAUDE.md:
- `CLAUDE.md` (root) — architecture, build pipeline, edition model, current status
- `src/paper_boy/CLAUDE.md` — Python library modules, config format, design decisions
- `web/CLAUDE.md` — web app structure, DB schema, auth, key patterns
- `tests/CLAUDE.md` — test organization, run commands, conventions

Do NOT write implementation details to auto-memory (`MEMORY.md`). Memory is only for behavioral rules and cross-session gotchas not covered in any CLAUDE.md.

## Security

- **Email delivery**: Resend API from `delivery@paper-boy-news.com` — `RESEND_API_KEY` env var in GitHub Actions
- **Admin alerts**: `ADMIN_ALERT_EMAIL` env var (GitHub Actions secret) — receives failure notification emails with debug context
- **Google OAuth**: `client_id`/`client_secret` NOT stored in DB — build runner uses env vars exclusively. OAuth requests `drive.file` scope only
- **OPDS tokens**: 90-day expiry (`opds_token_expires_at`), auto-regenerate on expire. `Referrer-Policy: no-referrer` on all OPDS responses
- **Input validation**: Zod schema on `updateUserConfig()`, URL scheme validation on `addFeed()`/`setFeeds()`/`completeOnboarding()`
- **Security headers**: `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Strict-Transport-Security`, `Referrer-Policy`, `Permissions-Policy` via `next.config.ts`
- **Web Reader tokens**: 256-bit hex capability tokens (`secrets.token_hex(32)`), regex-validated before DB query, bot-safe client open beacon (`POST /api/read/[token]/open`), `Referrer-Policy: no-referrer`, `X-Robots-Tag: noindex, nofollow, noarchive`, `Cache-Control: private, no-store`, generic non-leaking OG metadata. `sanitize_html_for_web()` strips all `class`/`id`/`style` and non-placeholder external `<img>` tags
- **XSS prevention**: `nh3` HTML sanitizer strips `<script>`, event handlers, `javascript:` URIs before EPUB (`sanitize_html()`) and web reader (`sanitize_html_for_web()`) insertion (see `filters.py`). All EPUB metadata is HTML-escaped
- **Account deletion**: `web_editions` storage paths captured first, then profile (credentials + cascade) deleted, then `epubs` and `web-editions` storage cleaned, then auth user deleted — partial failure never leaves sensitive data orphaned
- **GitHub Actions**: Actions pinned to commit SHAs, `record_id` UUID-validated before use
- **GDrive API**: Single quotes escaped in folder name queries
- **Dependabot**: Automated security updates for npm, pip, and GitHub Actions (`.github/dependabot.yml`)

## Conventions

- TypeScript strict mode, path alias `@/*` → `src/*`
- Tailwind CSS v4 + shadcn/ui for all styling
- Server Actions in `web/src/actions/` for all data mutations
- Drizzle ORM for database access (never raw SQL in app code)
- Supabase client via `@/lib/supabase/server.ts` (server) and `@/lib/supabase/client.ts` (browser)
- All types in `web/src/types/index.ts`
- Core Python library uses `paper_boy` package namespace
- Config is YAML-based for CLI (`config.yaml`), Supabase DB for web app
- EPUB metadata: `calibre:series` for Kobo, standard EPUB3 for all devices
- EPUB structure: category-grouped when feeds have categories (web app), flat when no categories (CLI). Cover page in spine as non-linear (e-readers skip to TOC). End-of-edition page after last article. EPUB3 landmarks nav + EPUB2 guide for proper opening behavior
- Post-extraction content filtering pipeline: junk stripping → lede dedup → ScienceDaily metadata → BBC related → section junk → trailing junk → paywall detection → quality gate → (image processing) → figcaption paragraph dedup (see `filters.py`)
- Cover images: 600x900px, generated with Pillow, category-aware labels
- Secrets: never commit `.env.local`, use env vars in CI/deployment

## Deployment

| Service | Platform | Config |
|---------|----------|--------|
| Web app | Vercel | `web/` directory, `www.paper-boy-news.com` |
| EPUB builds | GitHub Actions | `.github/workflows/build-newspaper.yml` |
| Database | Supabase | PostgreSQL + Auth + Storage |
| DB migrations | GitHub Actions | `.github/workflows/supabase-migrate.yml` |
| Cron triggers | Cloudflare Worker | `cron-worker/` |
| Workflow keepalive | GitHub Actions | `.github/workflows/keepalive.yml` (GitHub disables scheduled workflows after 60 days without repo activity; this re-enables them weekly) |

## Release Process

### Adding a database migration

Database migrations are **deployed automatically** when merged to `main`. The history of doing this manually was lossy — on 2026-05-04 the `resend_message_id` migration was merged but never reached prod, and 5 users got phantom "delivery issue" emails when the post-send UPDATE failed against the missing column.

**Workflow**:

1. Create the migration file: `supabase/migrations/YYYYMMDDHHMMSS_short_description.sql`. Use the local timestamp at creation; the Supabase CLI orders by filename, so a file named with an older timestamp than what's already deployed will be skipped.
2. First non-empty line must be a `--` comment explaining **why** the change exists. The CI checker enforces this.
3. Update `web/src/db/schema.ts` to match (Drizzle camelCase ↔ snake_case). Update `web/src/types/index.ts` if the column is exposed.
4. If the change touches seeded tables, update `supabase/seed.sql`.
5. Locally: `supabase db reset` to verify the migration applies cleanly + seeds load.
6. Run `python scripts/check_migrations.py` locally to preview the safety report.
7. Open the PR. The `Supabase migrations` workflow comments back with the safety report (errors block merge; warnings/notes are advisory).
8. After merge, the deploy job runs `supabase db push --linked` against the production project. Watch the run on the Actions tab.

**Backwards-compatible migrations only**: the deploy job runs in parallel with Vercel's auto-deploy, so for a brief window the new code may be hitting the old schema (or vice versa). Stick to additive changes (`ADD COLUMN`, `CREATE TABLE`) for everything that can't be staged. For destructive changes, deploy in two steps: (a) stop reading/writing the column in app code → deploy → (b) drop the column in a follow-up PR.

**Safety nets in code**: `_safe_update_delivery_history()` in `scripts/build_for_users.py` retries `delivery_history` writes without keys listed in `on_drift_remove` if it sees a PGRST204 / "schema cache" error. This prevents user-facing failure emails when a column is briefly missing — but only on `delivery_history` writes. The dashboard SELECT path has no such fallback, so the migration must apply.

**Required GitHub secrets** (Settings → Secrets and variables → Actions):
- `SUPABASE_ACCESS_TOKEN` — personal access token from <https://supabase.com/dashboard/account/tokens>
- `SUPABASE_DB_PASSWORD` — DB password for the prod project (rotate via Supabase dashboard)
- `SUPABASE_PROJECT_REF` (optional repo variable; defaults to `mfcxiajybdebfexhedec`)

**Manual override**: in an emergency, the workflow has a `workflow_dispatch` trigger with a `dry_run` option. Use `gh workflow run supabase-migrate.yml -f dry_run=true` to lint + show pending without pushing, or `dry_run=false` to push immediately.

### Adding any other change

Vercel auto-deploys on push to `main`. The Cloudflare Worker (`cron-worker/`) is deployed manually via `cd cron-worker && wrangler deploy` — there's no CI for it because it changes rarely.

## Edition Model

Edition date = **today's calendar date** in the user's configured timezone (no rollover):

- Edition date is always today's date — `getEditionDate()` returns the current calendar date
- One edition per calendar day per user (enforced by partial unique index on `delivery_history`)
- Build time = midnight–5 AM user-local (6 build windows every 4 hours cover all timezones)
- Delivery time (user-local, typically 5–8 AM) = when the paper gets pushed to the user's device
- "Get it now" = async build (or delivery-only if already built) via GitHub Actions
- `isBeforeEditionCutoff()` checks if before 5 AM local — used for UI messaging (paper may still be building)

Key files:
- `web/src/lib/edition-date.ts` — timezone-aware edition date calculation
- `web/src/actions/build.ts` — `getItNow()` action with dedup guard + GitHub dispatch
- `web/src/components/dashboard-client.tsx` — 11-state dashboard state machine with polling
- `scripts/build_for_users.py` — build runner for GitHub Actions (3 modes: build, deliver, on-demand)

## Feed Stats System

Observed per-feed metrics stored in the `feed_stats` table (global, not per-user). Used for reading time estimation, source budget allocation, and UI display.

**Data collected per feed (per build):**
- Entry counts: `total_entries`, `fresh_24h`, `fresh_48h`, `attempted`, `extracted`
- Content metrics: `avg_word_count`, `median_word_count`, `avg_images`
- Derived: `articles_per_day` (rolling 30d avg `fresh_24h`), `extractable_per_day` (rolling 30d avg `extracted`), `estimated_read_min` (rolling 30d median words across `extracted > 0` days ÷ 238 WPM — never clobbered to 0 on quiet days), `daily_read_min` (`extractable_per_day × estimated_read_min`), `extraction_rate` (7d `extracted / attempted`), `consecutive_zero_days`, `health_status` (`healthy | quiet | degraded | broken | unknown`)
- `history` JSONB: rolling 30-day array of daily observations (`date`, `fresh_24h`, `attempted`, `extracted`, `avg_words`, `median_words`, `failed`)

**How stats are populated:**
1. **Scheduled builds** (automatic): Each GitHub Actions build window aggregates observations across all users (including `EmptyEditionError` and failed feeds) and upserts once via `upsert_feed_stats()` in `build_for_users.py`
2. **Weekly catalog health sweep** (automatic): `.github/workflows/catalog-health.yml` runs `scripts/check_catalog_health.py` every Sunday across all 72 catalog feeds (including unsubscribed feeds) and emails an admin digest if any feed becomes `degraded` or `broken`
3. **Local build → push** (manual, two steps):
   - `paper-boy build --no-limit` (or `/build-audit`) — builds EPUB + auto-saves `audit/feed-observations.json` with full extraction stats
   - `python scripts/seed_feed_stats.py --from-build` — reads the JSON, upserts to Supabase with history merging
4. **RSS scan** (manual, fast): `python scripts/seed_feed_stats.py` — fetches RSS entry counts only (no extraction), useful for initial seeding

**Key files:**
- `src/paper_boy/feeds.py` — `FeedObservation` dataclass, `get_feed_observations()`, observation collection in `fetch_feeds()`
- `scripts/build_for_users.py` — `upsert_feed_stats()` for scheduled builds
- `scripts/seed_feed_stats.py` — seed/push script (two modes: `--from-build` or RSS scan)
- `web/src/db/schema.ts` — `feedStats` Drizzle table
- `web/src/actions/feed-stats.ts` — `getFeedStats(urls)`, `getAllFeedStats()` server actions

## Current Status

- Core library, auth, and server actions are complete
- **Web Reader delivery (`"web"`)** — first-class zero-friction delivery method (default for `"other"` / "Phone, Tablet & Web", also available for Kobo and reMarkable). Builds a lightweight JSON + deduped JPEG bundle (`web_editions` table + `web-editions` private Storage bucket), emails a headline-preview link via Resend (no EPUB attachment), and renders a broadsheet reading UI at `/read/[token]` with Newsprint/Paper/Night themes, font sizing, TOC drawer, and bot-safe 24h post-open / 7d unopened expiry + automatic Storage cleanup
- Dashboard (`/dashboard`) — 11-state status card (including `awaiting-delivery`, `fetched-early`, `empty` with retry), primary "Read today's paper" CTA for active web editions, expandable "Today's headlines" preview, Americas-safe edition dates, async build with polling, past editions, schedule nudges, "Send to device" via File System Access API (Chrome/Edge)
- Settings (`/settings`) — accordion with 5 colored-border cards (Sources, Delivery, Schedule, Paper, Account), batch save with undo toast, chip grid source selection (72 curated feeds across 18 categories + visible/removable Custom RSS feeds + amber/red source health indicators), weighted BudgetBar with under-filled guidance. Deep linking via `?open=`. Sources/Delivery/Schedule locked during active builds. Google Drive delivery temporarily disabled via `GOOGLE_DRIVE_DISABLED` flag (Kobo defaults to KOReader instead of disabled Drive)
- Wireless sync (KOReader) — first-class delivery method (`"koreader"`). Per-user OPDS feed (`/api/opds/[token]/feed.xml`) + EPUB download proxy. Pull-based — build treats like `"local"` (skip deliver phase). Token auto-generated on method selection; device-specific setup instructions with external guide links
- Feed validation runs as a Next.js API route (no external backend needed)
- Old routes (`/sources`, `/delivery`, `/editions`) redirect to `/settings` or `/dashboard`
- Onboarding wizard and login flow are functional
- Legacy Streamlit prototype archived in `legacy/streamlit/`
- Legacy FastAPI backend archived in `legacy/api/`

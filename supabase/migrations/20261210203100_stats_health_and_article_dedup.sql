-- Add article URL dedup tracking on delivery_history and feed health
-- observability columns on feed_stats.
-- All changes are additive and safe to re-run.

-- ══════════════════════════════════════════════════════════
-- 1. Delivery history article URL tracking (cross-edition dedup)
-- ══════════════════════════════════════════════════════════

ALTER TABLE public.delivery_history
  ADD COLUMN IF NOT EXISTS article_urls jsonb NOT NULL DEFAULT '[]'::jsonb;

-- ══════════════════════════════════════════════════════════
-- 2. Feed health observability columns on feed_stats
-- ══════════════════════════════════════════════════════════

ALTER TABLE public.feed_stats
  ADD COLUMN IF NOT EXISTS extractable_per_day real;

ALTER TABLE public.feed_stats
  ADD COLUMN IF NOT EXISTS extraction_rate real;

ALTER TABLE public.feed_stats
  ADD COLUMN IF NOT EXISTS consecutive_zero_days integer NOT NULL DEFAULT 0;

ALTER TABLE public.feed_stats
  ADD COLUMN IF NOT EXISTS health_status text NOT NULL DEFAULT 'unknown';

ALTER TABLE public.feed_stats
  ADD COLUMN IF NOT EXISTS last_error text;

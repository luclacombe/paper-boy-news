-- Migrate existing users' dead pre-PR-#67 catalog feed URLs to verified active
-- replacements and restored endpoints, deduplicating if a user already has the
-- target feed or multiple legacy URLs that consolidate to the same target.

WITH mapping(old_url, new_url, new_name, new_category) AS (
  VALUES
    (
      'https://feedx.net/rss/ap.xml',
      'https://abcnews.go.com/abcnews/internationalheadlines',
      'ABC News World',
      'World News'
    ),
    (
      'https://www.reuters.com/world/',
      'https://rss.dw.com/rdf/rss-en-world',
      'DW World',
      'World News'
    ),
    (
      'https://www.reuters.com/business/',
      'https://feeds.bbci.co.uk/news/business/rss.xml',
      'BBC Business',
      'Business & Finance'
    ),
    (
      'https://www.ft.com/world?format=rss',
      'https://www.cnbc.com/id/100003114/device/rss/rss.html',
      'CNBC',
      'Business & Finance'
    ),
    (
      'https://www.ft.com/opinion?format=rss',
      'https://www.cnbc.com/id/100003114/device/rss/rss.html',
      'CNBC',
      'Business & Finance'
    ),
    (
      'https://www.ft.com/markets?format=rss',
      'https://www.cnbc.com/id/100003114/device/rss/rss.html',
      'CNBC',
      'Business & Finance'
    ),
    (
      'https://www.ft.com/technology?format=rss',
      'https://www.cnbc.com/id/100003114/device/rss/rss.html',
      'CNBC',
      'Business & Finance'
    ),
    (
      'https://www.businessoffashion.com/feed',
      'https://wwd.com/feed/',
      'WWD',
      'Fashion'
    ),
    (
      'https://www.espn.com/espn/rss/news',
      'https://content.core.api.espn.com/v1/sports/news?limit=20',
      'ESPN',
      'Sports'
    ),
    (
      'https://insideclimatenews.org/feed/',
      'https://insideclimatenews.org/wp-json/wp/v2/posts?per_page=15&_embed',
      'Inside Climate News',
      'Environment & Climate'
    ),
    (
      'https://petapixel.com/feed/',
      'https://www.dpreview.com/feeds/news.xml',
      'DPReview',
      'Photography'
    )
),
ranked AS (
  SELECT
    uf.id,
    uf.user_id,
    m.new_url,
    m.new_name,
    m.new_category,
    ROW_NUMBER() OVER (
      PARTITION BY uf.user_id, m.new_url
      ORDER BY uf.position, uf.created_at, uf.id
    ) AS rn,
    EXISTS (
      SELECT 1
      FROM public.user_feeds existing
      WHERE existing.user_id = uf.user_id
        AND existing.url = m.new_url
    ) AS already_has_target
  FROM public.user_feeds uf
  JOIN mapping m ON m.old_url = uf.url
),
updated AS (
  UPDATE public.user_feeds uf
  SET
    url = r.new_url,
    name = r.new_name,
    category = r.new_category
  FROM ranked r
  WHERE uf.id = r.id
    AND r.rn = 1
    AND NOT r.already_has_target
  RETURNING uf.id
)
DELETE FROM public.user_feeds uf
USING ranked r
WHERE uf.id = r.id
  AND (r.rn > 1 OR r.already_has_target);

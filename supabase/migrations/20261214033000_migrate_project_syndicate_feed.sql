-- Migrate existing users' dead Project Syndicate feed URL to its verified active
-- replacement (The Guardian Opinion), deduplicating if a user already has the
-- target feed or multiple legacy rows.

WITH mapping(old_url, new_url, new_name, new_category) AS (
  VALUES
    (
      'https://www.project-syndicate.org/rss',
      'https://www.theguardian.com/uk/commentisfree/rss',
      'The Guardian Opinion',
      'Opinion & Analysis'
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

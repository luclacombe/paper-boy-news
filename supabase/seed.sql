-- Seed data for local development
-- Creates test users via Supabase Auth + populates profiles, feeds, and delivery history
--
-- Test accounts (all passwords: "password123"):
--   dev@paperboy.local       — fresh user (onboarding NOT complete)
--   onboarded@paperboy.local — fully onboarded with feeds + delivery history

-- ══════════════════════════════════════════════════════════
-- Test user 1: Fresh user (pre-onboarding)
-- ══════════════════════════════════════════════════════════

-- Create auth user (the on_auth_user_created trigger auto-creates the profile)
INSERT INTO auth.users (
  instance_id, id, aud, role, email, encrypted_password,
  email_confirmed_at, raw_app_meta_data, raw_user_meta_data,
  created_at, updated_at, confirmation_token, recovery_token,
  email_change_token_new, email_change
) VALUES (
  '00000000-0000-0000-0000-000000000000',
  'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa',
  'authenticated', 'authenticated',
  'dev@paperboy.local',
  crypt('password123', gen_salt('bf')),
  now(), '{"provider":"email","providers":["email"]}', '{}',
  now(), now(), '', '', '', ''
);

-- Also insert into auth.identities (required by Supabase Auth)
INSERT INTO auth.identities (
  id, provider_id, user_id, identity_data, provider, last_sign_in_at, created_at, updated_at
) VALUES (
  gen_random_uuid(),
  'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa',
  'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa',
  jsonb_build_object('sub', 'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa', 'email', 'dev@paperboy.local'),
  'email',
  now(), now(), now()
);

-- ══════════════════════════════════════════════════════════
-- Test user 2: Onboarded user with feeds + history
-- ══════════════════════════════════════════════════════════

INSERT INTO auth.users (
  instance_id, id, aud, role, email, encrypted_password,
  email_confirmed_at, raw_app_meta_data, raw_user_meta_data,
  created_at, updated_at, confirmation_token, recovery_token,
  email_change_token_new, email_change
) VALUES (
  '00000000-0000-0000-0000-000000000000',
  'bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb',
  'authenticated', 'authenticated',
  'onboarded@paperboy.local',
  crypt('password123', gen_salt('bf')),
  now(), '{"provider":"email","providers":["email"]}', '{}',
  now(), now(), '', '', '', ''
);

INSERT INTO auth.identities (
  id, provider_id, user_id, identity_data, provider, last_sign_in_at, created_at, updated_at
) VALUES (
  gen_random_uuid(),
  'bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb',
  'bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb',
  jsonb_build_object('sub', 'bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb', 'email', 'onboarded@paperboy.local'),
  'email',
  now(), now(), now()
);

-- Wait for trigger to create profile, then update it
-- (trigger fires synchronously, so profile exists by now)

-- Get the auto-created profile ID and update it
UPDATE public.user_profiles SET
  title = 'The Morning Paper',
  device = 'kobo',
  delivery_method = 'local',
  reading_time = '20 min',
  total_article_budget = 7,
  include_images = true,
  delivery_time = '06:00',
  timezone = 'America/New_York',
  google_drive_folder = 'Rakuten Kobo',
  onboarding_complete = true,
  opds_token = 'deadbeefdeadbeefdeadbeefdeadbeefdeadbeefdeadbeefdeadbeefdeadbeef',
  opds_token_expires_at = now() + interval '90 days'
WHERE auth_id = 'bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb';

-- Add feeds for onboarded user
WITH profile AS (
  SELECT id FROM public.user_profiles
  WHERE auth_id = 'bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb'
)
INSERT INTO public.user_feeds (user_id, name, url, category, position) VALUES
  ((SELECT id FROM profile), 'BBC World', 'https://feeds.bbci.co.uk/news/world/rss.xml', 'World News', 0),
  ((SELECT id FROM profile), 'DW World', 'https://rss.dw.com/rdf/rss-en-world', 'World News', 1),
  ((SELECT id FROM profile), 'Hacker News', 'https://hnrss.org/frontpage', 'Technology', 2),
  ((SELECT id FROM profile), 'Ars Technica', 'https://feeds.arstechnica.com/arstechnica/index', 'Technology', 3),
  ((SELECT id FROM profile), 'The Verge', 'https://www.theverge.com/rss/index.xml', 'Technology', 4);

-- Add sample delivery history for onboarded user
WITH profile AS (
  SELECT id FROM public.user_profiles
  WHERE auth_id = 'bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb'
)
INSERT INTO public.delivery_history (
  user_id, status, edition_number, edition_date,
  article_count, source_count, file_size, file_size_bytes,
  delivery_method, delivery_message, sections
) VALUES
  (
    (SELECT id FROM profile), 'delivered', 1,
    to_char(now() - interval '2 days', 'YYYY-MM-DD'),
    24, 5, '1.2 MB', 1258291, 'local', 'Downloaded successfully',
    '[{"name":"World News","headlines":["Global summit concludes","Markets rally"]},{"name":"Technology","headlines":["New AI model released","Startup raises $50M"]}]'::jsonb
  ),
  (
    (SELECT id FROM profile), 'delivered', 2,
    to_char(now() - interval '1 day', 'YYYY-MM-DD'),
    3, 2, '18 KB', 18432, 'web', 'Web edition ready',
    '[{"name":"World News","headlines":["Maritime corridors reopen after summit agreement","European rail operators unveil overnight sleeper network"]},{"name":"Technology","headlines":["Open-source chipmakers push RISC-V into everyday laptops"]}]'::jsonb
  ),
  (
    (SELECT id FROM profile), 'failed', 3,
    to_char(now(), 'YYYY-MM-DD'),
    0, 0, '0 KB', 0, 'local', '',
    NULL
  );

-- Add sample active web edition for onboarded user (linked to edition #2)
WITH profile AS (
  SELECT id FROM public.user_profiles
  WHERE auth_id = 'bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb'
),
latest_delivery AS (
  SELECT id, edition_date
  FROM public.delivery_history
  WHERE user_id = (SELECT id FROM profile)
    AND edition_number = 2
  LIMIT 1
)
INSERT INTO public.web_editions (
  delivery_id,
  user_id,
  token,
  storage_prefix,
  image_paths,
  content_json,
  expires_at
) VALUES (
  (SELECT id FROM latest_delivery),
  (SELECT id FROM profile),
  'a1b2c3d4e5f60718293a4b5c6d7e8f90a1b2c3d4e5f60718293a4b5c6d7e8f90',
  NULL,
  '[]'::jsonb,
  jsonb_build_object(
    'version', 1,
    'title', 'The Morning Paper',
    'editionDate', (SELECT edition_date FROM latest_delivery),
    'generatedAt', to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS"Z"'),
    'articleCount', 3,
    'sourceCount', 2,
    'totalReadMinutes', 8,
    'signOff', 'You''re all caught up. Go start your day.',
    'categories', jsonb_build_array(
      jsonb_build_object(
        'name', 'World News',
        'sections', jsonb_build_array(
          jsonb_build_object(
            'name', 'BBC News',
            'articles', jsonb_build_array(
              jsonb_build_object(
                'id', 'art-0',
                'title', 'Maritime corridors reopen after summit agreement',
                'author', 'Claire Bennett',
                'published', to_char(now() - interval '1 day', 'FMMonth FMDD, YYYY'),
                'url', 'https://www.bbc.com/news/world-maritime-corridors',
                'domain', 'bbc.com',
                'readMinutes', 3,
                'wordCount', 640,
                'html', '<p>Port authorities across three continents began clearing a month-long backlog of container vessels early Tuesday after delegates signed an interim maritime corridor pact.</p><p>Shipping insurers noted that transit times on major Europe-to-Asia lanes are expected to normalize within two weeks, easing pressure on seasonal inventory and industrial components.</p><blockquote><p>Reliable sea lanes remain the quiet backbone of everyday commerce, from grain shipments to medical supplies.</p></blockquote><p>Trade ministers will reconvene in ninety days to review satellite compliance logs and formalize a permanent dispute mechanism.</p>'
              ),
              jsonb_build_object(
                'id', 'art-1',
                'title', 'European rail operators unveil overnight sleeper network',
                'author', 'Lukas Weber',
                'published', to_char(now() - interval '1 day', 'FMMonth FMDD, YYYY'),
                'url', 'https://www.bbc.com/news/europe-sleeper-rail',
                'domain', 'bbc.com',
                'readMinutes', 2,
                'wordCount', 480,
                'html', '<p>A coalition of four national rail carriers announced six new cross-border night trains linking Amsterdam, Zurich, Milan, and Barcelona ahead of the summer travel season.</p><p>Newly delivered coaches feature private solo cabins, quiet dining cars, and unified single-ticket booking across previously fragmented reservation portals.</p>'
              )
            )
          )
        )
      ),
      jsonb_build_object(
        'name', 'Technology',
        'sections', jsonb_build_array(
          jsonb_build_object(
            'name', 'Ars Technica',
            'articles', jsonb_build_array(
              jsonb_build_object(
                'id', 'art-2',
                'title', 'Open-source chipmakers push RISC-V into everyday laptops',
                'author', 'Samir Patel',
                'published', to_char(now() - interval '1 day', 'FMMonth FMDD, YYYY'),
                'url', 'https://arstechnica.com/information-technology/riscv-laptops',
                'domain', 'arstechnica.com',
                'readMinutes', 3,
                'wordCount', 710,
                'html', '<p>After years confined to embedded microcontrollers and developer boards, open-standard RISC-V processors are shipping inside thin-and-light laptops aimed at everyday Linux users.</p><h2>Why power efficiency matters</h2><p>Independent benchmarks show the newest eight-core designs trailing flagship x86 and ARM parts in heavy compilation, yet delivering twelve-hour battery life and completely silent fanless operation for writing, browsing, and terminal work.</p><p>Maintainers say upstream kernel support has matured to the point where mainline distributions boot out of the box without vendor patches.</p>'
              )
            )
          )
        )
      )
    )
  ),
  now() + interval '7 days'
);

-- Add private expiring web editions table, cleanup index, owner RLS policies,
-- and private storage bucket for web edition images.
-- All changes are additive and safe to re-run.

CREATE TABLE IF NOT EXISTS public.web_editions (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  delivery_id uuid NOT NULL UNIQUE REFERENCES public.delivery_history(id) ON DELETE CASCADE,
  user_id uuid NOT NULL REFERENCES public.user_profiles(id) ON DELETE CASCADE,
  token text NOT NULL UNIQUE,
  storage_prefix text,
  image_paths jsonb NOT NULL DEFAULT '[]'::jsonb,
  content_json jsonb,
  first_opened_at timestamptz,
  expires_at timestamptz NOT NULL,
  purged_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_web_editions_cleanup
  ON public.web_editions (expires_at)
  WHERE purged_at IS NULL;

ALTER TABLE public.web_editions ENABLE ROW LEVEL SECURITY;

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1
    FROM pg_policies
    WHERE schemaname = 'public'
      AND tablename = 'web_editions'
      AND policyname = 'Users read own web editions'
  ) THEN
    CREATE POLICY "Users read own web editions"
      ON public.web_editions FOR SELECT
      USING (
        user_id IN (
          SELECT id FROM public.user_profiles WHERE auth_id = auth.uid()
        )
      );
  END IF;
END $$;

-- Private storage bucket for web edition images (accessed via short-lived signed URLs)
INSERT INTO storage.buckets (id, name, public)
VALUES ('web-editions', 'web-editions', false)
ON CONFLICT (id) DO NOTHING;

DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1
    FROM pg_policies
    WHERE schemaname = 'storage'
      AND tablename = 'objects'
      AND policyname = 'Users read own web edition images'
  ) THEN
    CREATE POLICY "Users read own web edition images"
      ON storage.objects FOR SELECT
      USING (
        bucket_id = 'web-editions'
        AND (storage.foldername(name))[1] = auth.uid()::text
      );
  END IF;
END $$;

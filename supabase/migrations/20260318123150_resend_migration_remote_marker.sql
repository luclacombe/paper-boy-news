-- Historical no-op marker matching remote schema_migrations entry 20260318123150.
-- On 2026-03-18 12:31:50 UTC, 20260318000000_resend_migration.sql was applied manually
-- in production (before automated CI migration deploys existed), recording this extra
-- timestamp in supabase_migrations.schema_migrations. Keeping this no-op file aligns
-- local git history with production so `supabase db push --linked` succeeds cleanly.

DO $$ BEGIN NULL; END $$;

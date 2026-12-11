-- Historical no-op marker matching remote schema_migrations entry 20260504131743.
-- On 2026-05-04 13:17:43 UTC, 20260503000000_resend_message_id.sql was applied manually
-- in production during the 2026-05-04 schema-drift remediation (right before
-- supabase-migrate.yml was introduced), recording this extra timestamp in
-- supabase_migrations.schema_migrations. Keeping this no-op file aligns local git
-- history with production so `supabase db push --linked` succeeds cleanly.

DO $$ BEGIN NULL; END $$;

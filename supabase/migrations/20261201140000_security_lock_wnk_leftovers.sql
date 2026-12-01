-- Security audit C2 (2026-12-01): lock the leftover «wnk» project objects in the shared database.
--
-- The `on_wnk_auth_user_created` trigger copied every new Bilim user's email, name and phone into
-- `public.wnk_profiles`, whose policy let `anon` read every row. `wnk_subscribers` and `wnk_gaming_profiles`
-- were readable and writable by `anon` too. Nothing in Bilim (code, views, foreign keys, functions) uses these
-- objects. The trigger is removed and the tables are closed to the API roles (RLS stays on, no policies, no
-- grants); the rows are kept, only the service role can still reach them. Dropping the tables is a separate,
-- owner-approved step.

drop trigger if exists on_wnk_auth_user_created on auth.users;
drop function if exists public.handle_wnk_auth_user();

drop policy if exists wnk_activity_insert_public on public.wnk_activity_logs;
drop policy if exists wnk_activity_select_auth on public.wnk_activity_logs;
drop policy if exists wnk_matches_insert_public on public.wnk_gaming_matches;
drop policy if exists wnk_matches_select_public on public.wnk_gaming_matches;
drop policy if exists wnk_gaming_all_public on public.wnk_gaming_profiles;
drop policy if exists wnk_gaming_select_public on public.wnk_gaming_profiles;
drop policy if exists wnk_profiles_select_public on public.wnk_profiles;
drop policy if exists wnk_profiles_update_auth on public.wnk_profiles;
drop policy if exists wnk_saved_insert_auth on public.wnk_saved_resources;
drop policy if exists wnk_saved_select_auth on public.wnk_saved_resources;
drop policy if exists wnk_subscribers_insert_public on public.wnk_subscribers;
drop policy if exists wnk_subscribers_select_public on public.wnk_subscribers;
drop policy if exists wnk_subscribers_update_public on public.wnk_subscribers;

revoke all on table
  public.wnk_activity_logs, public.wnk_gaming_matches, public.wnk_gaming_profiles,
  public.wnk_profiles, public.wnk_saved_resources, public.wnk_subscribers
from anon, authenticated;

alter table public.wnk_activity_logs enable row level security;
alter table public.wnk_gaming_matches enable row level security;
alter table public.wnk_gaming_profiles enable row level security;
alter table public.wnk_profiles enable row level security;
alter table public.wnk_saved_resources enable row level security;
alter table public.wnk_subscribers enable row level security;

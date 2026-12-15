-- Additive schema and RLS baseline for Wajeez user data.
-- Foreign keys are NOT VALID so existing unverified rows are not rewritten or deleted.

create table if not exists public.users (
  id uuid primary key,
  email text,
  full_name text,
  avatar_url text,
  github_username text,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create table if not exists public.repositories (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null,
  owner text not null,
  repo text not null,
  html_url text,
  description text,
  language text,
  stars integer not null default 0,
  forks integer not null default 0,
  metadata jsonb not null default '{}'::jsonb,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint repositories_user_id_owner_repo_key unique (user_id, owner, repo),
  constraint repositories_id_user_id_key unique (id, user_id)
);

create table if not exists public.analysis_results (
  id uuid primary key default gen_random_uuid(),
  repository_id uuid not null,
  user_id uuid not null,
  status text not null default 'completed',
  file_tree jsonb,
  tech_stack jsonb,
  structure jsonb,
  import_relationships jsonb,
  graph_json jsonb,
  ai_analysis jsonb,
  error_message text,
  analyzed_at timestamptz,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint analysis_results_repository_id_key unique (repository_id)
);

create table if not exists public.analysis_history (
  id uuid primary key default gen_random_uuid(),
  repository_id uuid not null,
  user_id uuid not null,
  status text not null default 'completed',
  result_snapshot jsonb not null default '{}'::jsonb,
  error_message text,
  analyzed_at timestamptz,
  created_at timestamptz not null default now()
);

create table if not exists public.analysis_usage_limits (
  id bigint generated always as identity primary key,
  quota_key text not null,
  quota_type text not null check (quota_type in ('guest_ip', 'user')),
  day date not null,
  used_count integer not null default 0 check (used_count >= 0),
  minute_window timestamptz,
  minute_count integer not null default 0 check (minute_count >= 0),
  active_count integer not null default 0 check (active_count >= 0),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint analysis_usage_limits_key_day_unique
    unique (quota_key, quota_type, day)
);

-- Complete partial existing tables without removing or replacing stored values.
alter table public.users
  add column if not exists id uuid,
  add column if not exists email text,
  add column if not exists full_name text,
  add column if not exists avatar_url text,
  add column if not exists github_username text,
  add column if not exists created_at timestamptz default now(),
  add column if not exists updated_at timestamptz default now();

alter table public.repositories
  add column if not exists id uuid default gen_random_uuid(),
  add column if not exists user_id uuid,
  add column if not exists owner text,
  add column if not exists repo text,
  add column if not exists html_url text,
  add column if not exists description text,
  add column if not exists language text,
  add column if not exists stars integer default 0,
  add column if not exists forks integer default 0,
  add column if not exists metadata jsonb default '{}'::jsonb,
  add column if not exists created_at timestamptz default now(),
  add column if not exists updated_at timestamptz default now();

alter table public.analysis_results
  add column if not exists id uuid default gen_random_uuid(),
  add column if not exists repository_id uuid,
  add column if not exists user_id uuid,
  add column if not exists status text default 'completed',
  add column if not exists file_tree jsonb,
  add column if not exists tech_stack jsonb,
  add column if not exists structure jsonb,
  add column if not exists import_relationships jsonb,
  add column if not exists graph_json jsonb,
  add column if not exists ai_analysis jsonb,
  add column if not exists error_message text,
  add column if not exists analyzed_at timestamptz,
  add column if not exists created_at timestamptz default now(),
  add column if not exists updated_at timestamptz default now();

alter table public.analysis_history
  add column if not exists id uuid default gen_random_uuid(),
  add column if not exists repository_id uuid,
  add column if not exists user_id uuid,
  add column if not exists status text default 'completed',
  add column if not exists result_snapshot jsonb default '{}'::jsonb,
  add column if not exists error_message text,
  add column if not exists analyzed_at timestamptz,
  add column if not exists created_at timestamptz default now();

alter table public.analysis_usage_limits
  add column if not exists quota_key text,
  add column if not exists quota_type text,
  add column if not exists day date,
  add column if not exists used_count integer default 0,
  add column if not exists minute_window timestamptz,
  add column if not exists minute_count integer default 0,
  add column if not exists active_count integer default 0,
  add column if not exists created_at timestamptz default now(),
  add column if not exists updated_at timestamptz default now();

alter table public.repositories alter column id set default gen_random_uuid();
alter table public.repositories alter column stars set default 0;
alter table public.repositories alter column forks set default 0;
alter table public.repositories alter column metadata set default '{}'::jsonb;
alter table public.repositories alter column created_at set default now();
alter table public.repositories alter column updated_at set default now();
alter table public.analysis_results alter column id set default gen_random_uuid();
alter table public.analysis_results alter column status set default 'completed';
alter table public.analysis_results alter column created_at set default now();
alter table public.analysis_results alter column updated_at set default now();
alter table public.analysis_history alter column id set default gen_random_uuid();
alter table public.analysis_history alter column status set default 'completed';
alter table public.analysis_history alter column result_snapshot set default '{}'::jsonb;
alter table public.analysis_history alter column created_at set default now();

-- Required keys and uniqueness. These statements intentionally fail rather than
-- silently choosing ownership when legacy rows contain duplicate/null IDs.
do $$
begin
  if not exists (
    select 1 from pg_constraint
    where conrelid = 'public.users'::regclass and contype = 'p'
  ) then
    alter table public.users add constraint users_pkey primary key (id);
  end if;
  if not exists (
    select 1 from pg_constraint
    where conrelid = 'public.repositories'::regclass and contype = 'p'
  ) then
    alter table public.repositories add constraint repositories_pkey primary key (id);
  end if;
  if not exists (
    select 1 from pg_constraint
    where conrelid = 'public.analysis_results'::regclass and contype = 'p'
  ) then
    alter table public.analysis_results add constraint analysis_results_pkey primary key (id);
  end if;
  if not exists (
    select 1 from pg_constraint
    where conrelid = 'public.analysis_history'::regclass and contype = 'p'
  ) then
    alter table public.analysis_history add constraint analysis_history_pkey primary key (id);
  end if;
end;
$$;

do $$
begin
  if not exists (
    select 1 from pg_constraint
    where conrelid = 'public.repositories'::regclass
      and conname = 'repositories_user_id_owner_repo_key'
  ) then
    alter table public.repositories
      add constraint repositories_user_id_owner_repo_key
      unique (user_id, owner, repo);
  end if;
  if not exists (
    select 1 from pg_constraint
    where conrelid = 'public.repositories'::regclass
      and conname = 'repositories_id_user_id_key'
  ) then
    alter table public.repositories
      add constraint repositories_id_user_id_key unique (id, user_id);
  end if;
  if not exists (
    select 1 from pg_constraint
    where conrelid = 'public.analysis_results'::regclass
      and conname = 'analysis_results_repository_id_key'
  ) then
    alter table public.analysis_results
      add constraint analysis_results_repository_id_key unique (repository_id);
  end if;
  if not exists (
    select 1 from pg_constraint
    where conrelid = 'public.analysis_usage_limits'::regclass
      and conname = 'analysis_usage_limits_key_day_unique'
  ) then
    alter table public.analysis_usage_limits
      add constraint analysis_usage_limits_key_day_unique
      unique (quota_key, quota_type, day);
  end if;
end;
$$;

-- NOT VALID preserves legacy rows while enforcing these relationships for new writes.
do $$
begin
  if not exists (select 1 from pg_constraint where conrelid = 'public.repositories'::regclass and conname = 'repositories_user_id_fkey') then
    alter table public.repositories
      add constraint repositories_user_id_fkey
      foreign key (user_id) references public.users(id) not valid;
  end if;
  if not exists (select 1 from pg_constraint where conrelid = 'public.analysis_results'::regclass and conname = 'analysis_results_user_id_fkey') then
    alter table public.analysis_results
      add constraint analysis_results_user_id_fkey
      foreign key (user_id) references public.users(id) not valid;
  end if;
  if not exists (select 1 from pg_constraint where conrelid = 'public.analysis_history'::regclass and conname = 'analysis_history_user_id_fkey') then
    alter table public.analysis_history
      add constraint analysis_history_user_id_fkey
      foreign key (user_id) references public.users(id) not valid;
  end if;
  if not exists (select 1 from pg_constraint where conrelid = 'public.analysis_results'::regclass and conname = 'analysis_results_repository_owner_fkey') then
    alter table public.analysis_results
      add constraint analysis_results_repository_owner_fkey
      foreign key (repository_id, user_id)
      references public.repositories(id, user_id) not valid;
  end if;
  if not exists (select 1 from pg_constraint where conrelid = 'public.analysis_history'::regclass and conname = 'analysis_history_repository_owner_fkey') then
    alter table public.analysis_history
      add constraint analysis_history_repository_owner_fkey
      foreign key (repository_id, user_id)
      references public.repositories(id, user_id) not valid;
  end if;
end;
$$;

-- New writes must contain the ownership and application keys used by the RPC.
do $$
begin
  if not exists (select 1 from pg_constraint where conrelid = 'public.repositories'::regclass and conname = 'repositories_required_fields_check') then
    alter table public.repositories add constraint repositories_required_fields_check
      check (
        user_id is not null
        and owner is not null and btrim(owner) <> ''
        and repo is not null and btrim(repo) <> ''
        and coalesce(stars, 0) >= 0
        and coalesce(forks, 0) >= 0
      ) not valid;
  end if;
  if not exists (select 1 from pg_constraint where conrelid = 'public.analysis_results'::regclass and conname = 'analysis_results_required_fields_check') then
    alter table public.analysis_results add constraint analysis_results_required_fields_check
      check (repository_id is not null and user_id is not null) not valid;
  end if;
  if not exists (select 1 from pg_constraint where conrelid = 'public.analysis_history'::regclass and conname = 'analysis_history_required_fields_check') then
    alter table public.analysis_history add constraint analysis_history_required_fields_check
      check (repository_id is not null and user_id is not null) not valid;
  end if;
end;
$$;

create index if not exists repositories_user_updated_at_idx
  on public.repositories (user_id, updated_at desc);
create index if not exists analysis_results_user_id_idx
  on public.analysis_results (user_id);
create index if not exists analysis_history_user_created_at_idx
  on public.analysis_history (user_id, created_at desc);
create index if not exists analysis_history_repository_created_at_idx
  on public.analysis_history (repository_id, created_at desc);

alter table public.users enable row level security;
alter table public.repositories enable row level security;
alter table public.analysis_results enable row level security;
alter table public.analysis_history enable row level security;
alter table public.analysis_usage_limits enable row level security;

-- Remove default/public table privileges, then restore only operations used by
-- the authenticated frontend and security-invoker save RPC.
revoke all privileges on table public.users from public, anon, authenticated;
revoke all privileges on table public.repositories from public, anon, authenticated;
revoke all privileges on table public.analysis_results from public, anon, authenticated;
revoke all privileges on table public.analysis_history from public, anon, authenticated;
revoke all privileges on table public.analysis_usage_limits from public, anon, authenticated;

grant usage on schema public to authenticated;
grant select, insert, update on table public.users to authenticated;
grant select, insert, update on table public.repositories to authenticated;
grant select, insert, update on table public.analysis_results to authenticated;
grant select, insert on table public.analysis_history to authenticated;

-- Own-row policies. Restrictive guards ensure an unknown permissive legacy
-- policy cannot widen authenticated access beyond the ownership predicate.
drop policy if exists users_own_rows on public.users;
drop policy if exists users_ownership_guard on public.users;
create policy users_own_rows on public.users
  as permissive for all to authenticated
  using (id = auth.uid())
  with check (id = auth.uid());
create policy users_ownership_guard on public.users
  as restrictive for all to authenticated
  using (id = auth.uid())
  with check (id = auth.uid());

drop policy if exists repositories_own_rows on public.repositories;
drop policy if exists repositories_ownership_guard on public.repositories;
create policy repositories_own_rows on public.repositories
  as permissive for all to authenticated
  using (user_id = auth.uid())
  with check (user_id = auth.uid());
create policy repositories_ownership_guard on public.repositories
  as restrictive for all to authenticated
  using (user_id = auth.uid())
  with check (user_id = auth.uid());

drop policy if exists analysis_results_own_rows on public.analysis_results;
drop policy if exists analysis_results_ownership_guard on public.analysis_results;
create policy analysis_results_own_rows on public.analysis_results
  as permissive for all to authenticated
  using (user_id = auth.uid())
  with check (user_id = auth.uid());
create policy analysis_results_ownership_guard on public.analysis_results
  as restrictive for all to authenticated
  using (user_id = auth.uid())
  with check (user_id = auth.uid());

drop policy if exists analysis_history_own_rows on public.analysis_history;
drop policy if exists analysis_history_ownership_guard on public.analysis_history;
create policy analysis_history_own_rows on public.analysis_history
  as permissive for all to authenticated
  using (user_id = auth.uid())
  with check (user_id = auth.uid());
create policy analysis_history_ownership_guard on public.analysis_history
  as restrictive for all to authenticated
  using (user_id = auth.uid())
  with check (user_id = auth.uid());

-- Quotas are backend-only. These deny guards remain effective even if a broad
-- permissive legacy policy exists; direct table privileges stay revoked.
drop policy if exists analysis_usage_limits_deny_authenticated on public.analysis_usage_limits;
drop policy if exists analysis_usage_limits_deny_anon on public.analysis_usage_limits;
create policy analysis_usage_limits_deny_authenticated
  on public.analysis_usage_limits as restrictive for all to authenticated
  using (false) with check (false);
create policy analysis_usage_limits_deny_anon
  on public.analysis_usage_limits as restrictive for all to anon
  using (false) with check (false);

-- Preserve the existing application RPC boundary and quota service-role boundary.
revoke all on function public.save_repository_analysis(jsonb)
  from public, anon, authenticated;
grant execute on function public.save_repository_analysis(jsonb) to authenticated;

revoke all on function public.acquire_analysis_quota(text, text, integer, integer, integer)
  from public, anon, authenticated;
grant execute on function public.acquire_analysis_quota(text, text, integer, integer, integer)
  to service_role;

revoke all on function public.release_analysis_quota(text, text, date)
  from public, anon, authenticated;
grant execute on function public.release_analysis_quota(text, text, date)
  to service_role;

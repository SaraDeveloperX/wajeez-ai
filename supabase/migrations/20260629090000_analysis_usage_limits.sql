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

alter table public.analysis_usage_limits enable row level security;

revoke all on table public.analysis_usage_limits from public;
revoke all on table public.analysis_usage_limits from anon;
revoke all on table public.analysis_usage_limits from authenticated;

create or replace function public.acquire_analysis_quota(
  p_quota_key text,
  p_quota_type text,
  p_daily_limit integer,
  p_minute_limit integer,
  p_max_active integer
)
returns table (
  allowed boolean,
  reason text,
  quota_day date,
  used_count integer,
  active_count integer
)
language plpgsql
security definer
set search_path = public, pg_temp
as $$
declare
  v_now timestamptz := clock_timestamp();
  v_day date := (v_now at time zone 'utc')::date;
  v_minute_window timestamptz := date_trunc('minute', v_now);
  v_row public.analysis_usage_limits%rowtype;
  v_minute_count integer;
begin
  if p_quota_key is null or btrim(p_quota_key) = '' then
    raise exception using errcode = '22023', message = 'quota key is required';
  end if;
  if p_quota_type not in ('guest_ip', 'user') then
    raise exception using errcode = '22023', message = 'invalid quota type';
  end if;
  if p_daily_limit < 1 or p_minute_limit < 1 or p_max_active < 1 then
    raise exception using errcode = '22023', message = 'quota limits must be positive';
  end if;

  insert into public.analysis_usage_limits (
    quota_key,
    quota_type,
    day,
    minute_window
  )
  values (
    p_quota_key,
    p_quota_type,
    v_day,
    v_minute_window
  )
  on conflict (quota_key, quota_type, day) do nothing;

  select limits.*
  into v_row
  from public.analysis_usage_limits as limits
  where limits.quota_key = p_quota_key
    and limits.quota_type = p_quota_type
    and limits.day = v_day
  for update;

  v_minute_count := case
    when v_row.minute_window = v_minute_window then v_row.minute_count
    else 0
  end;

  if v_row.active_count >= p_max_active then
    return query
    select false, 'concurrent'::text, v_day, v_row.used_count, v_row.active_count;
    return;
  end if;

  if v_row.used_count >= p_daily_limit then
    return query
    select false, 'daily'::text, v_day, v_row.used_count, v_row.active_count;
    return;
  end if;

  if v_minute_count >= p_minute_limit then
    return query
    select false, 'minute'::text, v_day, v_row.used_count, v_row.active_count;
    return;
  end if;

  update public.analysis_usage_limits as limits
  set
    used_count = limits.used_count + 1,
    minute_window = v_minute_window,
    minute_count = v_minute_count + 1,
    active_count = limits.active_count + 1,
    updated_at = v_now
  where limits.id = v_row.id;

  return query
  select true, null::text, v_day, v_row.used_count + 1, v_row.active_count + 1;
end;
$$;

create or replace function public.release_analysis_quota(
  p_quota_key text,
  p_quota_type text,
  p_day date
)
returns integer
language plpgsql
security definer
set search_path = public, pg_temp
as $$
declare
  v_active_count integer;
begin
  update public.analysis_usage_limits as limits
  set
    active_count = greatest(limits.active_count - 1, 0),
    updated_at = clock_timestamp()
  where limits.quota_key = p_quota_key
    and limits.quota_type = p_quota_type
    and limits.day = p_day
  returning limits.active_count into v_active_count;

  return coalesce(v_active_count, 0);
end;
$$;

revoke all on function public.acquire_analysis_quota(text, text, integer, integer, integer) from public;
revoke all on function public.acquire_analysis_quota(text, text, integer, integer, integer) from anon;
revoke all on function public.acquire_analysis_quota(text, text, integer, integer, integer) from authenticated;
grant execute on function public.acquire_analysis_quota(text, text, integer, integer, integer) to service_role;

revoke all on function public.release_analysis_quota(text, text, date) from public;
revoke all on function public.release_analysis_quota(text, text, date) from anon;
revoke all on function public.release_analysis_quota(text, text, date) from authenticated;
grant execute on function public.release_analysis_quota(text, text, date) to service_role;

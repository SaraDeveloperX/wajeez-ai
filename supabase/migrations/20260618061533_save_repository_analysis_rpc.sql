create or replace function public.save_repository_analysis(
  p_result_snapshot jsonb
)
returns table (
  repository_id uuid,
  analysis_result_id uuid,
  history_id uuid
)
language plpgsql
security invoker
set search_path = public, pg_temp
as $$
declare
  v_user_id uuid := auth.uid();
  v_jwt jsonb := coalesce(auth.jwt(), '{}'::jsonb);
  v_user_metadata jsonb := '{}'::jsonb;
  v_metadata jsonb := '{}'::jsonb;
  v_owner text;
  v_repo text;
  v_email text;
  v_full_name text;
  v_avatar_url text;
  v_github_username text;
  v_stars integer := 0;
  v_forks integer := 0;
  v_has_repository_metadata boolean := false;
  v_has_stars boolean := false;
  v_has_forks boolean := false;
  v_now timestamptz := now();
  v_repository_id uuid;
  v_analysis_result_id uuid;
  v_history_id uuid;
begin
  if v_user_id is null then
    raise exception using
      errcode = '28000',
      message = 'Authentication required to save analysis.';
  end if;

  if p_result_snapshot is null or jsonb_typeof(p_result_snapshot) <> 'object' then
    raise exception using
      errcode = '22023',
      message = 'Analysis result snapshot must be a JSON object.';
  end if;

  if jsonb_typeof(p_result_snapshot -> 'owner') is distinct from 'string' then
    raise exception using
      errcode = '22023',
      message = 'Analysis result snapshot owner is required.';
  end if;

  if jsonb_typeof(p_result_snapshot -> 'repo') is distinct from 'string' then
    raise exception using
      errcode = '22023',
      message = 'Analysis result snapshot repo is required.';
  end if;

  v_owner := nullif(btrim(p_result_snapshot ->> 'owner'), '');
  v_repo := nullif(btrim(p_result_snapshot ->> 'repo'), '');

  if v_owner is null then
    raise exception using
      errcode = '22023',
      message = 'Analysis result snapshot owner is required.';
  end if;

  if v_repo is null then
    raise exception using
      errcode = '22023',
      message = 'Analysis result snapshot repo is required.';
  end if;

  if jsonb_typeof(p_result_snapshot -> 'metadata') = 'object' then
    v_metadata := p_result_snapshot -> 'metadata';
    v_has_repository_metadata := true;
  end if;

  if jsonb_typeof(v_metadata -> 'stars') = 'number' then
    v_has_stars := true;
    v_stars := greatest(
      0::numeric,
      least(2147483647::numeric, trunc((v_metadata ->> 'stars')::numeric))
    )::integer;
  end if;

  if jsonb_typeof(v_metadata -> 'forks') = 'number' then
    v_has_forks := true;
    v_forks := greatest(
      0::numeric,
      least(2147483647::numeric, trunc((v_metadata ->> 'forks')::numeric))
    )::integer;
  end if;

  if jsonb_typeof(v_jwt -> 'user_metadata') = 'object' then
    v_user_metadata := v_jwt -> 'user_metadata';
  elsif jsonb_typeof(v_jwt -> 'raw_user_meta_data') = 'object' then
    v_user_metadata := v_jwt -> 'raw_user_meta_data';
  end if;

  v_email := nullif(btrim(v_jwt ->> 'email'), '');
  v_full_name := coalesce(
    nullif(btrim(v_user_metadata ->> 'name'), ''),
    nullif(btrim(v_user_metadata ->> 'full_name'), '')
  );
  v_avatar_url := nullif(btrim(v_user_metadata ->> 'avatar_url'), '');
  v_github_username := coalesce(
    nullif(btrim(v_user_metadata ->> 'user_name'), ''),
    nullif(btrim(v_user_metadata ->> 'preferred_username'), '')
  );

  insert into public.users (
    id,
    email,
    full_name,
    avatar_url,
    github_username,
    created_at,
    updated_at
  )
  values (
    v_user_id,
    v_email,
    v_full_name,
    v_avatar_url,
    v_github_username,
    v_now,
    v_now
  )
  on conflict (id) do update
  set
    email = coalesce(excluded.email, public.users.email),
    full_name = coalesce(excluded.full_name, public.users.full_name),
    avatar_url = coalesce(excluded.avatar_url, public.users.avatar_url),
    github_username = coalesce(
      excluded.github_username,
      public.users.github_username
    ),
    updated_at = excluded.updated_at;

  insert into public.repositories (
    user_id,
    owner,
    repo,
    html_url,
    description,
    language,
    stars,
    forks,
    metadata,
    created_at,
    updated_at
  )
  values (
    v_user_id,
    v_owner,
    v_repo,
    case
      when jsonb_typeof(v_metadata -> 'html_url') = 'string'
      then nullif(btrim(v_metadata ->> 'html_url'), '')
      else null
    end,
    case
      when jsonb_typeof(v_metadata -> 'description') = 'string'
      then nullif(btrim(v_metadata ->> 'description'), '')
      else null
    end,
    case
      when jsonb_typeof(v_metadata -> 'language') = 'string'
      then nullif(btrim(v_metadata ->> 'language'), '')
      else null
    end,
    v_stars,
    v_forks,
    v_metadata,
    v_now,
    v_now
  )
  on conflict (user_id, owner, repo) do update
  set
    html_url = coalesce(excluded.html_url, public.repositories.html_url),
    description = coalesce(
      excluded.description,
      public.repositories.description
    ),
    language = coalesce(excluded.language, public.repositories.language),
    stars = case
      when v_has_stars then excluded.stars
      else public.repositories.stars
    end,
    forks = case
      when v_has_forks then excluded.forks
      else public.repositories.forks
    end,
    metadata = case
      when v_has_repository_metadata and v_metadata <> '{}'::jsonb
      then excluded.metadata
      else public.repositories.metadata
    end,
    updated_at = excluded.updated_at
  returning id into v_repository_id;

  insert into public.analysis_results (
    repository_id,
    user_id,
    status,
    file_tree,
    tech_stack,
    structure,
    import_relationships,
    graph_json,
    ai_analysis,
    error_message,
    analyzed_at,
    created_at,
    updated_at
  )
  values (
    v_repository_id,
    v_user_id,
    'completed',
    p_result_snapshot -> 'file_tree',
    p_result_snapshot -> 'tech_stack',
    p_result_snapshot -> 'structure',
    p_result_snapshot -> 'import_relationships',
    p_result_snapshot -> 'graph_json',
    p_result_snapshot -> 'ai_analysis',
    null,
    v_now,
    v_now,
    v_now
  )
  on conflict (repository_id) do update
  set
    user_id = excluded.user_id,
    status = excluded.status,
    file_tree = excluded.file_tree,
    tech_stack = excluded.tech_stack,
    structure = excluded.structure,
    import_relationships = excluded.import_relationships,
    graph_json = excluded.graph_json,
    ai_analysis = excluded.ai_analysis,
    error_message = null,
    analyzed_at = excluded.analyzed_at,
    updated_at = excluded.updated_at
  returning id into v_analysis_result_id;

  insert into public.analysis_history (
    repository_id,
    user_id,
    status,
    result_snapshot,
    error_message,
    analyzed_at,
    created_at
  )
  values (
    v_repository_id,
    v_user_id,
    'completed',
    p_result_snapshot,
    null,
    v_now,
    v_now
  )
  returning id into v_history_id;

  repository_id := v_repository_id;
  analysis_result_id := v_analysis_result_id;
  history_id := v_history_id;
  return next;
end;
$$;

revoke all on function public.save_repository_analysis(jsonb) from public;
revoke all on function public.save_repository_analysis(jsonb) from anon;
grant execute on function public.save_repository_analysis(jsonb) to authenticated;

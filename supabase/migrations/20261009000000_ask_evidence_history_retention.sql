-- PREPARED ONLY: review/apply separately. No client reads of compressed evidence.
-- Forward upgrade from immutable 20261005000000; never edit/re-mark that version.
-- Also rerunnable when the earlier Phase 4.1 draft was applied under that version.
-- Reuses the Phase 4 table; History retention is metadata, not a second payload.
-- Forward rollback: stop new handle writes and leave the secured table/links in
-- place. Do not drop retained evidence or rewrite existing History snapshots.
-- Keep retention/deletion triggers during an application rollback; dropping the
-- retention trigger would leave new History handles pending. If a trigger must
-- be disabled, first stop issuing/saving handles and preserve every existing
-- retained row and History link. Trigger recreation below does not remove IDs.
begin;

create table if not exists public.ask_evidence_bundles (
    context_id_hash text primary key,
    principal_hash text not null,
    repository text not null,
    ref text not null,
    created_at timestamptz not null default now(),
    expires_at timestamptz,
    payload_gzip text not null,
    payload_sha256 text not null,
    payload_size_bytes integer not null
);

alter table public.ask_evidence_bundles
    add column if not exists user_id uuid,
    add column if not exists retained boolean not null default false,
    add column if not exists surface_selection jsonb;

-- The original pending-only schema required expiry. Retention intentionally
-- relaxes this one column; nullable owner/surface columns must already match.
alter table public.ask_evidence_bundles alter column expires_at drop not null;

-- IF NOT EXISTS must not silently accept an incompatible earlier deployment.
do $$
declare
    v_column record;
begin
    for v_column in select * from (values
        ('context_id_hash', 'text'::regtype, true),
        ('principal_hash', 'text'::regtype, true),
        ('repository', 'text'::regtype, true), ('ref', 'text'::regtype, true),
        ('created_at', 'timestamptz'::regtype, true),
        ('expires_at', 'timestamptz'::regtype, false),
        ('payload_gzip', 'text'::regtype, true),
        ('payload_sha256', 'text'::regtype, true),
        ('payload_size_bytes', 'integer'::regtype, true),
        ('user_id', 'uuid'::regtype, false),
        ('retained', 'boolean'::regtype, true),
        ('surface_selection', 'jsonb'::regtype, false)
    ) as expected(name, type_oid, required) loop
        if not exists (select 1 from pg_attribute
            where attrelid = 'public.ask_evidence_bundles'::regclass
              and attname = v_column.name and atttypid = v_column.type_oid
              and not attisdropped and attnotnull = v_column.required) then
            raise exception 'Ask evidence schema drift: column %', v_column.name;
        end if;
    end loop;
    if not exists (select 1 from pg_constraint c
        where c.conrelid = 'public.ask_evidence_bundles'::regclass and c.contype = 'p'
          and c.conkey = array[(select attnum from pg_attribute
            where attrelid = c.conrelid and attname = 'context_id_hash')]) then
        raise exception 'Ask evidence schema drift: context hash primary key';
    end if;
end;
$$;

alter table public.ask_evidence_bundles alter column retained set default false;

-- Parse the trusted expressions on an empty temporary contract table so both
-- sides use PostgreSQL's own deparser. Keep literal case and grouping exact.
-- LIKE without INCLUDING CONSTRAINTS avoids inheriting existing drift; no
-- payload rows are copied, and the temporary relation disappears at commit.
create temporary table pg_temp.ask_evidence_expected_contract
    (like public.ask_evidence_bundles) on commit drop;

-- PostgreSQL parses the trusted default separately; no source-text or lossy
-- normalization can admit a missing/constant/other created_at default.
alter table pg_temp.ask_evidence_expected_contract
    alter column created_at set default pg_catalog.now();
do $defaults$
declare
    v_expected_default text;
    v_actual_default text;
begin
    select pg_get_expr(d.adbin, d.adrelid) into v_expected_default
    from pg_attrdef d join pg_attribute a
        on d.adrelid = a.attrelid and d.adnum = a.attnum
    where a.attrelid = 'pg_temp.ask_evidence_expected_contract'::regclass
      and a.attname = 'created_at' and not a.attisdropped;
    select pg_get_expr(d.adbin, d.adrelid) into v_actual_default
    from pg_attrdef d join pg_attribute a
        on d.adrelid = a.attrelid and d.adnum = a.attnum
    where a.attrelid = 'public.ask_evidence_bundles'::regclass
      and a.attname = 'created_at' and not a.attisdropped;
    if v_expected_default is null then
        raise exception 'Ask evidence contract default is unavailable';
    end if;
    if v_actual_default is distinct from v_expected_default then
        raise exception 'Ask evidence schema drift: created_at default';
    end if;
end;
$defaults$;

-- Named constraints can be rerun, but a changed definition requires review.
do $contract$
declare
    v_check record;
    v_definition text;
    v_expected_definition text;
begin
    for v_check in select * from (values
        ('ask_evidence_context_hash_check', $$context_id_hash ~ '^[0-9a-f]{64}$'$$),
        ('ask_evidence_principal_hash_check', $$principal_hash ~ '^[0-9a-f]{64}$'$$),
        ('ask_evidence_payload_hash_check', $$payload_sha256 ~ '^[0-9a-f]{64}$'$$),
        ('ask_evidence_payload_bytes_check', 'octet_length(payload_gzip) >= 1 and octet_length(payload_gzip) <= 5592408'),
        ('ask_evidence_payload_size_check', 'payload_size_bytes >= 1 and payload_size_bytes <= 16781311'),
        ('ask_evidence_retention_check', '(not retained and expires_at is not null) or (retained and user_id is not null and expires_at is null)'),
        ('ask_evidence_surface_check', $$surface_selection is null or jsonb_typeof(surface_selection) = 'object'$$),
        ('ask_evidence_owner_hash_check', $$user_id is null or principal_hash = encode(sha256(convert_to('user:' || user_id::text, 'UTF8')), 'hex')$$),
        ('ask_evidence_repository_check', $$repository ~ '^[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}$'$$),
        ('ask_evidence_ref_check', $$ref ~ '^([0-9a-fA-F]{40}|[0-9a-fA-F]{64})$'$$)
    ) as expected(name, expression) loop
        execute format('alter table pg_temp.ask_evidence_expected_contract add constraint %I check (%s)',
                       v_check.name, v_check.expression);
        select pg_get_constraintdef(oid) into v_expected_definition from pg_constraint
        where conrelid = 'pg_temp.ask_evidence_expected_contract'::regclass and conname = v_check.name;
        select pg_get_constraintdef(oid) into v_definition from pg_constraint
        where conrelid = 'public.ask_evidence_bundles'::regclass and conname = v_check.name;
        if v_definition is null then
            execute format('alter table public.ask_evidence_bundles add constraint %I check (%s)',
                           v_check.name, v_check.expression);
        elsif v_definition is distinct from v_expected_definition then
            raise exception 'Ask evidence schema drift: constraint %', v_check.name;
        end if;
    end loop;
    if not exists (select 1 from pg_constraint
        where conrelid = 'public.ask_evidence_bundles'::regclass
          and conname = 'ask_evidence_bundles_user_id_fkey') then
        alter table public.ask_evidence_bundles
            add constraint ask_evidence_bundles_user_id_fkey
            foreign key (user_id) references auth.users(id) on delete cascade;
    end if;
    if not exists (select 1 from pg_constraint c
        where c.conrelid = 'public.ask_evidence_bundles'::regclass
          and c.conname = 'ask_evidence_bundles_user_id_fkey' and c.contype = 'f'
          and c.confrelid = 'auth.users'::regclass and c.confdeltype = 'c'
          and c.conkey = array[(select attnum from pg_attribute
              where attrelid = c.conrelid and attname = 'user_id')]
          and c.confkey = array[(select attnum from pg_attribute
              where attrelid = c.confrelid and attname = 'id')]) then
        raise exception 'Ask evidence schema drift: owner foreign key';
    end if;
end;
$contract$;

create table if not exists public.ask_evidence_history_links (
    history_id uuid primary key references public.analysis_history(id) on delete cascade,
    context_id_hash text not null references public.ask_evidence_bundles(context_id_hash) on delete cascade
);
do $$
declare
    v_relation record;
begin
    if not exists (select 1 from pg_constraint c
        where c.conrelid = 'public.ask_evidence_history_links'::regclass and c.contype = 'p'
          and c.conkey = array[(select attnum from pg_attribute
              where attrelid = c.conrelid and attname = 'history_id' and atttypid = 'uuid'::regtype)]) then
        raise exception 'Ask evidence schema drift: History link primary key';
    end if;
    if not exists (select 1 from pg_attribute
        where attrelid = 'public.ask_evidence_history_links'::regclass
          and attname = 'context_id_hash' and atttypid = 'text'::regtype and attnotnull and not attisdropped) then
        raise exception 'Ask evidence schema drift: History link context hash';
    end if;
    if exists (select 1 from pg_index i
        where i.indrelid = 'public.ask_evidence_history_links'::regclass and i.indisunique
          and (select attnum from pg_attribute where attrelid = i.indrelid
               and attname = 'context_id_hash') = any(i.indkey)) then
        raise exception 'Ask evidence schema drift: context hash must allow multiple History links';
    end if;
    for v_relation in select * from (values
        ('history_id', 'public.analysis_history'::regclass, 'id'),
        ('context_id_hash', 'public.ask_evidence_bundles'::regclass, 'context_id_hash')
    ) as expected(column_name, target_oid, target_column) loop
        if not exists (select 1 from pg_constraint c
            where c.conrelid = 'public.ask_evidence_history_links'::regclass and c.contype = 'f'
              and c.confrelid = v_relation.target_oid and c.confdeltype = 'c'
              and c.conkey = array[(select attnum from pg_attribute
                  where attrelid = c.conrelid and attname = v_relation.column_name)]
              and c.confkey = array[(select attnum from pg_attribute
                  where attrelid = c.confrelid and attname = v_relation.target_column)]) then
            raise exception 'Ask evidence schema drift: History link foreign key %', v_relation.column_name;
        end if;
    end loop;
end;
$$;

create index if not exists ask_evidence_bundles_expiry on public.ask_evidence_bundles(expires_at);
create index if not exists ask_evidence_bundles_principal on public.ask_evidence_bundles(principal_hash);
create index if not exists ask_evidence_history_links_context on public.ask_evidence_history_links(context_id_hash);
do $$
declare
    v_index record;
begin
    for v_index in select * from (values
        ('ask_evidence_bundles_expiry', 'public.ask_evidence_bundles'::regclass, 'expires_at'),
        ('ask_evidence_bundles_principal', 'public.ask_evidence_bundles'::regclass, 'principal_hash'),
        ('ask_evidence_history_links_context', 'public.ask_evidence_history_links'::regclass, 'context_id_hash')
    ) as expected(name, table_oid, column_name) loop
        if not exists (select 1 from pg_index i
            where i.indexrelid = to_regclass('public.' || v_index.name)
              and i.indrelid = v_index.table_oid and i.indisvalid and not i.indisunique
              and i.indnatts = 1 and i.indpred is null
              and i.indkey[0] = (select attnum from pg_attribute
                                where attrelid = i.indrelid and attname = v_index.column_name)) then
            raise exception 'Ask evidence schema drift: index %', v_index.name;
        end if;
    end loop;
end;
$$;
alter table public.ask_evidence_bundles enable row level security;
alter table public.ask_evidence_history_links enable row level security;
revoke all on public.ask_evidence_bundles from public, anon, authenticated, service_role;
revoke all on public.ask_evidence_history_links from public, anon, authenticated, service_role;
grant select, insert, delete on public.ask_evidence_bundles to service_role;
grant select on public.ask_evidence_history_links to service_role;
-- The compact History projection is part of retained read authorization.
grant usage on schema public to service_role;
grant select on public.analysis_history to service_role;

create or replace function public.guard_ask_evidence_insert()
returns trigger language plpgsql security definer set search_path = pg_catalog
as $$
declare
    v_global_bytes bigint;
    v_principal_bytes bigint;
    v_new_bytes bigint := octet_length(new.payload_gzip);
begin
    if new.retained or new.expires_at is null or new.expires_at <= now() then
        raise exception 'New Ask evidence must be pending with a future expiry';
    end if;
    -- Volatile trigger queries get fresh READ COMMITTED snapshots after waiting.
    -- Refuse other isolation levels instead of trusting a stale budget snapshot.
    if current_setting('transaction_isolation') <> 'read committed' then
        raise exception 'Ask evidence inserts require READ COMMITTED isolation';
    end if;
    perform pg_advisory_xact_lock(82461005000000::bigint);
    select coalesce(sum(octet_length(payload_gzip)::bigint), 0)
        into v_global_bytes from public.ask_evidence_bundles;
    select coalesce(sum(octet_length(payload_gzip)::bigint), 0)
        into v_principal_bytes from public.ask_evidence_bundles
        where principal_hash = new.principal_hash;
    -- Budgets count stored base64 bytes, including retained records. No eviction.
    if v_new_bytes > 5592408 or v_new_bytes < 1
       or v_principal_bytes + v_new_bytes > 268435456
       or v_global_bytes + v_new_bytes > 1073741824 then
        raise exception using errcode = '54000', message = 'Ask evidence storage limit reached';
    end if;
    return new;
end;
$$;

create or replace function public.retain_history_ask_evidence()
returns trigger language plpgsql security definer set search_path = pg_catalog
as $$
declare
    v_handle jsonb := new.result_snapshot -> 'analysis_context_id';
    v_context_id text;
    v_hash text;
    v_actor uuid := auth.uid();
    v_index jsonb := new.result_snapshot -> 'repository_code_index';
    v_surface jsonb;
    v_bundle public.ask_evidence_bundles%rowtype;
begin
    -- Existing snapshots without a handle keep their previous save behavior.
    if v_handle is null or v_handle = 'null'::jsonb then
        delete from public.ask_evidence_history_links where history_id = new.id;
        return new;
    end if;
    v_context_id := new.result_snapshot ->> 'analysis_context_id';
    if jsonb_typeof(v_handle) is distinct from 'string'
       or v_context_id !~ '^[A-Za-z0-9_-]{43}$' then
        raise exception using errcode = '22023', message = 'Invalid Ask evidence handle';
    end if;
    if new.user_id is null or (v_actor is distinct from new.user_id
        and coalesce(auth.role(), '') <> 'service_role'
        and session_user not in ('postgres', 'supabase_admin')) then
        raise exception using errcode = '42501', message = 'Ask evidence History owner mismatch';
    end if;
    if jsonb_typeof(v_index) is distinct from 'object'
       or jsonb_typeof(v_index -> 'repository') is distinct from 'string'
       or jsonb_typeof(v_index -> 'ref') is distinct from 'string' then
        raise exception using errcode = '22023', message = 'Ask evidence revision is required';
    end if;
    v_hash := encode(sha256(convert_to(v_context_id, 'UTF8')), 'hex');
    select * into v_bundle from public.ask_evidence_bundles
        where context_id_hash = v_hash for update;
    if not found or v_bundle.principal_hash is distinct from
        encode(sha256(convert_to('user:' || new.user_id::text, 'UTF8')), 'hex')
       or (v_bundle.user_id is not null and v_bundle.user_id is distinct from new.user_id)
       or lower(v_bundle.repository) is distinct from lower(v_index ->> 'repository')
       or v_bundle.ref is distinct from v_index ->> 'ref'
       or (not v_bundle.retained and v_bundle.expires_at <= now()) then
        raise exception using errcode = '22023', message = 'Ask evidence is unavailable or does not match History';
    end if;
    if not exists (select 1 from public.repositories r
        where r.id = new.repository_id and r.user_id = new.user_id
          and lower(r.owner || '/' || r.repo) = lower(v_bundle.repository))
       or (new.result_snapshot ? 'owner' and
           (jsonb_typeof(new.result_snapshot -> 'owner') is distinct from 'string'
            or lower(new.result_snapshot ->> 'owner') is distinct from lower(split_part(v_bundle.repository, '/', 1))))
       or (new.result_snapshot ? 'repo' and
           (jsonb_typeof(new.result_snapshot -> 'repo') is distinct from 'string'
            or lower(new.result_snapshot ->> 'repo') is distinct from lower(split_part(v_bundle.repository, '/', 2)))) then
        raise exception using errcode = '22023', message = 'Ask evidence repository does not match History';
    end if;
    if v_bundle.surface_selection is not null then
        if new.result_snapshot -> 'surface_selection' is not null
           and new.result_snapshot -> 'surface_selection' <> 'null'::jsonb
           and jsonb_typeof(new.result_snapshot -> 'surface_selection') is distinct from 'object' then
            raise exception using errcode = '22023', message = 'Invalid Ask evidence surface selection';
        end if;
        v_surface := jsonb_build_object(
            'analysis_mode', new.result_snapshot -> 'surface_selection' -> 'analysis_mode',
            'selected_surface_id', new.result_snapshot -> 'surface_selection' -> 'selected_surface_id');
        if v_bundle.surface_selection is distinct from v_surface then
            raise exception using errcode = '22023', message = 'Ask evidence surface selection mismatch';
        end if;
    end if;
    update public.ask_evidence_bundles
        set user_id = new.user_id, retained = true, expires_at = null
        where context_id_hash = v_hash;
    -- Updating a link releases the old bundle only after the last reference goes.
    insert into public.ask_evidence_history_links(history_id, context_id_hash)
        values (new.id, v_hash)
        on conflict (history_id) do update set context_id_hash = excluded.context_id_hash;
    return new;
end;
$$;

create or replace function public.delete_unlinked_ask_evidence()
returns trigger language plpgsql security definer set search_path = pg_catalog
as $$
begin
    if tg_op = 'UPDATE' and old.context_id_hash = new.context_id_hash then
        return new;
    end if;
    -- Serialize release with retention/cleanup. A bundle may have many links.
    perform 1 from public.ask_evidence_bundles
        where context_id_hash = old.context_id_hash for update;
    if not exists (select 1 from public.ask_evidence_history_links
                   where context_id_hash = old.context_id_hash) then
        delete from public.ask_evidence_bundles where context_id_hash = old.context_id_hash;
    end if;
    return old;
end;
$$;

create or replace function public.cleanup_ask_evidence_bundles(p_limit integer default 64)
returns integer language plpgsql security definer set search_path = pg_catalog
as $$
declare
    v_limit integer := greatest(1, least(coalesce(p_limit, 64), 256));
    v_deleted integer;
begin
    with expired as (
        select b.context_id_hash from public.ask_evidence_bundles b
        where not b.retained and b.expires_at <= now()
          and not exists (select 1 from public.ask_evidence_history_links l
                          where l.context_id_hash = b.context_id_hash)
        order by b.expires_at, b.context_id_hash
        limit v_limit for update of b skip locked
    )
    delete from public.ask_evidence_bundles b using expired e
        where b.context_id_hash = e.context_id_hash;
    get diagnostics v_deleted = row_count;
    return v_deleted;
end;
$$;

revoke all on function public.guard_ask_evidence_insert() from public, anon, authenticated, service_role;
revoke all on function public.retain_history_ask_evidence() from public, anon, authenticated, service_role;
revoke all on function public.delete_unlinked_ask_evidence() from public, anon, authenticated, service_role;
revoke all on function public.cleanup_ask_evidence_bundles(integer) from public, anon, authenticated, service_role;
grant execute on function public.cleanup_ask_evidence_bundles(integer) to service_role;

drop trigger if exists ask_evidence_insert_guard on public.ask_evidence_bundles;
create trigger ask_evidence_insert_guard before insert on public.ask_evidence_bundles
    for each row execute function public.guard_ask_evidence_insert();
drop trigger if exists analysis_history_ask_evidence_retention on public.analysis_history;
create trigger analysis_history_ask_evidence_retention
    after insert or update of result_snapshot, user_id, repository_id on public.analysis_history
    for each row execute function public.retain_history_ask_evidence();
drop trigger if exists ask_evidence_link_delete on public.ask_evidence_history_links;
create trigger ask_evidence_link_delete after delete on public.ask_evidence_history_links
    for each row execute function public.delete_unlinked_ask_evidence();
drop trigger if exists ask_evidence_link_change on public.ask_evidence_history_links;
create trigger ask_evidence_link_change after update of context_id_hash on public.ask_evidence_history_links
    for each row execute function public.delete_unlinked_ask_evidence();

-- Preserve valid already-saved snapshots even when their old pending TTL elapsed.
-- No History rewrite, no reconstruction from the browser, no recovery of deleted
-- payloads. Deleted accounts cannot reacquire ownership through this backfill.
insert into public.ask_evidence_history_links(history_id, context_id_hash)
select h.id, b.context_id_hash
from public.analysis_history h
join auth.users u on u.id = h.user_id
join public.repositories r on r.id = h.repository_id and r.user_id = h.user_id
join public.ask_evidence_bundles b
    on b.context_id_hash = encode(sha256(convert_to(h.result_snapshot ->> 'analysis_context_id', 'UTF8')), 'hex')
   and b.principal_hash = encode(sha256(convert_to('user:' || h.user_id::text, 'UTF8')), 'hex')
   and (b.user_id is null or b.user_id = h.user_id)
   and lower(b.repository) = lower(h.result_snapshot -> 'repository_code_index' ->> 'repository')
   and b.ref = h.result_snapshot -> 'repository_code_index' ->> 'ref'
   and (b.surface_selection is null or
        b.surface_selection = jsonb_build_object(
            'analysis_mode', h.result_snapshot -> 'surface_selection' -> 'analysis_mode',
            'selected_surface_id', h.result_snapshot -> 'surface_selection' -> 'selected_surface_id'))
where jsonb_typeof(h.result_snapshot -> 'analysis_context_id') = 'string'
  and h.result_snapshot ->> 'analysis_context_id' ~ '^[A-Za-z0-9_-]{43}$'
  and jsonb_typeof(h.result_snapshot -> 'repository_code_index') = 'object'
  and jsonb_typeof(h.result_snapshot -> 'repository_code_index' -> 'repository') = 'string'
  and jsonb_typeof(h.result_snapshot -> 'repository_code_index' -> 'ref') = 'string'
  and lower(r.owner || '/' || r.repo) = lower(b.repository)
  and (not h.result_snapshot ? 'owner' or
       (jsonb_typeof(h.result_snapshot -> 'owner') = 'string'
        and lower(h.result_snapshot ->> 'owner') = lower(split_part(b.repository, '/', 1))))
  and (not h.result_snapshot ? 'repo' or
       (jsonb_typeof(h.result_snapshot -> 'repo') = 'string'
        and lower(h.result_snapshot ->> 'repo') = lower(split_part(b.repository, '/', 2))))
  and (b.surface_selection is null or h.result_snapshot -> 'surface_selection' is null
       or h.result_snapshot -> 'surface_selection' = 'null'::jsonb
       or jsonb_typeof(h.result_snapshot -> 'surface_selection') = 'object')
on conflict (history_id) do nothing;

update public.ask_evidence_bundles b set user_id = h.user_id, retained = true, expires_at = null
from public.ask_evidence_history_links l join public.analysis_history h on h.id = l.history_id
where b.context_id_hash = l.context_id_hash
  and b.principal_hash = encode(sha256(convert_to('user:' || h.user_id::text, 'UTF8')), 'hex');

commit;

"""Static migration contracts only; these tests never connect to a database."""

import re
from pathlib import Path


MIGRATION = (Path(__file__).resolve().parents[2] / "supabase" / "migrations"
             / "20261009000000_ask_evidence_history_retention.sql")


def _sql():
    # Remove comments so an explanatory comment cannot satisfy a security guard.
    source = re.sub(r"--[^\n]*", "", MIGRATION.read_text(encoding="utf-8")).lower()
    return re.sub(r"\s+", " ", source).strip()


def _function(name):
    match = re.search(
        rf"create or replace function public\.{name}\([^;]*?as \$\$(.*?)\$\$;",
        _sql(),
    )
    assert match, f"Missing function {name}"
    return match.group(0), match.group(1)


def test_schema_is_additive_repeatable_and_rejects_incompatible_existing_tables():
    sql = _sql()
    assert sql.startswith("begin;") and sql.endswith("commit;")
    assert "create table if not exists public.ask_evidence_bundles" in sql
    assert "add column if not exists user_id uuid" in sql
    assert "add column if not exists retained boolean not null default false" in sql
    assert "add column if not exists surface_selection jsonb" in sql
    assert "alter column expires_at drop not null" in sql
    assert "ask evidence schema drift" in sql
    assert "pg_attribute" in sql and "pg_constraint" in sql
    assert "create extension" not in sql
    assert not re.search(r"\b(?:drop table|truncate)\b", sql)


def test_browser_cannot_read_write_tables_or_invoke_privileged_functions():
    sql = _sql()
    for table in ("ask_evidence_bundles", "ask_evidence_history_links"):
        assert f"alter table public.{table} enable row level security" in sql
        assert f"revoke all on public.{table} from public, anon, authenticated, service_role" in sql
    assert "grant select, insert, delete on public.ask_evidence_bundles to service_role" in sql
    assert "grant select on public.ask_evidence_history_links to service_role" in sql
    assert "grant usage on schema public to service_role" in sql
    assert "grant select on public.analysis_history to service_role" in sql
    for name in ("guard_ask_evidence_insert", "retain_history_ask_evidence",
                 "delete_unlinked_ask_evidence", "cleanup_ask_evidence_bundles"):
        signature = "integer" if name == "cleanup_ask_evidence_bundles" else ""
        assert (f"revoke all on function public.{name}({signature}) "
                "from public, anon, authenticated, service_role") in sql
        definition, _ = _function(name)
        assert "security definer set search_path = pg_catalog" in definition
    assert "grant execute on function public.cleanup_ask_evidence_bundles(integer) to service_role" in sql
    assert not re.search(r"grant[^;]+\bto\s+(?:public|anon|authenticated)\b", sql)


def test_check_drift_compares_exact_deparsed_expressions_without_lossy_normalization():
    sql = _sql()
    assert ("create temporary table pg_temp.ask_evidence_expected_contract "
            "(like public.ask_evidence_bundles) on commit drop") in sql
    contract = re.search(r"do \$contract\$(.*?)\$contract\$;", sql).group(1)
    assert "alter table pg_temp.ask_evidence_expected_contract add constraint %i check (%s)" in contract
    assert "select pg_get_constraintdef(oid) into v_expected_definition" in contract
    assert "'pg_temp.ask_evidence_expected_contract'::regclass" in contract
    assert "select pg_get_constraintdef(oid) into v_definition" in contract
    assert "v_definition is distinct from v_expected_definition" in contract
    assert "regexp_replace" not in contract
    assert "lower(" not in contract
    assert "replace(" not in contract
    assert "including constraints" not in sql
    assert "insert into pg_temp.ask_evidence_expected_contract" not in sql


def test_history_save_atomically_verifies_handle_owner_revision_and_surface():
    _, body = _function("retain_history_ask_evidence")
    assert "new.result_snapshot -> 'analysis_context_id'" in body
    assert "^[a-za-z0-9_-]{43}$" in body
    assert "sha256(convert_to(v_context_id, 'utf8'))" in body
    assert "auth.uid()" in body and "v_actor is distinct from new.user_id" in body
    assert "sha256(convert_to('user:' || new.user_id::text, 'utf8'))" in body
    assert "new.result_snapshot -> 'repository_code_index'" in body
    assert "v_bundle.ref is distinct from" in body
    assert "lower(v_bundle.repository) is distinct from" in body
    assert "v_bundle.surface_selection is distinct from v_surface" in body
    assert "from public.repositories r" in body
    assert "r.id = new.repository_id and r.user_id = new.user_id" in body
    assert "lower(r.owner || '/' || r.repo) = lower(v_bundle.repository)" in body
    assert "new.result_snapshot ? 'owner'" in body
    assert "new.result_snapshot ? 'repo'" in body
    assert "for update" in body
    assert "raise exception" in body
    assert "retained = true, expires_at = null" in body
    assert "insert into public.ask_evidence_history_links" in body
    assert "after insert or update of result_snapshot, user_id" in _sql()
    assert "after insert or update of result_snapshot, user_id, repository_id" in _sql()


def test_missing_legacy_handle_is_allowed_but_invalid_supplied_handle_is_rejected():
    _, body = _function("retain_history_ask_evidence")
    assert "v_handle is null or v_handle = 'null'::jsonb" in body
    assert "return new" in body
    assert "jsonb_typeof(v_handle) is distinct from 'string'" in body
    assert "invalid ask evidence handle" in body
    assert "v_bundle.expires_at <= now()" in body


def test_multiple_history_rows_can_share_one_bundle_and_last_link_deletes_it():
    sql = _sql()
    assert "history_id uuid primary key references public.analysis_history(id) on delete cascade" in sql
    assert "context_id_hash text not null references public.ask_evidence_bundles(context_id_hash) on delete cascade" in sql
    assert "create index if not exists ask_evidence_history_links_context" in sql
    assert not re.search(r"unique\s*\(\s*context_id_hash\s*\)", sql)
    assert "context hash must allow multiple history links" in sql
    _, body = _function("delete_unlinked_ask_evidence")
    assert "for update" in body
    assert "not exists" in body and "public.ask_evidence_history_links" in body
    assert "delete from public.ask_evidence_bundles" in body
    assert "after delete on public.ask_evidence_history_links" in sql
    assert "after update of context_id_hash on public.ask_evidence_history_links" in sql


def test_cleanup_rpc_is_bounded_locks_candidates_and_never_deletes_retained_rows():
    definition, body = _function("cleanup_ask_evidence_bundles")
    assert "p_limit integer default 64" in definition
    assert "greatest(1, least(coalesce(p_limit, 64), 256))" in body
    assert "not b.retained" in body and "b.expires_at <= now()" in body
    assert "not exists" in body and "public.ask_evidence_history_links" in body
    assert "limit v_limit for update of b skip locked" in body
    assert "get diagnostics v_deleted = row_count" in body


def test_storage_limit_serializes_inserts_and_refuses_overflow_without_eviction():
    _, body = _function("guard_ask_evidence_insert")
    assert "pg_advisory_xact_lock" in body
    assert "transaction_isolation" in body and "read committed" in body
    assert "sum(octet_length(payload_gzip)::bigint)" in body
    assert "principal_hash = new.principal_hash" in body
    assert "268435456" in body and "1073741824" in body
    assert "raise exception" in body
    assert "delete from" not in body
    assert "new.retained" in body and "new.expires_at is null" in body
    assert "before insert on public.ask_evidence_bundles" in _sql()


def test_backfill_uses_verified_existing_identity_without_rewriting_history():
    sql = _sql()
    assert "insert into public.ask_evidence_history_links(history_id, context_id_hash) select" in sql
    assert "h.result_snapshot ->> 'analysis_context_id' ~ '^[a-za-z0-9_-]{43}$'" in sql
    assert "sha256(convert_to('user:' || h.user_id::text, 'utf8'))" in sql
    assert "lower(h.result_snapshot -> 'repository_code_index' ->> 'repository')" in sql
    assert "h.result_snapshot -> 'repository_code_index' ->> 'ref'" in sql
    assert "b.surface_selection is null or" in sql
    assert "join public.repositories r on r.id = h.repository_id and r.user_id = h.user_id" in sql
    assert "lower(r.owner || '/' || r.repo) = lower(b.repository)" in sql
    assert "on conflict (history_id) do nothing" in sql
    assert not re.search(r"(?:update|delete from) public\.analysis_history\b", sql)
    assert "references auth.users(id) on delete cascade" in sql


def test_retention_state_and_payload_bounds_have_database_constraints():
    sql = _sql()
    assert "not retained and expires_at is not null" in sql
    assert "retained and user_id is not null and expires_at is null" in sql
    assert "octet_length(payload_gzip) >= 1 and octet_length(payload_gzip) <= 5592408" in sql
    assert "payload_size_bytes >= 1 and payload_size_bytes <= 16781311" in sql
    assert "create index if not exists ask_evidence_bundles_principal" in sql
    assert "create index if not exists ask_evidence_bundles_expiry" in sql

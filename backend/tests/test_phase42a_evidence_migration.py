"""Static upgrade contracts; no application imports, SQL execution, or DB access."""

import hashlib
import re
from pathlib import Path


MIGRATIONS = Path(__file__).resolve().parents[2] / "supabase" / "migrations"
ORIGINAL = MIGRATIONS / "20261005000000_ask_evidence_bundles.sql"
FORWARD = MIGRATIONS / "20261009000000_ask_evidence_history_retention.sql"


def _normalized_sql(path):
    if not path.is_file():
        return ""
    # Assertions must inspect executable SQL, never explanatory comments.
    sql = re.sub(r"--[^\n]*", "", path.read_text(encoding="utf-8"))
    return re.sub(r"\s+", " ", sql).strip().lower()


def _candidate_sql():
    # Before the fix, inspect the revised old version to expose its weak guards.
    return _normalized_sql(FORWARD if FORWARD.is_file() else ORIGINAL)


def test_original_applied_version_keeps_the_phase4_artifact_byte_for_byte():
    # Reusing this version leaves old-applied projects without retention work.
    assert hashlib.sha256(ORIGINAL.read_bytes()).hexdigest() == (
        "4834f6fa87df8d7ed6e2a508916a94207a6cb578dd1e3e4a510427a4e93bc603"
    )


def test_history_upgrade_has_a_new_unique_version_after_the_original():
    assert FORWARD.is_file(), "History retention must use a forward migration version"
    versions = [path.name.split("_", 1)[0] for path in MIGRATIONS.glob("*.sql")]
    assert len(versions) == len(set(versions)), "Migration versions must be unique"
    assert FORWARD.name.split("_", 1)[0] > ORIGINAL.name.split("_", 1)[0]
    sql = _normalized_sql(FORWARD)
    assert sql.startswith("begin;") and sql.endswith("commit;")
    # Fresh and original-applied upgrades add metadata without replacing payloads.
    assert "add column if not exists user_id uuid" in sql
    assert "add column if not exists retained boolean not null default false" in sql
    assert "create table if not exists public.ask_evidence_history_links" in sql
    assert not re.search(r"\b(?:drop table|truncate)\b", sql)
    assert not re.search(r"(?:update|delete from) public\.analysis_history\b", sql)
    assert "schema_migrations" not in sql


def test_nullable_owner_is_verified_exactly_in_the_catalog_guard():
    sql = _candidate_sql()
    guard = re.search(r"for v_column in select \* from \(values(.*?)end loop;", sql)
    assert guard, "Missing executable column schema guard"
    body = guard.group(1)
    assert "('user_id', 'uuid'::regtype, false)" in body
    assert "('surface_selection', 'jsonb'::regtype, false)" in body
    # A one-sided required check accepts NOT NULL owners and breaks guest writes.
    assert re.search(r"\battnotnull\s*=\s*v_column\.required\b", body)
    assert "not v_column.required or attnotnull" not in body
    assert re.search(r"if not exists \(select 1 from pg_attribute .*?"
                     r"raise exception 'ask evidence schema drift: column %'", body)
    # Expiry deliberately changes from the original pending-only NOT NULL state.
    assert sql.index("alter column expires_at drop not null") < guard.start()
    assert "alter column user_id drop not null" not in sql


def test_created_at_default_is_compared_to_a_trusted_parsed_now_expression():
    sql = _candidate_sql()
    assert ("alter table pg_temp.ask_evidence_expected_contract "
            "alter column created_at set default pg_catalog.now()") in sql
    guard = re.search(r"do \$defaults\$(.*?)\$defaults\$;", sql)
    assert guard, "Missing executable created_at default guard"
    body = guard.group(1)
    assert "pg_attrdef" in body and "pg_attribute" in body
    assert "d.adnum = a.attnum" in body and "a.attname = 'created_at'" in body
    assert "pg_get_expr(d.adbin, d.adrelid) into v_expected_default" in body
    assert "pg_get_expr(d.adbin, d.adrelid) into v_actual_default" in body
    assert "'pg_temp.ask_evidence_expected_contract'::regclass" in body
    assert "'public.ask_evidence_bundles'::regclass" in body
    assert re.search(r"if v_actual_default is distinct from v_expected_default then "
                     r"raise exception 'ask evidence schema drift: created_at default'", body)
    # Missing, constant, or other expression defaults must fail, not be repaired.
    assert "v_expected_default is null" in body
    assert "lower(" not in body and "regexp_replace" not in body
    assert not re.search(r"alter table public\.ask_evidence_bundles "
                         r"alter column created_at set default", sql)

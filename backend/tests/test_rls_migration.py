import re
import unittest
from pathlib import Path


MIGRATION_PATH = (
    Path(__file__).resolve().parents[2]
    / "supabase"
    / "migrations"
    / "20260629130000_reproducible_user_schema_rls.sql"
)


class ReproducibleRlsMigrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sql = MIGRATION_PATH.read_text(encoding="utf-8").lower()
        cls.normalized = re.sub(r"\s+", " ", cls.sql)

    def test_all_required_tables_and_rls_are_declared(self):
        tables = (
            "users",
            "repositories",
            "analysis_results",
            "analysis_history",
            "analysis_usage_limits",
        )
        for table in tables:
            with self.subTest(table=table):
                self.assertIn(
                    f"create table if not exists public.{table}",
                    self.normalized,
                )
                self.assertIn(
                    f"alter table public.{table} enable row level security",
                    self.normalized,
                )

    def test_authenticated_rows_have_ownership_guards(self):
        self.assertGreaterEqual(self.normalized.count("using (id = auth.uid())"), 2)
        self.assertGreaterEqual(
            self.normalized.count("with check (id = auth.uid())"), 2
        )
        self.assertGreaterEqual(
            self.normalized.count("using (user_id = auth.uid())"), 6
        )
        self.assertGreaterEqual(
            self.normalized.count("with check (user_id = auth.uid())"), 6
        )
        self.assertEqual(self.normalized.count("as restrictive for all to authenticated"), 5)

    def test_quota_table_and_rpcs_are_not_public(self):
        self.assertIn(
            "revoke all privileges on table public.analysis_usage_limits "
            "from public, anon, authenticated",
            self.normalized,
        )
        self.assertIn(
            "analysis_usage_limits_deny_authenticated",
            self.normalized,
        )
        self.assertIn("analysis_usage_limits_deny_anon", self.normalized)
        self.assertIn(
            "grant execute on function public.acquire_analysis_quota"
            "(text, text, integer, integer, integer) to service_role",
            self.normalized,
        )
        self.assertIn(
            "grant execute on function public.release_analysis_quota"
            "(text, text, date) to service_role",
            self.normalized,
        )

    def test_required_relationships_and_indexes_are_present(self):
        for constraint in (
            "repositories_user_id_fkey",
            "analysis_results_user_id_fkey",
            "analysis_history_user_id_fkey",
            "analysis_results_repository_owner_fkey",
            "analysis_history_repository_owner_fkey",
            "analysis_results_repository_id_key",
        ):
            self.assertIn(constraint, self.normalized)
        for index in (
            "repositories_user_updated_at_idx",
            "analysis_results_user_id_idx",
            "analysis_history_user_created_at_idx",
            "analysis_history_repository_created_at_idx",
        ):
            self.assertIn(index, self.normalized)

    def test_migration_contains_no_destructive_data_operations(self):
        for pattern in (
            r"\bdrop\s+table\b",
            r"\btruncate\b",
            r"\bdelete\s+from\b",
        ):
            self.assertIsNone(re.search(pattern, self.normalized))
        self.assertNotRegex(
            self.normalized,
            r"grant\s+all(?:\s+privileges)?[^;]+to\s+(?:anon|authenticated)",
        )


if __name__ == "__main__":
    unittest.main()

import asyncio
import json
import unittest
from unittest.mock import patch

from app.analyzers import file_reader
from app.analyzers.evidence_architecture_graph import build_evidence_architecture_graph
from app.analyzers.evidence_ir import build_evidence_ir
from app.analyzers.flow_ranking_context import build_flow_ranking_context
from app.analyzers.semantic_architecture import build_semantic_architecture
from app.analyzers.unified_analysis import build_unified_professional_analysis
from app.services.github_service import MAX_FILE_SIZE_BYTES, fetch_file_content


class FakeStreamResponse:
    def __init__(self, status_code=200, headers=None, chunks=None):
        self.status_code = status_code
        self.headers = headers or {}
        self._chunks = chunks or []
        self.chunks_yielded = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, traceback):
        return False

    async def aiter_bytes(self):
        for chunk in self._chunks:
            self.chunks_yielded += 1
            yield chunk


class FakeAsyncClient:
    def __init__(self, response):
        self.response = response

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, traceback):
        return False

    def stream(self, method, url, headers):
        return self.response


class FileDownloadSafetyTests(unittest.IsolatedAsyncioTestCase):
    async def test_oversized_file_skipped_by_content_length(self):
        response = FakeStreamResponse(
            headers={"content-length": str(MAX_FILE_SIZE_BYTES + 1)},
            chunks=[b"should not be read"],
        )

        with patch(
            "app.services.github_service.httpx.AsyncClient",
            return_value=FakeAsyncClient(response),
        ):
            result = await fetch_file_content(
                "owner", "repo", "main", "large.txt", max_size=200_000
            )

        self.assertEqual(
            result,
            {
                "content": "",
                "size": MAX_FILE_SIZE_BYTES + 1,
                "ok": False,
                "skip_reason": "oversized",
            },
        )
        self.assertEqual(response.chunks_yielded, 0)

    async def test_oversized_file_skipped_while_streaming(self):
        response = FakeStreamResponse(
            chunks=[b"a" * 60_000, b"b" * 40_001, b"not read"],
        )

        with patch(
            "app.services.github_service.httpx.AsyncClient",
            return_value=FakeAsyncClient(response),
        ):
            result = await fetch_file_content(
                "owner", "repo", "main", "large.txt"
            )

        self.assertEqual(
            result,
            {
                "content": "",
                "size": MAX_FILE_SIZE_BYTES + 1,
                "ok": False,
                "skip_reason": "oversized",
            },
        )
        self.assertEqual(response.chunks_yielded, 2)

    async def test_non_200_response_is_structured_and_not_read(self):
        response = FakeStreamResponse(
            status_code=404,
            chunks=[b"should not be read"],
        )

        with patch(
            "app.services.github_service.httpx.AsyncClient",
            return_value=FakeAsyncClient(response),
        ):
            result = await fetch_file_content(
                "owner", "repo", "main", "missing.txt"
            )

        self.assertEqual(
            result,
            {
                "content": "",
                "size": 0,
                "ok": False,
                "skip_reason": "non_200",
                "status_code": 404,
            },
        )
        self.assertEqual(response.chunks_yielded, 0)

    async def test_file_reads_do_not_exceed_configured_concurrency(self):
        active = 0
        peak = 0

        async def tracked_fetch(owner, repo, branch, path):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.01)
            active -= 1
            return {
                "content": path,
                "size": len(path),
                "ok": True,
                "skip_reason": None,
            }

        paths = [f"src/file_{index}.py" for index in range(12)]

        with patch(
            "app.analyzers.file_reader.fetch_file_content",
            side_effect=tracked_fetch,
        ):
            result = await file_reader.read_important_files(
                "owner", "repo", "main", paths
            )

        self.assertEqual(len(result["files"]), 12)
        self.assertEqual(
            peak, file_reader.MAX_CONCURRENT_FILE_DOWNLOADS
        )
        self.assertEqual(file_reader.MAX_CONCURRENT_FILE_DOWNLOADS, 5)

    async def test_individual_file_error_is_skipped_without_failing_analysis(self):
        async def sometimes_fails(owner, repo, branch, path):
            del owner, repo, branch
            if path.endswith("broken.py"):
                raise RuntimeError("secret file download failure")
            return {
                "content": "print('ok')",
                "size": 11,
                "ok": True,
                "skip_reason": None,
            }

        with patch(
            "app.analyzers.file_reader.fetch_file_content",
            side_effect=sometimes_fails,
        ):
            result = await file_reader.read_important_files(
                "owner",
                "repo",
                "main",
                ["src/good.py", "src/broken.py"],
            )

        self.assertEqual([item["path"] for item in result["files"]], ["src/good.py"])
        self.assertEqual(
            result["skipped"],
            [
                {
                    "path": "src/broken.py",
                    "reason": "fetch_error",
                    "status_code": None,
                    "size": 0,
                }
            ],
        )

    async def test_smart_selection_retains_explainable_dependency_metadata(self):
        candidate_files = [
            "README.md",
            "package.json",
            "src/main.ts",
            "src/routes/users.ts",
            "src/services/userService.ts",
            "src/auth/session.ts",
            "src/db/models.ts",
            "src/config/environment.ts",
            "src/integrations/paymentClient.ts",
            "src/runtime.ts",
            "src/pages/home.tsx",
            "src/pages/settings.tsx",
            "src/pages/profile.tsx",
            "tests/main.test.ts",
            "public/logo.png",
        ]
        contents = {
            "README.md": "A deterministic service repository.",
            "package.json": '{"dependencies":{"vite":"1.0.0"}}',
            "src/main.ts": 'import { run } from "./services/userService"; run();',
            "src/services/userService.ts": "export const run = () => true;",
        }

        async def content_fetch(owner, repo, branch, path):
            del owner, repo, branch
            content = contents.get(path, "export const value = true;")
            return {
                "content": content,
                "size": len(content),
                "ok": True,
                "skip_reason": None,
            }

        with patch(
            "app.analyzers.file_reader.fetch_file_content",
            side_effect=content_fetch,
        ):
            result = await file_reader.read_important_files(
                "owner",
                "repo",
                "main",
                ["README.md", "package.json", "src/main.ts"],
                candidate_files=candidate_files,
                folders=["src", "src/services", "src/routes"],
            )

        selected = result["selected_paths"]
        details = {item["path"]: item for item in result["selection_details"]}
        self.assertLessEqual(len(selected), file_reader.MAX_FILES_TO_READ)
        self.assertNotIn("tests/main.test.ts", selected)
        self.assertNotIn("public/logo.png", selected)
        self.assertLessEqual(
            len([path for path in selected if path.startswith("src/pages/")]),
            file_reader.ARCHITECTURE_BUCKET_LIMITS["ui"],
        )
        self.assertTrue(details["src/services/userService.ts"]["dependency_expanded"])
        self.assertEqual(
            details["src/services/userService.ts"]["source_entry_point"],
            "src/main.ts",
        )
        self.assertEqual(details["src/services/userService.ts"]["selection_pass"], 2)
        self.assertEqual(details["src/services/userService.ts"]["detected_role"], "services")
        self.assertTrue(details["src/services/userService.ts"]["selection_reason"])
        self.assertTrue(all(item["was_read"] for item in result["selection_details"]))

    async def test_runtime_aware_selection_prevents_storybook_from_displacing_product(self):
        primary = [
            "apps/web/src/server.ts",
            "apps/web/app/api/v3/surveys/route.ts",
            "apps/web/modules/survey/editor/actions.ts",
            "apps/web/modules/auth/lib/auth.ts",
            "apps/web/modules/auth/lib/session.ts",
            "apps/web/modules/data/queries.ts",
            "apps/web/modules/billing/lib/stripe.ts",
            *[f"apps/web/app/api/v3/surveys/{index}/route.ts" for index in range(7)],
            *[f"apps/web/modules/survey/services/service-{index}.ts" for index in range(6)],
            *[f"apps/web/modules/data/models/model-{index}.ts" for index in range(5)],
            *[f"apps/web/modules/runtime/core-{index}.ts" for index in range(12)],
        ]
        auxiliary = [
            "apps/storybook/package.json",
            "apps/storybook/vite.config.ts",
            "apps/storybook/src/main.tsx",
            *[f"apps/storybook/src/stories/story-{index}.tsx" for index in range(12)],
        ]
        candidates = [
            "README.md",
            "pnpm-workspace.yaml",
            "package.json",
            "apps/web/package.json",
            *primary,
            *auxiliary,
        ]
        contents = {
            "README.md": "Formbricks is a survey platform for collecting product feedback.",
            "package.json": '{"name":"formbricks","scripts":{"start":"turbo run start"}}',
            "apps/web/package.json": (
                '{"name":"@formbricks/web","scripts":{"start":"next start"},'
                '"dependencies":{"@formbricks/database":"workspace:*"}}'
            ),
            "apps/storybook/package.json": '{"name":"@formbricks/storybook"}',
        }

        async def content_fetch(owner, repo, branch, path):
            del owner, repo, branch
            content = contents.get(path, "export const value = true;")
            return {"content": content, "size": len(content), "ok": True}

        with patch(
            "app.analyzers.file_reader.fetch_file_content",
            side_effect=content_fetch,
        ):
            result = await file_reader.read_important_files(
                "formbricks",
                "formbricks",
                "pinned",
                ["README.md", "package.json", "apps/storybook/src/main.tsx"],
                candidate_files=candidates,
                folders=["apps", "apps/web", "apps/storybook"],
            )

        details = result["selection_details"]
        self.assertEqual(result["primary_runtimes"], ["runtime:apps/web"])
        self.assertLessEqual(len(details), file_reader.MAX_FILES_TO_READ)
        self.assertGreaterEqual(
            sum(item["runtime_priority"] == "primary" for item in details),
            20,
        )
        self.assertLessEqual(
            sum(item["runtime_priority"] == "auxiliary" for item in details),
            file_reader.MAX_AUXILIARY_ARCHITECTURE_FILES,
        )
        selected = set(result["selected_paths"])
        self.assertIn("apps/web/app/api/v3/surveys/route.ts", selected)
        self.assertIn("apps/web/modules/auth/lib/auth.ts", selected)
        self.assertIn("apps/web/modules/billing/lib/stripe.ts", selected)
        self.assertNotIn("apps/storybook/src/main.tsx", selected)

    async def test_unanchored_primary_surface_receives_bounded_completion_reads(self):
        structural = [f"src/a{index:02d}/main.py" for index in range(21)]
        candidates = ["README.md", "package.json", *structural]
        contents = {
            "README.md": "Acme is a hosted server application.",
            "package.json": '{"name":"acme","scripts":{"start":"next start"}}',
            **{
                path: "def helper():\n    return 1\n"
                for path in structural
            },
            "src/a18/main.py": (
                "def main():\n"
                "    return start_server()\n\n"
                "if __name__ == '__main__':\n"
                "    main()\n"
            ),
        }

        async def content_fetch(owner, repo, branch, path):
            del owner, repo, branch
            content = contents[path]
            return {"content": content, "size": len(content), "ok": True}

        with patch(
            "app.analyzers.file_reader.fetch_file_content",
            side_effect=content_fetch,
        ):
            result = await file_reader.read_important_files(
                "owner",
                "acme",
                "pinned",
                ["README.md", "package.json"],
                candidate_files=candidates,
                folders=["src", *[f"src/a{index:02d}" for index in range(21)]],
            )

        completion = result["adaptive_acquisition"]["anchor_completion"]
        status = completion["surface_statuses"][0]
        self.assertEqual(status["status"], "verified")
        self.assertIn("src/a18/main.py", completion["files_read"])
        self.assertLessEqual(
            len(completion["files_read"]),
            file_reader.MAX_ANCHOR_COMPLETION_FILES_PER_SURFACE,
        )
        self.assertIn("src/a18/main.py", status["verified_anchor_paths"])

    async def test_runtime_aware_selection_favors_dbt_runtime_over_docs_frontend(self):
        candidates = [
            "README.md",
            "Cargo.toml",
            "pyproject.toml",
            "crates/dbt-main/Cargo.toml",
            "crates/dbt-runtime/Cargo.toml",
            "crates/dbt-python/Cargo.toml",
            "crates/dbt-parser/Cargo.toml",
            "crates/dbt-scheduler/Cargo.toml",
            "crates/dbt-adapter/Cargo.toml",
            "crates/dbt-main/src/main_impl.rs",
            "crates/dbt-python/python/dbt/cli/main.py",
            *[f"crates/dbt-main/src/runtime-{index}.rs" for index in range(9)],
            *[f"crates/dbt-runtime/src/task-{index}.rs" for index in range(9)],
            "crates/dbt-parser/src/dbt_project_config.rs",
            "crates/dbt-scheduler/src/schedule.rs",
            "crates/dbt-adapter/src/adapter.rs",
            "crates/dbt-docs-server/web/package.json",
            "crates/dbt-docs-server/web/src/main.tsx",
            *[f"crates/dbt-docs-server/web/src/search/result-{index}.ts" for index in range(14)],
        ]
        contents = {
            "README.md": "dbt Fusion is a fast dbt engine, parser, scheduler, and CLI runtime.",
            "Cargo.toml": '[workspace]\nmembers=["crates/dbt-main","crates/dbt-runtime"]',
            "crates/dbt-main/Cargo.toml": (
                '[package]\nname="dbt-main"\n[dependencies]\n'
                'dbt-parser={workspace=true}\ndbt-scheduler={workspace=true}\n'
                'dbt-adapter={workspace=true}'
            ),
            "crates/dbt-runtime/Cargo.toml": '[package]\nname="dbt-runtime"',
            "crates/dbt-python/Cargo.toml": '[package]\nname="dbt-python"',
            "crates/dbt-parser/Cargo.toml": '[package]\nname="dbt-parser"',
            "crates/dbt-scheduler/Cargo.toml": '[package]\nname="dbt-scheduler"',
            "crates/dbt-adapter/Cargo.toml": '[package]\nname="dbt-adapter"',
            "crates/dbt-docs-server/web/package.json": '{"name":"dbt-docs-web"}',
        }

        async def content_fetch(owner, repo, branch, path):
            del owner, repo, branch
            content = contents.get(path, "pub fn value() {}")
            return {"content": content, "size": len(content), "ok": True}

        with patch(
            "app.analyzers.file_reader.fetch_file_content",
            side_effect=content_fetch,
        ):
            result = await file_reader.read_important_files(
                "dbt-labs",
                "dbt-core",
                "pinned",
                ["README.md", "Cargo.toml", "crates/dbt-docs-server/web/src/main.tsx"],
                candidate_files=candidates,
                folders=["crates", "crates/dbt-main", "crates/dbt-docs-server"],
            )

        selected = set(result["selected_paths"])
        primary_roots = {
            item["root"] for item in result["runtime_candidates"] if item["primary"]
        }
        self.assertTrue(
            {"crates/dbt-main", "crates/dbt-runtime"}.issubset(primary_roots),
            primary_roots,
        )
        self.assertIn(
            "crates/dbt-python/python/dbt/cli/main.py",
            selected,
            (primary_roots, selected),
        )
        self.assertIn("crates/dbt-scheduler/src/schedule.rs", selected)
        self.assertIn("crates/dbt-parser/src/dbt_project_config.rs", selected)
        self.assertNotIn("crates/dbt-docs-server/web/src/main.tsx", selected)
        self.assertGreaterEqual(
            sum(item["runtime_priority"] == "primary" for item in result["selection_details"]),
            20,
        )

    async def test_runtime_aware_selection_favors_medusa_backend_over_admin_and_docs(self):
        candidates = [
            "README.md",
            "turbo.json",
            "package.json",
            "packages/medusa/package.json",
            "packages/medusa/src/index.ts",
            "packages/medusa/src/loaders/api.ts",
            "packages/medusa/src/api/middlewares.ts",
            "packages/medusa/src/utils/middlewares/authenticate-middleware.ts",
            "packages/medusa/src/core-flows/index.ts",
            "packages/medusa/src/modules/payment-stripe.ts",
            *[f"packages/medusa/src/api/store/resource-{index}/route.ts" for index in range(7)],
            *[f"packages/medusa/src/services/service-{index}.ts" for index in range(6)],
            *[f"packages/medusa/src/modules/module-{index}.ts" for index in range(10)],
            "packages/admin/dashboard/package.json",
            "packages/admin/dashboard/src/main.tsx",
            *[f"packages/admin/dashboard/src/pages/page-{index}.tsx" for index in range(10)],
            "www/package.json",
            *[f"www/apps/docs/page-{index}.mdx" for index in range(10)],
        ]
        contents = {
            "README.md": "Medusa is a commerce backend with APIs, workflows, modules, and payments.",
            "package.json": '{"name":"root","workspaces":["packages/*"]}',
            "packages/medusa/package.json": (
                '{"name":"@medusajs/medusa","dependencies":'
                '{"@medusajs/core-flows":"workspace:*"}}'
            ),
            "packages/admin/dashboard/package.json": '{"name":"@medusajs/admin"}',
            "www/package.json": '{"name":"medusa-docs"}',
        }

        async def content_fetch(owner, repo, branch, path):
            del owner, repo, branch
            content = contents.get(path, "export const value = true;")
            return {"content": content, "size": len(content), "ok": True}

        with patch(
            "app.analyzers.file_reader.fetch_file_content",
            side_effect=content_fetch,
        ):
            result = await file_reader.read_important_files(
                "medusajs",
                "medusa",
                "pinned",
                ["README.md", "package.json", "packages/admin/dashboard/src/main.tsx"],
                candidate_files=candidates,
                folders=["packages", "packages/medusa", "packages/admin", "www"],
            )

        selected = set(result["selected_paths"])
        self.assertIn("packages/medusa/src/index.ts", selected)
        self.assertIn("packages/medusa/src/loaders/api.ts", selected)
        self.assertIn("packages/medusa/src/api/middlewares.ts", selected)
        self.assertIn(
            "packages/medusa/src/utils/middlewares/authenticate-middleware.ts",
            selected,
        )
        self.assertIn("packages/medusa/src/modules/payment-stripe.ts", selected)
        self.assertNotIn("packages/admin/dashboard/src/main.tsx", selected)
        self.assertGreaterEqual(
            sum(item["runtime_priority"] == "primary" for item in result["selection_details"]),
            20,
        )

    async def test_ambiguous_surfaces_pause_then_scope_deep_acquisition(self):
        candidates = [
            "README.md",
            "package.json",
            "services/alpha/package.json",
            "services/alpha/src/server.ts",
            "services/alpha/src/service.ts",
            "services/beta/package.json",
            "services/beta/src/server.ts",
            "services/beta/src/service.ts",
            "docs/dev-server/package.json",
            "docs/dev-server/src/server.ts",
        ]
        contents = {
            "README.md": "Acme is a hosted backend platform.",
            "package.json": '{"name":"acme","private":true,"workspaces":["services/*","docs/*"]}',
            "services/alpha/package.json": '{"name":"alpha-server","scripts":{"start":"node src/server.ts"},"dependencies":{"express":"1"}}',
            "services/beta/package.json": '{"name":"beta-server","scripts":{"start":"node src/server.ts"},"dependencies":{"express":"1"}}',
            "docs/dev-server/package.json": '{"name":"docs-server","scripts":{"start":"node src/server.ts"},"dependencies":{"express":"1"}}',
            "services/alpha/src/server.ts": "import express from 'express'; export const app = express(); app.listen(3000);",
            "services/beta/src/server.ts": "import express from 'express'; export const app = express(); app.listen(3001);",
        }

        async def content_fetch(owner, repo, branch, path):
            del owner, repo, branch
            content = contents.get(path, "export function run() { return true; }")
            return {"content": content, "size": len(content), "ok": True}

        with patch(
            "app.analyzers.file_reader.fetch_file_content",
            side_effect=content_fetch,
        ):
            pending = await file_reader.read_important_files(
                "owner",
                "acme",
                "pinned",
                ["README.md", "package.json"],
                candidate_files=candidates,
                folders=["services", "services/alpha", "services/beta", "docs"],
            )

            self.assertEqual(
                pending["surface_selection"]["analysis_mode"],
                "surface_selection_required",
            )
            choices = pending["surface_selection"]["candidate_surfaces"]
            self.assertEqual(len(choices), 2)
            self.assertEqual(pending["adaptive_acquisition"]["deep_file_count"], 0)
            self.assertFalse(
                any("docs" in item["root"] for item in choices),
                choices,
            )

            selected_id = next(
                item["surface_id"] for item in choices if item["root"] == "services/beta"
            )
            scoped = await file_reader.read_important_files(
                "owner",
                "acme",
                "pinned",
                ["README.md", "package.json"],
                candidate_files=candidates,
                folders=["services", "services/alpha", "services/beta", "docs"],
                selected_surface_id=selected_id,
            )

        self.assertEqual(scoped["surface_selection"]["analysis_mode"], "automatic")
        self.assertEqual(scoped["primary_runtimes"], ["runtime:services/beta"])
        deep_details = [
            item for item in scoped["selection_details"] if item["selection_pass"] > 0
        ]
        self.assertTrue(deep_details)
        self.assertTrue(
            all(item.get("runtime_id") == "runtime:services/beta" for item in deep_details),
            deep_details,
        )
        scoped_paths = {item["path"] for item in scoped["files"]}
        self.assertIn("README.md", scoped_paths)
        self.assertIn("package.json", scoped_paths)
        self.assertIn("services/beta/package.json", scoped_paths)
        self.assertFalse(
            any(path.startswith("services/alpha/") for path in scoped_paths),
            scoped_paths,
        )
        evidence_ir = build_evidence_ir(
            scoped["files"],
            selection_details=scoped["selection_details"],
            known_paths=set(candidates),
        )
        flow_context = build_flow_ranking_context(
            scoped["files"],
            scoped["selection_details"],
            repository="owner/acme",
            anchor_model=scoped["_anchor_model_object"],
        )
        architecture = build_semantic_architecture(
            evidence_ir,
            flow_ranking_context=flow_context,
        )
        graph = build_evidence_architecture_graph(architecture, evidence_ir)
        professional = build_unified_professional_analysis(
            repository="owner/acme",
            ir=evidence_ir,
            architecture=architecture,
            graph=graph,
            read_files_content=scoped["files"],
            anchor_model=scoped["_anchor_model_object"],
            runtime_candidates=scoped["runtime_candidates"],
        )
        professional_payload = professional.to_dict()
        projected = json.dumps(
            {
                "components": architecture.to_dict(),
                "graph": graph.to_dict(),
                "capabilities": professional_payload["capabilities"],
                "important_files": professional_payload["important_files"],
                "start_here": professional_payload["start_here"],
                "architecture_summary": professional_payload["architecture_summary"],
                "concerns": professional_payload["concerns"],
                "limitations": professional_payload["limitations"],
            },
            sort_keys=True,
        )
        self.assertNotIn("services/alpha", projected)
        scoped_paths = {item["path"] for item in scoped["files"]}
        self.assertIn("README.md", scoped_paths)
        self.assertIn("package.json", scoped_paths)
        self.assertIn("services/beta/package.json", scoped_paths)
        self.assertFalse(
            any(path.startswith("services/alpha/") for path in scoped_paths),
            scoped_paths,
        )


if __name__ == "__main__":
    unittest.main()

import unittest

from app.analyzers.global_surface_adjudication import run_shadow_global_adjudication
from app.analyzers.repository_anchors import RepositoryIdentity, build_repository_anchor_model
from app.analyzers.repository_map_models import (
    PackageRuntimeEdge,
    PackageRuntimeNode,
    RepositoryMap,
)


def _node(
    root: str,
    kind: str,
    score: int,
    *,
    primary: bool = False,
    deployable: bool = False,
    public: bool = False,
    auxiliary: bool = False,
    entries: tuple[str, ...] = (),
    manifests: tuple[str, ...] = (),
    workspaces: tuple[str, ...] = (),
) -> PackageRuntimeNode:
    return PackageRuntimeNode(
        node_id=f"package:{root}",
        root=root,
        name=root.rsplit("/", 1)[-1] if root != "." else "acme",
        kind=kind,
        manifests=manifests,
        source_roots=((f"{root}/src" if root != "." else "src"),),
        languages={"TypeScript": 20},
        source_file_count=20,
        declared_entries=entries,
        workspace_members=workspaces,
        deployable=deployable,
        public=public,
        auxiliary=auxiliary,
        primary=primary,
        score=score,
    )


def _identity(kind: str = "application/product") -> RepositoryIdentity:
    return RepositoryIdentity(
        project_name="Acme",
        purpose="Acme is a collaborative product with a server and browser application.",
        project_kind=kind,
        runtime_surfaces=("frontend", "backend"),
        canonical_document_path="README.md",
        source_paths=("README.md", "package.json"),
        source_hierarchy=("canonical_root_document:README.md",),
        confidence="high",
    )


def _map(nodes, primary_ids, paths, edges=()) -> RepositoryMap:
    return RepositoryMap(
        repository="owner/acme",
        repository_kind="application/product",
        language_distribution={"TypeScript": 80},
        top_level_areas=(),
        packages=tuple(nodes),
        package_edges=tuple(edges),
        manifests=tuple(path for path in paths if path.endswith("package.json")),
        orientation_candidates=("README.md", "package.json"),
        structural_anchor_candidates=tuple(
            path for path in paths if path.endswith(("main.ts", "main.tsx"))
        ),
        primary_surface_ids=tuple(primary_ids),
        rejected_surface_ids=tuple(node.node_id for node in nodes if node.node_id not in primary_ids),
    )


class GlobalSurfaceAdjudicationTests(unittest.IsolatedAsyncioTestCase):
    def _ambiguous_fixture(self):
        root = _node(
            ".", "package/runtime", 80, manifests=("package.json",),
            workspaces=("apps/*", "packages/*"),
        )
        server = _node(
            "apps/server", "backend/API", 210, deployable=True,
            entries=("apps/server/src/main.ts",), manifests=("apps/server/package.json",),
        )
        web = _node(
            "apps/web", "frontend", 195, deployable=True,
            entries=("apps/web/src/main.tsx",), manifests=("apps/web/package.json",),
        )
        sdk = _node(
            "packages/sdk", "SDK", 225, primary=True, public=True,
            entries=("packages/sdk/src/index.ts",), manifests=("packages/sdk/package.json",),
        )
        known = {
            "README.md", "package.json", "apps/server/package.json",
            "apps/server/src/main.ts", "apps/web/package.json", "apps/web/src/main.tsx",
            "packages/sdk/package.json", "packages/sdk/src/index.ts",
        }
        edges = (
            PackageRuntimeEdge(root.node_id, server.node_id, "workspace_contains", "package.json", "apps/*"),
            PackageRuntimeEdge(root.node_id, web.node_id, "workspace_contains", "package.json", "apps/*"),
            PackageRuntimeEdge(root.node_id, sdk.node_id, "workspace_contains", "package.json", "packages/*"),
        )
        mapped = _map([sdk, server, web, root], [sdk.node_id], known, edges)
        identity = _identity()
        anchors = build_repository_anchor_model(
            identity,
            [
                {
                    "path": "apps/server/src/main.ts",
                    "content": "import { NestFactory } from '@nestjs/core';\nNestFactory.create(AppModule);\n",
                },
                {
                    "path": "apps/web/src/main.tsx",
                    "content": "import { createRoot } from 'react-dom/client';\ncreateRoot(el).render(<App />);\n",
                },
            ],
            known,
            [
                {"runtime_id": "runtime:apps/server", "root": "apps/server", "primary": False, "score": 210},
                {"runtime_id": "runtime:apps/web", "root": "apps/web", "primary": False, "score": 195},
                {"runtime_id": "runtime:packages/sdk", "root": "packages/sdk", "primary": True, "score": 225},
            ],
        )
        return mapped, identity, anchors, known, root, server, web, sdk

    async def test_one_global_comparison_replaces_auxiliary_sdk_with_product_runtimes(self):
        mapped, identity, anchors, known, root, server, web, sdk = self._ambiguous_fixture()
        calls = 0

        async def adjudicator(request):
            nonlocal calls
            calls += 1
            ids = {item["root"]: item["id"] for item in request["candidate_surfaces"]}
            return {
                "primary_surfaces": [ids["apps/server"], ids["apps/web"]],
                "secondary_surfaces": [ids["."]],
                "auxiliary_surfaces": [ids["packages/sdk"]],
                "ranking_reasons": [
                    {
                        "surface": ids["apps/server"],
                        "reason": "The server is a deployable product runtime.",
                        "evidence_paths": ["apps/server/package.json", "apps/server/src/main.ts"],
                    },
                    {
                        "surface": ids["apps/web"],
                        "reason": "The browser application is a deployable product runtime.",
                        "evidence_paths": ["apps/web/package.json", "apps/web/src/main.tsx"],
                    },
                    {
                        "surface": ids["."],
                        "reason": "The root is the workspace aggregator.",
                        "evidence_paths": ["package.json"],
                    },
                    {
                        "surface": ids["packages/sdk"],
                        "reason": "The SDK is public but secondary to the application identity.",
                        "evidence_paths": ["packages/sdk/package.json"],
                    },
                ],
                "contradictions": [
                    {
                        "surface": ids["packages/sdk"],
                        "claim": "The SDK score conflicts with the product identity.",
                        "evidence_paths": ["packages/sdk/package.json"],
                    }
                ],
                "evidence_requiring_verification": [
                    {
                        "surface": ids["apps/server"],
                        "path": "apps/server/src/main.ts",
                        "evidence_type": "runtime_entry",
                        "anchor_type": "",
                    },
                    {
                        "surface": ids["apps/web"],
                        "path": "apps/web/src/main.tsx",
                        "evidence_type": "runtime_entry",
                        "anchor_type": "",
                    },
                ],
                "confidence": "high",
            }

        result = await run_shadow_global_adjudication(
            "owner/acme", mapped, identity, anchors, known, adjudicator,
        )

        self.assertEqual(calls, 1)
        self.assertTrue(result.ambiguity.triggered)
        self.assertEqual(set(result.assisted_surface_ids), {server.node_id, web.node_id})
        self.assertNotIn(sdk.node_id, result.assisted_surface_ids)
        self.assertEqual(result.secondary_surface_ids, (root.node_id,))
        self.assertTrue(result.adjudication.valid)
        self.assertEqual(len(result.adjudication.verified_evidence), 2)
        self.assertFalse(result.production_changed)
        self.assertEqual(result.adjudicator_tool_calls, 0)

    async def test_clear_repository_skips_adjudication(self):
        entry = _node(
            ".", "CLI", 250, primary=True, deployable=True,
            entries=("src/main.ts",), manifests=("package.json",),
        )
        known = {"README.md", "package.json", "src/main.ts"}
        mapped = _map([entry], [entry.node_id], known)
        identity = _identity("CLI")
        anchors = build_repository_anchor_model(
            identity,
            [{"path": "src/main.ts", "content": "new Command().parse();\n"}],
            known,
            [{"runtime_id": "runtime:.", "root": ".", "primary": True, "score": 250}],
        )

        async def should_not_run(_request):
            self.fail("clear repository called the adjudicator")

        result = await run_shadow_global_adjudication(
            "owner/acme", mapped, identity, anchors, known, should_not_run,
        )

        self.assertFalse(result.ambiguity.triggered)
        self.assertEqual(result.adjudicator_calls, 0)
        self.assertEqual(result.assisted_surface_ids, result.baseline_surface_ids)

    async def test_unverified_or_incomplete_output_fails_closed(self):
        mapped, identity, anchors, known, _, _, _, _ = self._ambiguous_fixture()

        async def adjudicator(request):
            return {
                "primary_surfaces": ["package:invented"],
                "secondary_surfaces": [],
                "auxiliary_surfaces": [],
                "ranking_reasons": [
                    {
                        "surface": "package:invented",
                        "reason": "Invented runtime.",
                        "evidence_paths": ["invented/main.ts"],
                    }
                ],
                "contradictions": [],
                "evidence_requiring_verification": [
                    {
                        "surface": "package:invented",
                        "path": "invented/main.ts",
                        "evidence_type": "runtime_entry",
                        "anchor_type": "",
                    }
                ],
                "confidence": "high",
                "architecture": {"edges": ["invented"]},
            }

        result = await run_shadow_global_adjudication(
            "owner/acme", mapped, identity, anchors, known, adjudicator,
        )

        self.assertEqual(result.assisted_surface_ids, result.baseline_surface_ids)
        self.assertFalse(result.adjudication.valid)
        self.assertFalse(result.production_changed)
        self.assertEqual(result.adjudication.verified_evidence, ())


if __name__ == "__main__":
    unittest.main()

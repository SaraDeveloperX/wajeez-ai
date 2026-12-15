import asyncio
import unittest

from app.analyzers.repository_anchors import (
    RepositoryIdentity,
    build_repository_anchor_model,
)
from app.analyzers.repository_map_models import (
    PackageRuntimeEdge,
    PackageRuntimeNode,
    RepositoryMap,
)
from app.analyzers.shadow_surface_exploration import (
    MAX_EXPLORE_WORKERS,
    assess_surface_ambiguity,
    run_shadow_surface_exploration,
)


def _node(
    root: str,
    kind: str,
    score: int,
    *,
    primary: bool = False,
    deployable: bool = False,
    public: bool = False,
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
        primary=primary,
        score=score,
    )


def _identity(kind: str = "application/product") -> RepositoryIdentity:
    return RepositoryIdentity(
        project_name="Acme",
        purpose="Acme is a collaborative web product with a server and browser application.",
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
        language_distribution={"TypeScript": 60},
        top_level_areas=(),
        packages=tuple(nodes),
        package_edges=tuple(edges),
        manifests=tuple(path for path in paths if path.endswith("package.json")),
        orientation_candidates=("README.md", "package.json"),
        structural_anchor_candidates=tuple(
            path for path in paths if path.endswith(("main.ts", "main.tsx", "index.ts"))
        ),
        primary_surface_ids=tuple(primary_ids),
        rejected_surface_ids=tuple(node.node_id for node in nodes if node.node_id not in primary_ids),
    )


class ShadowSurfaceGateTests(unittest.TestCase):
    def test_clear_single_package_repository_uses_zero_workers(self):
        entry = "src/main.ts"
        node = _node(
            ".", "CLI", 250, primary=True, deployable=True,
            entries=(entry,), manifests=("package.json",),
        )
        mapped = _map([node], [node.node_id], {"README.md", "package.json", entry})
        identity = _identity("CLI")
        anchor_model = build_repository_anchor_model(
            identity,
            [{"path": entry, "content": "import { Command } from 'commander';\nnew Command().parse();\n"}],
            {"README.md", "package.json", entry},
            [{"runtime_id": "runtime:.", "root": ".", "primary": True, "score": 250}],
        )

        gate = assess_surface_ambiguity(mapped, identity, anchor_model)

        self.assertFalse(gate.triggered)
        self.assertEqual(gate.candidate_surface_ids, ())


class ShadowSurfaceExplorationTests(unittest.IsolatedAsyncioTestCase):
    def _ambiguous_fixture(self):
        server_entry = "apps/server/src/main.ts"
        web_entry = "apps/web/src/main.tsx"
        sdk_entry = "packages/sdk/src/index.ts"
        root = _node(
            ".", "package/runtime", 80, manifests=("package.json",),
            workspaces=("apps/*", "packages/*"),
        )
        server = _node(
            "apps/server", "backend/API", 220, primary=True, deployable=True,
            entries=(server_entry,), manifests=("apps/server/package.json",),
        )
        web = _node(
            "apps/web", "frontend", 205, deployable=True,
            entries=(web_entry,), manifests=("apps/web/package.json",),
        )
        sdk = _node(
            "packages/sdk", "SDK", 175, public=True,
            entries=(sdk_entry,), manifests=("packages/sdk/package.json",),
        )
        known = {
            "README.md", "package.json", server_entry, web_entry, sdk_entry,
            "apps/server/package.json", "apps/web/package.json", "packages/sdk/package.json",
        }
        edges = (
            PackageRuntimeEdge(root.node_id, server.node_id, "workspace_contains", "package.json", "apps/*"),
            PackageRuntimeEdge(root.node_id, web.node_id, "workspace_contains", "package.json", "apps/*"),
            PackageRuntimeEdge(root.node_id, sdk.node_id, "workspace_contains", "package.json", "packages/*"),
        )
        mapped = _map([server, web, sdk, root], [server.node_id], known, edges)
        identity = _identity()
        contents = {
            server_entry: "import { NestFactory } from '@nestjs/core';\nNestFactory.create(AppModule);\n",
            web_entry: "import { createRoot } from 'react-dom/client';\ncreateRoot(el).render(<App />);\n",
            sdk_entry: "export { Client } from './client';\n",
        }
        anchor_model = build_repository_anchor_model(
            identity,
            [{"path": server_entry, "content": contents[server_entry]}],
            known,
            [
                {"runtime_id": "runtime:apps/server", "root": "apps/server", "primary": True, "score": 220},
                {"runtime_id": "runtime:apps/web", "root": "apps/web", "primary": False, "score": 205},
            ],
        )
        return mapped, identity, anchor_model, known, contents, server, web, sdk

    async def test_ambiguous_candidates_run_in_parallel_and_verified_frontend_is_added(self):
        mapped, identity, anchor_model, known, contents, server, web, sdk = self._ambiguous_fixture()
        active = 0
        maximum_active = 0

        async def worker(request):
            nonlocal active, maximum_active
            active += 1
            maximum_active = max(maximum_active, active)
            await asyncio.sleep(0.01)
            active -= 1
            surface = request["candidate_surface"]
            role = surface["deterministic_kind"]
            entry = surface["declared_entries"][0] if surface["declared_entries"] else surface["manifests"][0]
            anchor_type = {
                "backend/API": "server_startup",
                "frontend": "user_facing_web_runtime",
                "SDK": "public_library_api",
                "package/runtime": "public_library_api",
            }[role]
            return {
                "surface": surface["id"],
                "proposed_role": role,
                "evidence_to_verify": [
                    {"path": entry, "evidence_type": "runtime_entry", "claim": "resolved runtime entry"}
                ],
                "expected_anchors": [{"path": entry, "anchor_type": anchor_type}],
                "contradictions": [],
                "confidence": "high",
            }

        async def loader(paths):
            return [{"path": path, "content": contents.get(path, "")} for path in paths]

        result = await run_shadow_surface_exploration(
            "owner/acme",
            mapped,
            identity,
            anchor_model,
            [{"path": "README.md", "content": identity.purpose}],
            known,
            worker,
            path_sizes={path: len(content) for path, content in contents.items()},
            path_loader=loader,
        )

        self.assertTrue(result.ambiguity.triggered)
        self.assertGreaterEqual(maximum_active, 2)
        self.assertLessEqual(result.worker_count, MAX_EXPLORE_WORKERS)
        self.assertIn(server.node_id, result.assisted_surface_ids)
        self.assertIn(web.node_id, result.assisted_surface_ids)
        self.assertFalse(result.production_changed)
        self.assertEqual(result.worker_tool_calls, 0)

    async def test_invalid_paths_and_unlicensed_anchor_claims_are_rejected(self):
        mapped, identity, anchor_model, known, contents, _, _, _ = self._ambiguous_fixture()

        async def worker(request):
            return {
                "surface": request["candidate_surface"]["id"],
                "proposed_role": "backend/API",
                "evidence_to_verify": [
                    {"path": "invented/server.ts", "evidence_type": "runtime_entry", "claim": "server"}
                ],
                "expected_anchors": [
                    {"path": "invented/server.ts", "anchor_type": "server_startup"}
                ],
                "contradictions": [
                    {"claim": "invented contradiction", "evidence_paths": ["invented/server.ts"]}
                ],
                "confidence": "high",
            }

        result = await run_shadow_surface_exploration(
            "owner/acme", mapped, identity, anchor_model, [], known, worker,
            path_sizes={}, path_loader=None,
        )

        self.assertTrue(result.proposals)
        self.assertTrue(all(not item.eligible for item in result.proposals))
        self.assertTrue(all(not item.verified_anchors for item in result.proposals))
        self.assertEqual(result.assisted_surface_ids, result.baseline_surface_ids)
        self.assertEqual(result.verification_read_calls, 0)

    async def test_worker_confidence_cannot_override_deterministic_role_contract(self):
        mapped, identity, anchor_model, known, _, _, _, _ = self._ambiguous_fixture()

        async def worker(request):
            manifest = request["candidate_surface"]["manifests"][0]
            return {
                "surface": request["candidate_surface"]["id"],
                "proposed_role": "worker",
                "evidence_to_verify": [
                    {"path": manifest, "evidence_type": "manifest", "claim": "worker runtime"}
                ],
                "expected_anchors": [],
                "contradictions": [],
                "confidence": "high",
            }

        result = await run_shadow_surface_exploration(
            "owner/acme", mapped, identity, anchor_model, [], known, worker,
        )

        self.assertTrue(all(not item.role_verified for item in result.proposals))
        self.assertEqual(result.assisted_surface_ids, result.baseline_surface_ids)


if __name__ == "__main__":
    unittest.main()

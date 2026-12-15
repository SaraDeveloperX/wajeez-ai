import unittest
from dataclasses import replace
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException
from app.analyzers.repository_map_models import PackageRuntimeNode, RepositoryMap
from app.analyzers.surface_selection import (
    SurfaceSelectionError,
    derive_surface_selection,
    scope_repository_map,
)
from app.api import analyze as analyze_module
from app.schemas.analyze_schema import AnalyzeRequest


def _node(
    root: str,
    name: str,
    *,
    primary: bool = False,
    auxiliary: bool = False,
) -> PackageRuntimeNode:
    return PackageRuntimeNode(
        node_id=f"package:{root}",
        root=root,
        name=name,
        kind="backend/API",
        manifests=(f"{root}/package.json",),
        source_roots=(f"{root}/src",),
        languages={"TypeScript": 4},
        source_file_count=4,
        scripts=("start",),
        declared_entries=(f"{root}/src/server.ts",),
        deployable=True,
        public=False,
        auxiliary=auxiliary,
        primary=primary,
        surface_class=(
            "auxiliary_tooling"
            if auxiliary
            else "primary_product"
            if primary
            else "secondary_supporting"
        ),
        score=200,
    )


class SurfaceSelectionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.alpha = _node("services/alpha", "alpha-server", primary=True)
        self.beta = _node("services/beta", "beta-server")
        self.docs = _node("docs/dev-server", "docs-server", auxiliary=True)
        self.known = {
            "services/alpha/package.json",
            "services/alpha/src/server.ts",
            "services/beta/package.json",
            "services/beta/src/server.ts",
            "docs/dev-server/package.json",
            "docs/dev-server/src/server.ts",
        }
        self.items = [
            {
                "path": "services/alpha/package.json",
                "content": '{"name":"alpha-server","scripts":{"start":"node src/server.ts"}}',
            },
            {
                "path": "services/beta/package.json",
                "content": '{"name":"beta-server","scripts":{"start":"node src/server.ts"}}',
            },
            {
                "path": "docs/dev-server/package.json",
                "content": '{"name":"docs-server","scripts":{"start":"node src/server.ts"}}',
            },
        ]

    def _map(self) -> RepositoryMap:
        return RepositoryMap(
            repository="owner/acme",
            repository_kind="application/product",
            language_distribution={"TypeScript": 12},
            top_level_areas=(),
            packages=(self.alpha, self.beta, self.docs),
            package_edges=(),
            manifests=tuple(sorted(path for path in self.known if path.endswith("package.json"))),
            orientation_candidates=tuple(sorted(path for path in self.known if path.endswith("package.json"))),
            structural_anchor_candidates=(),
            primary_surface_ids=(self.alpha.node_id,),
            secondary_surface_ids=(self.beta.node_id,),
            auxiliary_surface_ids=(self.docs.node_id,),
            rejected_surface_ids=(self.beta.node_id, self.docs.node_id),
            surface_uncertainties=(
                {
                    "kind": "indistinguishable_same_role_surfaces",
                    "candidate_ids": [self.alpha.node_id, self.beta.node_id, self.docs.node_id],
                    "reason": "Comparable verified server surfaces remain tied.",
                },
            ),
        )

    def test_verified_same_role_ambiguity_requires_selection(self) -> None:
        decision = derive_surface_selection(self._map(), self.items, self.known)

        self.assertEqual(decision.analysis_mode, "surface_selection_required")
        self.assertEqual(
            {item.surface_id for item in decision.candidate_surfaces},
            {self.alpha.node_id, self.beta.node_id},
        )
        self.assertNotIn(
            self.docs.node_id,
            {item.surface_id for item in decision.candidate_surfaces},
        )
        self.assertTrue(
            all(item.verified_anchors for item in decision.candidate_surfaces)
        )
        self.assertTrue(
            all("Backend / API" in item.label for item in decision.candidate_surfaces)
        )

    def test_selected_surface_scopes_deep_runtime_ownership(self) -> None:
        decision = derive_surface_selection(
            self._map(),
            self.items,
            self.known,
            selected_surface_id=self.beta.node_id,
        )
        scoped = scope_repository_map(self._map(), self.beta.node_id)

        self.assertEqual(decision.analysis_mode, "automatic")
        self.assertEqual(decision.selected_surface_id, self.beta.node_id)
        self.assertEqual(scoped.primary_surface_ids, (self.beta.node_id,))
        self.assertEqual(
            [item.node_id for item in scoped.packages if item.primary],
            [self.beta.node_id],
        )
        self.assertEqual(
            next(item for item in scoped.packages if item.node_id == self.alpha.node_id).surface_class,
            "secondary_supporting",
        )

    def test_unverified_or_invalid_choices_fail_closed(self) -> None:
        items = [item for item in self.items if "beta" not in item["path"]]
        automatic = derive_surface_selection(self._map(), items, self.known)
        self.assertEqual(automatic.analysis_mode, "automatic")
        self.assertEqual(automatic.candidate_surfaces, ())

        with self.assertRaises(SurfaceSelectionError):
            derive_surface_selection(
                self._map(),
                self.items,
                self.known,
                selected_surface_id=self.docs.node_id,
            )

    def test_unrelated_one_sided_uncertainties_are_not_combined(self) -> None:
        unanchored_primary = _node("services/engine", "engine", primary=True)
        repository_map = replace(
            self._map(),
            packages=(unanchored_primary, self.alpha, self.beta, self.docs),
            primary_surface_ids=(unanchored_primary.node_id,),
            secondary_surface_ids=(self.alpha.node_id, self.beta.node_id),
            surface_uncertainties=(
                {
                    "kind": "indistinguishable_same_role_surfaces",
                    "candidate_ids": [unanchored_primary.node_id, self.alpha.node_id],
                },
                {
                    "kind": "indistinguishable_same_role_surfaces",
                    "candidate_ids": [unanchored_primary.node_id, self.beta.node_id],
                },
            ),
        )
        decision = derive_surface_selection(repository_map, self.items, self.known)

        self.assertEqual(decision.analysis_mode, "automatic")
        self.assertEqual(decision.candidate_surfaces, ())


class SurfaceSelectionApiTests(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    async def _metadata(owner: str, repo: str) -> dict:
        return {
            "name": repo,
            "full_name": f"{owner}/{repo}",
            "description": "A hosted backend platform.",
            "language": "TypeScript",
            "private": False,
            "default_branch": "main",
            "canonical_owner": owner,
            "canonical_repo": repo,
        }

    @staticmethod
    async def _tree(owner: str, repo: str, branch: str) -> dict:
        del owner, repo, branch
        return {
            "tree": [
                {"path": "README.md", "type": "blob", "size": 32},
                {"path": "package.json", "type": "blob", "size": 64},
                {"path": "services/alpha/package.json", "type": "blob", "size": 64},
                {"path": "services/alpha/src/server.ts", "type": "blob", "size": 64},
                {"path": "services/beta/package.json", "type": "blob", "size": 64},
                {"path": "services/beta/src/server.ts", "type": "blob", "size": 64},
            ],
            "truncated": False,
        }

    async def test_api_returns_orientation_without_starting_deep_analysis(self) -> None:
        observed: dict[str, object] = {}

        async def fake_read(owner, repo, branch, important_files, **context):
            del owner, repo, branch, important_files
            observed.update(context)
            return {
                "selected_paths": ["README.md", "package.json"],
                "files": [
                    {
                        "path": "README.md",
                        "size": 32,
                        "language_hint": "markdown",
                        "content_preview": "A hosted backend platform.",
                        "content": "A hosted backend platform.",
                    },
                    {
                        "path": "package.json",
                        "size": 64,
                        "language_hint": "json",
                        "content_preview": '{"name":"acme"}',
                        "content": '{"name":"acme"}',
                    },
                ],
                "skipped": [],
                "repository_identity": {
                    "purpose": "A hosted backend platform.",
                    "confidence": "high",
                    "source_paths": ["README.md", "missing.md"],
                },
                "surface_selection": {
                    "analysis_mode": "surface_selection_required",
                    "candidate_surfaces": [
                        {
                            "surface_id": "package:services/alpha",
                            "label": "Alpha - Backend / API application",
                            "product_role": "Backend / API application",
                            "root": "services/alpha",
                            "verified_anchors": [
                                {
                                    "path": "services/alpha/src/server.ts",
                                    "anchor_type": "manifest_script",
                                    "evidence": "services/alpha/package.json:start",
                                }
                            ],
                            "reason": "Verified application entry.",
                            "confidence": "high",
                        },
                        {
                            "surface_id": "package:services/beta",
                            "label": "Beta - Backend / API application",
                            "product_role": "Backend / API application",
                            "root": "services/beta",
                            "verified_anchors": [
                                {
                                    "path": "services/beta/src/server.ts",
                                    "anchor_type": "manifest_script",
                                    "evidence": "services/beta/package.json:start",
                                }
                            ],
                            "reason": "Verified application entry.",
                            "confidence": "high",
                        },
                    ],
                    "reason": "Comparable verified product surfaces remain ambiguous.",
                    "confidence": "medium",
                },
                "adaptive_acquisition": {
                    "status": "awaiting_surface_selection",
                    "deep_file_count": 0,
                },
            }

        with (
            patch.object(analyze_module, "fetch_github_metadata", side_effect=self._metadata),
            patch.object(analyze_module, "fetch_file_tree", side_effect=self._tree),
            patch.object(analyze_module, "read_important_files", side_effect=fake_read),
            patch.object(
                analyze_module,
                "build_repository_code_index",
                new=AsyncMock(return_value={"metrics": {}, "files": [], "symbols": [], "relationships": []}),
            ),
        ):
            result = await analyze_module.analyze_repo(
                AnalyzeRequest(github_url="https://github.com/owner/acme")
            )

        self.assertEqual(result.analysis_mode, "surface_selection_required")
        self.assertEqual(len(result.surface_selection.candidate_surfaces), 2)
        self.assertEqual(result.project_brief.evidence_files, ["README.md"])
        self.assertIsNone(result.professional_analysis)
        self.assertIsNone(observed.get("selected_surface_id"))
        self.assertTrue(result.ingestion_summary.ai_analysis_skipped)

    async def test_api_rejects_an_unverified_surface_identifier(self) -> None:
        async def fake_read(*args, **kwargs):
            del args, kwargs
            raise SurfaceSelectionError("The requested product surface is not verified.")

        with (
            patch.object(analyze_module, "fetch_github_metadata", side_effect=self._metadata),
            patch.object(analyze_module, "fetch_file_tree", side_effect=self._tree),
            patch.object(analyze_module, "read_important_files", side_effect=fake_read),
        ):
            with self.assertRaises(HTTPException) as raised:
                await analyze_module.analyze_repo(
                    AnalyzeRequest(
                        github_url="https://github.com/owner/acme",
                        surface_id="package:docs/dev-server",
                    )
                )

        self.assertEqual(raised.exception.status_code, 422)


if __name__ == "__main__":
    unittest.main()

import unittest
from unittest.mock import patch

from app.analyzers import file_reader
from app.analyzers.repository_anchors import (
    RepositoryIdentity,
    build_repository_anchor_model,
    build_repository_identity,
    manifest_anchor_bindings,
)
from app.analyzers.repository_map import build_repository_map, primary_runtime_records


class RepositoryMapTests(unittest.TestCase):
    def test_full_tree_product_surfaces_outrank_auxiliary_sdk_cli(self):
        known = {
            "README.md",
            "package.json",
            "apps/server/package.json",
            "apps/server/src/server.ts",
            "apps/server/src/auth/session.ts",
            "apps/web/package.json",
            "apps/web/src/main.tsx",
            "packages/sdk/package.json",
            "packages/sdk/src/cli.ts",
            "packages/shared/package.json",
            "packages/shared/src/index.ts",
        }
        items = [
            {
                "path": "README.md",
                "content": "# Atlas CRM\nAtlas is a customer relationship product with a web application and API server.",
            },
            {
                "path": "package.json",
                "content": '{"name":"atlas","private":true,"workspaces":["apps/*","packages/*"]}',
            },
            {
                "path": "apps/server/package.json",
                "content": '{"name":"@atlas/server","scripts":{"start":"node src/server.ts"},"dependencies":{"express":"1","@atlas/shared":"workspace:*"}}',
            },
            {
                "path": "apps/web/package.json",
                "content": '{"name":"@atlas/web","scripts":{"start":"next start"},"dependencies":{"next":"1","react":"1"}}',
            },
            {
                "path": "packages/sdk/package.json",
                "content": '{"name":"@atlas/sdk","bin":{"atlas":"./src/cli.ts"}}',
            },
            {
                "path": "packages/shared/package.json",
                "content": '{"name":"@atlas/shared","exports":"./src/index.ts"}',
            },
        ]
        preliminary = build_repository_map("owner/atlas", known, orientation_items=items)
        identity = build_repository_identity("owner/atlas", items, known)
        mapped = build_repository_map(
            "owner/atlas", known, orientation_items=items, repository_identity=identity
        )

        primary_roots = {node.root for node in mapped.primary_surfaces}
        self.assertEqual(identity.project_kind, "application/product")
        self.assertTrue(
            {"apps/server", "apps/web"}.issubset(primary_roots),
            [(node.root, node.kind, node.score, node.primary, node.score_reasons) for node in mapped.packages],
        )
        self.assertNotIn("packages/sdk", primary_roots)
        self.assertGreaterEqual(len(preliminary.packages), 5)
        self.assertTrue(
            any(
                edge.relationship_type == "manifest_dependency"
                and edge.source == "package:apps/server"
                and edge.target == "package:packages/shared"
                for edge in mapped.package_edges
            )
        )

    def test_native_entry_is_mapped_for_orientation_without_semantic_architecture(self):
        known = {"README.md", "go.mod", "cmd/acme/main.go", "internal/service/service.go"}
        items = [
            {"path": "README.md", "content": "# Acme\nAcme is a command-line task runner."},
            {"path": "go.mod", "content": "module example.com/acme\n"},
        ]
        mapped = build_repository_map("owner/acme", known, orientation_items=items)

        self.assertIn("cmd/acme/main.go", mapped.structural_anchor_candidates)
        self.assertTrue(
            any("cmd/acme/main.go" in node.declared_entries for node in mapped.packages)
        )

    def test_native_product_command_outranks_release_commands(self):
        known = {
            "go.mod",
            "cmd/acme/acme.go",
            "cmd/release/main.go",
            "cmd/release/notes.go",
        }
        items = [{"path": "go.mod", "content": "module example.com/acme\n"}]
        mapped = build_repository_map("owner/acme", known, orientation_items=items)

        self.assertIn("cmd/acme/acme.go", mapped.structural_anchor_candidates)
        self.assertNotIn("cmd/release/main.go", mapped.structural_anchor_candidates)
        self.assertNotIn("cmd/release/notes.go", mapped.structural_anchor_candidates)

    def test_cargo_dependency_paths_do_not_become_binary_entries(self):
        known = {
            "Cargo.toml",
            "crates/tool/Cargo.toml",
            "crates/tool/src/main.rs",
            "crates/tool/tests/serde.rs",
        }
        items = [
            {
                "path": "crates/tool/Cargo.toml",
                "content": (
                    '[package]\nname="tool"\n'
                    '[dev-dependencies.fixture]\npath="tests/serde.rs"\n'
                ),
            }
        ]
        mapped = build_repository_map("owner/tool", known, orientation_items=items)
        node = next(item for item in mapped.packages if item.root == "crates/tool")

        self.assertIn("crates/tool/src/main.rs", node.declared_entries)
        self.assertNotIn("crates/tool/tests/serde.rs", node.declared_entries)

    def test_cli_main_package_outranks_specialized_helper_binary(self):
        known = {
            "Cargo.toml",
            "crates/acme-main/Cargo.toml",
            "crates/acme-main/src/main.rs",
            "crates/acme-adapter/Cargo.toml",
            "crates/acme-adapter/src/bin/sync.rs",
        }
        items = [
            {
                "path": "Cargo.toml",
                "content": '[workspace]\nmembers=["crates/acme-main","crates/acme-adapter"]\n',
            },
            {
                "path": "crates/acme-main/Cargo.toml",
                "content": '[package]\nname="acme-main"\n[[bin]]\npath="src/main.rs"\n',
            },
            {
                "path": "crates/acme-adapter/Cargo.toml",
                "content": '[package]\nname="acme-adapter"\n[[bin]]\npath="src/bin/sync.rs"\n',
            },
        ]
        identity = RepositoryIdentity(
            project_name="Acme",
            purpose="Acme is a command-line package manager.",
            project_kind="CLI",
            runtime_surfaces=("cli", "native package/runtime"),
            canonical_document_path="README.md",
            source_paths=(),
            source_hierarchy=(),
            confidence="high",
            limitations=(),
        )
        mapped = build_repository_map(
            "owner/acme", known, orientation_items=items, repository_identity=identity
        )

        self.assertEqual(mapped.primary_surfaces[0].root, "crates/acme-main")

    def test_native_server_binary_outranks_same_name_library_package(self):
        known = {
            "Cargo.toml",
            "crates/relay/Cargo.toml",
            "crates/relay/src/lib.rs",
            "crates/relay-server/Cargo.toml",
            "crates/relay-server/src/main.rs",
        }
        items = [
            {
                "path": "Cargo.toml",
                "content": '[workspace]\nmembers=["crates/relay","crates/relay-server"]\n',
            },
            {"path": "crates/relay/Cargo.toml", "content": '[package]\nname="relay"\n'},
            {
                "path": "crates/relay-server/Cargo.toml",
                "content": '[package]\nname="relay-server"\n[[bin]]\npath="src/main.rs"\n',
            },
        ]
        identity = RepositoryIdentity(
            project_name="Relay",
            purpose="Relay is an event ingestion backend service.",
            project_kind="backend/API",
            runtime_surfaces=("native package/runtime",),
            canonical_document_path="README.md",
            source_paths=(),
            source_hierarchy=(),
            confidence="high",
            limitations=(),
        )
        mapped = build_repository_map(
            "owner/relay", known, orientation_items=items, repository_identity=identity
        )

        self.assertEqual(mapped.primary_surfaces[0].root, "crates/relay-server")

    def test_hidden_top_level_paths_keep_their_leading_dot(self):
        known = {
            ".devcontainer/docker-compose.yml",
            ".worktree-container/docker-compose.yml",
            "README.md",
        }
        mapped = build_repository_map("owner/tool", known)

        mapped_paths = {
            path
            for area in mapped.top_level_areas
            for path in area.manifests
        } | set(mapped.orientation_candidates)
        self.assertNotIn("devcontainer/docker-compose.yml", mapped_paths)
        self.assertNotIn("worktree-container/docker-compose.yml", mapped_paths)
        self.assertNotIn(".devcontainer/docker-compose.yml", mapped.orientation_candidates)
        self.assertNotIn(".worktree-container/docker-compose.yml", mapped.orientation_candidates)
        self.assertIn(".devcontainer", {area.path for area in mapped.top_level_areas})

    def test_subpath_export_is_metadata_not_a_primary_entry(self):
        known = {
            "package.json",
            "src/index.ts",
            "src/version.ts",
        }
        items = [
            {
                "path": "package.json",
                "content": (
                    '{"name":"acme","exports":{'
                    '".":"./src/index.ts","./version":"./src/version.ts"}}'
                ),
            }
        ]
        mapped = build_repository_map("owner/acme", known, orientation_items=items)
        node = next(item for item in mapped.packages if item.root == ".")
        bindings = manifest_anchor_bindings(items, known)

        self.assertIn("src/index.ts", node.declared_entries)
        self.assertNotIn("src/version.ts", node.declared_entries)
        self.assertEqual(
            [record["path"] for record in bindings["package.json"]],
            ["src/index.ts"],
        )

    def test_bare_manifest_bin_path_resolves_as_local_entry(self):
        known = {"package.json", "cli.js"}
        items = [
            {
                "path": "package.json",
                "content": '{"name":"acme","bin":{"acme":"cli.js"}}',
            }
        ]
        mapped = build_repository_map("owner/acme", known, orientation_items=items)
        bindings = manifest_anchor_bindings(items, known)

        self.assertIn("cli.js", mapped.packages[0].declared_entries)
        self.assertEqual(bindings["package.json"][0]["path"], "cli.js")

    def test_backend_framework_dependency_outweighs_frontend_asset_dependency(self):
        known = {"pyproject.toml", "package.json", "src/acme/app.py", "assets/main.ts"}
        items = [
            {
                "path": "pyproject.toml",
                "content": '[project]\nname="acme"\ndependencies=["django"]\n',
            },
            {
                "path": "package.json",
                "content": '{"private":true,"dependencies":{"react":"1"}}',
            },
        ]
        mapped = build_repository_map("owner/acme", known, orientation_items=items)

        self.assertEqual(mapped.packages[0].kind, "backend/API")

    def test_explicit_bin_outweighs_frontend_dependency_for_tool_repository(self):
        known = {"README.md", "package.json", "bin/acme.js", "src/index.ts"}
        items = [
            {
                "path": "README.md",
                "content": "# Acme\nAcme is a build tool with a development server.",
            },
            {
                "path": "package.json",
                "content": '{"name":"acme","bin":{"acme":"bin/acme.js"},"dependencies":{"react":"1"}}',
            },
        ]
        preliminary = build_repository_map("owner/acme", known, orientation_items=items)
        identity = build_repository_identity(
            "owner/acme", items, known, primary_runtime_records(preliminary)
        )
        mapped = build_repository_map(
            "owner/acme", known, orientation_items=items, repository_identity=identity
        )

        self.assertEqual(mapped.primary_surfaces[0].kind, "CLI")

    def test_root_deployable_product_runtime_is_not_displaced_by_worker(self):
        known = {
            "README.md",
            "package.json",
            "src/server.ts",
            "workers/embed/package.json",
            "workers/embed/src/main.rs",
        }
        items = [
            {
                "path": "README.md",
                "content": "# Acme\nAcme is an analytics platform with a server and background workers.",
            },
            {
                "path": "package.json",
                "content": '{"name":"acme-root","scripts":{"start":"node src/server.ts"}}',
            },
            {
                "path": "workers/embed/package.json",
                "content": '{"name":"embed-worker","scripts":{"worker":"node src/main.rs"}}',
            },
        ]
        preliminary = build_repository_map("owner/acme", known, orientation_items=items)
        identity = build_repository_identity(
            "owner/acme", items, known, primary_runtime_records(preliminary)
        )
        mapped = build_repository_map(
            "owner/acme", known, orientation_items=items, repository_identity=identity
        )

        self.assertEqual(mapped.primary_surfaces[0].root, ".")
        self.assertEqual([surface.root for surface in mapped.primary_surfaces], ["."])

    def test_workspace_product_runtime_can_complement_root_runtime(self):
        known = {
            "README.md",
            "package.json",
            "server.js",
            "apps/web/package.json",
            "apps/web/src/main.tsx",
        }
        items = [
            {
                "path": "README.md",
                "content": "# Acme\nAcme is a customer workflow platform with a web application.",
            },
            {
                "path": "package.json",
                "content": '{"name":"acme","scripts":{"start":"node server.js"},"workspaces":["apps/*"]}',
            },
            {
                "path": "apps/web/package.json",
                "content": '{"name":"@acme/web","scripts":{"start":"next start"},"dependencies":{"next":"1"}}',
            },
            {"path": "server.js", "content": "export const server = true;"},
        ]
        preliminary = build_repository_map("owner/acme", known, orientation_items=items)
        identity = build_repository_identity(
            "owner/acme", items, known, primary_runtime_records(preliminary)
        )
        mapped = build_repository_map(
            "owner/acme", known, orientation_items=items, repository_identity=identity
        )

        self.assertEqual(
            {surface.root for surface in mapped.primary_surfaces},
            {".", "apps/web"},
            [
                (node.root, node.kind, node.score, node.score_reasons)
                for node in mapped.packages
            ],
        )

    def test_workspace_aggregator_does_not_displace_deployable_child(self):
        known = {
            "README.md",
            "package.json",
            "pnpm-workspace.yaml",
            "apps/web/package.json",
            "apps/web/src/main.tsx",
        }
        items = [
            {
                "path": "README.md",
                "content": "# Acme\nAcme is a product experience platform.",
            },
            {
                "path": "package.json",
                "content": '{"name":"acme","scripts":{"start":"turbo run start"}}',
            },
            {"path": "pnpm-workspace.yaml", "content": "packages:\n  - 'apps/*'\n"},
            {
                "path": "apps/web/package.json",
                "content": '{"name":"@acme/web","scripts":{"start":"next start"},"dependencies":{"next":"1"}}',
            },
        ]
        preliminary = build_repository_map("owner/acme", known, orientation_items=items)
        identity = build_repository_identity(
            "owner/acme", items, known, primary_runtime_records(preliminary)
        )
        mapped = build_repository_map(
            "owner/acme", known, orientation_items=items, repository_identity=identity
        )

        self.assertEqual([surface.root for surface in mapped.primary_surfaces], ["apps/web"])

    def test_root_product_runtime_rejects_unnamed_duplicate_server_package(self):
        known = {
            "README.md",
            "package.json",
            "pyproject.toml",
            "acme/asgi.py",
            "services/cache/package.json",
            "services/cache/src/server.ts",
        }
        items = [
            {
                "path": "README.md",
                "content": "# Acme\nAcme is an analytics product platform.",
            },
            {
                "path": "package.json",
                "content": '{"name":"acme","main":"acme/asgi.py","scripts":{"start":"python -m acme"},"workspaces":["services/*"]}',
            },
            {
                "path": "pyproject.toml",
                "content": '[project]\nname="acme"\ndependencies=["django"]\n',
            },
            {
                "path": "services/cache/package.json",
                "content": '{"name":"cache-server","scripts":{"start":"node src/server.ts"},"dependencies":{"express":"1"}}',
            },
        ]
        preliminary = build_repository_map("owner/acme", known, orientation_items=items)
        identity = build_repository_identity(
            "owner/acme", items, known, primary_runtime_records(preliminary)
        )
        mapped = build_repository_map(
            "owner/acme", known, orientation_items=items, repository_identity=identity
        )

        self.assertEqual([surface.root for surface in mapped.primary_surfaces], ["."])

    def test_primary_surface_set_requires_distinct_product_coverage(self):
        known = {
            "README.md",
            "package.json",
            "apps/api/package.json",
            "apps/api/src/server.ts",
            "apps/web/package.json",
            "apps/web/src/main.tsx",
            "apps/worker/package.json",
            "apps/worker/src/worker.ts",
            "packages/sdk/package.json",
            "packages/sdk/src/index.ts",
        }
        items = [
            {
                "path": "README.md",
                "content": (
                    "# Acme\nAcme is a customer operations platform with a web "
                    "application, API server, and background job workers."
                ),
            },
            {
                "path": "package.json",
                "content": '{"name":"acme","private":true,"workspaces":["apps/*","packages/*"]}',
            },
            {
                "path": "apps/api/package.json",
                "content": '{"name":"@acme/api","scripts":{"start":"node src/server.ts"},"dependencies":{"express":"1"}}',
            },
            {
                "path": "apps/web/package.json",
                "content": '{"name":"@acme/web","scripts":{"start":"next start"},"dependencies":{"next":"1","react":"1"}}',
            },
            {
                "path": "apps/worker/package.json",
                "content": '{"name":"@acme/worker","scripts":{"worker":"node src/worker.ts"}}',
            },
            {
                "path": "packages/sdk/package.json",
                "content": '{"name":"@acme/sdk","exports":"./src/index.ts"}',
            },
        ]
        preliminary = build_repository_map("owner/acme", known, orientation_items=items)
        identity = build_repository_identity(
            "owner/acme", items, known, primary_runtime_records(preliminary)
        )
        mapped = build_repository_map(
            "owner/acme", known, orientation_items=items, repository_identity=identity
        )

        self.assertEqual(
            {surface.root for surface in mapped.primary_surfaces},
            {"apps/api", "apps/web", "apps/worker"},
        )
        sdk = next(node for node in mapped.packages if node.root == "packages/sdk")
        self.assertEqual(sdk.surface_class, "secondary_supporting")
        self.assertFalse(sdk.primary)
        self.assertLessEqual(len(mapped.primary_surface_ids), 3)

    def test_same_role_surface_tie_is_exposed_as_uncertain_not_promoted(self):
        known = {
            "README.md",
            "package.json",
            "services/alpha/package.json",
            "services/alpha/src/server.ts",
            "services/beta/package.json",
            "services/beta/src/server.ts",
        }
        items = [
            {
                "path": "README.md",
                "content": "# Acme\nAcme is a hosted backend platform.",
            },
            {
                "path": "package.json",
                "content": '{"name":"acme","private":true,"workspaces":["services/*"]}',
            },
            {
                "path": "services/alpha/package.json",
                "content": '{"name":"alpha-server","scripts":{"start":"node src/server.ts"},"dependencies":{"express":"1"}}',
            },
            {
                "path": "services/beta/package.json",
                "content": '{"name":"beta-server","scripts":{"start":"node src/server.ts"},"dependencies":{"express":"1"}}',
            },
        ]
        preliminary = build_repository_map("owner/acme", known, orientation_items=items)
        identity = build_repository_identity(
            "owner/acme", items, known, primary_runtime_records(preliminary)
        )
        mapped = build_repository_map(
            "owner/acme", known, orientation_items=items, repository_identity=identity
        )

        self.assertEqual(len(mapped.primary_surfaces), 1)
        self.assertEqual(len(mapped.surface_uncertainties), 1)
        self.assertEqual(
            mapped.surface_uncertainties[0]["kind"],
            "indistinguishable_same_role_surfaces",
        )
        secondary_roots = {
            node.root
            for node in mapped.packages
            if node.surface_class == "secondary_supporting"
        }
        self.assertEqual(
            secondary_roots.intersection({"services/alpha", "services/beta"}),
            ({"services/alpha", "services/beta"} - {mapped.primary_surfaces[0].root}),
        )

    def test_non_deployable_frontend_library_is_supporting_not_product_runtime(self):
        known = {
            "README.md",
            "package.json",
            "apps/server/package.json",
            "apps/server/src/server.ts",
            "packages/docregistry/package.json",
            "packages/docregistry/src/index.ts",
        }
        items = [
            {
                "path": "README.md",
                "content": "# Acme\nAcme is a hosted application platform.",
            },
            {
                "path": "package.json",
                "content": '{"name":"acme","private":true,"workspaces":["apps/*","packages/*"]}',
            },
            {
                "path": "apps/server/package.json",
                "content": '{"name":"acme-server","scripts":{"start":"node src/server.ts"},"dependencies":{"express":"1"}}',
            },
            {
                "path": "packages/docregistry/package.json",
                "content": '{"name":"@acme/docregistry","exports":"./src/index.ts","dependencies":{"react":"1"}}',
            },
        ]
        preliminary = build_repository_map("owner/acme", known, orientation_items=items)
        identity = build_repository_identity(
            "owner/acme", items, known, primary_runtime_records(preliminary)
        )
        mapped = build_repository_map(
            "owner/acme", known, orientation_items=items, repository_identity=identity
        )

        self.assertEqual([node.root for node in mapped.primary_surfaces], ["apps/server"])
        supporting = next(
            node for node in mapped.packages if node.root == "packages/docregistry"
        )
        self.assertEqual(supporting.surface_class, "secondary_supporting")

    def test_auxiliary_workspace_packages_are_classified_not_promoted(self):
        known = {
            "package.json",
            "apps/server/package.json",
            "apps/server/src/server.ts",
            "docs/package.json",
            "docs/src/index.ts",
            "tests/e2e/package.json",
            "tests/e2e/src/index.ts",
            "packages/buildutils/package.json",
            "packages/buildutils/src/index.ts",
        }
        items = [
            {
                "path": "package.json",
                "content": '{"name":"acme","private":true,"workspaces":["apps/*","docs","tests/*"]}',
            },
            {
                "path": "apps/server/package.json",
                "content": '{"name":"acme-server","scripts":{"start":"node src/server.ts"},"dependencies":{"express":"1"}}',
            },
            {"path": "docs/package.json", "content": '{"name":"acme-docs","exports":"./src/index.ts"}'},
            {"path": "tests/e2e/package.json", "content": '{"name":"acme-e2e","exports":"./src/index.ts"}'},
            {"path": "packages/buildutils/package.json", "content": '{"name":"acme-buildutils","description":"Build utilities for Acme","exports":"./src/index.ts"}'},
        ]
        mapped = build_repository_map("owner/acme", known, orientation_items=items)

        auxiliary_roots = {
            node.root for node in mapped.packages if node.surface_class == "auxiliary_tooling"
        }
        self.assertEqual(auxiliary_roots, {"docs", "packages/buildutils", "tests/e2e"})
        self.assertEqual([node.root for node in mapped.primary_surfaces], ["apps/server"])
        runtime_records = primary_runtime_records(mapped)
        self.assertTrue(
            all(
                record["auxiliary"]
                for record in runtime_records
                if record["root"] in auxiliary_roots
            )
        )

    def test_canonical_root_product_outranks_isolated_subordinate_tools(self):
        known = {
            "README.md",
            "pyproject.toml",
            "acme/app.py",
            "utils/client-app/package.json",
            "utils/client-app/src/server.ts",
            "extensions-cli/pyproject.toml",
            "extensions-cli/src/extensions_cli/cli.py",
        }
        items = [
            {
                "path": "README.md",
                "content": "# Acme\nAcme is a hosted data exploration platform.",
            },
            {
                "path": "pyproject.toml",
                "content": '[project]\nname="apache-acme"\ndependencies=["flask"]\n',
            },
            {
                "path": "utils/client-app/package.json",
                "content": '{"name":"client-app","scripts":{"start":"node src/server.ts"},"dependencies":{"express":"1"}}',
            },
            {
                "path": "extensions-cli/pyproject.toml",
                "content": '[project]\nname="acme-extensions-cli"\n[project.scripts]\nacme-extensions="extensions_cli.cli:main"\n',
            },
        ]
        preliminary = build_repository_map("owner/acme", known, orientation_items=items)
        identity = build_repository_identity(
            "owner/acme", items, known, primary_runtime_records(preliminary)
        )
        mapped = build_repository_map(
            "owner/acme", known, orientation_items=items, repository_identity=identity
        )

        self.assertEqual([node.root for node in mapped.primary_surfaces], ["."])
        self.assertEqual(
            next(node for node in mapped.packages if node.root == "extensions-cli").surface_class,
            "auxiliary_tooling",
        )

    def test_native_helper_does_not_join_primary_cli_surface_set(self):
        known = {
            "README.md",
            "Cargo.toml",
            "src/main.rs",
            "crates/acme-globfilter/Cargo.toml",
            "crates/acme-globfilter/src/main.rs",
        }
        items = [
            {
                "path": "README.md",
                "content": "# Acme\nAcme is a command-line package manager.",
            },
            {
                "path": "Cargo.toml",
                "content": '[package]\nname="acme"\n[workspace]\nmembers=["crates/acme-globfilter"]\n',
            },
            {
                "path": "crates/acme-globfilter/Cargo.toml",
                "content": '[package]\nname="acme-globfilter"\n',
            },
        ]
        preliminary = build_repository_map("owner/acme", known, orientation_items=items)
        identity = build_repository_identity(
            "owner/acme", items, known, primary_runtime_records(preliminary)
        )
        mapped = build_repository_map(
            "owner/acme", known, orientation_items=items, repository_identity=identity
        )

        self.assertEqual([node.root for node in mapped.primary_surfaces], ["."])
        helper = next(
            node for node in mapped.packages if node.root == "crates/acme-globfilter"
        )
        self.assertFalse(helper.primary)

    def test_workspace_orchestrator_yields_to_server_and_product_ui(self):
        known = {
            "README.md",
            "package.json",
            "scripts/notice.mjs",
            "packages/server/package.json",
            "packages/server/bin/server.js",
            "packages/editor-ui/package.json",
            "packages/editor-ui/src/index.tsx",
        }
        items = [
            {
                "path": "README.md",
                "content": "# Acme\nAcme is a workflow automation platform.",
            },
            {
                "path": "package.json",
                "content": '{"name":"acme-monorepo","private":true,"workspaces":["packages/*"],"scripts":{"start":"node scripts/notice.mjs"}}',
            },
            {
                "path": "packages/server/package.json",
                "content": '{"name":"acme-server","bin":{"acme":"bin/server.js"},"scripts":{"start":"node bin/server.js"},"dependencies":{"express":"1","acme-editor-ui":"1"}}',
            },
            {
                "path": "packages/editor-ui/package.json",
                "content": '{"name":"acme-editor-ui","private":true,"scripts":{"build":"vite build"},"dependencies":{"react":"1"}}',
            },
        ]
        preliminary = build_repository_map("owner/acme", known, orientation_items=items)
        identity = build_repository_identity(
            "owner/acme", items, known, primary_runtime_records(preliminary)
        )
        mapped = build_repository_map(
            "owner/acme", known, orientation_items=items, repository_identity=identity
        )

        self.assertEqual(
            {node.root for node in mapped.primary_surfaces},
            {"packages/server", "packages/editor-ui"},
        )
        self.assertFalse(next(node for node in mapped.packages if node.root == ".").primary)

    def test_manifestless_root_placeholder_yields_to_canonical_library_package(self):
        known = {
            "README.md",
            "maintenance.py",
            "libs/acme/pyproject.toml",
            "libs/acme/acme/__init__.py",
            "libs/acme/acme/client.py",
        }
        items = [
            {
                "path": "README.md",
                "content": "# Acme\nAcme is a framework for building data applications.",
            },
            {
                "path": "libs/acme/pyproject.toml",
                "content": '[project]\nname="acme"\ndescription="Acme framework"\n',
            },
        ]
        preliminary = build_repository_map("owner/acme", known, orientation_items=items)
        identity = build_repository_identity(
            "owner/acme", items, known, primary_runtime_records(preliminary)
        )
        mapped = build_repository_map(
            "owner/acme", known, orientation_items=items, repository_identity=identity
        )

        self.assertEqual([node.root for node in mapped.primary_surfaces], ["libs/acme"])


class IdentityNormalizationTests(unittest.TestCase):
    def test_user_interface_product_description_is_an_application_not_cli_tooling(self):
        known = {"README.md", "package.json", "src/cli.ts"}
        items = [
            {
                "path": "README.md",
                "content": (
                    "# Acme Lab\nAcme Lab is the next-generation user interface for "
                    "interactive computing."
                ),
            },
            {
                "path": "package.json",
                "content": '{"name":"acme-lab","bin":{"acme-lab":"src/cli.ts"}}',
            },
        ]

        identity = build_repository_identity("owner/acme-lab", items, known)

        self.assertEqual(identity.project_kind, "application")

    def test_badges_rst_images_and_navigation_do_not_become_identity(self):
        known = {"README.rst", "pyproject.toml"}
        items = [
            {
                "path": "README.rst",
                "content": (
                    ".. image:: https://img.shields.io/build.svg\n"
                    "   :target: https://example.test\n\n"
                    "Support Acme\n------------\n"
                    "[Docs](docs) | [Roadmap](roadmap) | [Sponsor](sponsor)\n\n"
                    "Acme Engine\n===========\n"
                    "Acme Engine is a Python workflow framework for durable task execution.\n"
                ),
            },
            {
                "path": "pyproject.toml",
                "content": '[project]\nname="acme-engine"\ndescription="Workflow framework"\n',
            },
        ]
        identity = build_repository_identity("owner/acme-engine", items, known)

        self.assertEqual(identity.project_name, "Acme Engine")
        self.assertIn("durable task execution", identity.purpose)

    def test_workspace_suffix_does_not_become_product_name(self):
        known = {"README.md", "package.json"}
        items = [
            {
                "path": "README.md",
                "content": "A scheduling platform for teams and individuals.",
            },
            {
                "path": "package.json",
                "content": '{"name":"calcom-monorepo","private":true}',
            },
        ]
        identity = build_repository_identity("owner/cal.diy", items, known)

        self.assertEqual(identity.project_name, "calcom")

    def test_document_warning_does_not_displace_product_description(self):
        known = {"README.md"}
        items = [
            {
                "path": "README.md",
                "content": (
                    "# Acme\n\n"
                    "[!WARNING] Acme v1 moved to another branch for maintenance.\n\n"
                    "Acme is a workflow engine and command-line tool for reliable data builds.\n"
                ),
            }
        ]
        identity = build_repository_identity("owner/acme", items, known)

        self.assertIn("workflow engine", identity.purpose)

    def test_identity_kind_uses_canonical_purpose_before_runtime_hints(self):
        http_client = build_repository_identity(
            "owner/acme-http",
            [
                {
                    "path": "README.md",
                    "content": "# Acme HTTP\nAcme HTTP is an HTTP client for Python.",
                }
            ],
            {"README.md"},
            [
                {
                    "runtime_id": "runtime:.",
                    "root": ".",
                    "runtime_type": "backend_api",
                    "primary": True,
                }
            ],
        )
        dependency_tool = build_repository_identity(
            "owner/acme-deps",
            [
                {
                    "path": "README.md",
                    "content": "# Acme Deps\nPython packaging and dependency management made easy.",
                }
            ],
            {"README.md"},
        )
        dev_server = build_repository_identity(
            "owner/acme-dev",
            [
                {
                    "path": "README.md",
                    "content": "# Acme Dev\nA dev server with fast module replacement.",
                },
                {
                    "path": "package.json",
                    "content": '{"name":"acme-dev","bin":"bin/acme.js","scripts":{"dev":"node bin/acme.js"}}',
                },
            ],
            {"README.md", "package.json", "bin/acme.js"},
        )
        native_proxy = build_repository_identity(
            "owner/acme-relay",
            [
                {
                    "path": "README.md",
                    "content": "# Acme Relay\nAcme Relay is a service that moves server work into a proxy process.",
                },
                {
                    "path": "Cargo.toml",
                    "content": '[package]\nname="acme-relay"\n',
                },
            ],
            {"README.md", "Cargo.toml", "src/main.rs"},
        )

        self.assertEqual(http_client.project_kind, "library")
        self.assertEqual(dependency_tool.project_kind, "CLI")
        self.assertEqual(dev_server.project_kind, "CLI")
        self.assertEqual(native_proxy.project_kind, "backend/API")

    def test_generic_schema_constructor_is_not_graphql_anchor(self):
        known = {"src/acme/schema.py"}
        identity = RepositoryIdentity(
            project_name="Acme",
            purpose="Acme is an application.",
            project_kind="application",
            runtime_surfaces=(),
            canonical_document_path=None,
            source_paths=(),
            source_hierarchy=(),
            confidence="medium",
            limitations=(),
        )
        runtime = {
            "runtime_id": "runtime:src/acme",
            "root": "src/acme",
            "runtime_type": "application",
            "score": 200,
            "primary": True,
        }
        model = build_repository_anchor_model(
            identity,
            [
                {
                    "path": "src/acme/schema.py",
                    "content": "import voluptuous as vol\nCONFIG_SCHEMA = vol.Schema({'enabled': bool})\n",
                }
            ],
            known,
            [runtime],
        )

        self.assertFalse(any(anchor.anchor_type == "graphql_root" for anchor in model.anchors))

    def test_auxiliary_script_entry_does_not_displace_product_entry(self):
        known = {"acme/__main__.py", "script/checks/__main__.py"}
        identity = RepositoryIdentity(
            project_name="Acme",
            purpose="Acme is an application runtime.",
            project_kind="application",
            runtime_surfaces=(),
            canonical_document_path=None,
            source_paths=(),
            source_hierarchy=(),
            confidence="medium",
            limitations=(),
        )
        runtime = {
            "runtime_id": "runtime:.",
            "root": ".",
            "runtime_type": "application",
            "score": 200,
            "primary": True,
        }
        model = build_repository_anchor_model(
            identity,
            [
                {"path": "acme/__main__.py", "content": "def main():\n    return 0\n"},
                {"path": "script/checks/__main__.py", "content": "def main():\n    return 0\n"},
            ],
            known,
            [runtime],
        )

        self.assertTrue(model.anchor_for_path("acme/__main__.py").primary)
        self.assertFalse(model.anchor_for_path("script/checks/__main__.py").primary)

    def test_vue_mount_is_a_structural_web_runtime_anchor(self):
        identity = RepositoryIdentity(
            project_name="Acme",
            purpose="Acme is a web product.",
            project_kind="application/product",
            runtime_surfaces=("web/server runtime",),
            canonical_document_path=None,
            source_paths=(),
            source_hierarchy=(),
            confidence="medium",
            limitations=(),
        )
        runtime = {
            "runtime_id": "runtime:app",
            "root": "app",
            "runtime_type": "frontend",
            "score": 200,
            "primary": True,
        }
        model = build_repository_anchor_model(
            identity,
            [
                {
                    "path": "app/src/main.ts",
                    "content": (
                        "import { createApp } from 'vue';\n"
                        "import App from './App.vue';\n"
                        "const app = createApp(App);\napp.mount('#app');\n"
                    ),
                }
            ],
            {"app/src/main.ts", "app/src/App.vue"},
            [runtime],
        )

        anchor = model.anchor_for_path("app/src/main.ts")
        self.assertIsNotNone(anchor)
        self.assertEqual(anchor.anchor_type, "user_facing_web_runtime")
        self.assertTrue(anchor.primary)

    def test_wrapped_asgi_application_is_a_structural_server_anchor(self):
        identity = RepositoryIdentity(
            project_name="Acme",
            purpose="Acme is a backend product.",
            project_kind="backend/API",
            runtime_surfaces=("backend api",),
            canonical_document_path="README.md",
            source_paths=(),
            source_hierarchy=(),
            confidence="high",
            limitations=(),
        )
        runtime = {
            "runtime_id": "runtime:.",
            "root": ".",
            "runtime_type": "backend_api",
            "score": 220,
            "primary": True,
        }
        model = build_repository_anchor_model(
            identity,
            [
                {
                    "path": "acme/asgi.py",
                    "content": (
                        "from django.core.asgi import get_asgi_application\n"
                        "def wrap(app):\n    return app\n"
                        "try:\n    application = wrap(get_asgi_application())\n"
                        "finally:\n    pass\n"
                    ),
                }
            ],
            {"acme/asgi.py"},
            [runtime],
        )

        anchor = model.anchor_for_path("acme/asgi.py")
        self.assertIsNotNone(anchor)
        self.assertEqual(anchor.anchor_type, "http_server")
        self.assertTrue(anchor.primary)

    def test_react_root_variable_render_is_a_structural_web_anchor(self):
        identity = RepositoryIdentity(
            project_name="Acme",
            purpose="Acme is a web product.",
            project_kind="application/product",
            runtime_surfaces=("frontend",),
            canonical_document_path="README.md",
            source_paths=(),
            source_hierarchy=(),
            confidence="high",
            limitations=(),
        )
        runtime = {
            "runtime_id": "runtime:web",
            "root": "web",
            "runtime_type": "frontend",
            "score": 220,
            "primary": True,
        }
        model = build_repository_anchor_model(
            identity,
            [
                {
                    "path": "web/src/main.tsx",
                    "content": (
                        "import { createRoot } from 'react-dom/client';\n"
                        "const root = createRoot(document.getElementById('root')!);\n"
                        "root.render(<App />);\n"
                    ),
                }
            ],
            {"web/src/main.tsx"},
            [runtime],
        )

        anchor = model.anchor_for_path("web/src/main.tsx")
        self.assertIsNotNone(anchor)
        self.assertEqual(anchor.anchor_type, "user_facing_web_runtime")
        self.assertTrue(anchor.primary)

    def test_application_view_class_is_not_a_repository_primary_anchor(self):
        identity = RepositoryIdentity(
            project_name="Acme Tickets",
            purpose="Acme is a ticketing application.",
            project_kind="application/product",
            runtime_surfaces=("web/server runtime",),
            canonical_document_path="README.md",
            source_paths=(),
            source_hierarchy=(),
            confidence="high",
            limitations=(),
        )
        runtime = {
            "runtime_id": "runtime:.",
            "root": ".",
            "runtime_type": "application",
            "score": 220,
            "primary": True,
        }
        model = build_repository_anchor_model(
            identity,
            [
                {
                    "path": "acme/views/orders.py",
                    "content": "from django.views import View\nclass Orders(View):\n    pass\n",
                },
                {
                    "path": "acme/__main__.py",
                    "content": "def main():\n    return 0\n",
                },
            ],
            {"acme/views/orders.py", "acme/__main__.py"},
            [runtime],
        )

        self.assertFalse(model.anchor_for_path("acme/views/orders.py").primary)
        self.assertTrue(model.anchor_for_path("acme/__main__.py").primary)


class AdaptiveAcquisitionTests(unittest.IsolatedAsyncioTestCase):
    async def test_adaptive_budget_is_allocated_across_primary_surface_set(self):
        candidates = {
            "README.md": 100,
            "package.json": 180,
            "apps/api/package.json": 220,
            "apps/api/src/server.ts": 160,
            "apps/api/src/service.ts": 120,
            "apps/web/package.json": 220,
            "apps/web/src/main.tsx": 160,
            "apps/web/src/app.tsx": 120,
            **{f"apps/api/src/domain/service-{index}.ts": 80 for index in range(12)},
            **{f"apps/web/src/components/view-{index}.tsx": 80 for index in range(12)},
        }
        contents = {
            "README.md": "# Acme\nAcme is a customer platform with a web application and API server.",
            "package.json": '{"name":"acme","private":true,"workspaces":["apps/*"]}',
            "apps/api/package.json": '{"name":"@acme/api","scripts":{"start":"node src/server.ts"},"dependencies":{"express":"1"}}',
            "apps/api/src/server.ts": "import { run } from './service'; export const server = run();",
            "apps/api/src/service.ts": "export function run() { return true }",
            "apps/web/package.json": '{"name":"@acme/web","scripts":{"start":"next start"},"dependencies":{"next":"1","react":"1"}}',
            "apps/web/src/main.tsx": "import { App } from './app'; export const root = <App />;",
            "apps/web/src/app.tsx": "export function App() { return null }",
        }

        async def fetch(owner, repo, branch, path):
            del owner, repo, branch
            content = contents.get(path, "export const value = true;")
            return {"content": content, "size": len(content), "ok": True}

        with patch("app.analyzers.file_reader.fetch_file_content", side_effect=fetch):
            result = await file_reader.read_important_files(
                "owner",
                "acme",
                "main",
                ["README.md", "package.json"],
                candidate_files=candidates,
                folders=["apps", "apps/api", "apps/web"],
                enable_evidence_closure=False,
            )

        diagnostics = result["adaptive_acquisition"]
        allocations = diagnostics["primary_surface_allocation"]
        self.assertEqual(
            {item["root"] for item in allocations},
            {"apps/api", "apps/web"},
        )
        self.assertTrue(all(item["deep_file_count"] > 0 for item in allocations))
        self.assertEqual(len(result["primary_runtimes"]), 2)

    async def test_orientation_and_deep_code_use_independent_bounded_budgets(self):
        candidates = {
            "README.md": 80,
            "package.json": 180,
            "apps/api/package.json": 220,
            "apps/api/src/server.ts": 140,
            "apps/api/src/service.ts": 100,
            "apps/api/src/auth/session.ts": 90,
            **{f"apps/api/src/domain/service-{index}.ts": 80 for index in range(35)},
        }
        contents = {
            "README.md": "# Acme API\nAcme is a backend product for processing customer workflows.",
            "package.json": '{"name":"acme","private":true,"workspaces":["apps/*"]}',
            "apps/api/package.json": '{"name":"@acme/api","scripts":{"start":"node src/server.ts"},"dependencies":{"express":"1"}}',
            "apps/api/src/server.ts": "import { run } from './service'; export const server = run();",
            "apps/api/src/service.ts": "export function run() { return true }",
        }

        async def fetch(owner, repo, branch, path):
            del owner, repo, branch
            content = contents.get(path, "export const value = true;")
            return {"content": content, "size": len(content), "ok": True}

        with patch("app.analyzers.file_reader.fetch_file_content", side_effect=fetch):
            result = await file_reader.read_important_files(
                "owner",
                "acme",
                "main",
                ["README.md", "package.json"],
                candidate_files=candidates,
                folders=["apps", "apps/api", "apps/api/src"],
                enable_evidence_closure=False,
            )

        diagnostics = result["adaptive_acquisition"]
        self.assertIn("apps/api/package.json", diagnostics["orientation_files_read"])
        self.assertIn("apps/api/src/server.ts", result["selected_paths"])
        self.assertLessEqual(diagnostics["orientation_file_count"], file_reader.MAX_ORIENTATION_FILES)
        self.assertLessEqual(diagnostics["deep_file_count"], file_reader.MAX_DEEP_FILES)
        self.assertLessEqual(diagnostics["orientation_bytes"], file_reader.MAX_ORIENTATION_BYTES)
        self.assertLessEqual(diagnostics["deep_source_bytes"], file_reader.MAX_DEEP_SOURCE_BYTES)


if __name__ == "__main__":
    unittest.main()

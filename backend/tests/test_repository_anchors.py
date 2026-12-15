import unittest

from app.analyzers.evidence_ir import build_evidence_ir
from app.analyzers.flow_ranking_context import build_flow_ranking_context
from app.analyzers.repository_anchors import (
    RepositoryAnchor,
    RepositoryAnchorModel,
    RepositoryIdentity,
    anchor_probe_paths,
    build_repository_anchor_model,
    build_repository_identity,
    build_runtime_anchor_coverage,
    discover_readme_indirection,
    manifest_anchor_bindings,
)
from app.analyzers.semantic_architecture import (
    build_semantic_architecture,
    principal_flow_ranking_diagnostics,
)
from app.analyzers.file_reader import RuntimeCandidate, _reconcile_runtime_candidates_with_anchors


def _runtime(root="src/acme", runtime_id="runtime:acme", runtime_type="library"):
    return {
        "runtime_id": runtime_id,
        "root": root,
        "runtime_type": runtime_type,
        "score": 500,
        "primary": True,
        "auxiliary": False,
    }


class RepositoryIdentityTests(unittest.TestCase):
    def test_canonical_setext_title_outranks_manifest_package_name(self):
        known = {"README.md", "Cargo.toml", "crates/helper/Cargo.toml"}
        items = [
            {
                "path": "README.md",
                "content": "Aurora Search\n-------------\nAurora Search is a command-line source search tool.\n",
            },
            {"path": "Cargo.toml", "content": '[package]\nname="helper-cli"\n'},
            {"path": "crates/helper/Cargo.toml", "content": '[package]\nname="helper-core"\n'},
        ]

        identity = build_repository_identity("owner/aurora", items, known)

        self.assertEqual(identity.project_name, "Aurora Search")
        self.assertTrue(identity.purpose.startswith("Aurora Search is"))

    def test_canonical_local_readme_indirection_controls_identity(self):
        known = {"README.md", "docs/README.md", "package.json"}
        items = [
            {"path": "README.md", "content": "docs/README.md"},
            {
                "path": "docs/README.md",
                "content": "# Acme Scheduler\nAcme coordinates durable workflow execution for teams.",
            },
            {
                "path": "package.json",
                "content": '{"name":"acme","description":"Workflow scheduling platform","scripts":{"start":"node src/server.js"}}',
            },
        ]
        identity = build_repository_identity("owner/acme", items, known, [_runtime(".")])

        self.assertEqual(
            discover_readme_indirection("README.md", "docs/README.md", known),
            "docs/README.md",
        )
        self.assertEqual(identity.canonical_document_path, "docs/README.md")
        self.assertIn("durable workflow execution", identity.purpose)
        self.assertEqual(identity.source_hierarchy[0], "canonical_root_document:docs/README.md")

    def test_ambiguous_readme_links_fail_closed(self):
        content = "[README](docs/README.md) and [Overview](guide/README.md)"
        self.assertIsNone(
            discover_readme_indirection(
                "README.md", content, {"README.md", "docs/README.md", "guide/README.md"}
            )
        )

    def test_repository_matching_title_outranks_instruction_heading(self):
        known = {"README.md", "package.json"}
        items = [
            {
                "path": "README.md",
                "content": "<h3>Acme Cloud</h3>\n<h3>In a terminal just run:</h3>\nAcme Cloud is a self-hosted scheduling platform.",
            },
            {"path": "package.json", "content": '{"private":true,"scripts":{"start":"node server.js"}}'},
        ]
        identity = build_repository_identity("owner/acme-cloud", items, known, [_runtime(".")])

        self.assertEqual(identity.project_name, "Acme Cloud")
        self.assertEqual(identity.project_kind, "application/platform")

    def test_root_manifest_names_project_when_readme_heading_is_a_tagline(self):
        known = {"README.md", "package.json"}
        items = [
            {
                "path": "README.md",
                "content": "# The collaborative backend for builders\nNexus exposes data through APIs for application teams.",
            },
            {
                "path": "package.json",
                "content": '{"name":"nexus","private":true,"scripts":{"start":"node api/server.js"}}',
            },
        ]

        identity = build_repository_identity("owner/nexus", items, known)

        self.assertEqual(identity.project_name, "nexus")
        self.assertIn("exposes data through APIs", identity.purpose)

    def test_workspace_suffix_does_not_replace_product_identity(self):
        known = {"readme.md", "package.json", "api/package.json"}
        items = [
            {
                "path": "readme.md",
                "content": "# The backend to build anything\nAtlas exposes data through REST and GraphQL APIs.",
            },
            {
                "path": "package.json",
                "content": '{"name":"atlas-monorepo","private":true,"scripts":{"start":"node api/server.js"}}',
            },
            {
                "path": "api/package.json",
                "content": '{"name":"@atlas/api","private":true,"scripts":{"start":"node src/server.js"}}',
            },
        ]

        identity = build_repository_identity(
            "atlas/atlas",
            items,
            known,
            [_runtime(root="api", runtime_id="runtime:api", runtime_type="backend")],
        )

        self.assertEqual(identity.project_name, "atlas")
        self.assertIn("REST and GraphQL APIs", identity.purpose)


class RepositoryAnchorTests(unittest.TestCase):
    def test_pyproject_console_script_is_a_verified_cli_anchor(self):
        known = {"README.md", "pyproject.toml", "src/acme/cli.py", "src/acme/service.py"}
        items = [
            {"path": "README.md", "content": "Acme is a command-line workflow library."},
            {
                "path": "pyproject.toml",
                "content": '[project]\nname="acme"\ndescription="Workflow CLI"\n[project.scripts]\nacme="acme.cli:main"\n',
            },
            {
                "path": "src/acme/cli.py",
                "content": "from .service import run\ndef main():\n    return run()\n",
            },
        ]
        runtime = _runtime()
        identity = build_repository_identity("owner/acme", items, known, [runtime])
        bindings = manifest_anchor_bindings(items, known)
        model = build_repository_anchor_model(
            identity,
            items,
            known,
            [runtime],
            [
                {
                    "source": "src/acme/cli.py",
                    "target": "src/acme/service.py",
                    "type": "internal_import",
                }
            ],
        )

        self.assertEqual(bindings["pyproject.toml"][0]["path"], "src/acme/cli.py")
        anchor = next(item for item in model.anchors if item.path == "src/acme/cli.py")
        self.assertEqual(anchor.anchor_type, "cli_dispatcher")
        self.assertTrue(anchor.primary)
        self.assertEqual(anchor.implementation_targets, ("src/acme/service.py",))

    def test_workspace_pyproject_script_resolves_within_its_surface(self):
        known = {
            "packages/api/pyproject.toml",
            "packages/api/acme_api/cli.py",
        }
        items = [
            {
                "path": "packages/api/pyproject.toml",
                "content": '[project.scripts]\nacme-api="acme_api.cli:main"\n',
            },
            {
                "path": "packages/api/acme_api/cli.py",
                "content": "def main():\n    return 0\n",
            },
        ]
        runtime = _runtime(
            root="packages/api",
            runtime_id="runtime:packages/api",
            runtime_type="backend_api",
        )
        bindings = manifest_anchor_bindings(items, known)
        model = build_repository_anchor_model(
            RepositoryIdentity("Acme", "Acme API product.", "application", (), None, (), (), "medium"),
            items,
            known,
            [runtime],
        )

        self.assertEqual(
            bindings["packages/api/pyproject.toml"][0]["path"],
            "packages/api/acme_api/cli.py",
        )
        self.assertTrue(model.anchor_for_path("packages/api/acme_api/cli.py").primary)

    def test_setup_cfg_console_script_is_a_verified_cli_anchor(self):
        known = {
            "setup.cfg",
            "packages/runtime/acme/cli.py",
        }
        items = [
            {
                "path": "setup.cfg",
                "content": (
                    "[options.entry_points]\n"
                    "console_scripts =\n"
                    "    acme = acme.cli:main\n"
                ),
            },
            {
                "path": "packages/runtime/acme/cli.py",
                "content": "def main():\n    return 0\n",
            },
        ]
        runtime = _runtime(root=".", runtime_id="runtime:.", runtime_type="cli")
        model = build_repository_anchor_model(
            RepositoryIdentity("Acme", "Acme command line tool.", "CLI", (), None, (), (), "medium"),
            items,
            known,
            [runtime],
        )

        anchor = model.anchor_for_path("packages/runtime/acme/cli.py")
        self.assertIsNotNone(anchor)
        self.assertEqual(anchor.anchor_type, "cli_dispatcher")
        self.assertTrue(anchor.primary)

    def test_workspace_module_suffix_resolution_fails_closed_on_collision(self):
        known = {
            "pyproject.toml",
            "packages/one/acme/cli.py",
            "packages/two/acme/cli.py",
        }
        items = [
            {
                "path": "pyproject.toml",
                "content": '[project.scripts]\nacme="acme.cli:main"\n',
            },
        ]

        self.assertEqual(manifest_anchor_bindings(items, known), {})

    def test_extensionless_manifest_bin_is_a_verified_surface_anchor(self):
        known = {"packages/cli/package.json", "packages/cli/bin/acme"}
        items = [
            {
                "path": "packages/cli/package.json",
                "content": '{"name":"acme-cli","bin":"./bin/acme"}',
            },
            {
                "path": "packages/cli/bin/acme",
                "content": "#!/usr/bin/env node\nrequire('../dist/main')\n",
            },
        ]
        runtime = _runtime(
            root="packages/cli",
            runtime_id="runtime:packages/cli",
            runtime_type="cli",
        )
        model = build_repository_anchor_model(
            RepositoryIdentity("Acme", "Acme product platform.", "application", (), None, (), (), "medium"),
            items,
            known,
            [runtime],
        )

        anchor = model.anchor_for_path("packages/cli/bin/acme")
        self.assertIsNotNone(anchor)
        self.assertEqual(anchor.anchor_type, "cli_dispatcher")
        self.assertTrue(anchor.primary)

    def test_public_library_anchor_is_scored_for_its_own_primary_surface(self):
        path = "packages/engine/src/index.ts"
        runtime = _runtime(
            root="packages/engine",
            runtime_id="runtime:packages/engine",
            runtime_type="public_library",
        )
        model = build_repository_anchor_model(
            RepositoryIdentity("Acme", "Acme is a product application.", "application", (), None, (), (), "medium"),
            [{"path": path, "content": "export { execute } from './execute'\n"}],
            {path},
            [runtime],
        )

        self.assertTrue(model.anchor_for_path(path).primary)

    def test_secondary_surface_anchor_does_not_satisfy_unanchored_primary(self):
        primary = _runtime(
            root="apps/web",
            runtime_id="runtime:apps/web",
            runtime_type="frontend",
        )
        secondary = {
            **_runtime(
                root="packages/helper",
                runtime_id="runtime:packages/helper",
                runtime_type="library",
            ),
            "primary": False,
        }
        model = build_repository_anchor_model(
            RepositoryIdentity("Acme", "Acme web product.", "application", (), None, (), (), "medium"),
            [
                {"path": "apps/web/src/helper.ts", "content": "export const value = 1\n"},
                {
                    "path": "packages/helper/src/server.ts",
                    "content": "const server = createServer(() => {}); server.listen(3000)\n",
                },
            ],
            {"apps/web/src/helper.ts", "packages/helper/src/server.ts"},
            [primary, secondary],
        )

        self.assertEqual(model.primary_anchor_paths, ())
        self.assertIn(
            "No structurally verified primary anchor was found for runtime runtime:apps/web.",
            model.diagnostics,
        )

    def test_path_name_is_only_a_probe_not_an_anchor(self):
        known = {"src/acme/app.py"}
        items = [{"path": "src/acme/app.py", "content": "def format_title(value):\n    return value.title()\n"}]
        runtime = _runtime(runtime_type="application")
        identity = build_repository_identity("owner/acme", items, known, [runtime])
        model = build_repository_anchor_model(identity, items, known, [runtime])

        self.assertEqual(model.anchors, ())
        self.assertEqual(model.primary_anchor_paths, ())

    def test_python_module_guard_is_a_positive_execution_anchor(self):
        path = "src/acme/runtime.py"
        content = (
            "def main():\n"
            "    return run_server()\n\n"
            "if __name__ == '__main__':\n"
            "    main()\n"
        )
        runtime = _runtime(root="src/acme")
        model = build_repository_anchor_model(
            RepositoryIdentity("Acme", "Acme server product.", "application", (), None, (), (), "medium"),
            [{"path": path, "content": content}],
            {path},
            [runtime],
        )

        anchor = model.anchor_for_path(path)
        self.assertIsNotNone(anchor)
        self.assertEqual(anchor.anchor_type, "primary_package_entry")
        self.assertTrue(anchor.primary)

    def test_uninvoked_main_helper_is_not_an_execution_anchor(self):
        path = "src/acme/helpers.py"
        runtime = _runtime(root="src/acme")
        model = build_repository_anchor_model(
            RepositoryIdentity("Acme", "Acme server product.", "application", (), None, (), (), "medium"),
            [{"path": path, "content": "def main():\n    return format_value()\n"}],
            {path},
            [runtime],
        )

        self.assertIsNone(model.anchor_for_path(path))

    def test_explicit_development_main_is_not_a_primary_execution_anchor(self):
        path = "src/acme/gateway.py"
        content = (
            "def main():\n"
            "    \"\"\"Serve a development app for documentation purposes.\"\"\"\n"
            "    return serve()\n\n"
            "if __name__ == '__main__':\n"
            "    main()\n"
        )
        runtime = _runtime(root="src/acme")
        model = build_repository_anchor_model(
            RepositoryIdentity("Acme", "Acme server product.", "application", (), None, (), (), "medium"),
            [{"path": path, "content": content}],
            {path},
            [runtime],
        )

        self.assertIsNone(model.anchor_for_path(path))

    def test_auxiliary_help_module_guard_is_not_a_primary_anchor(self):
        path = "src/acme/help.py"
        content = (
            "def main():\n"
            "    return print_help()\n\n"
            "if __name__ == '__main__':\n"
            "    main()\n"
        )
        runtime = _runtime(root="src/acme")
        model = build_repository_anchor_model(
            RepositoryIdentity("Acme", "Acme client library.", "library", (), None, (), (), "medium"),
            [{"path": path, "content": content}],
            {path},
            [runtime],
        )

        anchor = model.anchor_for_path(path)
        self.assertIsNotNone(anchor)
        self.assertTrue(anchor.auxiliary)
        self.assertFalse(anchor.primary)

    def test_javascript_local_entry_invocation_is_a_positive_anchor(self):
        path = "app/server/entry.ts"
        content = (
            "async function main() { return startServer(); }\n"
            "main().catch(reportFatalError);\n"
        )
        runtime = _runtime(
            root="app", runtime_id="runtime:app", runtime_type="backend_api"
        )
        model = build_repository_anchor_model(
            RepositoryIdentity("Acme", "Acme server product.", "application", (), None, (), (), "medium"),
            [{"path": path, "content": content}],
            {path},
            [runtime],
        )

        anchor = model.anchor_for_path(path)
        self.assertIsNotNone(anchor)
        self.assertEqual(anchor.anchor_type, "primary_package_entry")
        self.assertTrue(anchor.primary)

    def test_camel_case_dev_entry_is_not_a_primary_product_anchor(self):
        path = "app/server/devServerMain.ts"
        runtime = _runtime(
            root="app", runtime_id="runtime:app", runtime_type="backend_api"
        )
        model = build_repository_anchor_model(
            RepositoryIdentity("Acme", "Acme server product.", "application", (), None, (), (), "medium"),
            [
                {
                    "path": path,
                    "content": "async function main() {}\nmain().catch(console.error);\n",
                }
            ],
            {path},
            [runtime],
        )

        anchor = model.anchor_for_path(path)
        self.assertIsNotNone(anchor)
        self.assertTrue(anchor.auxiliary)
        self.assertFalse(anchor.primary)

    def test_build_config_is_not_an_application_anchor_but_react_root_is(self):
        known = {"package.json", "vite.config.ts", "src/main.tsx"}
        items = [
            {"path": "package.json", "content": '{"scripts":{"dev":"vite"}}'},
            {
                "path": "vite.config.ts",
                "content": "import { defineConfig } from 'vite'; export default defineConfig({});",
            },
            {
                "path": "src/main.tsx",
                "content": "import { createRoot } from 'react-dom/client'; createRoot(document.getElementById('root')!).render(<App />);",
            },
        ]
        runtime = _runtime(root=".", runtime_type="frontend")
        identity = build_repository_identity("owner/acme", items, known, [runtime])
        model = build_repository_anchor_model(identity, items, known, [runtime])

        self.assertIsNone(model.anchor_for_path("vite.config.ts"))
        self.assertEqual(
            model.anchor_for_path("src/main.tsx").anchor_type,
            "user_facing_web_runtime",
        )

    def test_bound_imported_http_method_is_a_structural_route_anchor(self):
        path = "app/api/orders/route.ts"
        items = [
            {
                "path": path,
                "content": "import { GET } from './handler';\nexport { GET };\n",
            }
        ]
        runtime = _runtime(root=".", runtime_type="frontend")
        identity = build_repository_identity("owner/shop", items, {path}, [runtime])
        model = build_repository_anchor_model(identity, items, {path}, [runtime])

        anchor = model.anchor_for_path(path)
        self.assertIsNotNone(anchor)
        self.assertEqual(anchor.anchor_type, "api_router_root")
        self.assertEqual(anchor.symbol, "GET")

    def test_application_roots_outrank_nested_server_actions(self):
        known = {
            "package.json",
            "app/layout.tsx",
            "app/page.tsx",
            "app/settings/developer/hooks/actions.ts",
        }
        items = [
            {"path": "package.json", "content": '{"scripts":{"start":"next start"}}'},
            {"path": "app/layout.tsx", "content": "export default function RootLayout() { return null }"},
            {"path": "app/page.tsx", "content": "export default function Home() { return null }"},
            {
                "path": "app/settings/developer/hooks/actions.ts",
                "content": "'use server'; export async function rotateHook() {}",
            },
        ]
        runtime = _runtime(root=".", runtime_type="frontend")
        identity = build_repository_identity("owner/scheduler", items, known, [runtime])
        model = build_repository_anchor_model(identity, items, known, [runtime])

        self.assertTrue(model.anchor_for_path("app/layout.tsx").primary)
        self.assertTrue(model.anchor_for_path("app/page.tsx").primary)
        self.assertGreater(
            model.anchor_for_path("app/layout.tsx").score,
            model.anchor_for_path("app/settings/developer/hooks/actions.ts").score,
        )

    def test_bound_handler_route_retains_anchor_quota_over_leaf_endpoint(self):
        known = {
            "package.json",
            "app/layout.tsx",
            "app/page.tsx",
            "app/health/route.ts",
            "app/api/surveys/[surveyId]/route.ts",
            "modules/api/surveys/handler.ts",
        }
        items = [
            {"path": "package.json", "content": '{"scripts":{"start":"next start"}}'},
            {"path": "app/layout.tsx", "content": "export default function RootLayout() { return null }"},
            {"path": "app/page.tsx", "content": "export default function Home() { return null }"},
            {"path": "app/health/route.ts", "content": "export function GET() { return new Response('ok') }"},
            {
                "path": "app/api/surveys/[surveyId]/route.ts",
                "content": "import { GET } from '../../../../modules/api/surveys/handler'; export { GET };",
            },
        ]
        runtime = _runtime(root=".", runtime_type="frontend")
        identity = build_repository_identity("owner/survey-platform", items, known, [runtime])
        model = build_repository_anchor_model(identity, items, known, [runtime])

        self.assertTrue(model.anchor_for_path("app/api/surveys/[surveyId]/route.ts").primary)
        self.assertFalse(model.anchor_for_path("app/health/route.ts").primary)

    def test_nested_framework_middleware_is_not_a_primary_anchor(self):
        known = {
            "README.md",
            "src/aurora/applications.py",
            "src/aurora/routing.py",
            "src/aurora/middleware/limits.py",
        }
        application = "class Aurora:\n    async def __call__(self, scope, receive, send):\n        pass\n"
        items = [
            {"path": "README.md", "content": "Aurora is an ASGI framework."},
            {"path": "src/aurora/applications.py", "content": application},
            {"path": "src/aurora/routing.py", "content": application},
            {"path": "src/aurora/middleware/limits.py", "content": application},
        ]
        runtime = _runtime(root="src/aurora", runtime_type="library")
        identity = build_repository_identity("owner/aurora", items, known, [runtime])
        model = build_repository_anchor_model(identity, items, known, [runtime])

        self.assertTrue(model.anchor_for_path("src/aurora/applications.py").primary)
        self.assertTrue(model.anchor_for_path("src/aurora/routing.py").primary)
        self.assertFalse(model.anchor_for_path("src/aurora/middleware/limits.py").primary)

    def test_framework_public_exports_are_library_anchors(self):
        known = {"README.md", "pyproject.toml", "src/aurora/__init__.py", "src/aurora/app.py"}
        items = [
            {"path": "README.md", "content": "Aurora is an ASGI web framework for Python applications."},
            {"path": "pyproject.toml", "content": '[project]\nname="aurora"\ndescription="ASGI framework"\n'},
            {"path": "src/aurora/__init__.py", "content": "from .app import Aurora\n__all__ = ['Aurora']\n"},
        ]
        runtime = _runtime(root="src/aurora", runtime_type="library")
        identity = build_repository_identity("owner/aurora", items, known, [runtime])
        model = build_repository_anchor_model(identity, items, known, [runtime])

        self.assertEqual(identity.project_kind, "framework")
        self.assertIn("src/aurora/__init__.py", model.primary_anchor_paths)
        self.assertEqual(model.anchor_for_path("src/aurora/__init__.py").anchor_type, "public_library_api")

    def test_django_urlpattern_registration_is_a_structural_router_anchor(self):
        known = {"README.md", "shop/urls.py", "shop/views.py"}
        items = [
            {"path": "README.md", "content": "Shop is a commerce backend application."},
            {
                "path": "shop/urls.py",
                "content": "from django.urls import include, path\nurlpatterns = [path('api/', include('shop.api'))]\n",
            },
        ]
        runtime = _runtime(root="shop", runtime_id="runtime:shop", runtime_type="backend")
        identity = build_repository_identity("owner/shop", items, known, [runtime])
        model = build_repository_anchor_model(identity, items, known, [runtime])

        anchor = model.anchor_for_path("shop/urls.py")
        self.assertIsNotNone(anchor)
        self.assertEqual(anchor.anchor_type, "api_router_root")
        self.assertTrue(anchor.primary)

    def test_native_main_is_orientation_anchor_without_deep_semantics(self):
        known = {"go.mod", "cmd/tool/main.go"}
        items = [
            {"path": "go.mod", "content": "module example.com/tool\n"},
            {"path": "cmd/tool/main.go", "content": "package main\nfunc main() {}\n"},
        ]
        runtime = _runtime(root="cmd/tool", runtime_type="go_runtime")
        identity = build_repository_identity("owner/tool", items, known, [runtime])
        model = build_repository_anchor_model(identity, items, known, [runtime])

        self.assertIn("cmd/tool/main.go", model.primary_anchor_paths)
        self.assertEqual(model.anchor_for_path("cmd/tool/main.go").anchor_type, "primary_package_entry")

    def test_auxiliary_js_tooling_cannot_own_an_unsupported_go_runtime(self):
        known = {"main.go", "vite.config.ts", *(f"internal/unit_{index}.go" for index in range(8))}
        items = [
            {"path": "main.go", "content": "package main\nfunc main() {}\n"},
            {"path": "vite.config.ts", "content": "export default defineConfig({})\n"},
        ]
        runtime = _runtime(root=".", runtime_type="go_runtime")
        identity = build_repository_identity("owner/tool", items, known, [runtime])
        model = build_repository_anchor_model(identity, items, known, [runtime])

        self.assertIn("main.go", model.primary_anchor_paths)
        vite_anchor = model.anchor_for_path("vite.config.ts")
        self.assertIsNone(vite_anchor)

    def test_python_main_module_is_an_anchor_without_requiring_an_internal_guard(self):
        known = {"src/acme/__main__.py", "src/acme/cli.py"}
        items = [
            {"path": "src/acme/__main__.py", "content": "from .cli import main\nmain()\n"},
        ]
        runtime = _runtime()
        identity = build_repository_identity("owner/acme", items, known, [runtime])
        model = build_repository_anchor_model(identity, items, known, [runtime])

        self.assertIn("src/acme/__main__.py", model.primary_anchor_paths)

    def test_verified_product_anchor_reconciles_an_anchorless_helper_runtime(self):
        helper = RuntimeCandidate(
            runtime_id="runtime:packages/helper",
            root="packages/helper",
            runtime_type="package",
            score=90,
            reasons=("local connectivity",),
            auxiliary=False,
            primary=True,
            connected=False,
            entry_points=("packages/helper/server.ts",),
            manifests=("packages/helper/package.json",),
            source_files=20,
        )
        web = RuntimeCandidate(
            runtime_id="runtime:apps/web",
            root="apps/web",
            runtime_type="frontend",
            score=60,
            reasons=("workspace runtime",),
            auxiliary=False,
            primary=False,
            connected=False,
            entry_points=(),
            manifests=("apps/web/package.json",),
            source_files=200,
        )
        identity = RepositoryIdentity("acme", "Acme is a web scheduling product.", "application", ("web",), None, (), (), "medium")
        anchor = RepositoryAnchor(
            "AWEB", "apps/web/app/page.tsx", "user_facing_web_runtime", "runtime:apps/web",
            None, 119, False, True, ("exported application root surface",), (), "high"
        )
        model = RepositoryAnchorModel(identity, (anchor,), (), (), ())
        reconciled = _reconcile_runtime_candidates_with_anchors([helper, web], model)

        self.assertTrue(next(item for item in reconciled if item.runtime_id == "runtime:apps/web").primary)
        self.assertFalse(next(item for item in reconciled if item.runtime_id == "runtime:packages/helper").primary)

    def test_anchor_probes_are_bounded_and_prioritize_manifest_bindings(self):
        known = {
            "package.json", "src/cli.ts", "src/server.ts", "src/app.py",
            "src/schema.py", "src/router.py", "src/__init__.py", "src/extra/urls.py",
        }
        items = [
            {"path": "package.json", "content": '{"bin":"./src/cli.ts"}'},
        ]
        probes = anchor_probe_paths(known, items, [_runtime(root=".", runtime_type="monorepo")])

        self.assertLessEqual(len(probes), 6)
        self.assertEqual(probes[0]["path"], "src/cli.ts")
        self.assertEqual(
            sum(probe["candidate_type"] == "api_router_root" for probe in probes),
            1,
        )


class AnchorFlowTests(unittest.TestCase):
    def test_secondary_anchor_is_not_aligned_by_import_cooccurrence(self):
        identity = RepositoryIdentity("aurora", "Aurora is an ASGI framework.", "framework", ("package",), None, (), (), "medium")
        root = RepositoryAnchor("AROOT", "src/aurora/applications.py", "framework_application", "runtime:aurora", "Aurora", 300, True, True, ("ASGI callable",), ("src/aurora/middleware/limits.py",), "high")
        middleware = RepositoryAnchor("AMID", "src/aurora/middleware/limits.py", "framework_application", "runtime:aurora", "Limits", 130, False, True, ("ASGI callable",), (), "high")
        model = RepositoryAnchorModel(identity, (root, middleware), (root.anchor_id,), (root.path,), (middleware.path,))
        details = [
            {"path": root.path, "detected_role": "entry_point", "runtime_id": "runtime:aurora", "runtime_priority": "primary", "primary_anchor": True, "anchor_id": root.anchor_id, "anchor_type": root.anchor_type, "anchor_distance": 0, "anchor_source_path": root.path},
            {"path": middleware.path, "detected_role": "entry_point", "runtime_id": "runtime:aurora", "runtime_priority": "primary", "primary_anchor": False, "anchor_id": middleware.anchor_id, "anchor_type": middleware.anchor_type, "anchor_distance": 0, "anchor_source_path": middleware.path},
        ]
        context = build_flow_ranking_context([], details, repository="owner/aurora", anchor_model=model)

        self.assertTrue(context.is_anchor_aligned(root.path))
        self.assertFalse(context.is_anchor_aligned(middleware.path))

    def test_unrelated_complete_chain_is_rejected_when_primary_anchor_exists(self):
        files = [
            {"path": "src/acme/cli.py", "content": "from .engine import run\ndef main():\n    return run()\n"},
            {"path": "src/acme/engine.py", "content": "def run():\n    return True\n"},
            {"path": "src/acme/helper.py", "content": "from .utility import clean\ndef execute():\n    return clean()\n"},
            {"path": "src/acme/utility.py", "content": "def clean():\n    return True\n"},
        ]
        details = []
        for item in files:
            path = item["path"]
            details.append(
                {
                    "path": path,
                    "detected_role": "entry_point" if path in {"src/acme/cli.py", "src/acme/helper.py"} else "core_runtime",
                    "selection_reason": "generic anchor test",
                    "selection_pass": 2,
                    "dependency_expanded": path == "src/acme/engine.py",
                    "source_entry_point": "src/acme/cli.py" if path == "src/acme/engine.py" else None,
                    "was_read": True,
                    "runtime_id": "runtime:acme",
                    "runtime_type": "cli",
                    "runtime_priority": "primary",
                    "runtime_score": 500,
                    "primary_anchor": path == "src/acme/cli.py",
                    "anchor_id": "A-CLI" if path in {"src/acme/cli.py", "src/acme/engine.py"} else None,
                    "anchor_type": "cli_dispatcher" if path in {"src/acme/cli.py", "src/acme/engine.py"} else None,
                    "anchor_distance": 0 if path == "src/acme/cli.py" else 1 if path == "src/acme/engine.py" else None,
                    "anchor_source_path": "src/acme/cli.py" if path in {"src/acme/cli.py", "src/acme/engine.py"} else None,
                }
            )
        identity = RepositoryIdentity(
            project_name="acme",
            purpose="Acme runs workflows from a CLI.",
            project_kind="CLI",
            runtime_surfaces=("cli",),
            canonical_document_path=None,
            source_paths=(),
            source_hierarchy=(),
            confidence="medium",
        )
        anchor = RepositoryAnchor(
            anchor_id="A-CLI",
            path="src/acme/cli.py",
            anchor_type="cli_dispatcher",
            runtime_id="runtime:acme",
            symbol="main",
            score=300,
            primary=True,
            public=True,
            evidence=("pyproject.toml:project-script",),
            implementation_targets=("src/acme/engine.py",),
            confidence="high",
        )
        model = RepositoryAnchorModel(
            identity=identity,
            anchors=(anchor,),
            primary_anchor_ids=(anchor.anchor_id,),
            primary_anchor_paths=(anchor.path,),
            anchor_reachable_paths=("src/acme/engine.py",),
        )
        ir = build_evidence_ir(files, selection_details=details, known_paths={item["path"] for item in files})
        context = build_flow_ranking_context(files, details, repository="owner/acme", anchor_model=model)
        architecture = build_semantic_architecture(ir, flow_ranking_context=context)
        diagnostics = principal_flow_ranking_diagnostics(ir, architecture, context)

        self.assertTrue(all(flow.steps[0].file in {"src/acme/cli.py", "src/acme/engine.py"} for flow in architecture.principal_flows))
        helper = next(
            (
                item
                for item in diagnostics["rejected_high_scoring_alternatives"]
                if item["entry_interface"].startswith("src/acme/helper.py:")
            ),
            None,
        )
        if helper:
            self.assertEqual(helper["rejection_reason"], "not aligned to a verified primary anchor")

    def test_runtime_coverage_is_architectural_not_file_count(self):
        identity = RepositoryIdentity("acme", "Acme runs workflows.", "CLI", ("cli",), None, (), (), "medium")
        anchor = RepositoryAnchor("A1", "src/acme/cli.py", "cli_dispatcher", "runtime:acme", "main", 300, True, True, ("manifest",), ("src/acme/engine.py",), "high")
        model = RepositoryAnchorModel(identity, (anchor,), ("A1",), (anchor.path,), ("src/acme/engine.py",))
        details = [
            {"path": "src/acme/cli.py", "runtime_id": "runtime:acme", "detected_role": "entry_point", "was_read": True},
            {"path": "src/acme/engine.py", "runtime_id": "runtime:acme", "detected_role": "core_runtime", "was_read": True},
        ]
        coverage = build_runtime_anchor_coverage(model, [_runtime()], details)

        self.assertTrue(coverage[0].primary_anchor_known)
        self.assertTrue(coverage[0].anchor_implementation_read)
        self.assertFalse(coverage[0].meaningful_boundary_reached)
        self.assertFalse(coverage[0].principal_flow_obtained)


if __name__ == "__main__":
    unittest.main()

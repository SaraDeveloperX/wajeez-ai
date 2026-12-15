import json
import os
import unittest
from fastapi import HTTPException

from app.analyzers import ai_analysis as ai_analysis_module
from app.analyzers.architecture_map import build_architecture_map
from app.analyzers.file_filter import MAX_IMPORTANT_FILES, filter_tree
from app.analyzers.import_analyzer import analyze_imports
from app.analyzers.reading_path import build_reading_path, build_start_here
from app.analyzers.structure_analyzer import analyze_structure
from app.analyzers.url_parser import parse_github_url
from app.api import analyze as analyze_module
from app.api import chat as chat_module
from app.schemas.analyze_schema import AIAnalysis, AnalyzeRequest, FileTreeSummary, ProjectStructure, RepoMetadata


class UrlParserTests(unittest.TestCase):
    def test_parse_supported_github_urls(self):
        self.assertEqual(
            parse_github_url("https://github.com/openai/codex"),
            ("openai", "codex"),
        )
        self.assertEqual(
            parse_github_url("github.com/owner/repo.git?tab=readme"),
            ("owner", "repo"),
        )
        self.assertEqual(
            parse_github_url("https://github.com/owner/repo/tree/main/src"),
            ("owner", "repo"),
        )

    def test_rejects_invalid_github_urls(self):
        invalid_urls = [
            "",
            "https://example.com/owner/repo",
            "https://github.com",
            "https://github.com/owner",
            "ftp://github.com/owner/repo",
            "https://github.com:443/owner/repo",
            "https://user@github.com/owner/repo",
            "https://github.com/owner_with_underscore/repo",
            "https://github.com/owner/repo%2Fother",
            "https://github.com.evil.test/owner/repo",
        ]

        for invalid_url in invalid_urls:
            with self.subTest(invalid_url=invalid_url):
                with self.assertRaises(ValueError):
                    parse_github_url(invalid_url)


class FileFilterTests(unittest.TestCase):
    def test_file_filter_includes_ecosystem_markers_and_stays_bounded(self):
        tree = [
            {"path": "README.md", "type": "blob"},
            {"path": "docs/intro.md", "type": "blob"},
            {"path": "package.json", "type": "blob"},
            {"path": "package-lock.json", "type": "blob"},
            {"path": "pnpm-lock.yaml", "type": "blob"},
            {"path": "tsconfig.json", "type": "blob"},
            {"path": "next.config.ts", "type": "blob"},
            {"path": "vite.config.ts", "type": "blob"},
            {"path": "tailwind.config.ts", "type": "blob"},
            {"path": "postcss.config.mjs", "type": "blob"},
            {"path": "requirements.txt", "type": "blob"},
            {"path": "pyproject.toml", "type": "blob"},
            {"path": "poetry.lock", "type": "blob"},
            {"path": "Pipfile", "type": "blob"},
            {"path": "go.mod", "type": "blob"},
            {"path": "Cargo.toml", "type": "blob"},
            {"path": "pom.xml", "type": "blob"},
            {"path": "build.gradle", "type": "blob"},
            {"path": "Dockerfile", "type": "blob"},
            {"path": "docker-compose.yml", "type": "blob"},
            {"path": ".github/workflows/ci.yml", "type": "blob"},
            {"path": "src/main.ts", "type": "blob"},
            {"path": "app/page.tsx", "type": "blob"},
            {"path": "routes/index.ts", "type": "blob"},
            {"path": "controllers/users.ts", "type": "blob"},
            {"path": "services/users.ts", "type": "blob"},
            {"path": "components/Button.tsx", "type": "blob"},
            {"path": "lib/utils.ts", "type": "blob"},
            {"path": "tests/app.test.ts", "type": "blob"},
            {"path": "node_modules/pkg/index.js", "type": "blob"},
        ]

        result = filter_tree(tree)
        important = set(result["important_files"])

        for expected in {
            "README.md",
            "tsconfig.json",
            "go.mod",
            "Cargo.toml",
            "Dockerfile",
            ".github/workflows/ci.yml",
            "services/users.ts",
            "tests/app.test.ts",
        }:
            self.assertIn(expected, important)

        self.assertNotIn("package-lock.json", important)
        self.assertNotIn("pnpm-lock.yaml", important)
        self.assertNotIn("poetry.lock", important)
        self.assertNotIn("node_modules/pkg/index.js", important)
        self.assertLessEqual(len(result["important_files"]), MAX_IMPORTANT_FILES)

    def test_requests_like_repo_prioritizes_core_source_before_supporting_clutter(self):
        tree = [
            {"path": "README.md", "type": "blob"},
            {"path": "pyproject.toml", "type": "blob"},
            {"path": "setup.py", "type": "blob"},
            {"path": "docs/requirements.txt", "type": "blob"},
            {"path": "docs/index.rst", "type": "blob"},
            {"path": "tests/certs/README.md", "type": "blob"},
            {"path": "tests/certs/expired/README.md", "type": "blob"},
            {"path": ".github/workflows/run-tests.yml", "type": "blob"},
            {"path": ".github/workflows/lint.yml", "type": "blob"},
            {"path": "src/requests/__init__.py", "type": "blob"},
            {"path": "src/requests/api.py", "type": "blob"},
            {"path": "src/requests/sessions.py", "type": "blob"},
            {"path": "src/requests/models.py", "type": "blob"},
            {"path": "src/requests/adapters.py", "type": "blob"},
            {"path": "src/requests/exceptions.py", "type": "blob"},
            {"path": "src/requests/utils.py", "type": "blob"},
            {"path": "tests/test_requests.py", "type": "blob"},
        ]

        important = filter_tree(tree)["important_files"]

        for expected in {
            "README.md",
            "pyproject.toml",
            "setup.py",
            "src/requests/__init__.py",
            "src/requests/api.py",
            "src/requests/sessions.py",
            "src/requests/models.py",
            "src/requests/adapters.py",
        }:
            self.assertIn(expected, important)

        self.assertLess(
            important.index("src/requests/api.py"),
            important.index(".github/workflows/run-tests.yml"),
        )
        self.assertLess(
            important.index("src/requests/sessions.py"),
            important.index("tests/certs/README.md"),
        )
        self.assertLess(
            important.index("src/requests/models.py"),
            important.index("docs/requirements.txt"),
        )
        self.assertLess(
            important.index("tests/test_requests.py"),
            important.index(".github/workflows/lint.yml"),
        )


class ImportAnalyzerTests(unittest.TestCase):
    def test_python_import_parser_avoids_multiline_malformed_targets(self):
        relationships = analyze_imports(
            [
                {
                    "path": "src/requests/__init__.py",
                    "content": """
import os
import sys
import requests.sessions as sessions

if sys.version_info < (3, 10):
    pass

try:
    import warnings
except ImportError:
    pass

from requests import Session
from .models import Request
from . import utils
""",
                }
            ]
        )

        targets = [rel["target"] for rel in relationships]

        for expected in {"os", "sys", "requests.sessions", "warnings", "requests", ".models", "."}:
            self.assertIn(expected, targets)

        self.assertNotIn("sys\n\nif sys.version_info", targets)
        self.assertNotIn("warnings\n\ntry", targets)
        self.assertTrue(all("\n" not in target for target in targets))
        self.assertTrue(all(" " not in target for target in targets))


class StructureAnalyzerTests(unittest.TestCase):
    def test_python_library_public_api_files_are_entry_surfaces(self):
        important_files = [
            "README.md",
            "pyproject.toml",
            "src/requests/__init__.py",
            "src/requests/api.py",
            "src/requests/sessions.py",
            "src/requests/models.py",
            "src/requests/status_codes.py",
            "tests/test_requests.py",
        ]
        files_content = [
            {
                "path": "pyproject.toml",
                "content": "[project]\nname = 'requests'\n",
                "content_preview": "",
            }
        ]

        result = analyze_structure(
            folders=["src", "src/requests", "tests"],
            important_files=important_files,
            files_content=files_content,
        )

        self.assertEqual(result["project_type"], "Python library")
        self.assertIn("src/requests/__init__.py", result["entry_points"])
        self.assertIn("src/requests/api.py", result["entry_points"])
        self.assertIn("src/requests/sessions.py", result["entry_points"])
        self.assertIn("src/requests/models.py", result["entry_points"])
        self.assertNotIn("src/requests/status_codes.py", result["entry_points"])
        self.assertNotIn("tests/test_requests.py", result["entry_points"])


class ReadingPathTests(unittest.TestCase):
    def test_reading_path_orders_repository_review_steps(self):
        important_files = [
            "README.md",
            "package.json",
            "src/main.ts",
            "src/App.tsx",
            "src/api/routes.ts",
            "src/services/users.ts",
            "src/lib/utils.ts",
            "tests/app.test.ts",
        ]

        steps = build_reading_path(
            important_files=important_files,
            folders=["src", "src/api", "tests"],
            structure={"entry_points": ["src/main.ts"]},
        )

        titles = [step["title"] for step in steps]
        self.assertEqual(titles[0], "Start with the project overview")
        self.assertIn("Review setup and configuration", titles)
        self.assertIn("Find the main entry points", titles)
        self.assertIn("Follow routes, controllers, and services", titles)
        self.assertIn("Check tests and automation", titles)

        api_step = next(
            step for step in steps if step["title"] == "Follow routes, controllers, and services"
        )
        self.assertIn("src/api/routes.ts", api_step["files"])
        self.assertIn("requests", api_step["reason"])
        self.assertIn("workflows", api_step["reason"])

        overview_step = steps[0]
        self.assertIn("project purpose", overview_step["reason"])
        self.assertIn("setup", overview_step["reason"])

        config_step = next(
            step for step in steps if step["title"] == "Review setup and configuration"
        )
        self.assertIn("dependencies", config_step["reason"])
        self.assertIn("runtime setup", config_step["reason"])

        entry_step = next(
            step for step in steps if step["title"] == "Find the main entry points"
        )
        self.assertIn("startup flow", entry_step["reason"])

        test_step = next(
            step for step in steps if step["title"] == "Check tests and automation"
        )
        self.assertIn("expected behavior", test_step["reason"])

    def test_reading_path_overview_avoids_weak_supporting_docs(self):
        important_files = [
            "README.md",
            "pyproject.toml",
            "src/requests/__init__.py",
            "src/requests/api.py",
            "docs/requirements.txt",
            "tests/certs/README.md",
            "docs/index.rst",
            ".github/workflows/run-tests.yml",
        ]

        steps = build_reading_path(
            important_files=important_files,
            folders=["src", "docs", "tests"],
            structure={"entry_points": ["src/requests/__init__.py", "src/requests/api.py"]},
        )

        overview_step = steps[0]
        self.assertEqual(overview_step["title"], "Start with the project overview")
        self.assertEqual(overview_step["files"][0], "README.md")
        self.assertIn("docs/index.rst", overview_step["files"])
        self.assertNotIn("docs/requirements.txt", overview_step["files"])
        self.assertNotIn("tests/certs/README.md", overview_step["files"])

        entry_step = next(
            step for step in steps if step["title"] == "Find the main entry points"
        )
        self.assertIn("public API surface", entry_step["reason"])

    def test_reading_path_overview_keeps_support_docs_out_when_readme_exists(self):
        important_files = [
            "README.md",
            "docs/requirements.txt",
            "tests/certs/README.md",
            "tests/certs/expired/README.md",
            "pyproject.toml",
            "src/requests/__init__.py",
            "src/requests/api.py",
        ]

        steps = build_reading_path(
            important_files=important_files,
            folders=["src", "docs", "tests"],
            structure={"entry_points": ["src/requests/__init__.py", "src/requests/api.py"]},
        )

        overview_step = steps[0]
        self.assertEqual(overview_step["title"], "Start with the project overview")
        self.assertEqual(overview_step["files"], ["README.md"])
        self.assertNotIn("docs/requirements.txt", overview_step["files"])
        self.assertNotIn("tests/certs/README.md", overview_step["files"])
        self.assertNotIn("tests/certs/expired/README.md", overview_step["files"])

    def test_start_here_returns_ordered_per_file_items(self):
        items = build_start_here(
            important_files=[
                "README.md",
                "package.json",
                "src/main.ts",
                "src/api/routes.ts",
                "src/services/llm_service.ts",
                "src/lib/utils.ts",
                "tests/app.test.ts",
            ],
            folders=["src", "src/api", "tests"],
            structure={"entry_points": ["src/main.ts"]},
        )

        self.assertGreaterEqual(len(items), 3)
        self.assertLessEqual(len(items), 6)
        self.assertEqual(items[0]["order"], 1)
        self.assertEqual(items[0]["path"], "README.md")
        self.assertEqual(items[0]["category"], "overview")
        self.assertTrue(all(item["reason"] for item in items))
        self.assertTrue(all(item["what_to_notice"] for item in items))
        self.assertEqual(len({item["path"] for item in items}), len(items))
        self.assertGreaterEqual(len(items), 3)
        self.assertLessEqual(len(items), 6)
        self.assertIn("entry_point", {item["category"] for item in items})
        self.assertIn("core_flow", {item["category"] for item in items})
        paths = [item["path"] for item in items]
        if "package.json" in paths:
            self.assertLess(paths.index("src/main.ts"), paths.index("package.json"))
            self.assertLess(paths.index("src/api/routes.ts"), paths.index("package.json"))
        self.assertNotIn("This file is important", " ".join(item["reason"] for item in items))

    def test_start_here_prefers_flask_core_source_over_examples_and_config(self):
        items = build_start_here(
            important_files=[
                "README.md",
                "pyproject.toml",
                "examples/tutorial/app.py",
                "examples/javascript/js_example.py",
                "docs/conf.py",
                "src/flask/__init__.py",
                "src/flask/app.py",
                "src/flask/sansio/app.py",
                "src/flask/blueprints.py",
                "src/flask/sessions.py",
                "src/flask/cli.py",
                "tests/test_basic.py",
            ],
            folders=["src", "src/flask", "examples", "docs", "tests"],
            structure={
                "project_type": "Flask backend",
                "entry_points": [
                    "src/flask/__init__.py",
                    "src/flask/app.py",
                    "src/flask/sessions.py",
                ],
            },
        )

        paths = [item["path"] for item in items]
        reasons = [item["reason"] for item in items]

        self.assertGreaterEqual(len(items), 3)
        self.assertLessEqual(len(items), 6)
        self.assertEqual(paths[0], "README.md")
        self.assertIn("src/flask/__init__.py", paths)
        self.assertIn("src/flask/app.py", paths)
        self.assertIn("src/flask/blueprints.py", paths)
        self.assertIn("src/flask/sessions.py", paths)
        self.assertNotIn("pyproject.toml", paths)
        self.assertFalse(any(path.startswith("examples/") for path in paths))
        self.assertGreater(len(set(reasons)), 1)
        joined_text = " ".join(
            reasons + [item["what_to_notice"] for item in items]
        ).lower()
        self.assertNotIn("open this file to build context", joined_text)
        self.assertNotIn("use the generated reading path", joined_text)


class ArchitectureMapTests(unittest.TestCase):
    def test_architecture_map_uses_human_level_nodes(self):
        result = build_architecture_map(
            important_files=[
                "frontend/src/app/page.tsx",
                "frontend/src/components/results/ResultsPage.tsx",
                "backend/app/api/analyze.py",
                "backend/app/api/chat.py",
                "backend/app/services/llm_service.py",
                "backend/app/services/auth_service.py",
                "backend/app/services/pinecone_service.py",
                "backend/requirements.txt",
            ],
            tech_stack={
                "frontend": ["Next.js", "React"],
                "backend": ["FastAPI"],
                "database": [],
                "ai": ["OpenAI"],
                "languages": ["Python", "TypeScript"],
                "tools": [],
            },
            structure={"project_type": "Full-stack application"},
            import_relationships=[
                {
                    "source": "backend/app/api/analyze.py",
                    "target": "httpx",
                    "type": "imports",
                }
            ],
        )

        node_types = {node["type"] for node in result["nodes"]}
        node_ids = {node["id"] for node in result["nodes"]}
        raw_file_ids = {
            "frontend/src/app/page.tsx",
            "backend/app/api/analyze.py",
            "backend/app/services/llm_service.py",
        }
        self.assertIn("ui", node_types)
        self.assertIn("api", node_types)
        self.assertIn("service", node_types)
        self.assertIn("llm", node_types)
        self.assertTrue(node_types <= {"ui", "api", "service", "database", "external_api", "llm", "auth", "storage", "tooling", "unknown"})
        self.assertFalse(node_ids.intersection(raw_file_ids))
        self.assertLessEqual(len(result["nodes"]), 6)
        self.assertTrue(result["summary"])
        self.assertTrue(all("files" in node for node in result["nodes"]))
        self.assertTrue(all("relationship" in edge for edge in result["edges"]))
        self.assertTrue(all("evidence_files" in edge for edge in result["edges"]))

    def test_architecture_map_uses_framework_nodes_for_flask_package(self):
        result = build_architecture_map(
            important_files=[
                "README.md",
                "pyproject.toml",
                "examples/tutorial/app.py",
                "src/flask/__init__.py",
                "src/flask/app.py",
                "src/flask/sansio/app.py",
                "src/flask/blueprints.py",
                "src/flask/sessions.py",
                "src/flask/cli.py",
                "tests/test_basic.py",
            ],
            tech_stack={
                "frontend": [],
                "backend": ["Flask"],
                "database": [],
                "ai": [],
                "languages": ["Python"],
                "tools": ["Pytest"],
            },
            structure={"project_type": "Flask backend"},
            import_relationships=[
                {
                    "source": "src/flask/app.py",
                    "target": ".sessions",
                    "type": "imports",
                    "raw_import": "from .sessions import SecureCookieSessionInterface",
                }
            ],
        )

        labels = {node["label"] for node in result["nodes"]}
        node_ids = {node["id"] for node in result["nodes"]}
        node_types = {node["type"] for node in result["nodes"]}
        all_evidence = [
            path
            for node in result["nodes"]
            for path in node.get("files", [])
        ] + [
            path
            for edge in result["edges"]
            for path in edge.get("evidence_files", [])
        ]

        self.assertIn("Core Framework", labels)
        self.assertIn("App / Request Handling", labels)
        self.assertIn("Routing / Blueprints", labels)
        self.assertIn("Sessions / Config", labels)
        self.assertLessEqual(len(result["nodes"]), 6)
        self.assertNotIn("ui", node_ids)
        self.assertNotIn("api", node_ids)
        self.assertNotIn("llm", node_ids)
        self.assertNotIn("auth", node_ids)
        self.assertNotIn("database", node_ids)
        self.assertNotIn("UI", labels)
        self.assertNotIn("API", labels)
        self.assertNotIn("LLM", labels)
        self.assertNotIn("Auth", labels)
        self.assertNotIn("Database", labels)
        self.assertTrue(node_types <= {"service", "tooling"})
        self.assertTrue(all("\n" not in path for path in all_evidence))
        self.assertTrue(all(not path.lower().startswith("from ") for path in all_evidence))
        self.assertTrue(all(not path.lower().startswith("import ") for path in all_evidence))

    def test_architecture_map_does_not_invent_app_nodes_without_evidence(self):
        result = build_architecture_map(
            important_files=[
                "README.md",
                "pyproject.toml",
                "src/flask/__init__.py",
                "src/flask/app.py",
                "src/flask/blueprints.py",
                "src/flask/sessions.py",
            ],
            tech_stack={
                "frontend": [],
                "backend": ["Flask"],
                "database": [],
                "ai": [],
                "languages": ["Python"],
                "tools": [],
            },
            structure={"project_type": "Flask backend"},
            import_relationships=[],
        )

        forbidden = {"UI", "API", "LLM", "Auth", "Database"}
        self.assertTrue(forbidden.isdisjoint({node["label"] for node in result["nodes"]}))


class ProjectBriefTests(unittest.TestCase):
    def test_project_brief_uses_specific_flask_defaults_and_compact_evidence(self):
        file_tree = FileTreeSummary(
            total_files=12,
            analyzed_files=12,
            ignored_files_count=0,
            folders=["src", "src/flask", "examples", "tests"],
            important_files=[
                "README.md",
                "pyproject.toml",
                "examples/tutorial/app.py",
                "src/flask/__init__.py",
                "src/flask/app.py",
                "src/flask/sansio/app.py",
                "src/flask/blueprints.py",
                "src/flask/sessions.py",
                "tests/test_basic.py",
            ],
        )
        raw_contents = [
            {"path": "README.md", "content_preview": "Flask web framework"},
            {"path": "pyproject.toml", "content_preview": "name = 'Flask'"},
            {"path": "examples/tutorial/app.py", "content_preview": "from flask import Flask"},
            {"path": "src/flask/__init__.py", "content_preview": "from .app import Flask"},
            {"path": "src/flask/app.py", "content_preview": "class Flask:"},
            {"path": "src/flask/blueprints.py", "content_preview": "class Blueprint:"},
            {"path": "src/flask/sessions.py", "content_preview": "class SessionMixin:"},
        ]
        ai_raw = {
            "project_brief": {
                "what_it_does": "A modular architecture catering to developers.",
                "why_it_exists": "Use the generated reading path to understand the project.",
                "how_it_works": "Open this file to build context before moving deeper into the repository.",
                "what_matters_most": "Use the generated reading path.",
                "confidence": "high",
                "evidence_files": [
                    "from flask import Flask",
                    "examples/tutorial/app.py",
                    "pyproject.toml",
                    "src/flask/app.py",
                    "src/flask/sessions.py",
                    "src/flask/__init__.py",
                ],
            }
        }

        brief = analyze_module._build_project_brief(
            metadata=RepoMetadata(
                name="flask",
                full_name="pallets/flask",
                description="The Python micro framework for building web applications.",
            ),
            structure=ProjectStructure(
                project_type="Flask backend",
                entry_points=["src/flask/__init__.py", "src/flask/app.py"],
            ),
            ai_analysis=AIAnalysis(
                overview="A modular architecture catering to developers.",
                architecture_summary="Use the generated reading path.",
            ),
            ai_raw=ai_raw,
            raw_contents=raw_contents,
            import_relationships=[],
            reading_path=[
                {
                    "title": "Find the main entry points",
                    "files": ["src/flask/__init__.py", "src/flask/app.py"],
                    "reason": "Trace the framework surface.",
                }
            ],
            file_tree=file_tree,
            warnings=[],
        )

        display_text = " ".join(
            [
                brief.what_it_does,
                brief.why_it_exists,
                brief.how_it_works,
                brief.what_matters_most,
            ]
        ).lower()
        self.assertIn("flask is a python web framework", brief.what_it_does.lower())
        self.assertIn("app object connects routing", brief.what_matters_most.lower())
        self.assertNotIn("use the generated reading path", display_text)
        self.assertNotIn("open this file to build context", display_text)
        self.assertNotIn("catering to developers", display_text)
        self.assertLessEqual(len(brief.evidence_files), 4)
        self.assertIn("README.md", brief.evidence_files)
        self.assertIn("src/flask/__init__.py", brief.evidence_files)
        self.assertIn("src/flask/app.py", brief.evidence_files)
        self.assertFalse(any(path.startswith("examples/") for path in brief.evidence_files))
        self.assertNotIn("pyproject.toml", brief.evidence_files)
        self.assertTrue(all("\n" not in path for path in brief.evidence_files))
        self.assertTrue(all(not path.lower().startswith("from ") for path in brief.evidence_files))


class AIAnalysisPromptTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.original_call_llm = ai_analysis_module.call_llm

    async def asyncTearDown(self):
        ai_analysis_module.call_llm = self.original_call_llm

    async def test_prompt_prefers_learner_next_steps_and_limits_generic_advice(self):
        captured: dict[str, str] = {}

        async def fake_call_llm(system_prompt: str, user_prompt: str):
            captured["system_prompt"] = system_prompt
            captured["user_prompt"] = user_prompt
            return None

        ai_analysis_module.call_llm = fake_call_llm

        result = await ai_analysis_module.run_ai_analysis(
            metadata={
                "full_name": "psf/requests",
                "description": "A simple, yet elegant, HTTP library.",
            },
            file_tree={
                "total_files": 130,
                "analyzed_files": 130,
                "ignored_files_count": 0,
                "folders": ["src", "tests", "docs"],
                "important_files": [
                    "README.md",
                    "pyproject.toml",
                    "src/requests/api.py",
                    "src/requests/sessions.py",
                    "tests/test_requests.py",
                ],
            },
            tech_stack={"languages": ["Python"], "tools": ["Pytest"]},
            structure={
                "project_type": "Python library",
                "entry_points": ["src/requests/api.py", "src/requests/sessions.py"],
            },
            files_content=[
                {
                    "path": "src/requests/api.py",
                    "size": 100,
                    "language_hint": "python",
                    "content": "def get(url, params=None, **kwargs):\n    return request('get', url, params=params, **kwargs)\n",
                },
                {
                    "path": "src/requests/sessions.py",
                    "size": 100,
                    "language_hint": "python",
                    "content": "class Session:\n    def request(self, method, url, **kwargs):\n        pass\n",
                },
            ],
            import_relationships=[
                {"source": "src/requests/api.py", "target": ".sessions", "type": "imports"},
            ],
            graph_json={"nodes": [], "edges": [{"source": "src/requests/api.py", "target": ".sessions"}]},
            reading_path=[
                {
                    "title": "Find the main entry points",
                    "files": ["src/requests/api.py", "src/requests/sessions.py"],
                    "reason": "Trace the public API surface.",
                }
            ],
            warnings=[
                "Wajeez read 23 selected file(s) out of 130 analyzed repository file(s), so this is a prioritized first-pass sample."
            ],
        )

        self.assertIsNone(result)
        system_prompt = captured["system_prompt"]
        user_prompt = captured["user_prompt"]

        self.assertIn("Default suggestions are for a learner/developer", system_prompt)
        self.assertIn("project_brief", system_prompt)
        self.assertIn("why_it_exists", system_prompt)
        self.assertIn("who_it_is_for", system_prompt)
        self.assertIn("what_matters_most", system_prompt)
        self.assertIn("confidence", system_prompt)
        self.assertIn("Do not recommend improving tests unless", system_prompt)
        self.assertIn("Do not recommend improving README/docs unless", system_prompt)
        self.assertIn("Do not recommend generic best practices", system_prompt)
        self.assertIn("concrete, learner-focused next steps", system_prompt)
        self.assertIn("Only include maintainer improvement advice when direct evidence proves a gap", system_prompt)
        self.assertIn("Health notes must be factual and limitation-based", system_prompt)
        self.assertIn("If Known Analysis Limits", system_prompt)
        self.assertIn("includes sampling", system_prompt)

        self.assertIn("## Known Analysis Limits", user_prompt)
        self.assertIn("prioritized first-pass sample", user_prompt)
        self.assertIn("src/requests/api.py", user_prompt)
        self.assertIn("src/requests/sessions.py", user_prompt)


class AnalyzeFlowTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.originals = {
            "fetch_github_metadata": analyze_module.fetch_github_metadata,
            "fetch_file_tree": analyze_module.fetch_file_tree,
            "read_important_files": analyze_module.read_important_files,
            "build_repository_code_index": analyze_module.build_repository_code_index,
            "run_ai_analysis": analyze_module.run_ai_analysis,
            "_rag_env_missing": analyze_module._rag_env_missing,
        }
        self.env_backup = {
            key: os.environ.get(key)
            for key in (
                "OPENAI_API_KEY",
                "PINECONE_API_KEY",
                "PINECONE_HOST",
                "ENABLE_INITIAL_INDEXING",
                "ANALYSIS_TIMEOUT_SECONDS",
            )
        }
        os.environ["ENABLE_INITIAL_INDEXING"] = "false"
        async def fake_code_index(**kwargs):
            return {
                "version": "11A.1",
                "repository": f"{kwargs['owner']}/{kwargs['repo']}",
                "ref": kwargs["ref"],
                "status": "complete",
                "complete": True,
                "incomplete_reasons": [],
                "files": [],
                "symbols": [],
                "relationships": [],
                "repository_identity": [],
                "lookups": {"by_name": {}, "by_qualified_name": {}},
                "metrics": {},
            }
        analyze_module.build_repository_code_index = fake_code_index


    async def asyncTearDown(self):
        for name, value in self.originals.items():
            setattr(analyze_module, name, value)
        for key, value in self.env_backup.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    def test_readme_limit_warning_uses_original_selection_snapshot(self):
        original = FileTreeSummary(
            total_files=20,
            analyzed_files=20,
            important_files=["README.md", "src/main.ts"],
        )
        presented = original.model_copy(deep=True)
        presented.important_files = ["src/main.ts"]

        warnings = analyze_module._build_analysis_limit_warnings(
            file_tree=original,
            selected_paths=["README.md", "src/main.ts"],
            raw_contents=[
                {
                    "path": "README.md",
                    "content": "A readable repository overview with enough detail for analysis.",
                }
            ],
            import_relationships=[],
            graph_json=analyze_module.GraphJson(),
            tech_stack=analyze_module.TechStack(languages=["TypeScript"]),
        )

        self.assertEqual(presented.important_files, ["src/main.ts"])
        self.assertFalse(any("README evidence is missing" in item for item in warnings))

    async def test_private_repo_is_rejected(self):
        async def fake_metadata(owner, repo):
            return {
                "name": repo,
                "full_name": f"{owner}/{repo}",
                "private": True,
                "default_branch": "main",
            }

        analyze_module.fetch_github_metadata = fake_metadata

        with self.assertRaises(HTTPException) as ctx:
            await analyze_module.analyze_repo(
                AnalyzeRequest(github_url="https://github.com/owner/private-repo"),
                user_id=None,
            )

        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("Private repositories are not supported", ctx.exception.detail)

    async def test_ingestion_summary_and_warnings_are_returned(self):
        async def fake_metadata(owner, repo):
            return {
                "name": repo,
                "full_name": f"{owner}/{repo}",
                "description": "Test repo",
                "language": "TypeScript",
                "private": False,
                "default_branch": "main",
            }

        async def fake_tree(owner, repo, branch):
            return {
                "truncated": True,
                "tree": [
                    {"path": "README.md", "type": "blob"},
                    {"path": "package.json", "type": "blob"},
                    {"path": "src/main.ts", "type": "blob"},
                    {"path": "src/services/api.ts", "type": "blob"},
                    {"path": "tests/app.test.ts", "type": "blob"},
                ],
            }

        async def fake_read(owner, repo, branch, important_files, **selection_context):
            return {
                "selected_paths": [
                    "README.md",
                    "package.json",
                    "src/main.ts",
                    "src/services/api.ts",
                    "tests/app.test.ts",
                ],
                "files": [
                    {
                        "path": "README.md",
                        "size": 20,
                        "language_hint": "markdown",
                        "content_preview": "Test repo",
                        "content": "Test repo",
                    }
                ],
                "skipped": [
                    {"path": "package.json", "reason": "oversized"},
                    {"path": "src/main.ts", "reason": "binary"},
                    {"path": "src/services/api.ts", "reason": "non_200"},
                    {"path": "tests/app.test.ts", "reason": "unsupported_file_type"},
                ],
            }

        async def fake_ai(*args, **kwargs):
            return None

        analyze_module.fetch_github_metadata = fake_metadata
        analyze_module.fetch_file_tree = fake_tree
        analyze_module.read_important_files = fake_read
        analyze_module.run_ai_analysis = fake_ai
        analyze_module._rag_env_missing = lambda: ["OPENAI_API_KEY"]

        result = await analyze_module.analyze_repo(
            AnalyzeRequest(github_url="https://github.com/owner/repo"),
            user_id=None,
        )

        self.assertEqual(result.ingestion_summary.total_files, 5)
        self.assertEqual(result.ingestion_summary.selected_files_count, 5)
        self.assertEqual(result.ingestion_summary.read_files_count, 1)
        self.assertEqual(result.ingestion_summary.skipped_oversized_files_count, 1)
        self.assertEqual(result.ingestion_summary.skipped_binary_non_utf8_files_count, 1)
        self.assertEqual(result.ingestion_summary.failed_raw_fetch_count, 1)
        self.assertTrue(result.ingestion_summary.github_tree_truncated)
        self.assertTrue(result.ingestion_summary.ai_analysis_skipped)
        self.assertEqual(result.rag_indexing.status, "indexing_skipped")
        self.assertTrue(result.reading_path)
        self.assertTrue(result.start_here)
        # Sparse evidence should not be padded into a generic three-step plan.
        self.assertGreaterEqual(len(result.start_here), 1)
        self.assertLessEqual(len(result.start_here), 6)
        self.assertEqual(
            len({item.path for item in result.start_here}),
            len(result.start_here),
        )
        self.assertFalse(result.architecture_map.nodes)
        self.assertFalse(result.architecture_map.edges)
        self.assertFalse(
            {node.id for node in result.architecture_map.nodes}.intersection(
                {node.id for node in result.graph_json.nodes}
            )
        )
        self.assertTrue(
            all(
                node.type
                in {
                    "ui",
                    "api",
                    "service",
                    "database",
                    "external_api",
                    "llm",
                    "auth",
                    "storage",
                    "tooling",
                    "unknown",
                }
                for node in result.architecture_map.nodes
            )
        )
        self.assertEqual(result.ask_wajeez.repo_full_name, "owner/repo")
        self.assertEqual(result.ask_wajeez.grounding, "analysis_context")
        self.assertFalse(result.ask_wajeez.suggested_questions)
        self.assertEqual(result.project_brief.confidence, "low")
        self.assertTrue(result.project_brief.what_it_does)
        self.assertFalse(result.project_brief.problem_it_solves)
        self.assertFalse(result.project_brief.most_important_thing)
        self.assertTrue(result.professional_analysis.limitations)
        self.assertEqual(result.appendix.tech_stack, result.tech_stack)
        self.assertEqual(result.appendix.technical_details, result.structure)
        self.assertEqual(result.appendix.graph_internals, result.graph_json)
        self.assertEqual(result.appendix.ingestion_summary, result.ingestion_summary)
        self.assertEqual(result.appendix.warnings, result.warnings)
        self.assertEqual(
            result.appendix.readable_file_previews,
            result.important_files_content,
        )
        self.assertIsNotNone(result.file_tree)
        self.assertIsNotNone(result.tech_stack)
        self.assertIsNotNone(result.structure)
        self.assertIsNotNone(result.graph_json)
        self.assertGreaterEqual(len(result.warnings), 5)
        self.assertTrue(
            any("analysis continued with readable source" in warning for warning in result.warnings)
        )
        self.assertTrue(
            any("File indexing was skipped" in warning for warning in result.warnings)
        )

    async def test_low_signal_repo_gets_cautious_ai_summary_and_warnings(self):
        async def fake_metadata(owner, repo):
            return {
                "name": repo,
                "full_name": f"{owner}/{repo}",
                "description": "Tiny demo repository",
                "language": None,
                "private": False,
                "default_branch": "main",
            }

        async def fake_tree(owner, repo, branch):
            return {
                "truncated": False,
                "tree": [
                    {"path": "README.md", "type": "blob"},
                ],
            }

        async def fake_read(owner, repo, branch, important_files, **selection_context):
            return {
                "selected_paths": ["README.md"],
                "files": [
                    {
                        "path": "README.md",
                        "size": 28,
                        "language_hint": "markdown",
                        "content_preview": "My first repository.",
                        "content": "My first repository.",
                    }
                ],
                "skipped": [],
            }

        async def inflated_ai(*args, **kwargs):
            return {
                "overview": "This is a full-stack platform with multiple production features.",
                "architecture_summary": "A layered service architecture coordinates APIs, workers, and storage.",
                "main_features": ["User management", "Payments", "Background jobs"],
                "suggestions": ["Document the architecture in more detail."],
                "health_notes": ["Looks production ready."],
            }

        analyze_module.fetch_github_metadata = fake_metadata
        analyze_module.fetch_file_tree = fake_tree
        analyze_module.read_important_files = fake_read
        analyze_module.run_ai_analysis = inflated_ai
        analyze_module._rag_env_missing = lambda: ["OPENAI_API_KEY"]

        result = await analyze_module.analyze_repo(
            AnalyzeRequest(github_url="https://github.com/octocat/Hello-World"),
            user_id=None,
        )

        self.assertIsNotNone(result.ai_analysis)
        self.assertIn(
            "Available repository evidence is limited",
            result.ai_analysis.architecture_summary,
        )
        self.assertEqual(result.project_brief.confidence, "low")
        self.assertIn("no invocation path", result.project_brief.how_it_works)
        self.assertFalse(result.ai_analysis.main_features)
        self.assertTrue(
            any("README evidence is very short" in warning for warning in result.warnings)
        )
        self.assertTrue(
            any("avoid strong architecture" in warning for warning in result.warnings)
        )
        self.assertFalse(result.ai_analysis.health_notes)
        self.assertFalse(result.professional_analysis.architecture_graph.edges)

    async def test_missing_readme_creates_honest_limitation_warning(self):
        async def fake_metadata(owner, repo):
            return {
                "name": repo,
                "full_name": f"{owner}/{repo}",
                "description": None,
                "language": "TypeScript",
                "private": False,
                "default_branch": "main",
            }

        async def fake_tree(owner, repo, branch):
            return {
                "truncated": False,
                "tree": [
                    {"path": "package.json", "type": "blob"},
                    {"path": "src/main.ts", "type": "blob"},
                ],
            }

        async def fake_read(owner, repo, branch, important_files, **selection_context):
            return {
                "selected_paths": ["package.json", "src/main.ts"],
                "files": [
                    {
                        "path": "package.json",
                        "size": 80,
                        "language_hint": "json",
                        "content_preview": '{"scripts":{"start":"node src/main.ts"},"dependencies":{}}',
                        "content": '{"scripts":{"start":"node src/main.ts"},"dependencies":{}}',
                    },
                    {
                        "path": "src/main.ts",
                        "size": 20,
                        "language_hint": "typescript",
                        "content_preview": "console.log('hello')",
                        "content": "console.log('hello')",
                    },
                ],
                "skipped": [],
            }

        async def fake_ai(*args, **kwargs):
            return None

        analyze_module.fetch_github_metadata = fake_metadata
        analyze_module.fetch_file_tree = fake_tree
        analyze_module.read_important_files = fake_read
        analyze_module.run_ai_analysis = fake_ai
        analyze_module._rag_env_missing = lambda: ["OPENAI_API_KEY"]

        result = await analyze_module.analyze_repo(
            AnalyzeRequest(github_url="https://github.com/owner/no-readme"),
            user_id=None,
        )

        self.assertTrue(
            any("README evidence is missing" in warning for warning in result.warnings)
        )
        self.assertTrue(
            any("dependency graph analysis is limited" in warning for warning in result.warnings)
        )


class ChatContextTests(unittest.TestCase):
    def test_compact_summary_includes_focused_outputs_and_selected_previews(self):
        summary = json.loads(
            chat_module._build_compact_summary(
                {
                    "project_brief": {
                        "what_it_does": "Explains repositories.",
                        "why_it_exists": "Helps users understand code quickly.",
                    },
                    "start_here": [
                        {
                            "path": "backend/app/api/analyze.py",
                            "reason": "Coordinates analysis.",
                        }
                    ],
                    "architecture_map": {
                        "nodes": [
                            {"id": "api", "label": "API", "type": "api"}
                        ],
                        "edges": [],
                    },
                    "ask_wajeez": {
                        "suggested_questions": ["Explain the main flow."]
                    },
                    "important_files_content": [
                        {
                            "path": "backend/app/api/analyze.py",
                            "language_hint": "python",
                            "content_preview": "def analyze_repo(): pass",
                        }
                    ],
                    "tech_stack": {"backend": ["FastAPI"]},
                    "graph_json": {
                        "nodes": [{"id": "backend/app/api/analyze.py"}],
                        "edges": [{"source": "a", "target": "b"}],
                    },
                }
            )
        )

        self.assertIn("project_brief", summary)
        self.assertIn("start_here", summary)
        self.assertIn("architecture_map", summary)
        self.assertIn("selected_file_previews", summary)
        self.assertEqual(
            summary["selected_file_previews"][0]["path"],
            "backend/app/api/analyze.py",
        )
        self.assertEqual(summary["graph_summary"]["total_nodes"], 1)


if __name__ == "__main__":
    unittest.main()

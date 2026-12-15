import unittest

from app.analyzers import architecture_evidence_closure as module
from app.analyzers.claim_grounding import validate_claim_sources
from app.analyzers.query_modes import mode_evidence_chunks


URLS = """from . import views
urlpatterns = [
    path("ping/<uuid:code>", views.ping),
]
"""

VIEWS = """from .models import Check
def ping(request, code, check: Check | None = None):
    check.ping(request)
"""

MODELS = """class Ping:
    def save(self):
        pass

class Check:
    def ping(self, request):
        ping = Ping()
        ping.save()
"""


def _context():
    return {
        "surface_selection": {
            "analysis_mode": "automatic",
            "selected_surface_id": None,
            "candidate_surfaces": [],
        },
        "professional_analysis": {
            "architecture_summary": {
                "runtime_units": [{"entry_points": ["app/urls.py"]}],
            },
            "architecture_coverage": {
                "runtime_tracks": [{
                    "runtime_id": "runtime:.",
                    "anchor_paths": ["app/urls.py"],
                }],
            },
        },
    }


class ArchitectureEvidenceClosureTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.original_tree = module._bounded_tree
        self.original_read = module._read_batch

    async def asyncTearDown(self):
        module._bounded_tree = self.original_tree
        module._read_batch = self.original_read

    async def test_route_handler_domain_write_closes_in_three_rounds(self):
        contents = {
            "app/urls.py": URLS,
            "app/views.py": VIEWS,
            "app/models.py": MODELS,
        }

        async def tree(*_args):
            return {"tree": [
                {"type": "blob", "path": path, "size": len(text.encode())}
                for path, text in contents.items()
            ], "truncated": False}

        async def read(_owner, _repo, _ref, paths, **_kwargs):
            return [
                {"path": path, "content": contents[path], "size": len(contents[path].encode())}
                for path in paths if path in contents
            ]

        module._bounded_tree = tree
        module._read_batch = read
        result = await module.acquire_architecture_evidence(
            owner="owner",
            repo="repo",
            ref="commit",
            question=(
                "Trace the request from `app/urls.py` through `app/views.py` "
                "to the `Check` operation in `app/models.py` that records it."
            ),
            context=_context(),
        )
        self.assertEqual(result.status, "completed")
        self.assertEqual(result.rounds_completed, 3)
        self.assertEqual(result.files_read, [
            "app/urls.py", "app/views.py", "app/models.py",
        ])
        self.assertTrue(all(
            item["source_type"] == "architecture_closure_step"
            and item["architecture_chain_complete"] is True
            and item["line_start"] == item["line_end"] > 0
            and item["symbol"]
            and item["relationship_target_path"]
            and item["relationship_target"]
            and item["relationship_semantics"]
            for item in result.chunks
        ))
        self.assertTrue(any(
            item["relationship_type"] == "route_registration"
            for item in result.chunks
        ))
        self.assertTrue(any(
            item["relationship_type"] == "database_write"
            for item in result.chunks
        ))

    async def test_import_without_execution_never_closes_architecture(self):
        contents = {
            "app/main.py": "from .service import run\n",
            "app/service.py": "def run():\n    pass\n",
        }

        async def tree(*_args):
            return {"tree": [
                {"type": "blob", "path": path, "size": len(text.encode())}
                for path, text in contents.items()
            ], "truncated": False}

        async def read(_owner, _repo, _ref, paths, **_kwargs):
            return [
                {"path": path, "content": contents[path], "size": len(contents[path].encode())}
                for path in paths if path in contents
            ]

        module._bounded_tree = tree
        module._read_batch = read
        context = _context()
        context["professional_analysis"]["architecture_summary"]["runtime_units"][0]["entry_points"] = ["app/main.py"]
        context["professional_analysis"]["architecture_coverage"]["runtime_tracks"][0]["anchor_paths"] = ["app/main.py"]
        result = await module.acquire_architecture_evidence(
            owner="owner",
            repo="repo",
            ref="commit",
            question="Trace `app/main.py` to the `run` execution in `app/service.py`.",
            context=context,
        )
        self.assertNotEqual(result.status, "completed")
        self.assertFalse(any(
            item.get("relationship_type") == "imports" for item in result.chunks
        ))

    async def test_unselected_surface_path_is_not_crossed(self):
        context = _context()
        context["surface_selection"] = {
            "analysis_mode": "surface_selection_required",
            "selected_surface_id": "surface:web",
            "candidate_surfaces": [{
                "surface_id": "surface:web",
                "root": "apps/web",
                "verified_anchors": [{"path": "apps/web/main.py"}],
            }],
        }

        async def tree(*_args):
            return {"tree": [
                {"type": "blob", "path": "apps/web/main.py", "size": 12},
                {"type": "blob", "path": "apps/admin/main.py", "size": 12},
            ], "truncated": False}

        async def read(*_args, **_kwargs):
            self.fail("Out-of-surface evidence must be rejected before source reads.")

        module._bounded_tree = tree
        module._read_batch = read
        result = await module.acquire_architecture_evidence(
            owner="owner",
            repo="repo",
            ref="commit",
            question="Trace `apps/admin/main.py` to `run`.",
            context=context,
        )
        self.assertEqual(result.status, "scope_required")
        self.assertEqual(result.files_read, [])

    def test_partial_chain_is_excluded_from_architecture_synthesis(self):
        chunk = {
            "file_path": "app/urls.py",
            "source_type": "architecture_closure_step",
            "line_start": 3,
            "line_end": 3,
            "structured_evidence": True,
            "semantic_state": "semantically_verified",
            "evidence_direct": True,
            "on_demand_verified": True,
            "architecture_closure_verified": True,
            "architecture_chain_complete": False,
        }
        self.assertEqual(mode_evidence_chunks("architecture", [chunk]), [])

    def test_arabic_registration_claim_binds_exact_closure_step(self):
        chunk = {
            "file_path": "llm/cli.py",
            "source_type": "architecture_closure_step",
            "text": "568: @cli.command(name=\"prompt\")",
            "symbol": "cli",
            "relationship_target_path": "llm/cli.py",
            "relationship_target": "prompt",
            "relationship_type": "workflow_registration",
            "relationship_semantics": "registers command handler",
            "line_start": 568,
            "line_end": 568,
            "structured_evidence": True,
            "semantic_state": "semantically_verified",
            "evidence_direct": True,
            "on_demand_verified": True,
            "architecture_closure_verified": True,
            "architecture_chain_complete": True,
        }
        answer, paths = validate_claim_sources(
            [{
                "text": "يسجل `cli` معالج الأمر `prompt` في `llm/cli.py`.",
                "source_paths": ["llm/cli.py"],
            }],
            [chunk],
            {"llm/cli.py"},
            query_mode="architecture",
        )
        self.assertTrue(answer)
        self.assertEqual(paths, ["llm/cli.py"])


if __name__ == "__main__":
    unittest.main()

from __future__ import annotations

from app.analyzers.query_clarification import resolve_query_contract
from app.analyzers.repository_code_index import build_repository_code_index_from_contents
from app.api.chat import _clarification_response


def _index(files: dict[str, str]) -> dict:
    return build_repository_code_index_from_contents(
        [{"path": path, "content": content} for path, content in files.items()],
        known_paths=set(files),
        repository="owner/repo",
        ref="commit",
        lazy_relationships=False,
    )


def test_exact_lookup_is_resolved_without_interpretation_model() -> None:
    index = _index({"pkg/worker.py": "class Worker:\n    def run(self):\n        return 1\n"})
    outcome = resolve_query_contract(
        "Locate the definition of `Worker.run` in `pkg/worker.py`.",
        known_paths={"pkg/worker.py"},
        repository_index=index,
        permitted_paths={"pkg/worker.py"},
    )

    assert outcome.status == "deterministic_resolved"
    assert outcome.contract.requested_symbol == "Worker.run"
    assert outcome.contract.explicit_owner_file == "pkg/worker.py"
    assert outcome.contract.ambiguity_state == "resolved"


def test_behavior_contract_is_deterministic_and_atomizes_coordinated_operations() -> None:
    index = _index({
        "pkg/worker.py": (
            "class Worker:\n"
            "    def run(self, value):\n"
            "        if value:\n"
            "            return 'success'\n"
            "        return 'failure'\n"
        )
    })
    outcome = resolve_query_contract(
        "How does `Worker.run` in `pkg/worker.py` validate and normalize input, "
        "choose success versus failure, and return the result?",
        known_paths={"pkg/worker.py"},
        repository_index=index,
        permitted_paths={"pkg/worker.py"},
    )

    assert outcome.status == "deterministic_resolved"
    assert outcome.contract.mode == "code_behavior"
    assert outcome.contract.resolution_target == "concrete_implementation"
    assert [point.text for point in outcome.contract.behavior_points][:2] == [
        "validate input", "normalize input",
    ]
    assert any(point.complete_control_flow for point in outcome.contract.behavior_points)


def test_unqualified_duplicate_returns_only_verified_clarification_candidates() -> None:
    index = _index({
        "one/service.py": "def run():\n    return 1\n",
        "two/service.py": "def run():\n    return 2\n",
    })
    outcome = resolve_query_contract(
        "Where is `run` defined?",
        known_paths={"one/service.py", "two/service.py"},
        repository_index=index,
        permitted_paths={"one/service.py", "two/service.py"},
    )

    assert outcome.status == "clarification_required"
    assert outcome.contract.ambiguity_state == "ambiguous"
    assert [(item.file_path, item.symbol) for item in outcome.candidates] == [
        ("one/service.py", "run"),
        ("two/service.py", "run"),
    ]
    response = _clarification_response("Where is `run` defined?", outcome)
    assert response.mode == "clarification_required"
    assert response.sources == []
    assert [item.file_path for item in response.clarification_candidates] == [
        "one/service.py", "two/service.py",
    ]


def test_explicit_owner_wins_over_duplicate_candidates() -> None:
    index = _index({
        "one/service.py": "def run():\n    return 1\n",
        "two/service.py": "def run():\n    return 2\n",
    })
    outcome = resolve_query_contract(
        "Find `run`, specifically the one owned by `two/service.py`.",
        known_paths={"one/service.py", "two/service.py"},
        repository_index=index,
        permitted_paths={"one/service.py", "two/service.py"},
    )

    assert outcome.status == "deterministic_resolved"
    assert outcome.contract.explicit_owner_file == "two/service.py"
    assert [(item.file_path, item.symbol) for item in outcome.candidates] == [
        ("two/service.py", "run"),
    ]


def test_explicit_path_exclusion_wins_and_is_preserved_in_contract() -> None:
    index = _index({
        "one/service.py": "def run():\n    return 1\n",
        "two/service.py": "def run():\n    return 2\n",
    })
    outcome = resolve_query_contract(
        "Locate `run` in `one/service.py`; do not select `two/service.py`.",
        known_paths={"one/service.py", "two/service.py"},
        repository_index=index,
        permitted_paths={"one/service.py", "two/service.py"},
    )

    assert outcome.status == "deterministic_resolved"
    assert outcome.contract.explicit_owner_file == "one/service.py"
    assert outcome.contract.excluded_paths == ("two/service.py",)
    assert [item.file_path for item in outcome.candidates] == ["one/service.py"]


def test_explicit_symbol_exclusion_wins_before_candidate_selection() -> None:
    index = _index({
        "pkg/service.py": (
            "class Service:\n"
            "    def run(self):\n"
            "        return 1\n"
            "class Worker:\n"
            "    def run(self):\n"
            "        return 2\n"
        ),
    })
    outcome = resolve_query_contract(
        "Where is `run` defined? Exclude `Service.run`.",
        known_paths={"pkg/service.py"},
        repository_index=index,
        permitted_paths={"pkg/service.py"},
    )

    assert outcome.status == "deterministic_resolved"
    assert outcome.contract.excluded_symbols == ("Service.run",)
    assert [(item.file_path, item.symbol) for item in outcome.candidates] == [
        ("pkg/service.py", "Worker.run"),
    ]


def test_explicit_module_owner_wins_over_same_named_symbol() -> None:
    index = _index({
        "one/service.py": "def run():\n    return 1\n",
        "two/service.py": "def run():\n    return 2\n",
    })
    outcome = resolve_query_contract(
        "Where is `run` defined in module `two.service`?",
        known_paths={"one/service.py", "two/service.py"},
        repository_index=index,
        permitted_paths={"one/service.py", "two/service.py"},
    )

    assert outcome.status == "deterministic_resolved"
    assert outcome.contract.explicit_owner_module == "two.service"
    assert [item.file_path for item in outcome.candidates] == ["two/service.py"]


def test_exact_symbol_case_prevents_false_clarification() -> None:
    index = _index({
        "pkg/schema.py": "class Schema:\n    pass\n",
        "pkg/constants.py": "SCHEMA = 'schema'\n",
        "examples/demo.py": "schema = object()\n",
    })
    outcome = resolve_query_contract(
        "Where is `Schema` defined?",
        known_paths={"pkg/schema.py", "pkg/constants.py", "examples/demo.py"},
        repository_index=index,
        permitted_paths={"pkg/schema.py", "pkg/constants.py", "examples/demo.py"},
    )

    assert outcome.status == "deterministic_resolved"
    assert [(item.file_path, item.symbol) for item in outcome.candidates] == [
        ("pkg/schema.py", "Schema"),
    ]


def test_explicit_reexport_owner_is_not_mistaken_for_definition_ambiguity() -> None:
    index = _index({
        "pkg/__init__.py": "from .schema import Schema\n",
        "pkg/schema.py": "class Schema:\n    pass\n",
        "elsewhere/schema.py": "class Schema:\n    pass\n",
    })
    outcome = resolve_query_contract(
        "From which file does `pkg/__init__.py` re-export `Schema`, and what is its final definition?",
        known_paths={"pkg/__init__.py", "pkg/schema.py", "elsewhere/schema.py"},
        repository_index=index,
        permitted_paths={"pkg/__init__.py", "pkg/schema.py", "elsewhere/schema.py"},
    )

    assert outcome.status == "deterministic_unresolved"
    assert outcome.contract.mode == "factual_lookup"
    assert outcome.contract.explicit_owner_file == "pkg/__init__.py"
    assert outcome.contract.export_intent == "reexport_endpoint"
    assert outcome.contract.ambiguity_state == "unresolved"


def test_ambiguous_reexport_returns_verified_public_owner_candidates() -> None:
    index = _index({
        "one/__init__.py": "from .schema import Schema\n",
        "one/schema.py": "class Schema:\n    pass\n",
        "two/__init__.py": "from .schema import Schema\n",
        "two/schema.py": "class Schema:\n    pass\n",
    })
    outcome = resolve_query_contract(
        "Which public file re-exports `Schema`?",
        known_paths={
            "one/__init__.py", "one/schema.py", "two/__init__.py", "two/schema.py",
        },
        repository_index=index,
        permitted_paths={
            "one/__init__.py", "one/schema.py", "two/__init__.py", "two/schema.py",
        },
    )

    assert outcome.status == "clarification_required"
    assert [(item.file_path, item.symbol, item.kind) for item in outcome.candidates] == [
        ("one/__init__.py", "Schema", "re_export"),
        ("two/__init__.py", "Schema", "re_export"),
    ]


def test_exact_reexport_trace_remains_factual_not_architecture() -> None:
    index = _index({
        "src/index.ts": "export * from './logic';\n",
        "src/logic/index.ts": "export { createFormControl } from './createFormControl';\n",
        "src/logic/createFormControl.ts": "export function createFormControl() { return {}; }\n",
    })
    outcome = resolve_query_contract(
        "Trace the chained wildcard re-export of `createFormControl` from `src/index.ts` "
        "through `src/logic/index.ts` to its final implementation. Give the public "
        "re-export line and final definition range.",
        known_paths={
            "src/index.ts", "src/logic/index.ts", "src/logic/createFormControl.ts",
        },
        repository_index=index,
        permitted_paths={
            "src/index.ts", "src/logic/index.ts", "src/logic/createFormControl.ts",
        },
    )

    assert outcome.contract.mode == "factual_lookup"
    assert outcome.contract.explicit_owner_file == "src/index.ts"
    assert outcome.contract.export_intent == "reexport_endpoint"


def test_multiple_positive_owners_require_clarification() -> None:
    index = _index({
        "one/service.py": "def run():\n    return 1\n",
        "two/service.py": "def run():\n    return 2\n",
    })
    outcome = resolve_query_contract(
        "Is `run` defined in `one/service.py` or `two/service.py`?",
        known_paths={"one/service.py", "two/service.py"},
        repository_index=index,
        permitted_paths={"one/service.py", "two/service.py"},
    )

    assert outcome.status == "clarification_required"
    assert outcome.contract.explicit_owner_file == ""
    assert {item.file_path for item in outcome.candidates} == {
        "one/service.py", "two/service.py",
    }

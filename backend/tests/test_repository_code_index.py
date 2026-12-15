from __future__ import annotations

import asyncio
import json

import app.analyzers.repository_code_index as code_index_module
from app.analyzers.repository_code_index import (
    acquire_repository_code_index_evidence,
    build_repository_code_index,
    build_repository_code_index_from_contents,
    permitted_repository_code_index_paths,
    repository_code_index_descriptor,
)


def _index(files: dict[str, str]) -> dict:
    return build_repository_code_index_from_contents(
        [{"path": path, "content": content} for path, content in files.items()],
        known_paths=set(files),
        repository="owner/repo",
        ref="commit",
    )


def _lazy_index(files: dict[str, str]) -> dict:
    return build_repository_code_index_from_contents(
        [{"path": path, "content": content} for path, content in files.items()],
        known_paths=set(files),
        repository="owner/repo",
        ref="commit",
        lazy_relationships=True,
    )


def test_duplicate_unqualified_symbols_fail_closed_and_path_qualifies() -> None:
    index = _index({
        "one/service.py": "def run():\n    return 1\n",
        "two/service.py": "def run():\n    return 2\n",
    })

    async def unused_fetcher(*args, **kwargs):  # pragma: no cover - factual lookup
        raise AssertionError("factual definition lookup must not read source")

    ambiguous = asyncio.run(acquire_repository_code_index_evidence(
        owner="owner", repo="repo", ref="commit", question="Where is `run` defined?",
        query_mode="factual_lookup", index=index,
        permitted_paths={"one/service.py", "two/service.py"}, fetcher=unused_fetcher,
    ))
    assert ambiguous["status"] == "ambiguous_symbol"
    assert ambiguous["chunks"] == []

    exact = asyncio.run(acquire_repository_code_index_evidence(
        owner="owner", repo="repo", ref="commit",
        question="Where is `run` in `two/service.py` defined?",
        query_mode="factual_lookup", index=index,
        permitted_paths={"one/service.py", "two/service.py"}, fetcher=unused_fetcher,
    ))
    assert exact["status"] == "completed"
    assert exact["chunks"][0]["file_path"] == "two/service.py"
    assert exact["chunks"][0]["line_start"] == 1


def test_concrete_symbol_contract_skips_intervening_python_overloads() -> None:
    content = (
        "from typing import overload\n"
        "@overload\n"
        "def open_value(value: int) -> int: ...\n"
        "@overload\n"
        "def open_value(value: str) -> str: ...\n"
        "def open_value(value):\n"
        "    return value\n"
    )
    index = _lazy_index({"pkg/io.py": content})
    result = asyncio.run(acquire_repository_code_index_evidence(
        owner="owner", repo="repo", ref="commit",
        question=(
            "Locate the concrete `open_value` implementation in `pkg/io.py` "
            "after its overload declarations."
        ),
        query_mode="factual_lookup", index=index,
        permitted_paths={"pkg/io.py"},
    ))
    assert result["status"] == "completed"
    assert result["chunks"][0]["line_start"] == 6
    assert result["query_contract"]["ambiguity_state"] == "resolved"


def test_case_sensitive_qualified_symbol_beats_same_file_property() -> None:
    content = (
        "class Client:\n"
        "    def task(self):\n"
        "        return 1\n"
        "    @property\n"
        "    def Task(self):\n"
        "        return object\n"
    )
    index = _lazy_index({"pkg/client.py": content})
    result = asyncio.run(acquire_repository_code_index_evidence(
        owner="owner", repo="repo", ref="commit",
        question="How does `Client.task` in `pkg/client.py` return?",
        query_mode="code_behavior", index=index,
        permitted_paths={"pkg/client.py"},
        fetcher=lambda *args, **kwargs: asyncio.sleep(
            0, result={"ok": True, "content": content}
        ),
    ))
    primary = next(item for item in result["chunks"] if item.get("behavior_primary"))
    assert primary["behavior_owner_symbol"] == "Client.task"
    assert primary["line_start"] == 2


def test_reexport_contract_returns_public_edge_and_endpoint_definition() -> None:
    index = _lazy_index({
        "pkg/index.ts": 'export { Worker } from "./worker";\n',
        "pkg/worker.ts": "export class Worker {}\n",
    })
    result = asyncio.run(acquire_repository_code_index_evidence(
        owner="owner", repo="repo", ref="commit",
        question=(
            "From which file does `pkg/index.ts` re-export `Worker`, and "
            "what is the final endpoint?"
        ),
        query_mode="factual_lookup", index=index,
        permitted_paths={"pkg/index.ts", "pkg/worker.ts"},
    ))
    assert result["status"] == "completed"
    assert {
        (item["source_type"], item["file_path"])
        for item in result["chunks"]
    } == {
        ("verified_symbol", "pkg/worker.ts"),
        ("verified_relationship", "pkg/index.ts"),
    }


def test_large_typescript_file_is_symbol_indexed_without_prefix_truncation() -> None:
    filler = "\n".join(f"const filler{i} = {i};" for i in range(9000))
    content = f"{filler}\nexport class Tail {{\n  execute() {{\n    return 42;\n  }}\n}}\n"
    assert len(content.encode("utf-8")) > 100_000
    index = _index({"src/large.ts": content})
    method = next(
        item for item in index["symbols"]
        if item["local_qualified_name"] == "Tail.execute"
    )
    assert method["line_start"] > 9000
    assert method["line_end"] >= method["line_start"] + 2

    async def source_fetcher(*args, **kwargs):
        return {"ok": True, "content": content, "size": len(content.encode("utf-8"))}

    result = asyncio.run(acquire_repository_code_index_evidence(
        owner="owner", repo="repo", ref="commit",
        question="What does `execute` in `src/large.ts` do?",
        query_mode="code_behavior", index=index,
        permitted_paths={"src/large.ts"}, fetcher=source_fetcher,
    ))
    source_slice = next(
        item for item in result["chunks"]
        if item["source_type"] == "licensed_source_slice"
    )
    assert source_slice["line_start"] == method["line_start"]
    assert "return 42" in source_slice["text"]
    assert result["metrics"]["files_read"] == 1


def test_typescript_reexport_resolves_exact_target() -> None:
    index = _index({
        "src/thing.ts": "export class Thing {}\n",
        "src/index.ts": 'export { Thing } from "./thing";\n',
    })
    relation = next(
        item for item in index["relationships"]
        if item["relationship_type"] == "re_exports"
    )
    assert relation["source_file"] == "src/index.ts"
    assert relation["target_file"] == "src/thing.ts"
    assert relation["target_symbol"] == "Thing"
    assert relation["source_line_start"] == relation["source_line_end"] == 1
    assert relation["semantic_state"] == "semantically_verified"
    assert relation["execution"] is False

    import_relation = next(
        item for item in _index({
            "src/a.ts": 'import { Thing } from "./thing";\nexport const value = Thing;\n',
            "src/thing.ts": "export class Thing {}\n",
        })["relationships"]
        if item["relationship_type"] == "imports"
    )
    assert import_relation["resolved"] is True
    assert import_relation["execution"] is False


def test_python_qualified_symbols_and_exact_ranges() -> None:
    index = _index({
        "src/pkg/worker.py": (
            "class Worker:\n"
            "    def run(self):\n"
            "        value = 1\n"
            "        return value\n"
        )
    })
    method = next(
        item for item in index["symbols"]
        if item["local_qualified_name"] == "Worker.run"
    )
    assert method["qualified_name"] == "src.pkg.worker::Worker.run"
    assert method["name"] == "run"
    assert (method["line_start"], method["line_end"]) == (2, 4)


def test_unresolved_dynamic_calls_remain_explicitly_unresolved() -> None:
    index = _index({
        "src/dynamic.py": (
            "def dispatch(service, name):\n"
            "    return getattr(service, name)()\n"
        ),
        "src/dynamic.ts": "export function dispatch(handlers, name) { return handlers[name](); }\n",
    })
    unresolved = [
        item for item in index["relationships"]
        if item["relationship_type"] == "dynamic_call"
    ]
    assert len(unresolved) == 2
    assert all(item["resolved"] is False for item in unresolved)
    assert all(item["execution"] is False for item in unresolved)
    assert all(item["semantic_state"] == "unresolved" for item in unresolved)


def test_selected_surface_index_paths_do_not_cross_unverified_roots() -> None:
    index = _index({
        "apps/web/main.py": "def start():\n    pass\n",
        "apps/admin/main.py": "def start():\n    pass\n",
        "shared/proven.py": "def shared():\n    pass\n",
        "README.md": "Example product for tests.\n",
    })
    context = {
        "surface_selection": {
            "analysis_mode": "automatic",
            "selected_surface_id": "web",
            "candidate_surfaces": [
                {"surface_id": "web", "root": "apps/web"},
                {"surface_id": "admin", "root": "apps/admin"},
            ],
        }
    }
    allowed = permitted_repository_code_index_paths(
        index, context, verified_boundary_paths={"shared/proven.py"}
    )
    assert allowed == {"apps/web/main.py", "shared/proven.py"}


def test_architecture_mode_cannot_acquire_from_repository_code_index() -> None:
    index = _index({"src/main.py": "def run():\n    return 1\n"})

    async def forbidden_fetch(*args, **kwargs):
        raise AssertionError("architecture mode must not read code-index source")

    result = asyncio.run(acquire_repository_code_index_evidence(
        owner="owner", repo="repo", ref="commit",
        question="Trace the architecture from `run` end to end.",
        query_mode="architecture", index=index,
        permitted_paths={"src/main.py"}, fetcher=forbidden_fetch,
    ))
    assert result["status"] == "mode_not_allowed"
    assert result["chunks"] == []


def test_multiline_generics_arrows_and_overloads_have_exact_implementation_ranges() -> None:
    content = (
        "export function choose<T>(value: T): T\n"
        "export function choose<T>(\n"
        "  value: T,\n"
        "): T {\n"
        "  return value;\n"
        "}\n"
        "export const mapValue = <T,\n"
        "  U extends { value: T },\n"
        ">(input: U): T => {\n"
        "  return input.value;\n"
        "};\n"
        "export class Box<T extends { value: string }> {\n"
        "  read<U>(fallback: U): string | U {\n"
        "    return this.value || fallback;\n"
        "  }\n"
        "  static create = <V>(value: V) => ({ value });\n"
        "}\n"
    )
    index = _index({"src/generic.ts": content})
    records = [
        (item["local_qualified_name"], item["kind"], item["line_start"], item["line_end"])
        for item in index["symbols"]
    ]
    assert ("choose", "function_overload", 1, 1) in records
    assert ("choose", "function", 2, 6) in records
    assert ("mapValue", "function", 7, 11) in records
    assert ("Box", "class", 12, 17) in records
    assert ("Box.read", "method", 13, 15) in records
    assert ("Box.create", "method", 16, 16) in records

    async def source_fetcher(*args, **kwargs):
        return {"ok": True, "content": content}

    behavior = asyncio.run(acquire_repository_code_index_evidence(
        owner="owner", repo="repo", ref="commit",
        question="How does `choose` return its value?", query_mode="code_behavior",
        index=index, permitted_paths={"src/generic.ts"}, fetcher=source_fetcher,
    ))
    implementation = next(
        item for item in behavior["chunks"]
        if item["source_type"] == "licensed_source_slice"
    )
    assert (implementation["line_start"], implementation["line_end"]) == (2, 6)

    factual = asyncio.run(acquire_repository_code_index_evidence(
        owner="owner", repo="repo", ref="commit",
        question="Where is `choose` defined?", query_mode="factual_lookup",
        index=index, permitted_paths={"src/generic.ts"}, fetcher=source_fetcher,
    ))
    definition = next(item for item in factual["chunks"] if item["source_type"] == "verified_symbol")
    assert (definition["line_start"], definition["line_end"]) == (1, 1)


def test_explicit_implementation_excludes_mentioned_declaration_file() -> None:
    index = _lazy_index({
        "index.d.ts": "export class Client { request(): void; }\n",
        "src/client.ts": "export class Client { request() { return 1; } }\n",
    })
    result = asyncio.run(acquire_repository_code_index_evidence(
        owner="owner", repo="repo", ref="commit",
        question=(
            "Locate the concrete implementation of `Client.request`, "
            "excluding the declaration in `index.d.ts`."
        ),
        query_mode="factual_lookup", index=index,
        permitted_paths={"index.d.ts", "src/client.ts"},
    ))
    assert result["status"] == "completed"
    assert result["chunks"][0]["file_path"] == "src/client.ts"
    assert result["chunks"][0]["line_start"] == 1


def test_positive_owner_path_wins_over_explicitly_rejected_duplicate() -> None:
    index = _lazy_index({
        "pkg/main.py": "class Model:\n    pass\n",
        "pkg/v1/main.py": "class Model:\n    pass\n",
    })
    result = asyncio.run(acquire_repository_code_index_evidence(
        owner="owner", repo="repo", ref="commit",
        question=(
            "Locate `Model` in `pkg/main.py`; do not select the duplicate "
            "in `pkg/v1/main.py`."
        ),
        query_mode="factual_lookup", index=index,
        permitted_paths={"pkg/main.py", "pkg/v1/main.py"},
    ))
    assert result["status"] == "completed"
    assert result["chunks"][0]["file_path"] == "pkg/main.py"


def test_arabic_concrete_implementation_skips_python_overloads() -> None:
    content = (
        "from typing import overload\n"
        "class Command:\n"
        "    @overload\n"
        "    def run(self, value: int) -> int: ...\n"
        "    def run(self, value):\n"
        "        return value\n"
    )
    index = _lazy_index({"pkg/command.py": content})
    result = asyncio.run(acquire_repository_code_index_evidence(
        owner="owner", repo="repo", ref="commit",
        question=(
            "أين يوجد التنفيذ الفعلي للدالة `Command.run` في "
            "`pkg/command.py` بعيداً عن تعريفات overload؟"
        ),
        query_mode="factual_lookup", index=index,
        permitted_paths={"pkg/command.py"},
    ))
    assert result["status"] == "completed"
    assert result["chunks"][0]["line_start"] == 5


def test_behavior_evidence_is_bound_to_one_concrete_owner() -> None:
    content = "export function run<T>(value: T) {\n  return value;\n}\n"
    index = _lazy_index({
        "packages/a/run.ts": content,
        "packages/b/run.ts": "export function run() { return 'wrong'; }\n",
    })

    async def source_fetcher(owner, repo, ref, path, **kwargs):
        del owner, repo, ref, kwargs
        return {"ok": True, "content": content} if path == "packages/a/run.ts" else {"ok": False}

    result = asyncio.run(acquire_repository_code_index_evidence(
        owner="owner", repo="repo", ref="commit",
        question="How does `run` in `packages/a/run.ts` return the generic value?",
        query_mode="code_behavior", index=index,
        permitted_paths={"packages/a/run.ts", "packages/b/run.ts"},
        fetcher=source_fetcher,
    ))
    primary = next(item for item in result["chunks"] if item.get("behavior_primary"))
    assert primary["behavior_owner_path"] == "packages/a/run.ts"
    assert primary["behavior_owner_symbol"] == "run"
    assert all(
        item.get("behavior_binding_id") == primary["behavior_binding_id"]
        for item in result["chunks"]
    )


def test_js_specifier_resolves_to_typescript_through_chained_reexports() -> None:
    index = _index({
        "src/public.ts": 'export { Thing } from "./middle.js";\n',
        "src/middle.ts": 'export { Thing } from "./thing.js";\n',
        "src/thing.ts": "export class Thing {}\n",
    })
    edges = [
        item for item in index["relationships"]
        if item["relationship_type"] == "re_exports"
    ]
    assert [(item["source_file"], item["target_file"]) for item in edges] == [
        ("src/middle.ts", "src/thing.ts"),
        ("src/public.ts", "src/middle.ts"),
    ]

    result = asyncio.run(acquire_repository_code_index_evidence(
        owner="owner", repo="repo", ref="commit",
        question="Where is `Thing` re-exported in `src/public.ts`?",
        query_mode="factual_lookup", index=index,
        permitted_paths=set({"src/public.ts", "src/middle.ts", "src/thing.ts"}),
    ))
    relationships = [
        item for item in result["chunks"]
        if item["source_type"] == "verified_relationship"
    ]
    assert relationships
    assert relationships[0]["file_path"] == "src/public.ts"
    assert relationships[0]["relationship_target_path"] == "src/middle.ts"
    assert relationships[0]["resolved_reexport_target_path"] == "src/thing.ts"
    assert relationships[0]["reexport_chain_length"] == 2


def test_namespace_and_module_qualified_lookup_stay_owned() -> None:
    index = _index({
        "src/tools.ts": (
            "export namespace Tools {\n"
            "  export function run() {\n"
            "    return 1;\n"
            "  }\n"
            "}\n"
        )
    })
    member = next(
        item for item in index["symbols"]
        if item["local_qualified_name"] == "Tools.run"
    )
    assert (member["line_start"], member["line_end"]) == (2, 4)
    result = asyncio.run(acquire_repository_code_index_evidence(
        owner="owner", repo="repo", ref="commit",
        question="Where is `src.tools.Tools.run` defined?",
        query_mode="factual_lookup", index=index,
        permitted_paths={"src/tools.ts"},
    ))
    assert result["status"] == "completed"
    assert result["chunks"][0]["matched_symbol"] == "src.tools.Tools.run"


def test_missing_symbol_does_not_degrade_to_path_only_answer() -> None:
    index = _index({"src/service.ts": "export const present = 1;\n"})
    result = asyncio.run(acquire_repository_code_index_evidence(
        owner="owner", repo="repo", ref="commit",
        question="Where is `missing` defined in `src/service.ts`?",
        query_mode="factual_lookup", index=index,
        permitted_paths={"src/service.ts"},
    ))
    assert result["status"] == "exact_symbol_missing"
    assert result["chunks"] == []


def test_parser_backed_inventory_has_no_candidate_count_ceiling() -> None:
    files = {
        f"src/module_{number}.ts": (
            f"export function symbol{number}<T>(value: T): T {{ return value; }}\n"
        )
        for number in range(5_101)
    }
    index = _lazy_index(files)
    assert index["version"].startswith("12A")
    assert index["metrics"]["indexed_files"] == 5_101
    assert index["metrics"]["relevant_source_coverage"] == 1.0
    assert len(index["symbols"]) == 5_101
    assert all(
        item.get("parser") == "tree_sitter_typescript"
        for item in index["files"]
    )


def test_parser_records_static_imports_and_named_exports() -> None:
    index = _lazy_index({
        "src/impl.ts": "export function choose<T>(value: T): T { return value; }\n",
        "src/api.ts": (
            'import { choose } from "./impl.js";\n'
            'export { choose as select } from "./impl.js";\n'
        ),
    })
    relationships = index["relationships"]
    assert any(
        item["relationship_type"] == "imports"
        and item["source_file"] == "src/api.ts"
        and item["target_file"] == "src/impl.ts"
        for item in relationships
    )
    exported = next(
        item for item in relationships
        if item["relationship_type"] == "re_exports"
    )
    assert exported["source_symbol"] == "export select"
    assert exported["target_symbol"] == "choose"
    assert exported["source_line_start"] == exported["source_line_end"] == 2


def test_factual_concrete_implementation_skips_overloads() -> None:
    index = _lazy_index({
        "src/api.ts": (
            "export function choose<T>(value: T): T;\n"
            "export function choose<T>(value: T): T {\n"
            "  return value;\n"
            "}\n"
        )
    })
    result = asyncio.run(acquire_repository_code_index_evidence(
        owner="owner",
        repo="repo",
        ref="commit",
        question=(
            "Where is the concrete implementation of `choose`, "
            "excluding its overload signatures?"
        ),
        query_mode="factual_lookup",
        index=index,
        permitted_paths={"src/api.ts"},
    ))
    definition = next(
        item for item in result["chunks"]
        if item["source_type"] == "verified_symbol"
    )
    assert (definition["line_start"], definition["line_end"]) == (2, 4)


def test_persistent_index_is_compact_reused_and_client_safe(
    tmp_path, monkeypatch,
) -> None:
    monkeypatch.setenv("WAJEEZ_CODE_INDEX_DIR", str(tmp_path))
    code_index_module._INDEX_CACHE.clear()
    tree = [
        {
            "path": f"src/file_{number}.py",
            "type": "blob",
            "size": 40,
            "sha": f"sha-{number}",
        }
        for number in range(120)
    ]
    calls = 0

    async def fetcher(owner, repo, ref, path, **kwargs):
        nonlocal calls
        calls += 1
        number = path.removeprefix("src/file_").removesuffix(".py")
        return {
            "ok": True,
            "content": f"def symbol_{number}():\n    return {number}\n",
        }

    first = asyncio.run(build_repository_code_index(
        owner="owner",
        repo="persistent",
        ref="a" * 40,
        raw_tree=tree,
        fetcher=fetcher,
    ))
    assert calls == 120
    persistent_size = first["metrics"]["persistent_size_bytes"]
    memory_size = len(json.dumps(first, ensure_ascii=False).encode("utf-8"))
    assert 0 < persistent_size < memory_size * 0.35

    descriptor = repository_code_index_descriptor(first)
    assert descriptor["descriptor"] is True
    assert "symbols" not in descriptor
    assert "files" not in descriptor

    code_index_module._INDEX_CACHE.clear()
    second = asyncio.run(build_repository_code_index(
        owner="owner",
        repo="persistent",
        ref="a" * 40,
        raw_tree=tree,
        fetcher=fetcher,
    ))
    assert calls == 120
    assert second["metrics"]["cache_hit"] is True
    assert len(second["symbols"]) == 120

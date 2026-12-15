"""Python API ownership survives profiles and bounded source acquisition."""
import asyncio
from dataclasses import replace

import pytest

from app.analyzers.evidence_ir import build_evidence_ir
from app.analyzers.product_projection import build_product_projection
from app.analyzers.python_acquisition import structural_python_source
from app.analyzers.python_packages import build_python_package_model
from app.analyzers.repository_code_index import build_repository_code_index_from_contents
from app.analyzers.semantic_architecture import build_semantic_architecture
from app.analyzers.semantic_component_contracts import classify_component_memberships
from app.services.ask_evidence_bundle import build_ask_evidence_bundle
from app.services.ask_retrieval import answer_bundle_question


REF = "a" * 40


def sources(package="click"):
    root = f"src/{package}/"
    return {
        "pyproject.toml": f'[project]\nname="{package}"\n',
        root + "__init__.py": "from .core import Command, Context\nfrom .decorators import command, option\n",
        root + "core.py": "from .parser import OptionParser\nclass Context: pass\nclass Command:\n    def main(self, args):\n        return OptionParser().parse_args(args)\n",
        root + "decorators.py": "from .core import Command\ndef command(name):\n    return Command()\ndef option(name):\n    return name\n",
        root + "parser.py": "class OptionParser:\n    def parse_args(self, args):\n        return args\n",
        root + "database.py": "class ImaginaryDatabase: pass\n",
    }


def analyze(files, *, structural=(), index=None):
    items = [{"path": p, "content": c} for p, c in files.items()]
    packages = build_python_package_model(set(files), items)
    items = [structural_python_source(i["path"], i["content"], packages)
             if i["path"] in structural else i for i in items]
    index = index or build_repository_code_index_from_contents(
        items, known_paths=set(files), repository="pallets/click", ref=REF,
        lazy_relationships=True)
    ir = build_evidence_ir(items, known_paths=set(files), code_index=index)
    model = build_semantic_architecture(ir)
    return items, index, ir, model


def test_typed_public_reexports_license_exact_component_contracts():
    _, _, ir, _ = analyze(sources())
    exported = {r.target_file + "::" + r.target_symbol for r in ir.relationships
                if r.semantic_contract == "python_re_exports"}
    memberships = classify_component_memberships(ir).memberships
    licensed = {m.file + "::" + (m.symbol or "") for m in memberships
                if m.role == "library_framework_surface"}
    assert {"src/click/core.py::Command", "src/click/decorators.py::command"} <= exported <= licensed
    assert "src/click/database.py::ImaginaryDatabase" not in licensed


@pytest.mark.parametrize("package", ["click", "requests", "widgets"])
def test_recognized_library_profiles_keep_separate_implementation_ownership(package):
    _, _, ir, model = analyze(sources(package))
    root = f"src/{package}/"
    owners = {p: c for c in model.components for p in c.files}
    assert {root + p for p in ("core.py", "decorators.py", "parser.py")} <= set(owners)
    assert owners[root + "core.py"].component_id != owners[root + "decorators.py"].component_id
    assert "Command" in owners[root + "core.py"].responsibility
    assert "command" in owners[root + "decorators.py"].responsibility
    assert "OptionParser" in owners[root + "parser.py"].responsibility
    assert root + "database.py" not in owners
    assert not ir.validation_errors and not model.validation_errors


def test_structural_core_exports_and_imports_survive_without_inventing_body_calls():
    _, _, ir, model = analyze(sources(), structural={"src/click/core.py"})
    assert any(r.relationship_type == "re_exports" and r.target_symbol == "Command"
               for r in ir.relationships)
    assert {"src/click/core.py", "src/click/parser.py"} <= {p for c in model.components for p in c.files}
    assert not any(r.source_file == "src/click/core.py" and r.relationship_type in
                   {"calls", "constructs", "returns"} for r in ir.relationships)
    assert not model.principal_flows
    assert not any(t.direct_relationship_count for t in model.semantic_transitions
                   if t.relationship_type in {"imports", "re_exports"})
    assert not model.validation_errors


def test_projected_component_facts_reach_revision_bound_ask_without_a_flow():
    items, index, ir, model = analyze(sources(), structural={"src/click/core.py"})
    product = build_product_projection("pallets/click", ir, model, items)
    assert product and not product.errors
    paths = {p for c in product.components for p in c["owned_files"]}
    assert {"src/click/core.py", "src/click/decorators.py", "src/click/parser.py"} <= paths
    assert not product.flow["steps"] and not product.map["edges"]
    assert all("execution path" not in c["responsibility"].lower() for c in product.components)
    reading = str(product.important_files) + str(product.start_here)
    assert "verified product flow" not in reading and "principal flow" not in reading
    assert "execution machinery" not in reading
    assert any("not established" in item["reason"] for item in product.limitations)
    bundle = build_ask_evidence_bundle("pallets/click", REF, items, ir, model, index, product,
                                     rag_indexing={"status": "indexing_skipped", "indexed_chunks": 0})
    response = asyncio.run(answer_bundle_question("What are the main components?", bundle))
    assert "Command" in response.answer and "command" in response.answer and "OptionParser" in response.answer
    assert response.sources and f"/blob/{REF}/" in response.answer
    with pytest.raises(ValueError, match="revision"):
        build_ask_evidence_bundle("pallets/click", "b" * 40, items, ir, model, index, product,
                                 rag_indexing={})


def test_ask_keeps_exact_semantic_ownership_beyond_display_symbol_limit():
    files = sources()
    files["src/click/core.py"] = files["src/click/core.py"].replace(
        "class Context: pass", "class Context:\n    def a(self): pass\n    def b(self): pass\n    def c(self): pass\n")
    files["src/click/core.py"] += "class ZPublic:\n    def invoke(self): return 1\n"
    files["src/click/__init__.py"] += "from .core import ZPublic\n"
    items, index, ir, model = analyze(files, structural={"src/click/core.py"})
    product = build_product_projection("pallets/click", ir, model, items)
    bundle = build_ask_evidence_bundle("pallets/click", REF, items, ir, model, index, product,
                                     rag_indexing={"status": "indexing_skipped", "indexed_chunks": 0})
    component = next(c for c in bundle["semantic_components"] if "src/click/core.py" in c["owned_files"])
    assert "ZPublic" in component["owned_symbols"]
    assert "src/click/core.py::ZPublic" in component["owned_endpoints"]


def test_broad_ask_keeps_verified_component_priority_on_equal_relevance():
    from app.services.ask_retrieval import retrieve_ask_evidence
    components = [{"id": cid, "label": label, "owned_files": ["api.py"],
                   "responsibility": "Declares a public API.",
                   "evidence": [{"path": "api.py", "line": 1}]}
                  for cid, label in [("z", "Primary"), ("y", "Second"), ("x", "Third"),
                                     ("w", "Fourth"), ("a", "Last")]]
    bundle = {"repository": "org/widget", "ref": REF, "semantic_components": components,
              "code_index": {"repository": "org/widget", "ref": REF, "files": [{"path": "api.py"}],
                             "symbols": [], "relationships": [], "lookups": {}}}
    packet = retrieve_ask_evidence("What are the main components?", bundle)
    assert [f["text"].split(":")[0] for f in packet["facts"]] == ["Primary", "Second", "Third", "Fourth"]


def test_partial_public_class_does_not_resolve_to_lowercase_decorator():
    items, index, ir, model = analyze(sources(), structural={"src/click/core.py"})
    product = build_product_projection("pallets/click", ir, model, items)
    bundle = build_ask_evidence_bundle("pallets/click", REF, items, ir, model, index, product,
                                     rag_indexing={"status": "indexing_skipped", "indexed_chunks": 0})
    response = asyncio.run(answer_bundle_question("How does `Command` fit into the architecture?", bundle))
    assert "Public exports: Command" in response.answer
    assert "src/click/decorators.py" not in response.answer
    assert not any(s["file_path"] == "src/click/core.py" for s in index["symbols"])
    record = next(s for s in bundle["code_index"]["symbols"]
                  if s["file_path"] == "src/click/core.py" and s["name"] == "Command")
    assert record["declaration_only"] is True
    assert not any(s["file_path"] == "src/click/core.py" for s in bundle["selected_sources"])
    behavior = asyncio.run(answer_bundle_question("How does `Command.main` execute?", bundle))
    assert behavior.grounding != "strong" and "OptionParser" not in behavior.answer


@pytest.mark.parametrize("path, expected", [("core.py", "Public exports: Command"),
                                          ("decorators.py", "Public exports: command"),
                                          ("parser.py", "Defines OptionParser")])
def test_explicit_component_file_selects_its_verified_owner(path, expected):
    items, index, ir, model = analyze(sources(), structural={"src/click/core.py"})
    product = build_product_projection("pallets/click", ir, model, items)
    bundle = build_ask_evidence_bundle("pallets/click", REF, items, ir, model, index, product,
                                     rag_indexing={"status": "indexing_skipped", "indexed_chunks": 0})
    response = asyncio.run(answer_bundle_question(f"Explain src/click/{path} as a component.", bundle))
    assert expected in response.answer
    assert len([s for s in response.sources if s.source_type == "semantic_component"]) <= 3


def test_file_component_facts_cannot_describe_an_excluded_package():
    items, index, ir, model = analyze(sources(), structural={"src/click/core.py"})
    product = build_product_projection("pallets/click", ir, model, items)
    bundle = build_ask_evidence_bundle("pallets/click", REF, items, ir, model, index, product,
                                     rag_indexing={"status": "indexing_skipped", "indexed_chunks": 0})
    bundle["code_index"]["files"].append({"path": "private/admin.py"})
    bundle["surface_selection"] = {"analysis_mode": "selected_product", "selected_surface_id": "click",
        "candidate_surfaces": [{"surface_id": "click", "root": "src/click"},
                               {"surface_id": "admin", "root": "private"}]}
    core = next(c for c in bundle["semantic_components"] if "src/click/core.py" in c["owned_files"])
    core["owned_files"].append("private/admin.py")
    core["responsibility"] = "Controls privileged administration."
    response = asyncio.run(answer_bundle_question("Explain src/click/core.py as a component.", bundle))
    assert "privileged" not in response.answer and "private" not in response.answer
    denied = asyncio.run(answer_bundle_question("Explain private/admin.py as a component.", bundle))
    assert denied.grounding == "insufficient" and not denied.sources


@pytest.mark.parametrize("api", ["from .core import *\n", "from .core import Command\n__all__ = discover()\n",
                                 "from .core import Command\nCommand = factory()\n",
                                 "from .core import Command\nfrom .other import Command\n",
                                 "from .missing import Command\n"])
def test_ambiguous_dynamic_or_unread_exports_cannot_license_components(api):
    files = sources()
    files["src/click/other.py"] = "class Command: pass\n"
    files["src/click/__init__.py"] = api
    _, _, ir, model = analyze(files, structural={"src/click/core.py"})
    assert not any(r.relationship_type == "re_exports" for r in ir.relationships)
    assert not any(c.role_contract == "python_implementation_closure" for c in model.components)


def test_stale_index_cannot_restore_removed_public_api():
    files = sources()
    _, index, _, _ = analyze(files)
    files["src/click/core.py"] = "class Different: pass\n"
    _, _, ir, model = analyze(files, index=index)
    assert "src/click/core.py" in ir.reconciliation["stale_sources"]
    assert not any(r.relationship_type == "re_exports" and r.target_symbol == "Command"
                   for r in ir.relationships)
    assert not any("Command" in c.symbols for c in model.components)


@pytest.mark.parametrize("body", ["class Command: pass\nCommand = factory()\n",
                                "class Command: pass\nclass Command: pass\n",
                                "Command = factory()\n"])
def test_ambiguous_structural_declarations_do_not_resolve_public_exports(body):
    files = sources()
    files["src/click/core.py"] = body
    _, _, ir, _ = analyze(files, structural={"src/click/core.py"})
    assert not any(r.relationship_type == "re_exports" and r.target_symbol == "Command"
                   for r in ir.relationships)


def test_application_primary_is_not_replaced_by_a_library_profile_hint():
    files = sources()
    files["pyproject.toml"] = '[project]\nname="app"\n[project.scripts]\napp="src.click.core:main"\n'
    _, _, ir, model = analyze(files)
    assert any(p["kind"] == "CLI" for p in ir.package_units)
    assert model.profile != "python_library"
    assert not any(c.role_contract == "python_implementation_closure" for c in model.components)


def test_public_api_selection_survives_supporting_component_pressure():
    from app.analyzers.product_projection import _component_selection
    from app.analyzers.semantic_architecture_models import SemanticComponent, SemanticArchitecture
    public = SemanticComponent("public", "ZPublic", "public_library_api", "Public API", (),
                               ("api.py",), ("ZPublic",), ("Spublic",), "high")
    supporting = [replace(public, component_id=f"impl{i}", name=f"A{i}", type="library_implementation")
                  for i in range(12)]
    model = SemanticArchitecture(profile="python_library", components=[*supporting, public])
    chosen = _component_selection(None, model, None, None)
    assert public in chosen and len(chosen) <= 7


def test_flowless_public_selection_retains_owners_and_verified_dependencies():
    files = sources()
    for i in range(8):
        files[f"src/click/extra{i}.py"] = f"def auxiliary{i}(): return {i}\n"
        files["src/click/__init__.py"] += f"from .extra{i} import auxiliary{i}\n"
    files["src/click/core.py"] = "from .values import A, B, C, D\nfrom .support import helper\n" + files["src/click/core.py"]
    files["src/click/values.py"] = "A=1\nB=2\nC=3\nD=4\nclass Unrelated: pass\n"
    files["src/click/support.py"] = "def helper(): return 1\n"
    items, _, ir, model = analyze(files, structural={"src/click/core.py"})
    product = build_product_projection("pallets/click", ir, model, items)
    paths = {p for c in product.components for p in c["owned_files"]}
    assert {"src/click/core.py", "src/click/decorators.py", "src/click/parser.py"} <= paths
    assert len(product.components) <= 7


def test_primary_api_is_not_displaced_by_unrelated_supporting_package_exports():
    from app.analyzers.product_projection import _component_selection
    _, _, ir, model = analyze(sources(), structural={"src/click/core.py"})
    core = next(c for c in model.components if "src/click/core.py" in c.files)
    primary = next(u for u in model.runtime_units if u.primary)
    extras = [replace(core, component_id=f"support{i}", name=f"A{i}", runtime_unit_ids=("secondary",),
                      files=(f"other{i}.py",), owned_endpoints=(f"other{i}.py::A{i}",)) for i in range(10)]
    api = next(r for r in ir.relationships if r.relationship_type == "re_exports")
    exports = [replace(api, relationship_type="exports", target_file=f"other{i}.py",
                       target_symbol=f"A{i}", source_file=f"other{i}.py")
               for i in range(10)]
    model.components.extend(extras)
    ir.relationships.extend(exports)
    selected = _component_selection(ir, model, primary, None)
    assert core in selected and not any(c in extras for c in selected)

"""Symbol claims retain their own coordinates through the real analysis/Ask pipeline."""
import asyncio
import hashlib
import json

import pytest

from test_python_component_integration import analyze, sources, REF
from app.analyzers.product_projection import build_product_projection
from app.services.ask_evidence_bundle import build_ask_evidence_bundle
from app.services.ask_retrieval import answer_bundle_question


def fixture(*, shift=0, alias="Command", structural=True, exports=None):
    files = sources("widgets")
    files["src/widgets/__init__.py"] = exports if exports is not None else (
        "\n" * (10 + shift) + f"from .core import Command as {alias}\n\n"
        "from .core import Context as Context\nfrom .decorators import command, option\n")
    items, index, ir, model = analyze(files, structural={"src/widgets/core.py"} if structural else ())
    product = build_product_projection("pallets/click", ir, model, items)
    bundle = build_ask_evidence_bundle("pallets/click", REF, items, ir, model, index, product,
        rag_indexing={"status": "indexing_skipped", "indexed_chunks": 0})
    return files, bundle


def ask(bundle, symbol):
    return asyncio.run(answer_bundle_question(f"How does `{symbol}` fit into the architecture?", bundle))


@pytest.mark.parametrize("shift", [0, 7])
@pytest.mark.parametrize("symbol,line", [("Command",11),("Context",13)])
def test_requested_public_symbol_never_borrows_another_export_coordinate(shift, symbol, line):
    files, bundle = fixture(shift=shift)
    response = ask(json.loads(json.dumps(bundle)), symbol)
    assert response.grounding == "strong"
    assert any(s.file_path == "src/widgets/__init__.py" and s.line_start == line + shift
               and s.line_end == line + shift and s.symbol == symbol for s in response.sources)
    other = "Context" if symbol == "Command" else "Command"
    assert other not in response.answer
    assert all(s.symbol == symbol for s in response.sources)
    assert f"/blob/{REF}/" in response.answer


def test_alias_claim_cites_its_actual_public_binding():
    _, bundle = fixture(alias="PublicCommand")
    response = ask(bundle, "PublicCommand")
    assert "Command" in response.answer and "PublicCommand" in response.answer
    assert any(s.file_path == "src/widgets/__init__.py" and s.symbol == "PublicCommand"
               and s.line_start == 11 for s in response.sources)
    assert "Context" not in response.answer


def test_multiline_exports_cite_the_requested_alias_line():
    files, bundle = fixture(exports="from .core import (\n    Command as PublicCommand,\n    Context,\n)\n")
    response = ask(bundle, "PublicCommand")
    assert any(s.file_path == "src/widgets/__init__.py" and s.line_start == 2
               and s.line_end == 2 for s in response.sources)


@pytest.mark.parametrize("exports", [
    "from .core import Command as PublicCommand\nfrom .other import Command as PublicCommand\n",
    "from .core import *\n",
    "from .core import Command as PublicCommand\n__all__ = discover()\n",
    "from .core import Command as PublicCommand\nPublicCommand = factory()\n",
])
def test_unproven_alias_does_not_license_a_public_export_claim(exports):
    _, bundle = fixture(exports=exports)
    response = ask(bundle, "PublicCommand")
    assert response.grounding != "strong" or "Public exports: PublicCommand" not in response.answer
    assert not any(s.source_type == "symbol_re_export" for s in response.sources)


def test_multiple_definitions_get_distinct_declaration_ranges():
    _, bundle = fixture(structural=False, exports="from .core import Command, Context\n")
    # Force declaration fallback; no unrelated component proof can replace it.
    bundle["symbol_evidence"] = {k:[p for p in v if p.get("relationship") != "re_exports"]
                                 for k,v in bundle.get("symbol_evidence",{}).items()}
    for symbol,line in [("Context",2),("Command",3)]:
        response = ask(bundle,symbol)
        assert any(s.file_path == "src/widgets/core.py" and s.symbol == symbol and s.line_start == line
                   for s in response.sources)
        assert all(s.symbol == symbol for s in response.sources)


def test_missing_symbol_evidence_omits_claim_instead_of_using_neighbor():
    _, bundle = fixture()
    bundle["symbol_evidence"] = {}
    response = ask(bundle,"Command")
    assert response.grounding == "insufficient" and not response.sources


def test_partial_declaration_can_be_cited_without_claiming_its_body_executes():
    _, bundle = fixture()
    response = ask(bundle,"Command")
    assert "Context" not in response.answer
    behavior = asyncio.run(answer_bundle_question("How does `Command.main` execute?",bundle))
    assert behavior.grounding == "insufficient" and not behavior.sources


@pytest.mark.parametrize("field,value", [("ref","b"*40),("repository","other/repository")])
def test_symbol_queries_reject_mismatched_index_identity(field,value):
    _, bundle = fixture()
    bundle["code_index"][field] = value
    response = ask(bundle,"Command")
    assert response.grounding == "insufficient" and not response.sources


def test_stale_export_digest_cannot_license_a_symbol_citation():
    _, bundle = fixture()
    # Definitions are removed to isolate the integrity check on the export.
    for key,proofs in bundle.get("symbol_evidence",{}).items():
        bundle["symbol_evidence"][key] = [dict(p,source_digest="0"*64) for p in proofs
                                          if p.get("relationship") == "re_exports"]
    response = ask(bundle,"Command")
    assert response.grounding == "insufficient" and not response.sources


def test_excluded_export_facade_is_never_cited_for_allowed_implementation():
    _, bundle = fixture(structural=False)
    bundle["surface_selection"] = {"analysis_mode":"selected_product","selected_surface_id":"core",
        "candidate_surfaces":[{"surface_id":"core","root":"src/widgets/core.py"},
                              {"surface_id":"facade","root":"src/widgets/__init__.py"}]}
    response = ask(bundle,"Command")
    assert response.grounding == "strong"
    assert not any(s.file_path == "src/widgets/__init__.py" for s in response.sources)


def test_bundle_preserves_exact_export_digest_and_endpoint():
    files,bundle=fixture()
    proofs=bundle.get("symbol_evidence",{}).get("src/widgets/core.py::Command",[])
    export=next((p for p in proofs if p.get("relationship")=="re_exports"),None)
    assert export is not None
    assert export["path"]=="src/widgets/__init__.py" and export["line"]==11
    assert export["symbol"]=="Command" and export["target_file"]=="src/widgets/core.py"
    assert export["target_symbol"]=="Command"
    assert export["source_digest"]==hashlib.sha256(files[export["path"]].encode()).hexdigest()
    assert export["evidence_id"] and export["provenance"]


@pytest.mark.parametrize("question", ["How is this project structured?", "What are the main components?"])
def test_component_overviews_do_not_attach_one_symbol_proof_to_many_declarations(question):
    _,bundle=fixture()
    response=asyncio.run(answer_bundle_question(question,bundle))
    assert "Defines Command, Context" not in response.answer
    assert "Public exports: Command, Context" not in response.answer
    assert any(s.symbol == "Command" for s in response.sources)


def test_symbol_navigation_cannot_borrow_a_component_reading_proof():
    _,bundle=fixture()
    response=asyncio.run(answer_bundle_question("Where should I start reading `Command`?",bundle))
    assert response.sources and all(s.symbol == "Command" for s in response.sources)


def test_missing_partial_declaration_slice_omits_declaration_citation():
    files=sources("widgets")
    files["src/widgets/__init__.py"]="from .core import Command\n"
    items,index,ir,model=analyze(files,structural={"src/widgets/core.py"})
    for item in items:
        if item["path"]=="src/widgets/core.py": item["source_slices"]=[]
    product=build_product_projection("pallets/click",ir,model,items)
    bundle=build_ask_evidence_bundle("pallets/click",REF,items,ir,model,index,product,
                                  rag_indexing={"status":"indexing_skipped"})
    bundle["symbol_evidence"]={k:[p for p in v if p.get("relationship")!="re_exports"]
                               for k,v in bundle["symbol_evidence"].items()}
    response=ask(bundle,"Command")
    assert response.grounding=="insufficient" and not response.sources



def test_verified_public_export_with_overload_signatures_keeps_concrete_ownership():
    files=sources("widgets")
    files["src/widgets/core.py"]="from typing import overload\n@overload\ndef Command(value: int) -> int: ...\n@overload\ndef Command(value: str) -> str: ...\ndef Command(value):\n    return value\nclass Context: pass\n"
    files["src/widgets/__init__.py"]="from .core import Command\n"
    items,index,ir,model=analyze(files)
    product=build_product_projection("pallets/click",ir,model,items)
    bundle=build_ask_evidence_bundle("pallets/click",REF,items,ir,model,index,product,
                                  rag_indexing={"status":"indexing_skipped"})
    response=ask(bundle,"Command")
    assert response.grounding=="strong"
    assert any(s.file_path=="src/widgets/__init__.py" and s.line_start==1 and s.symbol=="Command"
               for s in response.sources)

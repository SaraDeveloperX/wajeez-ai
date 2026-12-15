"""Pinned offline integration replay; the generic regressions run without this dataset."""
import hashlib
import json
from pathlib import Path

import pytest

from app.analyzers.evidence_ir import build_evidence_ir
from app.analyzers.product_projection import build_product_projection, project_product_professional
from app.analyzers.python_acquisition import structural_python_source
from app.analyzers.python_packages import build_python_package_model
from app.analyzers.repository_code_index import build_repository_code_index_from_contents
from app.analyzers.semantic_architecture import build_semantic_architecture
from app.schemas.analyze_schema import ProfessionalAnalysis
from app.services.ask_evidence_bundle import build_ask_evidence_bundle


REF = '2247b35ea1c47c727d7a06e51fa280e12a863ff6'
ROOT = Path(__file__).resolve().parents[2] / '.artifacts/python-semantic-release-2247b35'


@pytest.mark.parametrize('bounded', [False, True], ids=['full_source', 'bounded_structural'])
def test_pinned_click_preserves_facts_without_inventing_execution(bounded):
    if not (ROOT / 'manifest.json').exists():
        pytest.skip('Pinned offline Click source dataset is not installed')
    manifest = json.loads((ROOT / 'manifest.json').read_text())
    assert manifest['repository'] == 'pallets/click' and manifest['ref'] == REF
    raw = {p: (ROOT / 'sources' / p).read_bytes() for p in manifest['source_hashes']}
    assert all(hashlib.sha256(v).hexdigest() == manifest['source_hashes'][p] for p, v in raw.items())
    known = set(manifest['known_paths'])
    items = [{'path': p, 'content': v.decode('utf-8')} for p, v in raw.items()]
    packages = build_python_package_model(known, items)
    if bounded:
        items = [structural_python_source(i['path'], i['content'], packages)
                 if len(raw[i['path']]) > 100000 else i for i in items]
    index = build_repository_code_index_from_contents(items, known_paths=known,
        repository='pallets/click', ref=REF, lazy_relationships=True)
    ir = build_evidence_ir(items, known_paths=known, code_index=index)
    model = build_semantic_architecture(ir)
    product = build_product_projection('pallets/click', ir, model, items)
    assert not ir.validation_errors and not model.validation_errors and not product.errors
    assert not model.principal_flows and not product.flow['steps']
    assert not product.map['principal_flows']
    assert not any(n['label'] in {'External caller', 'Execution engine', 'Command authoring'} for n in product.components)
    assert not any(e['relationship'] in {'caller_invokes', 'external_handoff'} for e in product.map['edges'])
    assert all(not e['principal_flow_ids'] for e in product.map['edges'])
    core = next(n for n in product.components if 'src/click/core.py' in n['owned_files'])
    assert 'Command' in core['owned_symbols'][:3]
    assert not {'F', 'V', '_HELP_OPTION_STORAGE_NAME'} & set(core['owned_symbols'][:3])
    public = project_product_professional({'architecture_summary': {}}, product)
    public.update(profile='python_library', repository='pallets/click')
    response = ProfessionalAnalysis(**public)
    nodes = {n.id: n for n in response.architecture_graph.nodes}
    for edge in response.architecture_graph.edges:
        assert edge.source in nodes and edge.target in nodes
        assert edge.source_symbol in nodes[edge.source].owned_symbols
        assert edge.target_symbol in nodes[edge.target].owned_symbols
        assert edge.source_file in nodes[edge.source].owned_files
        assert edge.target_file in nodes[edge.target].owned_files
        assert all(p.symbol == edge.source_symbol and p.target == edge.target_symbol for p in edge.evidence)
        assert edge.label.startswith(f'{edge.source_symbol} {edge.relationship} {edge.target_symbol}')
    proofs = [p for e in response.architecture_graph.edges for p in e.evidence]
    for proof in proofs:
        assert proof.source_digest == manifest['source_hashes'][proof.path]
        assert proof.evidence_id in ir.evidence_registry and proof.provenance
        assert 1 <= proof.line <= len(raw[proof.path].splitlines())
    if bounded:
        assert not any(p.path == 'src/click/core.py' and p.relationship in {'calls', 'constructs', 'returns'} for p in proofs)
    else:
        # The old four edges used these facts, but no fact established a caller.
        for line, target, condition in [(3300, 'IntRange', 'count'),
                (3307, 'BoolParamType', 'flag_value is UNSET or isinstance(flag_value, bool)')]:
            for kind in ('constructs', 'returns'):
                edge = next(e for e in response.architecture_graph.edges if e.relationship == kind
                            and any(p.symbol == 'Option._pick_type' and p.line == line for p in e.evidence))
                assert edge.conditional and edge.condition == condition and edge.mode == 'structural'
                assert any(p.target == target for p in edge.evidence)
                assert edge.source_symbol == 'Option._pick_type' and edge.target_symbol == target
        parser_edges = [e for e in response.architecture_graph.edges if e.source_symbol == 'Command.make_parser']
        assert {e.relationship for e in parser_edges} == {'constructs', 'returns'}
        assert all(e.target_symbol == '_OptionParser' and not e.conditional for e in parser_edges)
        assert any(r.relationship_type == 'inherits' and r.source_symbol == 'IntRange' for r in ir.relationships)
        assert any(s.name == 'BoolParamType.convert' for s in ir.symbols)
    bundle = build_ask_evidence_bundle('pallets/click', REF, items, ir, model, index, product,
        professional_evidence=public, rag_indexing={'status': 'indexing_skipped', 'indexed_chunks': 0})
    assert bundle['ref'] == bundle['code_index']['ref'] == REF
    assert bundle['professional_evidence']['architecture_graph']['edges'] == product.map['edges']

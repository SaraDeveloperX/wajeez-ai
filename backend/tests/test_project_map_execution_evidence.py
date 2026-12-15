"""Project Map must not turn factory/type facts into caller execution."""
from dataclasses import replace

import pytest

from app.analyzers.product_projection import build_product_projection, project_product_professional
from app.analyzers.library_lifecycle import validate_lifecycle_flow
from app.schemas.analyze_schema import ProfessionalAnalysis
from test_python_component_integration import analyze


def factory_files(method='_pick_type'):
    return {
        'pyproject.toml': '[project]\nname="widget"\n',
        'widget/__init__.py': 'from .api import Command\n',
        'widget/api.py': f'''from .types import Kind
F = 1
V = 2
_HELP = 3
class Command:
    def {method}(self, enabled):
        if enabled:
            return Kind()
''',
        'widget/types.py': '''class Kind:
    def convert(self, value):
        return self.normalize(value)
    def normalize(self, value):
        return value
''',
    }


def project(files, structural=()):
    items, index, ir, model = analyze(files, structural=structural)
    product = build_product_projection('org/widget', ir, model, items)
    return index, ir, model, product


def test_private_factory_keeps_conditional_facts_without_execution_flow():
    _, ir, model, product = project(factory_files())
    assert not model.principal_flows
    assert not product.flow['steps']
    assert not product.map['principal_flows']
    assert not any(n['label'] in {'Execution engine', 'External caller'} for n in product.components)
    constructs = [e for e in product.map['edges'] if e['relationship'] == 'constructs']
    assert constructs
    assert all(e['conditional'] and e['condition'] == 'enabled' for e in constructs)
    assert all(not e['principal_flow_ids'] for e in constructs)
    assert any(e['relationship'] == 'returns' for e in product.map['edges'])
    assert not any(e['relationship'] in {'caller_invokes', 'external_handoff'} for e in product.map['edges'])
    assert all(e['evidence'] and e['evidence_ids'] for e in product.map['edges'])
    assert not ir.validation_errors and not model.validation_errors and not product.errors


def test_public_factory_retains_only_proven_internal_calls_and_missing_caller_limit():
    _, ir, model, product = project(factory_files('build'))
    assert model.principal_flows
    flow = model.principal_flows[0]
    assert not any(t.relationship_type in {'caller_invokes', 'external_handoff'} for t in flow.transitions)
    assert any(t.relationship_type == 'calls' for t in flow.transitions)
    assert not any(s.label == 'External caller' for s in flow.steps)
    assert flow.missing_evidence and set(flow.missing_evidence) <= set(product.flow['limitations'])
    for t in flow.transitions:
        if t.relationship_type != 'owns_method':
            fact = ir.evidence_registry[t.evidence_ids[0]]
            assert t.control_flow_context == fact['control_flow_context']
            assert t.control_flow_reason == fact['control_flow_reason']
        if t.relationship_type == 'calls':
            facts = [ir.evidence_registry[e] for e in t.evidence_ids]
            assert all(r['relationship_type'] == 'calls' for r in facts)
    assert not validate_lifecycle_flow(flow, ir)


@pytest.mark.parametrize('method', ['_pick_type', '__init__', 'build'])
def test_method_availability_and_construction_alone_never_license_invocation(method):
    files = factory_files(method)
    files['widget/types.py'] = 'class Kind:\n    def convert(self, value): return value\n'
    _, _, model, product = project(files)
    assert not model.principal_flows
    assert not product.flow['steps']


def test_bounded_source_retains_public_ownership_without_body_claims():
    _, _, model, product = project(factory_files(), structural={'widget/api.py'})
    assert not model.principal_flows
    assert not any(e['relationship'] in {'constructs', 'returns', 'calls'} for e in product.map['edges'])
    api = next(n for n in product.components if 'widget/api.py' in n['owned_files'])
    assert api['owned_symbols'][0] == 'Command'


def test_public_symbols_rank_before_helpers_and_conditions_survive_api_serialization():
    _, ir, _, product = project(factory_files())
    api = next(n for n in product.components if 'widget/api.py' in n['owned_files'])
    assert api['owned_symbols'][0] == 'Command'
    assert 'Command._pick_type' in api['owned_symbols']
    public = project_product_professional({'architecture_summary': {}}, product)
    public.update(profile='python_library', repository='org/widget')
    response = ProfessionalAnalysis(**public)
    edge = next(e for e in response.architecture_graph.edges if e.relationship == 'constructs')
    assert edge.conditional and edge.condition == 'enabled'
    proof = edge.evidence[0]
    assert proof.path == 'widget/api.py' and proof.symbol == 'Command._pick_type'
    assert proof.source_digest and proof.provenance
    assert proof.evidence_id in ir.evidence_registry


def test_validator_rejects_invented_caller_and_lost_condition():
    _, ir, model, _ = project(factory_files('build'))
    flow = model.principal_flows[0]
    call = next(t for t in flow.transitions if t.relationship_type == 'calls')
    forged = replace(call, relationship_type='caller_invokes', mode='caller_mediated', direct=False)
    assert validate_lifecycle_flow(replace(flow, transitions=(*flow.transitions, forged)), ir)
    constructed = next(t for t in flow.transitions if t.relationship_type == 'constructs')
    invalid = replace(constructed, conditional=False, condition=None)
    assert validate_lifecycle_flow(replace(flow, transitions=tuple(invalid if t == constructed else t for t in flow.transitions)), ir)


def test_public_entry_calls_keep_exact_cross_component_proof_and_branch():
    files = factory_files('build')
    files['widget/api.py'] += '''
    def execute(self, value, enabled):
        if enabled:
            kind = Kind()
            return kind.convert(value)
'''
    _, ir, model, product = project(files)
    calls = [e for e in product.map['edges'] if e['relationship'] == 'calls']
    assert calls
    call = next(e for e in calls if any(p['symbol'] == 'Command.execute' for p in e['evidence']))
    assert call['conditional'] and call['condition'] == 'enabled'
    assert call['direct'] and call['mode'] == 'direct'
    assert call['evidence'][0]['target'] == 'Kind.convert'
    for eid in call['evidence_ids']:
        fact = ir.evidence_registry[eid]
        assert fact['source_file'] == 'widget/api.py'
        assert fact['source_symbol'] == 'Command.execute'
        assert fact['target_file'] == 'widget/types.py'
        assert fact['target_symbol'] == 'Kind.convert'
        assert fact['relationship_type'] == 'calls'
    assert not model.validation_errors


@pytest.mark.parametrize('caller_path', ['tests/test_use.py', 'other/use.py'])
def test_unexported_or_test_caller_does_not_license_a_public_lifecycle(caller_path):
    files = factory_files('build')
    files['widget/types.py'] = '''from .worker import work
class Kind:
    def convert(self, value): return work(value)
'''
    files['widget/worker.py'] = 'def work(value): return value\n'
    files[caller_path] = 'from widget.types import Kind\ndef use():\n    kind = Kind()\n    return kind.convert(1)\n'
    _, _, model, product = project(files)
    assert not model.principal_flows
    assert not product.flow['steps']


def test_uninvoked_public_method_with_internal_calls_is_not_a_lifecycle():
    files = factory_files('build')
    files['widget/types.py'] = '''from .worker import work
class Kind:
    def convert(self, value): return work(value)
'''
    files['widget/worker.py'] = 'def work(value): return value\n'
    _, _, model, product = project(files)
    assert not model.principal_flows and not product.flow['steps']


def test_return_and_inheritance_edges_are_structural_even_with_public_call_evidence():
    files = factory_files('build')
    files['widget/api.py'] = files['widget/api.py'].replace('class Command:', 'class Product(Kind): pass\nclass Command:').replace('return Kind()', 'return Product()')
    _, _, _, product = project(files)
    edges = [e for e in product.map['edges'] if e['relationship'] in {'returns', 'inherits'}]
    assert {e['relationship'] for e in edges} == {'inherits'}  # Return is within its owning component.
    assert all(not e['direct'] and not e['principal_flow_ids'] and e['mode'] == 'structural' for e in edges)


def test_component_edges_do_not_merge_distinct_owners_or_concrete_types():
    files = factory_files()
    files['widget/api.py'] = '''from .types import First, Second
class Command: pass
class Factory:
    def first(self, enabled):
        if enabled: return First()
    def second(self, enabled):
        if enabled: return Second()
'''
    files['widget/__init__.py'] = 'from .api import Command, Factory\n'
    files['widget/types.py'] = 'class First: pass\nclass Second: pass\n'
    _, ir, model, product = project(files)
    assert len(product.components) == len(model.components) == 2
    assert len({n['id'] for n in product.components}) == 2
    assert not product.map['principal_flows']
    nodes = {n['id']: n for n in product.components}
    pairs = set()
    for edge in product.map['edges']:
        assert edge['source'] in nodes and edge['target'] in nodes
        assert edge['source_symbol'] in nodes[edge['source']]['owned_symbols']
        assert edge['target_symbol'] in nodes[edge['target']]['owned_symbols']
        assert edge['source_file'] == 'widget/api.py' and edge['target_file'] == 'widget/types.py'
        pairs.add((edge['source_symbol'], edge['target_symbol'], edge['relationship']))
        assert edge['label'] == f"{edge['source_symbol']} {edge['relationship']} {edge['target_symbol']} if enabled"
        for eid in edge['evidence_ids']:
            fact = ir.evidence_registry[eid]
            assert (fact['source_symbol'], fact['target_symbol']) == (edge['source_symbol'], edge['target_symbol'])
    assert pairs == {(source, target, kind) for source, target in
                     [('Factory.first', 'First'), ('Factory.second', 'Second')]
                    for kind in ('constructs', 'returns')}
    public = project_product_professional({'architecture_summary': {}}, product)
    public.update(profile='python_library', repository='org/widget')
    response = ProfessionalAnalysis(**public)
    assert {(e.source_symbol, e.target_symbol, e.relationship) for e in response.architecture_graph.edges} == pairs

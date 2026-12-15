"""General library lifecycle gates; no repository-specific production matching."""
import unittest
from dataclasses import replace

from app.analyzers.evidence_ir import build_evidence_ir
from app.analyzers.repository_code_index import build_repository_code_index_from_contents
from app.analyzers.semantic_architecture import build_semantic_architecture
from app.analyzers.semantic_architecture import validate_semantic_architecture


def library(prefix=''):
    return {
        prefix + 'pyproject.toml': '[project]\nname="widget"\ndescription="API tools server"\n',
        prefix + 'widget/__init__.py': 'from .author import Builder\n',
        prefix + 'widget/author.py': '''from .engine import Engine
class Product(Engine):
    pass
class Builder:
    def compile(self):
        product = Product[int]()
        return product
''',
        prefix + 'widget/engine.py': '''class Store:
    def save(self, value):
        raise NotImplementedError
class Channel:
    def update(self, value):
        self.value = value
class Engine:
    def invoke(self, value):
        return self.stream(value)
    def stream(self, value):
        channel = Channel()
        channel.update(value)
        return value
''',
    }


def analyze(files, **kwargs):
    items = [{'path': p, 'content': c} for p,c in files.items()]
    index = build_repository_code_index_from_contents(items, known_paths=set(files), lazy_relationships=True)
    ir = build_evidence_ir(items, known_paths=set(files), code_index=index, **kwargs)
    return index, ir, build_semantic_architecture(ir)


class PythonLibrarySemanticsTests(unittest.TestCase):
    def test_generic_factory_facts_and_internal_calls_do_not_invent_a_caller(self):
        index, ir, model = analyze(library())
        edges = {(r.source_symbol, r.relationship_type, r.target_symbol) for r in ir.relationships}
        self.assertIn(('Builder.compile', 'constructs', 'Product'), edges)
        self.assertIn(('Builder.compile', 'returns', 'Product'), edges)
        self.assertIn(('Product', 'inherits', 'Engine'), edges)
        self.assertIn(('Engine.invoke', 'calls', 'Engine.stream'), edges)
        self.assertTrue(model.components)
        self.assertTrue(any(u.type == 'public_library' for u in model.runtime_units))
        flow = next(f for f in model.principal_flows if f.type == 'library_lifecycle')
        self.assertFalse(any(s.external and s.label == 'External caller' for s in flow.steps))
        self.assertFalse(any(t.mode == 'caller_mediated' for t in flow.transitions))
        self.assertTrue(any(t.relationship_type == 'calls' for t in flow.transitions))
        self.assertTrue(any('No caller site' in reason for reason in flow.missing_evidence))
        self.assertTrue(all(t.evidence_ids for t in flow.transitions))
        self.assertFalse(ir.validation_errors, ir.validation_errors)
        self.assertFalse(model.validation_errors, model.validation_errors)
        self.assertFalse(any(r['execution'] for r in index['relationships'] if r['relationship_type'] in {'inherits', 'imports', 're_exports', 'returns'}))

    def test_index_closes_partial_acquisition_with_exact_provenance(self):
        files = library('libs/core/')
        items = [{'path': p, 'content': c} for p,c in files.items()]
        index = build_repository_code_index_from_contents(items, known_paths=set(files), lazy_relationships=True)
        partial = [i for i in items if not i['path'].endswith('engine.py')]
        ir = build_evidence_ir(partial, known_paths=set(files), code_index=index)
        calls = [r for r in ir.relationships if r.source_symbol == 'Engine.stream' and r.relationship_type == 'calls']
        self.assertTrue(calls)
        self.assertTrue(all(r.provenance for r in calls))
        self.assertFalse(ir.validation_errors, ir.validation_errors)

    def test_import_and_inheritance_are_not_temporal_execution(self):
        files = library()
        files['widget/author.py'] = 'from .engine import Engine\nclass Builder(Engine):\n    pass\n'
        _, ir, model = analyze(files)
        self.assertTrue(model.components)
        self.assertFalse(any(f.type == 'library_lifecycle' for f in model.principal_flows))
        self.assertFalse(any(r.relationship_type in {'calls', 'constructs'} and r.source_file.endswith('author.py') for r in ir.relationships))

    def test_dynamic_reassignment_cannot_manufacture_returned_executable(self):
        files = library()
        files['widget/author.py'] = '''from .engine import Engine
class Builder:
    def compile(self, factory):
        product = Engine()
        product = factory()
        return product
'''
        _, ir, model = analyze(files)
        self.assertFalse(any(r.relationship_type == 'returns' and r.source_symbol == 'Builder.compile' for r in ir.relationships))
        self.assertFalse(any(f.type == 'library_lifecycle' for f in model.principal_flows))

    def test_readme_cannot_override_implementation(self):
        files = library()
        _, _, before = analyze(files)
        files['README.md'] = '# HTTP server\nThe CLI runs automatically when compiled.'
        _, _, after = analyze(files)
        self.assertEqual([(u.type,u.name) for u in before.runtime_units], [(u.type,u.name) for u in after.runtime_units])
        self.assertEqual([f.type for f in before.principal_flows], [f.type for f in after.principal_flows])

    def test_stale_index_relationships_cannot_override_current_source(self):
        files = library()
        items = [{'path':p,'content':c} for p,c in files.items()]
        index = build_repository_code_index_from_contents(items,known_paths=set(files),lazy_relationships=True)
        files['widget/author.py'] = 'class Builder:\n    def compile(self, factory):\n        return factory()\n'
        ir = build_evidence_ir([{'path':p,'content':c} for p,c in files.items()],known_paths=set(files),code_index=index)
        self.assertIn('widget/author.py', ir.reconciliation['stale_sources'])
        self.assertFalse(any(r.relationship_type == 'returns' and r.source_symbol == 'Builder.compile' for r in ir.relationships))

    def test_conditional_configuration_remains_conditional(self):
        files = library()
        files['widget/author.py'] = '''from .engine import Engine, Store
class Product(Engine): pass
class Builder:
    def compile(self, persistence: Store | None = None):
        product = Product(persistence=persistence)
        return product
'''
        _,ir,model = analyze(files)
        configured = [r for r in ir.relationships if r.relationship_type=='configures']
        self.assertTrue(configured)
        self.assertTrue(all(r.conditional for r in configured))
        self.assertTrue(any(t.relationship_type=='configures' and t.conditional for f in model.principal_flows for t in f.transitions))

    def test_ambiguous_inherited_method_is_not_invokable(self):
        from app.analyzers.library_lifecycle import inherited_methods
        files = library()
        files['widget/author.py'] = '''from .engine import Engine
class Other:
    def invoke(self, value): return value
class Product(Engine, Other): pass
class Builder:
    def compile(self): return Product()
'''
        _,ir,_ = analyze(files)
        methods = inherited_methods(('widget/author.py','Product'),{(s.file,s.name):s for s in ir.symbols},ir.relationships)
        self.assertNotIn('invoke', methods)

    def test_invocation_without_call_evidence_is_rejected(self):
        _,ir,model = analyze(library())
        flow = model.principal_flows[0]
        model.principal_flows = [replace(flow,transitions=tuple(t for t in flow.transitions if t.relationship_type!='calls'))]
        self.assertTrue(any('missing_verified_call' in e for e in validate_semantic_architecture(model,ir)))

    def test_structural_edge_cannot_be_relabelled_execution(self):
        _,ir,model = analyze(library())
        flow = model.principal_flows[0]
        model.principal_flows = [replace(flow,transitions=tuple(replace(t,mode='direct',direct=True) if t.relationship_type=='inherits' else t for t in flow.transitions))]
        self.assertTrue(any('transition_semantics_mismatch' in e for e in validate_semantic_architecture(model,ir)))

    def test_nested_primary_library_not_displaced_by_support_cli(self):
        files = library('libs/core/')
        files.update({'libs/cli/pyproject.toml':'[project]\nname="widget-cli"\ndependencies=["widget"]\n[project.scripts]\nwidget="cli.main:main"\n',
                      'libs/cli/cli/main.py':'from widget import Builder\ndef main():\n    return Builder()\n'})
        from app.analyzers.repository_map import build_repository_map
        items = [{'path':p,'content':c} for p,c in files.items()]
        repo_map = build_repository_map('org/widget',set(files),orientation_items=items).to_dict()
        _,_,model = analyze(files,repository_map=repo_map)
        self.assertTrue(any(u.type=='public_library' and u.primary and u.package_root=='libs/core' for u in model.runtime_units))
        self.assertFalse(any(u.type=='cli' and u.primary for u in model.runtime_units))

    def test_cli_and_web_application_keep_their_runtime_shape(self):
        from app.analyzers.repository_map import build_repository_map
        for kind,files in [
            ('CLI',{'pyproject.toml':'[project]\nname="command"\n[project.scripts]\ncommand="command:main"\n',
                    'command.py':'def work(): return 1\ndef main(): return work()\n'}),
            ('backend/API',{'pyproject.toml':'[project]\nname="service"\ndependencies=["fastapi"]\n',
                            'app.py':'from fastapi import FastAPI\napp=FastAPI()\n@app.get("/")\ndef home(): return {"ok":True}\n'})]:
            with self.subTest(kind=kind):
                _,ir,model = analyze(files)
                self.assertTrue(any(p['kind']==kind for p in ir.package_units))
                self.assertNotEqual(model.profile,'python_library')
                self.assertTrue(model.runtime_units)
                self.assertTrue(any(u.type == ('cli' if kind=='CLI' else 'application') for u in model.runtime_units))
                self.assertFalse(model.validation_errors,model.validation_errors)

    def test_framework_protocol_has_public_components_without_process_entry(self):
        files = library()
        files['widget/engine.py'] = 'class Engine:\n    def invoke(self):\n        return self.extension()\n    def extension(self):\n        raise NotImplementedError\n'
        _,ir,model = analyze(files)
        self.assertTrue(model.components)
        self.assertTrue(model.interfaces)
        self.assertTrue(any(u.type=='public_library' for u in model.runtime_units))
        self.assertFalse(any(r.relationship_type=='calls' and r.target_symbol=='NotImplementedError' for r in ir.relationships))

    def test_generic_fluent_return_retains_product_subtype(self):
        files = library()
        files['widget/engine.py'] += '\n    def validate(self):\n        return self\n'
        files['widget/author.py'] = files['widget/author.py'].replace('return product','return product.validate()')
        _,ir,model = analyze(files)
        self.assertTrue(any(r.source_symbol=='Builder.compile' and r.relationship_type=='returns' and r.target_symbol=='Product' for r in ir.relationships))
        self.assertTrue(any(f.type=='library_lifecycle' for f in model.principal_flows))

    def test_annotated_protocol_dispatch_is_a_dynamic_boundary(self):
        files = library()
        files['widget/engine.py'] += '''
def apply_values(channels: dict[str, Channel], value):
    channels['key'].update(value)
'''
        _,ir,_ = analyze(files)
        dispatch = [r for r in ir.relationships if r.source_symbol=='apply_values' and r.target_symbol=='Channel.update']
        self.assertTrue(dispatch)
        self.assertTrue(all(r.relationship_type=='dispatches' for r in dispatch))

    def test_constructed_context_passed_as_configuration(self):
        files = library()
        files['widget/engine.py'] += '''
class Context: pass
def create():
    context = Context()
    return Engine(context=context)
'''
        _,ir,_ = analyze(files)
        self.assertTrue(any(r.source_symbol=='create' and r.relationship_type=='configures' and r.target_symbol=='Context' for r in ir.relationships))

    def test_context_manager_entry_connects_conditional_persistence(self):
        files = library()
        files['widget/engine.py'] = '''class Store:
    def get_tuple(self, key): raise NotImplementedError
class Loop:
    store: Store | None
    def __init__(self, store: Store | None = None):
        self.store = store
    def __enter__(self):
        if self.store:
            self.store.get_tuple('key')
        return self
    def tick(self): return 1
class Engine:
    def invoke(self):
        with Loop() as loop:
            return loop.tick()
    def run(self):
        return self.invoke()
'''
        _, ir, model = analyze(files)
        self.assertTrue(any(r.source_symbol=='Engine.invoke' and r.relationship_type=='context_enters' and r.target_symbol=='Loop.__enter__' for r in ir.relationships))
        flow = next(f for f in model.principal_flows if f.type=='library_lifecycle')
        self.assertTrue(any(t.relationship_type=='context_enters' for t in flow.transitions))
        self.assertTrue(any(t.relationship_type=='dispatches' and t.conditional for t in flow.transitions))

    def test_principal_flow_prefers_public_compiler_over_support_factory(self):
        files = library()
        files['widget/__init__.py'] = 'from .author import Builder, helper\n'
        files['widget/author.py'] += '''
def helper():
    return Engine()
'''
        _, _, model = analyze(files)
        flow = next(f for f in model.principal_flows if f.type=='library_lifecycle')
        self.assertTrue(flow.name.startswith('Builder.compile'), flow.name)

    def test_data_return_does_not_make_a_public_api_a_builder(self):
        files = {'pyproject.toml':'[project]\nname="widget"\n',
                 'widget/__init__.py':'from .store import Store\n',
                 'widget/store.py':'''class Data:
    def __init__(self, value): self.value = value
class Store:
    def read(self): return Data(1)
'''}
        _, _, model = analyze(files)
        store = next(c for c in model.components if c.name=='Store')
        self.assertEqual(store.type, 'public_library_api')
        self.assertFalse(model.principal_flows)

    def test_branching_library_flow_projects_to_graph_by_transition_ids(self):
        from app.analyzers.evidence_architecture_graph import build_evidence_architecture_graph
        _, ir, model = analyze(library())
        graph = build_evidence_architecture_graph(model, ir)
        self.assertFalse(graph.validation_errors, graph.validation_errors)
        self.assertFalse(any(edge.relationship_type=='returns' and
            any('External caller' in node.label for node in graph.nodes if node.node_id==edge.target_node_id)
            for edge in graph.edges))


class ConservativeRelationshipTests(unittest.TestCase):
    def extract(self, content):
        from app.analyzers.python_relationships import extract_python_relationships
        return extract_python_relationships([{'path':'pkg/main.py','content':content}],{'pkg/main.py'})

    def test_maybe_executed_assignments_do_not_prove_return_type(self):
        for body in ['for x in xs:\n        p = Engine()',
                     'while xs:\n        p = Engine()',
                     'try:\n        p = Engine()\n    except Exception:\n        p = factory()',
                     'match xs:\n        case 1:\n            p = Engine()']:
            with self.subTest(body=body):
                content = 'class Engine: pass\ndef build(factory, xs):\n    p = factory()\n    '+body+'\n    return p\n'
                self.assertFalse(any(r.relationship_type=='returns' and r.source_symbol=='build' for r in self.extract(content)))

    def test_context_manager_result_is_not_assumed_to_be_manager(self):
        content = 'class Engine:\n    def __enter__(self): return 42\ndef build():\n    with Engine() as value:\n        return value\n'
        self.assertFalse(any(r.relationship_type=='returns' and r.source_symbol=='build' for r in self.extract(content)))

    def test_rebound_module_class_is_not_a_verified_constructor(self):
        content = 'class Engine: pass\nEngine = lambda: 42\ndef build(): return Engine()\n'
        self.assertFalse(any(r.relationship_type in {'constructs','returns'} and r.source_symbol=='build' for r in self.extract(content)))

    def test_unknown_base_blocks_unproven_inherited_method(self):
        content = 'class Engine:\n    def run(self): return 1\nclass Product(ExternalUnknown, Engine): pass\ndef use():\n    p = Product()\n    p.run()\n'
        self.assertFalse(any(r.relationship_type=='calls' and r.target_symbol=='Engine.run' for r in self.extract(content)))

    def test_later_unknown_mixin_cannot_override_first_base_own_method(self):
        content = 'class Engine:\n    def run(self): return 1\nclass Product(Engine, ExternalUnknown): pass\ndef use():\n    p = Product()\n    p.run()\n'
        self.assertTrue(any(r.relationship_type=='calls' and r.target_symbol=='Engine.run' for r in self.extract(content)))

    def test_direct_public_package_definition_is_an_export(self):
        _,ir,model = analyze({'pyproject.toml':'[project]\nname="widget"\n',
                              'widget/__init__.py':'class Engine:\n    def work(self): return 1\n'})
        self.assertTrue(any(r.relationship_type=='exports' and r.target_symbol=='Engine' for r in ir.relationships))
        self.assertTrue(model.components)


if __name__ == '__main__':
    unittest.main()

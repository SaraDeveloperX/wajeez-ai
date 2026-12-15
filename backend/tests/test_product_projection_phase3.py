"""Visible product contract is one projection of verified semantic evidence."""
from app.analyzers.evidence_ir import build_evidence_ir
from app.analyzers.repository_code_index import build_repository_code_index_from_contents
from app.analyzers.semantic_architecture import build_semantic_architecture
from app.analyzers.product_projection import build_product_projection
from app.analyzers.product_projection import project_product_professional, project_product_brief, project_product_tech_stack
from app.analyzers.import_analyzer import analyze_imports
from app.schemas.analyze_schema import ProfessionalAnalysis, ProjectBrief, TechStack


def project(files, details=None):
    contents = [{'path': path, 'content': content} for path, content in files.items()]
    index = build_repository_code_index_from_contents(contents, known_paths=set(files), lazy_relationships=True)
    ir = build_evidence_ir(contents, known_paths=set(files), code_index=index,
                           selection_details=details)
    architecture = build_semantic_architecture(ir)
    return build_product_projection('org/widget', ir, architecture, contents,
                                    import_relationships=analyze_imports(contents, known_paths=set(files))), ir, architecture


def library():
    return {
        'README.md': '# Widget\nA revolutionary platform for everything and everyone.\n',
        'pyproject.toml': '[project]\nname="widget"\ndescription="Composable processing library"\ndependencies=["pydantic"]\n',
        'widget/__init__.py': 'from .builder import Builder\n',
        'widget/builder.py': '''from .engine import Engine
class Product(Engine): pass
class Builder:
    def compile(self):
        product = Product()
        return product
''',
        'widget/engine.py': '''class Channel:
    def update(self, value): self.value = value
class Engine:
    def invoke(self, value): return self.stream(value)
    def stream(self, value):
        channel = Channel()
        channel.update(value)
        return value
''',
    }


def test_library_sections_share_public_lifecycle_and_ignore_marketing():
    product, ir, architecture = project(library())
    assert product is not None
    assert product.brief['runtime_model'].startswith('Reusable Python library')
    assert 'developers' in product.brief['users_and_triggers'].lower()
    assert 'revolutionary' not in str(product.brief).lower()
    assert product.brief['declared_purpose'] == 'Composable processing library'
    assert not any('External caller' in step['label'] for step in product.flow['steps'])
    assert not any(edge['relationship']=='caller_invokes' for edge in product.map['edges'])
    assert any(t['relationship']=='calls' for t in product.flow['transitions'])
    assert product.flow['limitations']
    assert all(edge['evidence'] for edge in product.map['edges'])
    assert all(reference['path'] for edge in product.map['edges'] for reference in edge['evidence'])
    assert not any(edge['relationship'] in {'imports','inherits'} and edge['direct'] for edge in product.map['edges'])
    assert len(product.questions) == 3
    assert not product.errors


def test_important_files_and_reading_path_have_distinct_jobs():
    product, _, _ = project(library())
    important = [item['path'] for item in product.important_files]
    reading = [item['path'] for item in product.start_here]
    assert 'widget/builder.py' in important and 'widget/engine.py' in important
    assert [i['role'] for i in product.important_files] != [i['why_now'] for i in product.start_here]
    assert reading.index('widget/builder.py') < reading.index('widget/engine.py')
    assert all(item['what_to_understand'] and item['why_now'] for item in product.start_here)


def test_dynamic_factory_has_no_invented_lifecycle():
    files = library()
    files['widget/builder.py'] = '''class Builder:
    def compile(self, factory):
        return factory()
'''
    product, ir, architecture = project(files)
    assert product is not None
    assert not any(edge['relationship']=='caller_invokes' for edge in product.map['edges'])
    assert not product.flow['steps'] or not any('External caller' in step['label'] for step in product.flow['steps'])
    assert not product.errors


def test_public_contract_uses_same_projection_and_validates():
    product, _, _ = project(library())
    public = project_product_professional({'architecture_summary':{}}, product)
    public.update(profile='python_library',repository='org/widget')
    validated=ProfessionalAnalysis(**public)
    brief=ProjectBrief(**project_product_brief(product))
    stack=TechStack(**project_product_tech_stack(product))
    assert validated.project_brief.identity == brief.what_it_does
    assert [f.path for f in validated.important_files] == [f['path'] for f in product.important_files]
    assert [s.path for s in validated.reading_plan] == [s['path'] for s in product.start_here]
    assert len(validated.architecture_graph.nodes) == len(product.map['nodes'])
    assert len(validated.architecture_summary.principal_flows[0].steps) == len(product.flow['steps'])
    assert stack.languages == ['Python']


def test_application_cli_and_nested_library_have_valid_primary_units():
    examples = [
        ({'pyproject.toml':'[project]\nname="command"\n[project.scripts]\ncommand="command:main"\n',
          'command.py':'def work(): return 1\ndef main(): return work()\n'}, 'CLI'),
        ({'pyproject.toml':'[project]\nname="service"\ndependencies=["fastapi"]\n',
          'app.py':'from fastapi import FastAPI\napp=FastAPI()\n@app.get("/")\ndef home(): return {"ok":True}\n'}, 'application'),
        ({'libs/core/pyproject.toml':'[project]\nname="widget"\n',
          'libs/core/widget/__init__.py':'from .engine import Engine\n',
          'libs/core/widget/engine.py':'class Engine:\n    def invoke(self, value): return value\n',
          'libs/cli/pyproject.toml':'[project]\nname="widget-cli"\n[project.scripts]\nwidget="cli:main"\n',
          'libs/cli/cli.py':'from widget import Engine\ndef main(): return Engine()\n'}, 'library'),
    ]
    for files, expected in examples:
        product, _, architecture = project(files)
        assert product is not None, (expected, [(u.name,u.type) for u in architecture.runtime_units], len(architecture.components))
        assert product.brief['runtime_model']
        assert expected.lower() in product.brief['runtime_model'].lower(), (expected,[(u.name,u.type,u.primary) for u in architecture.runtime_units])
        assert not product.errors


def test_registered_worker_and_small_library_keep_bounded_product_contract():
    examples = [
        ({'pyproject.toml':'[project]\nname="event-worker"\n',
         'worker.py':'from celery import Celery\nqueue = Celery("events")\ndef handle_event(value):\n    return value\nqueue.add_listener("event", handle_event)\n'},
         [{'path':'worker.py','primary_anchor':True,'anchor_type':'worker_runtime',
           'anchor_id':'worker:queue','runtime_id':'event-worker','runtime_type':'worker_runtime'}]),
        ({'pyproject.toml':'[project]\nname="tiny"\n',
         'tiny/__init__.py':'from .core import Tool\n',
         'tiny/core.py':'class Tool:\n    def run(self, value): return value\n'}, None),
    ]
    for files, details in examples:
        product, _, architecture = project(files, details)
        assert product is not None, (list(files), [(u.name,u.type) for u in architecture.runtime_units])
        assert product.brief['identity']
        assert 0 < len(product.important_files) <= 8
        assert len(product.start_here) <= 6
        assert len(product.map['nodes']) <= 10
        assert not product.errors
        if 'worker.py' in files:
            assert 'Worker/service runtime' in product.brief['runtime_model']


def test_optional_persistence_is_conditional_without_making_state_optional():
    files=library()
    files['widget/engine.py']='''class Store:
    def get_tuple(self, key): raise NotImplementedError
class Channel:
    def update(self, value): self.value = value
class Loop:
    store: Store | None
    def __init__(self, store: Store | None = None): self.store = store
    def __enter__(self):
        if self.store: self.store.get_tuple('key')
        return self
    def tick(self):
        channel = Channel()
        channel.update(1)
        return 1
class Engine:
    def invoke(self):
        with Loop() as loop: return loop.tick()
    def run(self): return self.invoke()
'''
    product, _, architecture=project(files)
    assert product and architecture.principal_flows
    assert any(t.relationship_type=='dispatches' and t.conditional
               for t in architecture.principal_flows[0].transitions)
    channel_ids={node['id'] for node in product.map['nodes'] if node['label']=='Channel'}
    assert not any(edge['conditional'] and edge['target'] in channel_ids
                   for edge in product.map['edges'])
    assert all(edge['evidence'] for edge in product.map['edges'])
    assert not any(edge['relationship']=='inherits' and edge['direct'] for edge in product.map['edges'])


def test_documentation_only_evidence_has_no_invented_runtime_map_or_questions():
    product, _, architecture=project({'README.md':'A revolutionary platform for everything.'})
    assert not architecture.runtime_units
    assert product and not product.errors
    assert product.brief['confidence']=='low'
    assert 'revolutionary' not in str(product.brief).lower()
    assert product.start_here and product.important_files
    assert not product.components and not product.flow['steps']
    assert not product.map['nodes'] and not product.map['edges']
    assert not product.questions


def test_peer_public_surfaces_converge_without_becoming_execution_edges():
    files=library()
    files['widget/__init__.py'] += 'from .functional import entry\n'
    files['widget/builder.py'] = files['widget/builder.py'].replace('    def compile(self):',
        '    def add_node(self, node): pass\n    def add_edge(self, source, target): pass\n    def compile(self):')
    files['widget/functional.py'] = '''from .engine import Engine
class entry:
    def __call__(self, function):
        return Engine()
'''
    product, _, _=project(files)
    labels={c['label'] for c in product.components}
    assert {'Builder','entry','Engine'} <= labels
    assert 'Execution engine' not in labels and 'External caller' not in labels
    assert 'caller entry is not established' in product.brief['execution_model']
    assert {f['path'] for f in product.important_files} >= {'widget/builder.py','widget/functional.py'}
    assert all(e['evidence'] for e in product.map['edges'])
    assert all(not e['direct'] for e in product.map['edges'] if e['relationship']=='returns')
    assert all('verified' not in c['responsibility'] for c in product.components)
    assert not product.errors


def test_declared_technology_never_claims_implementation_usage():
    product, _, _=project(library())
    dependency=next(t for t in product.tech_stack if t['technology']=='pydantic')
    assert dependency['usage_status']=='declared_runtime_dependency'
    assert not dependency['used_in']


def test_development_tooling_is_separate_from_runtime_dependencies():
    files=library()
    files['pyproject.toml'] += '[dependency-groups]\nlint=["ruff>=0.1"]\n'
    product, _, _=project(files)
    tools=[item for item in product.tech_stack if item['technology']=='ruff']
    assert len(tools)==1
    assert tools[0]['usage_status']=='development_tooling'
    assert tools[0]['category']=='developer_tools'
    assert not tools[0]['used_in']
    assert all(not (item['usage_status']=='implementation_confirmed' and not item['used_in'])
               for item in product.tech_stack)


def test_inspected_import_can_confirm_implementation_dependency_without_execution_edge():
    files=library()
    files['widget/engine.py']='from pydantic import BaseModel\n'+files['widget/engine.py']
    product, _, _=project(files)
    dependency=next(item for item in product.tech_stack if item['technology']=='pydantic')
    assert dependency['usage_status']=='implementation_confirmed'
    assert dependency['used_in']==['widget/engine.py']
    assert any(ref['relationship']=='imports' for ref in dependency['evidence'])
    assert not any(edge['relationship']=='imports' for edge in product.map['edges'])

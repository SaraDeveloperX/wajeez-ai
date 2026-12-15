"""Phase 1: package-aware structural discovery, never execution inference."""
import unittest
from unittest.mock import patch

from app.analyzers.python_packages import build_python_package_model


class PythonPackageModelTests(unittest.TestCase):
    def fixture(self, prefix):
        files = {
            prefix + 'widget/__init__.py': 'from .api import Engine\n',
            prefix + 'widget/api/__init__.py': 'from .state import Engine\n',
            prefix + 'widget/api/state.py': 'class Engine:\n    def compile(self):\n        return self\n',
        }
        manifest = prefix.removesuffix('src/') + 'pyproject.toml'
        files[manifest] = '[project]\nname="widget-dist"\n'
        return files

    def test_equivalent_layouts_resolve_public_implementation(self):
        for prefix in ['', 'src/', 'libs/component/', 'libs/component/src/']:
            with self.subTest(prefix=prefix):
                files = self.fixture(prefix)
                model = build_python_package_model(set(files), [{'path': p, 'content': c} for p,c in files.items()])
                source = prefix + 'widget/__init__.py'
                self.assertEqual(model.resolve(source, 'widget.api.state'), prefix + 'widget/api/state.py')
                self.assertIn(source, model.public_modules)
                result = model.follow_export(source, 'Engine', files)
                self.assertEqual(result['path'], prefix + 'widget/api/state.py')
                self.assertEqual(result['symbol'], 'Engine')
                self.assertEqual(result['status'], 'resolved')

    def test_namespace_packages_and_cross_package_resolution(self):
        files = {
            'libs/core/pyproject.toml': '[project]\nname="core-dist"\n[tool.hatch.build.targets.wheel]\npackages=["shared"]\n',
            'libs/core/shared/graph/__init__.py': 'from .state import Engine\n',
            'libs/core/shared/graph/state.py': 'class Engine: pass\n',
            'libs/store/pyproject.toml': '[project]\nname="store-dist"\n',
            'libs/store/shared/checkpoint/base.py': 'class Saver: pass\n',
        }
        model = build_python_package_model(set(files), [{'path': p,'content': c} for p,c in files.items()])
        self.assertEqual(model.resolve('libs/core/shared/graph/state.py', 'shared.checkpoint.base'), 'libs/store/shared/checkpoint/base.py')
        self.assertIn('libs/core/shared/graph/__init__.py', model.public_modules)
        self.assertIsNone(model.resolve('libs/core/shared/graph/state.py', 'httpx'))

    def test_ambiguous_modules_do_not_choose_first_suffix(self):
        paths = {'libs/a/pyproject.toml', 'libs/a/common/core.py', 'libs/b/pyproject.toml', 'libs/b/common/core.py', 'consumer.py'}
        model = build_python_package_model(paths)
        self.assertIsNone(model.resolve('consumer.py', 'common.core'))
        self.assertEqual(model.resolve('libs/a/common/other.py', 'common.core'), 'libs/a/common/core.py')
        self.assertIsNone(model.resolve('libs/a/common/core.py', 'outside', 3))

    def test_manifest_custom_source_root(self):
        files = {'pyproject.toml': '[project]\nname="widget-dist"\n[tool.setuptools.package-dir]\n""="python_code"\n', 'python_code/widget/api.py': 'class Engine: pass\n'}
        model = build_python_package_model(set(files), [{'path': p,'content': c} for p,c in files.items()])
        self.assertEqual(model.resolve('example.py', 'widget.api'), 'python_code/widget/api.py')

    def test_pyproject_source_roots_survive_legacy_setup_file(self):
        files = {'pyproject.toml': '[project]\nname="widget"\n[tool.setuptools.package-dir]\n""="python_code"\n',
                 'setup.py': '# compatibility wrapper\n', 'setup.cfg': '[metadata]\nname=widget\n',
                 'python_code/widget/api.py': 'class Engine: pass\n'}
        model = build_python_package_model(set(files), [{'path': p, 'content': c} for p,c in files.items()])
        self.assertEqual(model.resolve('consumer.py', 'widget.api'), 'python_code/widget/api.py')

    def test_setup_cfg_declares_custom_namespace_source_root(self):
        files = {'libs/component/setup.cfg': '[metadata]\nname=widget-dist\n[options]\npackage_dir =\n    = python_code\npackages = find_namespace:\n[options.packages.find]\nwhere = python_code\n',
                 'libs/component/python_code/shared/widget/api.py': 'class Engine: pass\n'}
        model = build_python_package_model(set(files), [{'path': p, 'content': c} for p,c in files.items()])
        self.assertEqual(model.resolve('consumer.py', 'shared.widget.api'),
                         'libs/component/python_code/shared/widget/api.py')
        self.assertIsNone(model.resolve('consumer.py', 'python_code.shared.widget.api'))

    def test_cyclic_and_unknown_exports_are_unresolved(self):
        files = self.fixture('libs/component/')
        source = 'libs/component/widget/__init__.py'
        files['libs/component/widget/api/__init__.py'] = 'from .. import Engine\n'
        model = build_python_package_model(set(files))
        self.assertEqual(model.follow_export(source, 'Engine', files)['status'], 'cycle')
        self.assertNotEqual(model.follow_export(source, 'Unknown', files)['status'], 'resolved')

    def test_all_structural_consumers_agree(self):
        from app.analyzers.import_analyzer import analyze_imports
        from app.analyzers.evidence_ir import build_evidence_ir
        from app.analyzers.repository_code_index import build_repository_code_index_from_contents
        from app.analyzers.repository_anchors import _python_anchors
        files = self.fixture('libs/component/')
        files['libs/component/widget/__init__.py'] = 'from widget.api.state import Engine\n'
        items = [{'path': p, 'content': c} for p,c in files.items()]
        model = build_python_package_model(set(files), items)
        source = 'libs/component/widget/__init__.py'
        target = 'libs/component/widget/api/state.py'
        imports = analyze_imports(items, known_paths=set(files))
        self.assertTrue(any(r['source'] == source and r['target'] == target and r['type'] == 'internal_import' for r in imports))
        ir = build_evidence_ir(items, known_paths=set(files))
        self.assertTrue(any(r.source_file == source and r.target_file == target for r in ir.relationships))
        index = build_repository_code_index_from_contents(items, known_paths=set(files), lazy_relationships=True)
        self.assertTrue(any(r['source_file'] == source and r['target_file'] == target for r in index['relationships']))
        self.assertTrue(any(a[0] == 'public_library_api' for a in _python_anchors(source, files[source], model)))

    def test_namespace_from_import_resolves_child_consistently(self):
        from app.analyzers.import_analyzer import analyze_imports
        from app.analyzers.parser_code_intelligence import parse_source
        from app.analyzers.evidence_ir import build_evidence_ir
        files = {'libs/core/pyproject.toml': '[project]\nname="widget"\n',
                 'libs/core/widget/use.py': 'from widget.namespace import child\n',
                 'libs/core/widget/namespace/child.py': 'class Value: pass\n'}
        items = [{'path': p, 'content': c} for p,c in files.items()]
        model = build_python_package_model(set(files), items)
        source, target = 'libs/core/widget/use.py', 'libs/core/widget/namespace/child.py'
        imports = analyze_imports(items, known_paths=set(files))
        self.assertTrue(any(r['source'] == source and r['target'] == target for r in imports))
        parsed = parse_source(path=source, content=files[source], known_paths=set(files), package_model=model)
        self.assertTrue(any(r.target_file == target for r in parsed.module_relationships))
        ir = build_evidence_ir(items, known_paths=set(files))
        self.assertTrue(any(r.target_file == target for r in ir.relationships))

    def test_frontier_records_unresolved_read_exports(self):
        from app.analyzers.python_acquisition import python_evidence_frontier
        files = {'pyproject.toml': '[project]\nname="widget"\n', 'widget/__init__.py': 'from .other import Engine\n',
                 'widget/other/__init__.py': 'from .. import Engine\n'}
        items = [{'path': p, 'content': c} for p,c in files.items()]
        model = build_python_package_model(set(files), items)
        frontier = python_evidence_frontier(model, items, {'.'})
        self.assertTrue(frontier['export_gaps'])
        self.assertEqual(frontier['export_gaps'][0]['status'], 'cycle')

    def test_dynamic_wildcard_and_ambiguous_exports_cannot_report_closure(self):
        from app.analyzers.python_acquisition import python_evidence_frontier
        for source in ['from .impl import *\n', 'from .impl import Engine\n__all__ = make_exports()\n']:
            files = {'pyproject.toml': '[project]\nname="widget"\n', 'widget/__init__.py': source,
                     'widget/impl.py': 'class Engine: pass\n'}
            items = [{'path': p, 'content': c} for p,c in files.items() if p != 'widget/impl.py']
            model = build_python_package_model(set(files), items)
            frontier = python_evidence_frontier(model, items, {'.'})
            self.assertTrue(frontier['export_gaps'])
            self.assertIn('widget/impl.py', [r['path'] for r in frontier['requests']])
        files = {'pyproject.toml': '[project]\nname="consumer"\n', 'consumer/__init__.py': 'from common.api import Engine\n',
                 'libs/a/pyproject.toml': '', 'libs/a/common/api.py': '',
                 'libs/b/pyproject.toml': '', 'libs/b/common/api.py': ''}
        items = [{'path': p, 'content': c} for p,c in files.items()]
        frontier = python_evidence_frontier(build_python_package_model(set(files), items), items, {'.'})
        self.assertEqual(frontier['export_gaps'][0]['status'], 'ambiguous')

    def test_structural_retention_cap_even_for_newline_heavy_source(self):
        from app.analyzers.python_acquisition import structural_python_source, MAX_STRUCTURAL_RETAINED_BYTES
        source = '\n' * 100000 + 'class Engine: pass\n'
        result = structural_python_source('widget/engine.py', source, build_python_package_model({'widget/engine.py'}))
        self.assertLessEqual(len(result['content'].encode()) + sum(len(s['content'].encode()) for s in result['source_slices']), MAX_STRUCTURAL_RETAINED_BYTES)

    def test_index_does_not_mark_partial_source_as_fully_indexed(self):
        from app.analyzers.repository_code_index import build_repository_code_index_from_contents
        result = build_repository_code_index_from_contents([
            {'path': 'widget/engine.py', 'content': 'import os\n', 'structural_only': True, 'source_complete': False}
        ], known_paths={'widget/engine.py'})
        record = next(f for f in result['files'] if f['path'] == 'widget/engine.py')
        self.assertFalse(record['indexed'])
        self.assertEqual(record['status'], 'partial_source')

    def test_description_does_not_turn_library_into_api_or_tooling(self):
        from app.analyzers.repository_map import build_repository_map
        for description in ['Public API for application developers', 'Library tools for manipulating graphs']:
            files = self.fixture('libs/component/')
            files['libs/component/pyproject.toml'] += f'description="{description}"\n'
            items = [{'path': p, 'content': c} for p,c in files.items()]
            model = build_repository_map('acme/widget-dist', set(files), orientation_items=items)
            package = next(p for p in model.packages if p.root == 'libs/component')
            self.assertEqual(package.kind, 'public library')
            self.assertNotEqual(package.surface_class, 'auxiliary_tooling')

    def test_python_console_script_precedes_description(self):
        from app.analyzers.repository_map import build_repository_map
        files = self.fixture('libs/component/')
        files['libs/component/pyproject.toml'] += 'description="Client tools for an API"\n[project.scripts]\nwidget="widget.api.state:main"\n'
        model = build_repository_map('acme/widget-dist', set(files), orientation_items=[{'path': p, 'content': c} for p,c in files.items()])
        self.assertEqual(next(p for p in model.packages if p.root == 'libs/component').kind, 'CLI')


class PythonAcquisitionTests(unittest.IsolatedAsyncioTestCase):
    async def test_export_closure_and_bounded_large_implementation(self):
        from app.analyzers import file_reader
        files = {
            'README.md': '# Widget\nA reusable Python library for stateful computation.',
            'libs/core/pyproject.toml': '[project]\nname="widget"\ndescription="Public API tools"\ndependencies=["widget-store"]\n',
            'libs/core/widget/graph/__init__.py': 'from .state import Engine\n',
            'libs/core/widget/graph/state.py': 'from widget.runtime import Runtime\nfrom shared.store.base import Saver\nclass Engine:\n    def compile(self):\n        return Runtime()\n',
            'libs/core/widget/runtime.py': 'class Runtime:\n    def invoke(self):\n        return 42\n' + '# padding\n' * 15000,
            'libs/store/pyproject.toml': '[project]\nname="widget-store"\n',
            'libs/store/shared/store/base.py': 'class Saver: pass\n',
        }
        async def fetch(_owner, _repo, _ref, path, **kwargs):
            content = files[path]
            return {'content': content, 'size': len(content.encode()), 'ok': True}
        with patch.object(file_reader, 'fetch_file_content', side_effect=fetch), patch.object(file_reader, 'fetch_code_index_source_content', side_effect=fetch):
            result = await file_reader.read_important_files('acme', 'widget', 'a' * 40, ['README.md'], candidate_files={p: len(c.encode()) for p,c in files.items()}, enable_evidence_closure=False)
        by_path = {i['path']: i for i in result['files']}
        self.assertIn('libs/core/widget/graph/state.py', by_path)
        self.assertIn('libs/store/shared/store/base.py', by_path)
        self.assertIn('libs/core/widget/runtime.py', by_path, str({'skipped': result['skipped'], 'details': result['selection_details'], 'python': result.get('python_acquisition')}))
        large = by_path['libs/core/widget/runtime.py']
        self.assertTrue(large['structural_only'])
        self.assertFalse(large['source_complete'])
        self.assertIn('Runtime.invoke', [s['name'] for s in large['structural_symbols']])
        self.assertNotIn('return 42', large['content'])
        self.assertLess(result['adaptive_acquisition']['deep_source_bytes'], file_reader.MAX_DEEP_SOURCE_BYTES)
        self.assertEqual(result['python_acquisition']['export_gaps'], [])

    async def test_large_unproven_file_is_not_promoted(self):
        from app.analyzers import file_reader
        import asyncio
        with patch.object(file_reader, 'fetch_code_index_source_content') as special:
            items, skipped, used = await file_reader._fetch_paths_with_byte_budget('a','b','c',['noise.py'], asyncio.Semaphore(1), asyncio.get_running_loop().time()+1, maximum_bytes=1000000, candidate_sizes={'noise.py':200000})
        self.assertEqual(items, [])
        self.assertEqual(skipped[0]['reason'], 'too_large')
        special.assert_not_called()


if __name__ == '__main__':
    unittest.main()

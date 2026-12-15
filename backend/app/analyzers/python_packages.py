"""Manifest/topology-backed Python modules. Structural facts, never execution.

Resolution is shared by acquisition, anchors and both source indexes. Duplicate
modules are resolved only within the importing distribution or left ambiguous.
Namespace portions can span distributions; suffix matching is deliberately absent.
"""
from __future__ import annotations

import ast
import configparser
from dataclasses import dataclass
from functools import lru_cache
import posixpath
import tomllib
from typing import Iterable

_AUXILIARY = frozenset({
    'tests', 'test', '__tests__', 'examples', 'example', 'docs', 'benchmarks',
    'fixtures', 'venv', '.venv', 'node_modules', 'vendor', 'build', 'dist', 'bench', 'integration',
})
_MANIFESTS = {'pyproject.toml', 'setup.cfg', 'setup.py'}


def _norm(path: str) -> str:
    return posixpath.normpath(path.replace('\\', '/')).removeprefix('./')


def _under(path: str, root: str) -> bool:
    return root == '.' or path.startswith(root + '/')


def _source_path(path: str) -> bool:
    return path.endswith('.py') and not any(p in _AUXILIARY or p.startswith('.') or p.endswith(('-example', '-examples')) for p in path.split('/')[:-1])


@dataclass(frozen=True)
class PythonSourceRoot:
    directory: str
    owner: str
    manifest: str | None
    basis: str


@dataclass(frozen=True)
class PythonPackageModel:
    roots: tuple[PythonSourceRoot, ...]
    modules: dict[str, tuple[str, ...]]
    owners: dict[str, str]
    public_modules: tuple[str, ...]
    known_paths: frozenset[str]

    def resolve(self, source: str, module: str, level: int = 0) -> str | None:
        source = _norm(source)
        if level:
            roots = [r for r in self.roots if _under(source, r.directory)]
            root = max(roots, key=lambda r: len(r.directory), default=None)
            if root is None:
                return None
            base = posixpath.dirname(source)
            for _ in range(level - 1):
                base = posixpath.dirname(base)
            # Relative imports must remain inside a package, not its search root.
            if (base in {'', '.', root.directory} and level > 1) or not _under(base + '/_', root.directory):
                return None
            stem = posixpath.join(base, module.replace('.', '/')) if module else base
            matches = [p for p in (stem + '.py', stem + '/__init__.py') if p in self.known_paths]
            return matches[0] if len(matches) == 1 else None
        candidates = self.modules.get(module, ())
        if len(candidates) == 1:
            return candidates[0]
        owner = self.owners.get(source)
        if owner is None:
            matching = [r for r in self.roots if _under(source, r.directory)]
            owner = max(matching, key=lambda r: len(r.directory)).owner if matching else None
        local = [p for p in candidates if self.owners.get(p) == owner] if owner is not None else []
        return local[0] if len(local) == 1 else None

    def exports(self, path: str, content: str) -> list[dict]:
        """Static export candidates, retaining uncertainty for acquisition."""
        try:
            tree = ast.parse(content)
        except (SyntaxError, ValueError):
            return []
        declared = None
        dynamic = False
        for node in tree.body:
            if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == '__all__' for t in node.targets):
                try:
                    value = ast.literal_eval(node.value)
                    if isinstance(value, (list, tuple)) and all(isinstance(x, str) for x in value):
                        declared = set(value)
                    else:
                        dynamic = True
                except (ValueError, TypeError):
                    dynamic = True
        result = []
        for node in tree.body:
            if not isinstance(node, ast.ImportFrom):
                continue
            for alias in node.names:
                name = alias.asname or alias.name
                if name.startswith('_') or (alias.name != '*' and declared is not None and name not in declared):
                    continue
                module = node.module or ''
                target = self.resolve(path, module, node.level)
                submodule = self.resolve(path, '.'.join(filter(None, [module, alias.name])), node.level)
                status = 'resolved' if (submodule or target) else 'unresolved'
                if not (submodule or target) and not node.level:
                    candidates = self.modules.get(module, ()) + self.modules.get('.'.join(filter(None, [module, alias.name])), ())
                    status = 'ambiguous' if candidates else 'external'
                elif alias.name == '*':
                    status = 'wildcard'
                elif dynamic:
                    status = 'dynamic_exports'
                result.append({'source': path, 'export': name, 'target': submodule or target,
                               'symbol': None if submodule else alias.name, 'line': alias.lineno,
                               'status': status})
        return result

    def follow_export(self, path: str, symbol: str, contents: dict[str, str], maximum_depth: int = 8) -> dict:
        seen = set()
        chain = []
        for _ in range(maximum_depth):
            key = (path, symbol)
            if key in seen:
                return {'status': 'cycle', 'path': path, 'symbol': symbol, 'chain': chain}
            seen.add(key)
            chain.append(path)
            if path not in contents:
                return {'status': 'unread', 'path': path, 'symbol': symbol, 'chain': chain}
            try:
                tree = ast.parse(contents[path])
            except (SyntaxError, ValueError):
                return {'status': 'unparseable', 'path': path, 'symbol': symbol, 'chain': chain}
            if any((isinstance(n, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == symbol)
                   or (isinstance(n, ast.Assign) and any(isinstance(t, ast.Name) and t.id == symbol for t in n.targets))
                   or (isinstance(n, ast.AnnAssign) and isinstance(n.target, ast.Name) and n.target.id == symbol)
                   for n in tree.body):
                return {'status': 'resolved', 'path': path, 'symbol': symbol, 'chain': chain}
            edges = [e for e in self.exports(path, contents[path]) if e['export'] == symbol and e['target'] and e['status'] == 'resolved']
            if len(edges) != 1:
                return {'status': 'unresolved', 'path': path, 'symbol': symbol, 'chain': chain}
            if edges[0]['symbol'] is None:
                target = edges[0]['target']
                return {'status': 'resolved' if target in contents else 'unread', 'path': target, 'symbol': None, 'chain': chain + [target]}
            path, symbol = edges[0]['target'], edges[0]['symbol']
        return {'status': 'depth_limit', 'path': path, 'symbol': symbol, 'chain': chain}

    def to_dict(self) -> dict:
        from dataclasses import asdict
        return {'roots': [asdict(r) for r in self.roots], 'public_modules': list(self.public_modules),
                'ambiguous_modules': {m: list(p) for m, p in self.modules.items() if len(p) > 1}}


def build_python_package_model(known_paths: Iterable[str], items: Iterable[dict] = ()) -> PythonPackageModel:
    paths = tuple(sorted({_norm(p) for p in known_paths if p}))
    metadata = tuple(sorted((str(i['path']), str(i.get('content') or '')) for i in items
                            if posixpath.basename(str(i.get('path') or '')) in {'pyproject.toml', 'setup.cfg'}))
    return _build_model(paths, metadata)


@lru_cache(maxsize=16)
def _build_model(paths: tuple[str, ...], metadata: tuple[tuple[str, str], ...]) -> PythonPackageModel:
    known = frozenset(paths)
    manifests = sorted(p for p in paths if posixpath.basename(p) in _MANIFESTS
                       and not any(x in _AUXILIARY or x.endswith(('-example', '-examples')) for x in p.split('/')[:-1]))
    owner_roots = {}
    for manifest in manifests:
        # Sorted pyproject metadata takes precedence over compatibility wrappers.
        owner_roots.setdefault(posixpath.dirname(manifest) or '.', manifest)
    owners = {}
    source = [p for p in paths if _source_path(p)]
    for path in source:
        owners[path] = max((r for r in owner_roots if _under(path, r)), key=len, default='.')
    roots = set()
    contents = dict(metadata)
    for owner in sorted(set(owners.values()) | set(owner_roots)):
        owned = [p for p in source if owners[p] == owner]
        if not owned:
            continue
        manifest = owner_roots.get(owner)
        base = '' if owner == '.' else owner + '/'
        custom = set()
        try:
            data = tomllib.loads(contents.get(manifest, ''))
            tool = data.get('tool', {})
            setuptools = tool.get('setuptools', {})
            custom.update(str(v) for k,v in setuptools.get('package-dir', {}).items() if k == '')
            find = setuptools.get('packages', {})
            if isinstance(find, dict):
                custom.update(find.get('find', {}).get('where', []))
            for item in tool.get('poetry', {}).get('packages', []):
                if isinstance(item, dict):
                    custom.add(str(item.get('from') or '.'))
            for item in tool.get('hatch', {}).get('build', {}).get('targets', {}).get('wheel', {}).get('packages', []):
                custom.add(posixpath.dirname(str(item)) or '.')
        except (ValueError, TypeError, AttributeError):
            pass
        # setup.cfg remains a static metadata source, including when a minimal
        # pyproject only declares the build backend. Never execute setup.py.
        if not custom:
            config_path = base + 'setup.cfg'
            try:
                config = configparser.ConfigParser(interpolation=None)
                config.read_string(contents.get(config_path, ''))
                for declaration in config.get('options', 'package_dir', fallback='').splitlines():
                    package, separator, directory = declaration.partition('=')
                    if separator and not package.strip() and directory.strip():
                        custom.add(directory.strip())
                custom.update(line.strip() for line in config.get(
                    'options.packages.find', 'where', fallback='').splitlines() if line.strip())
            except configparser.Error:
                pass
        directories = {_norm(base + relative) for relative in custom
                       if isinstance(relative, str) and not relative.startswith('/') and '..' not in relative.split('/')}
        if not directories:
            if any(p.startswith(base + 'src/') for p in owned):
                directories.add(_norm(base + 'src'))
            # Infer flat packages from actual immediate source layout. Never use
            # distribution names as Python import names.
            if any('/' not in p[len(base):] or not p[len(base):].startswith('src/') for p in owned):
                directories.add(owner)
        for directory in directories:
            if any(_under(p, directory) for p in owned):
                roots.add(PythonSourceRoot(directory, owner, manifest, 'manifest_metadata' if custom else 'source_topology'))
    # An explicit script binding can prove a nonstandard package search root.
    # Unique qualified suffixes are allowed here ONLY because metadata names the
    # importable module; ordinary imports never use suffix matching.
    for manifest, text in metadata:
        bindings = []
        try:
            if manifest.endswith('setup.cfg'):
                config = configparser.ConfigParser(interpolation=None)
                config.read_string(text)
                bindings = [line.partition('=')[2].strip() for line in config.get('options.entry_points', 'console_scripts', fallback='').splitlines() if '=' in line]
            else:
                data = tomllib.loads(text)
                bindings = list(data.get('project', {}).get('scripts', {}).values()) + list(data.get('tool', {}).get('poetry', {}).get('scripts', {}).values())
        except (ValueError, TypeError, AttributeError, configparser.Error):
            continue
        owner = posixpath.dirname(manifest) or '.'
        for binding in bindings:
            if not isinstance(binding, str):
                continue
            module = binding.partition(':')[0].replace('.', '/')
            matches = [p for p in source if owners[p] == owner and any(('/' + p).endswith('/' + module + suffix) for suffix in ('.py', '/__init__.py'))]
            if len(matches) == 1:
                path = matches[0]
                suffix = module + ('/__init__.py' if path.endswith('/__init__.py') else '.py')
                directory = path[:-len(suffix)].rstrip('/') or '.'
                roots.add(PythonSourceRoot(directory, owner, manifest, 'manifest_script'))
    modules: dict[str, set[str]] = {}
    for path in source:
        for root in roots:
            if owners[path] != root.owner or not _under(path, root.directory):
                continue
            rel = path if root.directory == '.' else path[len(root.directory) + 1:]
            parts = rel.removesuffix('.py').split('/')
            if parts[-1] == '__init__':
                parts.pop()
            if not parts or not all(p.isidentifier() for p in parts):
                continue
            modules.setdefault('.'.join(parts), set()).add(path)
    public = tuple(sorted({p for values in modules.values() for p in values
                           if p.endswith('/__init__.py') and not any(
                               x.startswith('_') for x in p.split('/')[:-1])}))
    return PythonPackageModel(tuple(sorted(roots, key=lambda r: (r.owner, r.directory))),
                              {k: tuple(sorted(v)) for k,v in modules.items()}, owners, public, known)

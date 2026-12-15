"""Bounded structural evidence for library acquisition (no runtime inference)."""
from __future__ import annotations

import ast
from dataclasses import asdict

from app.analyzers.python_packages import PythonPackageModel
from app.analyzers.parser_code_intelligence import parse_source

MAX_STRUCTURAL_SOURCE_BYTES = 512 * 1024
MAX_STRUCTURAL_RETAINED_BYTES = 48 * 1024


def structural_python_source(path: str, content: str, model: PythonPackageModel) -> dict:
    """Inspect bounded complete input; retain declarations and exact import lines.

    The sparse content preserves original line numbers and contains ONLY module
    imports. It cannot license execution of omitted method bodies. Source slices
    are explicitly ranged, and the Code Index must refetch instead of preloading
    this partial body as complete source.
    """
    tree = ast.parse(content)
    parsed = parse_source(path=path, content=content, known_paths=set(model.known_paths), package_model=model)
    lines = content.splitlines(keepends=True)
    sparse = ['\n'] * len(lines) if len(lines) <= MAX_STRUCTURAL_RETAINED_BYTES // 2 else []
    ranges = []
    slices = []
    retained = len(sparse)
    for node in tree.body:
        if not isinstance(node, (ast.Import, ast.ImportFrom)):
            continue
        start, end = node.lineno, node.end_lineno or node.lineno
        value = ''.join(lines[start - 1:end])
        size = len(value.encode('utf-8'))
        if not sparse or retained + size > MAX_STRUCTURAL_RETAINED_BYTES:
            continue
        sparse[start - 1:end] = lines[start - 1:end]
        ranges.append([start, end])
        retained += size
    for symbol in parsed.symbols:
        # A few exact declaration lines, never a synthesized/truncated body.
        end = min(symbol.start_line + 2, symbol.end_line)
        value = ''.join(lines[symbol.start_line - 1:end])
        size = len(value.encode('utf-8'))
        if retained + size > MAX_STRUCTURAL_RETAINED_BYTES:
            break
        slices.append({'start_line': symbol.start_line, 'end_line': end, 'content': value})
        retained += size
    return {
        'path': path, 'size': len(content.encode('utf-8')), 'language_hint': 'python',
        'content': ''.join(sparse), 'content_preview': '', 'structural_only': True,
        'read_mode': 'bounded_structural', 'source_complete': False,
        'inspected_line_range': [1, len(lines)], 'source_ranges': ranges,
        'source_slices': slices, 'structural_symbols': [asdict(s) for s in parsed.symbols],
        'retained_source_bytes': retained,
    }


def python_evidence_frontier(model: PythonPackageModel, items: list[dict], primary_owners: set[str],
                             allowed_owners: set[str] | None = None) -> dict:
    """Find export closure gaps and one-hop implementation imports, not calls."""
    allowed_owners = allowed_owners if allowed_owners is not None else set(model.owners.values())
    by_path = {i['path']: i for i in items}
    contents = {p: str(i.get('content') or '') for p,i in by_path.items()}
    seeds = [p for p in model.public_modules if model.owners.get(p) in primary_owners]
    requests: dict[str, dict] = {}
    gaps = []
    export_targets = set()

    def request(path, source, symbol, priority, reason):
        if not path or model.owners.get(path) not in allowed_owners:
            return
        if path not in by_path:
            record = {'path': path, 'source': source, 'symbol': symbol, 'priority': priority, 'reason': reason}
            if path not in requests or priority < requests[path]['priority']:
                requests[path] = record

    for seed in seeds:
        if seed not in by_path:
            request(seed, None, None, 0, 'public_module')
            gaps.append({'source': seed, 'target': seed, 'status': 'unread_public_module'})
            continue
        for edge in model.exports(seed, contents[seed]):
            if edge['status'] == 'external':
                continue
            if edge['status'] != 'resolved':
                gaps.append({'source': seed, 'export': edge['export'], 'target': edge['target'], 'status': edge['status']})
                request(edge['target'], seed, edge['symbol'], 1, 'public_export_candidate')
                continue
            result = model.follow_export(seed, edge['export'], contents)
            target = result['path']
            export_targets.add(edge['target'])
            export_targets.update(result['chain'][1:])
            # Structural inspection proves declarations without claiming bodies.
            inspected = by_path.get(target, {})
            symbols = {s['name'] for s in inspected.get('structural_symbols', [])}
            complete = result['status'] == 'resolved' or result['symbol'] in symbols
            if result['status'] == 'unread':
                request(target, seed, result['symbol'], 1, 'public_export_implementation')
            if not complete:
                gaps.append({'source': seed, 'export': edge['export'], 'target': target, 'status': result['status']})
    # Once exported implementations are available, their concrete imports prove
    # which package dependencies are worth reading. No generic role padding.
    for source in sorted(export_targets):
        if source not in by_path:
            continue
        try:
            tree = ast.parse(contents[source])
        except (SyntaxError, ValueError):
            continue
        for node in tree.body:
            if not isinstance(node, (ast.Import, ast.ImportFrom)):
                continue
            for alias in node.names:
                if alias.name == '*':
                    continue
                if isinstance(node, ast.ImportFrom):
                    module = node.module or ''
                    target = model.resolve(source, '.'.join(filter(None, [module, alias.name])), node.level) or model.resolve(source, module, node.level)
                else:
                    target = model.resolve(source, alias.name)
                if not target:
                    continue
                # Prefer public APIs and cross-package interfaces over internal
                # helpers; all selected targets still need a resolved import.
                cross_package = model.owners.get(target) != model.owners.get(source)
                private = any(p.startswith('_') and p != '__init__.py' for p in target.split('/'))
                priority = 2 if cross_package else 3 if not private else 4
                request(target, source, alias.name, priority, 'implementation_import')
    return {'requests': sorted(requests.values(), key=lambda r: (r['priority'], r['path'].count('/'), r['path'])),
            'export_gaps': gaps, 'public_modules': seeds, 'implementation_targets': sorted(export_targets)}

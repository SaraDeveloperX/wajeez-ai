"""Versioned, source-bound local program model; never executes repository code.

Edges describe normal syntactic control flow, not feasibility or runtime type
inference. Unsupported constructs are opaque barriers. Calls resolve lexical
definitions only; dispatch, effects, external modules and exceptions during
expression evaluation remain unresolved. No prose or question words constitute
evidence. The model is intentionally independent of retrieval and LLM output.
"""
from __future__ import annotations

import ast
import hashlib
from collections import Counter
from copy import deepcopy

from tree_sitter_language_pack import get_parser

VERSION = '14.0'
# Promotion requires the regression and blind behavior gates. Candidate tests
# enable this in-process; a blocked candidate must not replace deployed behavior.
ENABLED = False
MAX_SOURCE_BYTES = 1_500_000
MAX_NODES = 4096


def _range(start, end, sc=0, ec=0):
    return dict(start_line=start, end_line=end, start_column=sc, end_column=ec)


def _walk(node):
    yield node
    for child in node.named_children:
        yield from _walk(child)


class PythonAdapter:
    language = 'python'

    def __init__(self, source):
        self.source = source
        self.tree = ast.parse(source)

    def text(self, node):
        return ast.get_source_segment(self.source, node) or ''

    def range(self, node):
        return _range(node.lineno, node.end_lineno, node.col_offset, node.end_col_offset)

    def definitions(self):
        found = []
        overload_names = set()
        typing_modules = set()
        for item in self.tree.body:
            if isinstance(item, ast.ImportFrom) and item.module in {'typing', 'typing_extensions'}:
                overload_names.update(a.asname or a.name for a in item.names if a.name == 'overload')
            elif isinstance(item, ast.Import):
                typing_modules.update(a.asname or a.name for a in item.names if a.name in {'typing', 'typing_extensions'})
        def visit(body, owners=()):
            for node in body:
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    overload = any(isinstance(d, ast.Name) and d.id in overload_names or
                                   isinstance(d, ast.Attribute) and d.attr == 'overload' and
                                   isinstance(d.value, ast.Name) and d.value.id in typing_modules
                                   for d in node.decorator_list)
                    if not overload:
                        found.append(('.'.join((*owners, node.name)), node))
                    visit(node.body, (*owners, node.name))
                elif isinstance(node, ast.ClassDef):
                    visit(node.body, (*owners, node.name))
        visit(self.tree.body)
        return found

    def body(self, node):
        return node.body

    def parameters(self, node):
        args = node.args
        return [a.arg for a in [*args.posonlyargs, *args.args, *args.kwonlyargs]] + [
            a.arg for a in (args.vararg, args.kwarg) if a]

    def definition_hazards(self, node):
        return (['decorator_runtime_binding'] if node.decorator_list else []) + (
            ['async_scheduling'] if isinstance(node, ast.AsyncFunctionDef) else [])

    def kind(self, node):
        if isinstance(node, ast.If): return 'condition'
        if isinstance(node, ast.Return): return 'return'
        if isinstance(node, ast.Raise): return 'raise'
        if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign, ast.Delete)):
            targets = getattr(node, 'targets', [getattr(node, 'target', None)])
            return 'mutation' if any(isinstance(t, (ast.Attribute, ast.Subscript)) for t in targets) else 'assignment'
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)): return 'definition'
        if isinstance(node, (ast.Import, ast.ImportFrom)): return 'import'
        if isinstance(node, ast.Pass): return 'pass'
        if isinstance(node, ast.Expr):
            return 'pass' if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str) else 'expression'
        return 'unresolved'

    def branch(self, node):
        return node.test, node.body, node.orelse

    def expression_tree(self, node):
        # Nested bodies have their own graph; never borrow their effects.
        if self.kind(node) == 'definition': return []
        root = node.test if isinstance(node, ast.If) else node
        def visit(n):
            yield n
            if isinstance(n, (ast.Lambda, ast.GeneratorExp)):
                return
            for child in ast.iter_child_nodes(n): yield from visit(child)
        return list(visit(root))

    def calls(self, node):
        return [dict(name=n.func.id if isinstance(n.func, ast.Name) else None,
                     expression=self.text(n), range=self.range(n), resolution='unresolved',
                     arguments=[self.text(a) for a in n.args], keywords=[dict(name=k.arg, expression=self.text(k.value)) for k in n.keywords])
                for n in self.expression_tree(node) if isinstance(n, ast.Call)]

    def references(self, node):
        return sorted({n.id for n in self.expression_tree(node)
                       if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)})

    def writes(self, node):
        return sorted({n.id for n in self.expression_tree(node)
                       if isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del))})

    def hazards(self, node):
        return sorted({type(n).__name__ for n in self.expression_tree(node)
                       if isinstance(n, (ast.BoolOp, ast.IfExp, ast.Lambda, ast.Yield,
                                         ast.YieldFrom, ast.Await, ast.ListComp,
                                         ast.SetComp, ast.DictComp, ast.GeneratorExp,
                                         ast.NamedExpr))})

    def shadowed(self, node):
        args = node.args
        names = {a.arg for a in [*args.posonlyargs, *args.args, *args.kwonlyargs]}
        names.update(a.arg for a in (args.vararg, args.kwarg) if a)
        for child in ast.walk(node):
            if child is not node and isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                names.add(child.name)
            if isinstance(child, ast.Name) and isinstance(child.ctx, (ast.Store, ast.Del)):
                names.add(child.id)
            elif isinstance(child, (ast.Import, ast.ImportFrom)):
                names.update(a.asname or a.name.split('.')[0] for a in child.names)
        return names

    def module_records(self):
        return [dict(kind='import', text=self.text(n), range=self.range(n))
                for n in self.tree.body if isinstance(n, (ast.Import, ast.ImportFrom))]

    def unstable(self):
        names = {n.id for n in ast.walk(self.tree)
                 if isinstance(n, ast.Name) and isinstance(n.ctx, (ast.Store, ast.Del))}
        names.update(n.name for n in ast.walk(self.tree)
                     if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.decorator_list)
        return names


class JavaScriptAdapter:
    def __init__(self, source, language):
        self.source = source.encode('utf-8')
        self.language = language
        self.tree = get_parser(language).parse(self.source).root_node
        if self.tree.has_error:
            raise ValueError('parser_error')

    def text(self, node):
        return self.source[node.start_byte:node.end_byte].decode('utf-8')

    def range(self, node):
        return _range(node.start_point.row + 1, node.end_point.row + 1,
                      node.start_point.column, node.end_point.column)

    def definitions(self):
        found = []
        def visit(node, owners=()):
            name = node.child_by_field_name('name')
            if node.type in {'function_declaration', 'function_expression', 'generator_function_declaration',
                             'method_definition', 'arrow_function'}:
                if name is None and node.parent and node.parent.type == 'variable_declarator':
                    name = node.parent.child_by_field_name('name')
                if name is not None and name.type in {'identifier', 'property_identifier'} and node.child_by_field_name('body'):
                    symbol = self.text(name)
                    found.append(('.'.join((*owners, symbol)), node))
                    owners = (*owners, symbol)
            elif node.type in {'class_declaration', 'class'} and name is not None:
                owners = (*owners, self.text(name))
            for child in node.named_children:
                visit(child, owners)
        visit(self.tree)
        return found

    def body(self, node):
        body = node.child_by_field_name('body')
        return list(body.named_children) if body.type == 'statement_block' else [body]

    def parameters(self, node):
        params = node.child_by_field_name('parameters') or node.child_by_field_name('parameter')
        return sorted({self.text(n) for n in _walk(params) if n.type == 'identifier'}) if params else []

    def definition_hazards(self, node):
        return ['generator_or_async_execution'] if any(c.type in {'async', '*'} for c in node.children) else []

    def kind(self, node):
        if node.parent and node.parent.type == 'arrow_function' and node.type != 'statement_block': return 'return'
        if node.type == 'if_statement': return 'condition'
        if node.type == 'return_statement': return 'return'
        if node.type == 'throw_statement': return 'raise'
        if node.type in {'lexical_declaration', 'variable_declaration'}: return 'assignment'
        if node.type == 'expression_statement':
            expr = node.named_children[0] if node.named_children else node
            if expr.type in {'assignment_expression', 'augmented_assignment_expression', 'update_expression'}:
                target = expr.child_by_field_name('left') or expr.child_by_field_name('argument')
                return 'mutation' if target and target.type in {'member_expression', 'subscript_expression'} else 'assignment'
            return 'expression'
        if node.type in {'function_declaration', 'class_declaration'}: return 'definition'
        if node.type == 'import_statement': return 'import'
        if node.type in {'empty_statement', 'comment'}: return 'pass'
        return 'unresolved'

    def branch(self, node):
        def statements(child):
            if child is None: return []
            if child.type == 'else_clause': return statements(child.named_children[-1])
            return list(child.named_children) if child.type == 'statement_block' else [child]
        return (node.child_by_field_name('condition'),
                statements(node.child_by_field_name('consequence')),
                statements(node.child_by_field_name('alternative')))

    def expression_tree(self, node):
        if self.kind(node) == 'definition': return []
        root = node.child_by_field_name('condition') if node.type == 'if_statement' else node
        def visit(n):
            yield n
            for child in n.named_children:
                if child.type not in {'arrow_function', 'function_expression', 'function_declaration', 'method_definition'}:
                    yield from visit(child)
        return list(visit(root))

    def calls(self, node):
        result = []
        for n in self.expression_tree(node):
            if n.type not in {'call_expression', 'new_expression'}: continue
            target = n.child_by_field_name('function')
            args = n.child_by_field_name('arguments')
            result.append(dict(name=self.text(target) if target and target.type == 'identifier' else None,
                               expression=self.text(n), range=self.range(n), resolution='unresolved',
                               arguments=[self.text(a) for a in args.named_children] if args else []))
        return result

    def references(self, node):
        return sorted({self.text(n) for n in self.expression_tree(node) if n.type == 'identifier'})

    def writes(self, node):
        result = set()
        for n in self.expression_tree(node):
            field = ('name' if n.type == 'variable_declarator' else 'left' if n.type in {
                'assignment_expression', 'augmented_assignment_expression'} else 'argument' if n.type == 'update_expression' else None)
            target = n.child_by_field_name(field) if field else None
            if target:
                result.update(self.text(c) for c in _walk(target) if c.type == 'identifier')
        return sorted(result)

    def hazards(self, node):
        hazards = set()
        for n in self.expression_tree(node):
            if n.type in {'ternary_expression', 'await_expression', 'yield_expression', 'optional_chain'}:
                hazards.add(n.type)
            if n.type == 'binary_expression':
                op = n.child_by_field_name('operator')
                if op and self.text(op) in {'&&', '||', '??'}: hazards.add('short_circuit')
        return sorted(hazards)

    def shadowed(self, node):
        params = node.child_by_field_name('parameters') or node.child_by_field_name('parameter')
        result = {self.text(n) for n in _walk(params) if n.type == 'identifier'} if params else set()
        for n in _walk(node):
            if n != node and n.type in {'function_declaration', 'class_declaration'}:
                name = n.child_by_field_name('name')
                if name: result.add(self.text(name))
            if n.type == 'variable_declarator':
                target = n.child_by_field_name('name')
                if target: result.update(self.text(c) for c in _walk(target) if c.type == 'identifier')
        return result

    def module_records(self):
        return [dict(kind='import' if n.type == 'import_statement' else 'export', text=self.text(n), range=self.range(n))
                for n in self.tree.named_children if n.type in {'import_statement', 'export_statement'}]

    def unstable(self):
        names = set()
        for n in _walk(self.tree):
            if n.type in {'assignment_expression', 'augmented_assignment_expression', 'update_expression'}:
                target = n.child_by_field_name('left') or n.child_by_field_name('argument')
                if target and target.type == 'identifier': names.add(self.text(target))
        return names


def build_program(path: str, source: str) -> dict:
    """Build every named concrete function in one immutable source snapshot."""
    model = dict(version=VERSION, path=path, source_sha256=hashlib.sha256(source.encode()).hexdigest(),
                 functions=[], modules=[], unresolved=[], range_columns='utf8_bytes')
    if len(source.encode()) > MAX_SOURCE_BYTES:
        model['unresolved'] = ['source_budget_exceeded']
        return model
    suffix = path.rsplit('.', 1)[-1].lower()
    try:
        if suffix == 'py': adapter = PythonAdapter(source)
        elif suffix in {'js', 'jsx', 'mjs', 'cjs', 'ts', 'tsx', 'mts', 'cts'}:
            adapter = JavaScriptAdapter(source, 'tsx' if suffix == 'tsx' else 'typescript' if suffix in {'ts', 'mts', 'cts'} else 'javascript')
        else: raise ValueError('unsupported_language')
        definitions = adapter.definitions()
        model['language'] = adapter.language
        model['modules'] = adapter.module_records()
        for symbol, definition in definitions:
            fn = dict(symbol=symbol, range=adapter.range(definition), nodes=[], unresolved=[],
                      shadowed=sorted(adapter.shadowed(definition)), parameters=adapter.parameters(definition), entry=None)
            fn['unresolved'].extend(adapter.definition_hazards(definition))
            model['functions'].append(fn)

            def emit(stmt, kind, frontier, guards, expression=None):
                if len(fn['nodes']) >= MAX_NODES: raise ValueError('node_budget_exceeded')
                node = dict(id=f'{symbol}:{len(fn["nodes"])}', kind=kind,
                            range=adapter.range(expression or stmt), text=adapter.text(expression or stmt),
                            guards=guards, edges=[], references=adapter.references(stmt), writes=adapter.writes(stmt),
                            calls=adapter.calls(stmt), unresolved=adapter.hazards(stmt))
                fn['nodes'].append(node)
                if fn['entry'] is None: fn['entry'] = node['id']
                for parent, label in frontier:
                    parent['edges'].append(dict(target=node['id'], label=label))
                if kind == 'unresolved': node['unresolved'].append('unsupported_control_flow')
                fn['unresolved'].extend(node['unresolved'])
                return node

            def block(statements, frontier, guards):
                active = True
                for stmt in statements:
                    if not active: break
                    kind = adapter.kind(stmt)
                    if kind == 'pass': continue
                    if kind == 'condition':
                        condition, consequent, alternative = adapter.branch(stmt)
                        node = emit(stmt, kind, frontier, guards, condition)
                        yes, yes_active = block(consequent, [(node, 'true')], guards + [dict(condition=node['id'], outcome=True)])
                        no, no_active = block(alternative, [(node, 'false')], guards + [dict(condition=node['id'], outcome=False)])
                        frontier = yes + no
                        active = yes_active or no_active
                        if yes_active and not no_active: guards = guards + [dict(condition=node['id'], outcome=True)]
                        if no_active and not yes_active: guards = guards + [dict(condition=node['id'], outcome=False)]
                    else:
                        node = emit(stmt, kind, frontier, guards)
                        active = kind not in {'return', 'raise'}
                        frontier = [(node, 'next')] if active else []
                return frontier, active

            frontier, falls_through = block(adapter.body(definition), [], [])
            fn['normal_fallthrough'] = falls_through
            if 'unsupported_control_flow' in fn['unresolved']:
                fn['normal_fallthrough'] = None
            fn['fallthrough_from'] = [dict(node=n['id'], label=label) for n, label in frontier]
            _bind_local_references(fn)
        counts = Counter(f['symbol'] for f in model['functions'])
        unstable = adapter.unstable()
        top_level = {f['symbol']: f for f in model['functions'] if '.' not in f['symbol'] and counts[f['symbol']] == 1}
        for fn in model['functions']:
            for node in fn['nodes']:
                for call in node['calls']:
                    name = call['name']
                    if name in top_level and name not in fn['shadowed'] and name not in unstable and not node['unresolved']:
                        call.update(resolution='lexical_definition', target=name, target_path=path)
                    else:
                        fn['unresolved'].append('call_target:' + call['expression'])
    except (SyntaxError, ValueError, RecursionError) as exc:
        model['functions'] = []
        model['unresolved'] = [str(exc)]
    return model


def _bind_local_references(fn: dict) -> None:
    """Reaching definitions over CFG edges; joins preserve all alternatives.

    These are lexical value definitions, not runtime heap/alias analysis.
    Unknown globals remain unknown rather than borrowing similarly named code.
    """
    nodes = {n['id']: n for n in fn['nodes']}
    predecessors = {key: [] for key in nodes}
    for node in nodes.values():
        for edge in node['edges']:
            predecessors[edge['target']].append(node['id'])
    inputs = {key: {} for key in nodes}
    outputs = {key: {} for key in nodes}
    entry = {name: {'unbound'} for node in nodes.values() for name in node['writes']}
    entry.update({name: {f'parameter:{name}'} for name in fn['parameters']})
    # The finite lattice converges; a bounded failure cannot grant evidence.
    for _ in range(len(nodes) + 1):
        changed = False
        for key, node in nodes.items():
            incoming = {name: set(ids) for name, ids in entry.items()} if key == fn['entry'] else {}
            for parent in predecessors[key]:
                for name, ids in outputs[parent].items(): incoming.setdefault(name, set()).update(ids)
            outgoing = {name: set(ids) for name, ids in incoming.items()}
            for name in node['writes']: outgoing[name] = {key}
            if inputs[key] != incoming or outputs[key] != outgoing: changed = True
            inputs[key], outputs[key] = incoming, outgoing
        if not changed: break
    else:
        fn['unresolved'].append('dataflow_budget_exceeded')
    for key, node in nodes.items():
        node['reference_bindings'] = [dict(name=name, definitions=sorted(inputs[key].get(name, set())),
                                           resolution='possibly_unbound' if 'unbound' in inputs[key].get(name, set()) else
                                           'reaching_definitions' if inputs[key].get(name) else 'unresolved')
                                      for name in node['references']]


def slice_program(model: dict, symbol: str, *, max_depth: int = 1, max_functions: int = 4,
                  focus_kinds: frozenset[str] | None = None) -> dict:
    """Conservative control/data slice. Defaults to all local behavior obligations.

    A caller can request typed output criteria, never lexical proof cardinality.
    Expansion follows only lexical call bindings in the same source snapshot.
    """
    result = dict(version=VERSION, path=model['path'], source_sha256=model['source_sha256'],
                  primary=symbol, functions=[], unresolved=list(model['unresolved']))
    candidates = [f for f in model['functions'] if f['symbol'] == symbol]
    if len(candidates) != 1:
        result['unresolved'].append('primary_implementation_not_unique')
        return result
    pending = [(candidates[0], 0)]
    seen = set()
    while pending:
        fn, depth = pending.pop(0)
        if fn['symbol'] in seen: continue
        if len(seen) >= max_functions:
            result['unresolved'].append('function_budget_exceeded')
            break
        seen.add(fn['symbol'])
        copy = deepcopy(fn)
        if focus_kinds:
            needed = {n['id'] for n in copy['nodes'] if n['kind'] in focus_kinds or n['unresolved']}
            changed = True
            while changed:
                before = set(needed)
                needed.update(g['condition'] for n in copy['nodes'] if n['id'] in needed for g in n['guards'])
                needed.update(d for n in copy['nodes'] if n['id'] in needed
                              for ref in n['reference_bindings'] for d in ref['definitions'] if d in {v['id'] for v in copy['nodes']})
                needed.update(n['id'] for n in copy['nodes'] if n['calls'] or n['kind'] == 'mutation')
                changed = before != needed
            copy['nodes'] = [n for n in copy['nodes'] if n['id'] in needed]
        result['functions'].append(copy)
        result['unresolved'].extend(fn['unresolved'])
        for node in copy['nodes']:
            for call in node['calls']:
                if call['resolution'] != 'lexical_definition': continue
                if depth >= max_depth:
                    result['unresolved'].append('call_depth_bound:' + call['target'])
                else:
                    pending.extend((target, depth + 1) for target in model['functions'] if target['symbol'] == call['target'])
    result['unresolved'] = sorted(set(result['unresolved']))
    return result

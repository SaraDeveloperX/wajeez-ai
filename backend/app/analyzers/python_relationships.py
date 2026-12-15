"""Exact Python syntax relationships shared by Code Index and Evidence IR.

This is a catalog extractor, not an execution simulator. Unknown receivers,
conditional assignments, dynamic factories and ambiguous inheritance fail closed.
No source is fetched here. Only already-budgeted complete bodies are inspected.
"""
from __future__ import annotations

import ast
from collections import Counter
from dataclasses import replace
import hashlib

from app.analyzers.evidence_ir_models import make_relationship
from app.analyzers.python_packages import build_python_package_model

TYPED_KINDS = frozenset({'constructs', 'inherits', 'calls', 'context_enters', 'returns', 'configures', 'dispatches',
                         'writes_state', 'output', 'callback_boundary', 'inheritance_boundary', 'exports'})


def source_digest(content):
    return hashlib.sha256(content.encode('utf-8')).hexdigest()


def _name(node):
    if isinstance(node, ast.Subscript):
        return _name(node.value)
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = _name(node.value)
        return base + '.' + node.attr if base else ''
    return ''


class PythonRelationships:
    def __init__(self, items, known_paths):
        self.model = build_python_package_model(known_paths, items)
        self.contents = {i['path']: i['content'] for i in items
                         if i['path'].endswith('.py') and i.get('content') is not None
                         and not i.get('structural_only') and i.get('source_complete') is not False
                         and i['path'] in self.model.owners}
        # Partial reads license exact declarations for export ownership only.
        # They never enter defs or receiver/call resolution with complete bodies.
        declarations = [s for i in items if i.get('structural_only') and i['path'] in self.model.owners
                        for s in i.get('structural_symbols', ())
                        if s.get('file') == i['path'] and s.get('name')]
        counts = Counter((s['file'], s['name']) for s in declarations)
        self.declarations = {(s['file'], s['name']) for s in declarations
                             if counts[s['file'], s['name']] == 1
                             and s.get('kind') in {'class', 'function', 'method', 'async_function', 'async_method'}}
        self.trees, self.defs, self.bindings, self.aliases = {}, {}, {}, {}
        self.parents, self.relationships = {}, []
        self.rebound, self.external_bindings, self.unknown_bases = set(), {}, {}
        self.hashes = {p: source_digest(c) for p,c in self.contents.items()}
        self.lines = {p: c.splitlines() for p,c in self.contents.items()}
        for path, content in self.contents.items():
            try:
                tree = ast.parse(content)
            except (SyntaxError, ValueError, RecursionError):
                continue
            self.trees[path] = tree
            self.bindings[path] = {}
            self.external_bindings[path] = {}
            for node in tree.body:
                if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                    self.rebound.discard((path,node.name))
                    self.defs[path, node.name] = node
                    if isinstance(node, ast.ClassDef):
                        for member in node.body:
                            if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)):
                                self.defs[path, node.name + '.' + member.name] = member
                elif isinstance(node, ast.ImportFrom):
                    for alias in node.names:
                        if alias.name == '*':
                            continue
                        child = self.model.resolve(path, '.'.join(filter(None,[node.module, alias.name])), node.level)
                        target = child or self.model.resolve(path, node.module or '', node.level)
                        if target:
                            self.bindings[path][alias.asname or alias.name] = (target, '' if child else alias.name)
                        else:
                            self.external_bindings[path][alias.asname or alias.name] = '.'.join(filter(None,[node.module,alias.name]))
                elif isinstance(node, ast.Import):
                    for alias in node.names:
                        target = self.model.resolve(path, alias.name)
                        if target:
                            self.bindings[path][alias.asname or alias.name] = (target, '')
                        else:
                            self.external_bindings[path][alias.asname or alias.name.split('.')[0]] = alias.name
                elif isinstance(node, (ast.Assign, ast.AnnAssign)):
                    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                    for target in targets:
                        if isinstance(target, ast.Name):
                            self.aliases[path, target.id] = node.value
                            self.rebound.add((path,target.id))
        for (path,name), node in self.defs.items():
            if isinstance(node, ast.ClassDef):
                bases = [self.resolve(path, _name(b)) for b in node.bases]
                self.parents[path,name] = [b for b in bases if b and isinstance(self.defs.get(b), ast.ClassDef)]
                unknown = []
                for base,resolved in zip(node.bases,bases):
                    spelling = _name(base)
                    head,_,tail = spelling.partition('.')
                    external = '.'.join(filter(None,[self.external_bindings[path].get(head,''),tail]))
                    if not resolved and spelling != 'object' and external not in {'typing.Generic','typing.Protocol','typing_extensions.Protocol','abc.ABC'}:
                        unknown.append(spelling or ast.unparse(base))
                self.unknown_bases[path,name] = unknown

    def resolve(self, path, name, seen=None, *, export_declarations=False):
        if not name:
            return None
        seen = set(seen or ())
        key = (path,name)
        if (path,name.split('.')[0]) in self.rebound:
            return None
        if key in seen or len(seen) >= 12:
            return None
        seen.add(key)
        if key in self.defs:
            return key
        if export_declarations and key in self.declarations:
            return key
        head, _, tail = name.partition('.')
        binding = self.bindings.get(path, {}).get(head)
        if binding:
            target, prefix = binding
            return self.resolve(target, '.'.join(filter(None,[prefix, tail])), seen,
                                export_declarations=export_declarations)
        if tail:
            cls, _, method = name.rpartition('.')
            return self.method((path,cls), method, seen)
        return None

    def method(self, cls, method, seen=None):
        endpoint = cls[0], cls[1] + '.' + method
        if endpoint in self.defs:
            return endpoint
        if self.unknown_bases.get(cls):
            node = self.defs.get(cls)
            first = self.resolve(cls[0],_name(node.bases[0])) if isinstance(node,ast.ClassDef) and node.bases else None
            direct = (first[0],first[1]+'.'+method) if first else None
            if direct in self.defs:
                return direct
            return None
        seen = set(seen or ())
        if cls in seen:
            return None
        seen.add(cls)
        # Multiple concrete bases remain ambiguous unless all agree. We do not
        # guess dynamic MRO/metaclass behavior.
        matches = {m for b in self.parents.get(cls, ()) if (m := self.method(b, method, seen))}
        return next(iter(matches)) if len(matches) == 1 else None

    def field_types(self, cls, name, seen=None):
        seen = set(seen or ())
        if cls in seen:
            return set()
        seen.add(cls)
        node = self.defs.get(cls)
        if not isinstance(node,ast.ClassDef):
            return set()
        for field in node.body:
            if isinstance(field,ast.AnnAssign) and isinstance(field.target,ast.Name) and field.target.id==name:
                return self.types(cls[0],field.annotation)
        return set().union(*(self.field_types(base,name,seen) for base in self.parents.get(cls,())))

    def types(self, path, node, seen=None):
        if node is None:
            return set()
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            try:
                return self.types(path, ast.parse(node.value, mode='eval').body, seen)
            except SyntaxError:
                return set()
        resolved = self.resolve(path, _name(node))
        if resolved and isinstance(self.defs.get(resolved), ast.ClassDef):
            return {resolved}
        key = (path,_name(node))
        seen = set(seen or ())
        if key in seen or len(seen) > 8:
            return set()
        seen.add(key)
        if key in self.aliases:
            return self.types(path, self.aliases[key], seen)
        binding = self.bindings.get(path, {}).get(_name(node))
        if binding:
            return self.types(binding[0], ast.Name(id=binding[1]), seen)
        result = set()
        for child in ast.iter_child_nodes(node):
            result.update(self.types(path, child, seen))
        return result

    def emit(self, path, source, node, kind, target=None, external=None, condition=None, receiver_identity=None):
        if not target and not external:
            return
        line = node.lineno
        rel = make_relationship(source_file=path, source_symbol=source, source_line=line,
            target_file=target[0] if target else None, target_symbol=target[1] if target else None,
            external_target=external, relationship_type=kind, evidence_type='python_verified_' + kind,
            extraction_method='python_ast_typed', evidence_text=self.lines[path][line-1],
            semantic_state='semantically_verified', semantic_contract='python_' + kind,
            receiver_identity=receiver_identity,
            semantic_reason='Exact syntax with qualified endpoint; structural relations do not assert execution.')
        self.relationships.append(replace(rel, source_digest=self.hashes[path],
            provenance=('python_ast:' + self.hashes[path],), conditional=bool(condition), condition=condition))

    def extract(self):
        for (path,name), node in self.defs.items():
            if isinstance(node, ast.ClassDef):
                for position,base_node in enumerate(node.bases):
                    base = self.resolve(path,_name(base_node))
                    if base in self.parents.get((path,name), ()):
                        self.emit(path,name,node,'inherits',base,receiver_identity='base:'+str(position))
                for unknown in self.unknown_bases.get((path,name),()):
                    self.emit(path,name,node,'inheritance_boundary',external='unresolved_base:'+unknown)
                continue
            _FunctionFacts(self, path, name, node).run()
        for path, tree in self.trees.items():
            if path in self.model.public_modules:
                declared = None
                for n in tree.body:
                    if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='__all__' for t in n.targets):
                        try:
                            declared = set(ast.literal_eval(n.value))
                        except (ValueError,TypeError):
                            declared = set()  # Dynamic exports stay unresolved.
                for n in tree.body:
                    if isinstance(n,(ast.ClassDef,ast.FunctionDef,ast.AsyncFunctionDef)) and not n.name.startswith('_') and (declared is None or n.name in declared) and self.resolve(path,n.name):
                        self.emit(path,n.name,n,'exports',(path,n.name))
            exports = self.model.exports(path, self.contents[path]) if path in self.model.public_modules else ()
            export_counts = Counter(edge['export'] for edge in exports)
            for edge in exports:
                if edge['status'] != 'resolved' or not edge['symbol'] or export_counts[edge['export']] != 1:
                    continue
                # Resolve through the public binding too, so rebinding at the
                # facade cannot turn an old import into a current public export.
                resolved = self.resolve(path, edge['export'], export_declarations=True)
                if resolved:
                    self.emit(path,edge['export'],ast.Constant(value=None,lineno=edge['line']), 're_exports',resolved)
        return sorted({r.evidence_id:r for r in self.relationships}.values(), key=lambda r:(r.source_file,r.source_line,r.relationship_type,r.evidence_id))


class _FunctionFacts(ast.NodeVisitor):
    def __init__(self, catalog, path, name, node):
        self.c, self.path, self.name, self.node = catalog,path,name,node
        self.env, self.annotations, self.conditions = {}, {}, []
        self.owner = (path, name.rpartition('.')[0]) if '.' in name else None
        if self.owner:
            self.env['self'] = self.owner
            self.env['cls'] = self.owner
        args = [*node.args.posonlyargs,*node.args.args,*node.args.kwonlyargs]
        for arg in args:
            self.annotations[arg.arg] = catalog.types(path,arg.annotation)
        self.shadowed = {arg.arg for arg in args}

    def run(self):
        for statement in self.node.body:
            self.visit(statement)

    def endpoint(self, node):
        if isinstance(node, ast.Subscript):
            return self.endpoint(node.value)
        name = _name(node)
        if name in self.env:
            return self.env[name]
        head, _, tail = name.partition('.')
        if head in self.env and tail and '.' not in tail:
            return self.c.method(self.env[head],tail)
        if head in self.shadowed:
            return None
        return self.c.resolve(self.path,name)

    def value_type(self, node):
        if isinstance(node, ast.Name):
            return self.env.get(node.id)
        if isinstance(node, ast.Call):
            endpoint = self.endpoint(node.func)
            if isinstance(self.c.defs.get(endpoint), ast.ClassDef):
                return endpoint
            function = self.c.defs.get(endpoint)
            if isinstance(function,(ast.FunctionDef,ast.AsyncFunctionDef)) and isinstance(node.func,ast.Attribute):
                returns = [n for n in ast.walk(function) if isinstance(n,ast.Return)]
                if returns and all(isinstance(n.value,ast.Name) and n.value.id == 'self' for n in returns):
                    # Verified fluent identity return preserves the actual
                    # receiver subtype, not merely the declaring base class.
                    return self.value_type(node.func.value)
        return None

    def emit(self,node,kind,target=None,external=None,extra=None):
        condition = '; '.join(self.conditions + ([extra] if extra else [])) or None
        self.c.emit(self.path,self.name,node,kind,target,external,condition)

    def receiver_types(self,node):
        if isinstance(node,ast.Subscript):
            return self.receiver_types(node.value)
        if isinstance(node,ast.Name):
            return self.annotations.get(node.id,set())
        if isinstance(node,ast.Attribute) and isinstance(node.value,ast.Name) and node.value.id=='self' and self.owner:
            return self.c.field_types(self.owner,node.attr)
        return set()

    def visit_Call(self,node):
        endpoint = self.endpoint(node.func)
        if endpoint:
            kind = 'constructs' if isinstance(self.c.defs[endpoint], ast.ClassDef) else 'calls'
            self.emit(node,kind,endpoint)
            if kind == 'constructs':
                for keyword in node.keywords:
                    if isinstance(keyword.value, ast.Name):
                        actual = self.env.get(keyword.value.id)
                        targets = {actual} if actual else self.annotations.get(keyword.value.id, ())
                        for target in targets:
                            self.emit(keyword,'configures',target,extra=None if actual else f'when {keyword.arg or keyword.value.id} is supplied')
        elif isinstance(node.func,ast.Attribute) and (types := self.receiver_types(node.func.value)):
            targets = {target for cls in types if (target := self.c.method(cls,node.func.attr))}
            if len(types)==1 and len(targets)==1:
                self.emit(node,'dispatches',next(iter(targets)),extra='receiver implementation is selected at runtime')
            else:
                self.emit(node,'callback_boundary',external='unresolved:' + _name(node.func))
        elif _name(node.func) and not _name(node.func).split('.')[0] in {'str','int','len','list','dict','set','tuple','bool','super','isinstance','getattr','hasattr','type','range','enumerate','zip','print'}:
            # A syntax boundary, explicitly not a resolved call/target.
            self.emit(node,'callback_boundary',external='unresolved:' + _name(node.func))
        self.generic_visit(node)

    def visit_Assign(self,node):
        self.visit(node.value)
        value = self.value_type(node.value)
        for target in node.targets:
            if isinstance(target, ast.Name):
                self.shadowed.add(target.id)
                self.env.pop(target.id,None)
                if value:
                    self.env[target.id] = value
            elif _name(target).startswith('self.'):
                self.emit(node,'writes_state',self.owner)

    def visit_AnnAssign(self,node):
        if isinstance(node.target,ast.Name):
            self.annotations[node.target.id] = self.c.types(self.path,node.annotation)
        if node.value is not None:
            self.visit_Assign(ast.Assign(targets=[node.target],value=node.value,lineno=node.lineno))

    def visit_AugAssign(self,node):
        if _name(node.target).startswith('self.'):
            self.emit(node,'writes_state',self.owner)
        self.visit(node.value)

    def visit_Return(self,node):
        if node.value:
            self.visit(node.value)
            value = self.value_type(node.value)
            if value:
                self.emit(node,'returns',value)
            else:
                self.emit(node,'output',external='return_value')

    def visit_Yield(self,node):
        self.emit(node,'output',external='yield_value')
        self.generic_visit(node)

    visit_YieldFrom = visit_Yield

    def visit_With(self,node):
        saved = dict(self.env)
        for item in node.items:
            self.visit(item.context_expr)
            value = self.value_type(item.context_expr)
            enter = self.c.method(value,'__aenter__' if isinstance(node,ast.AsyncWith) else '__enter__') if value else None
            if enter:
                # Python enters a resolved context manager before its body.
                # This is a direct protocol operation, independent of whether
                # __enter__ returns the manager as the bound value.
                self.emit(item.context_expr,'context_enters',enter)
            function = self.c.defs.get(enter)
            returns = [n for n in ast.walk(function) if isinstance(n,ast.Return)] if function else []
            if not returns or not all(isinstance(n.value,ast.Name) and n.value.id=='self' for n in returns):
                value = None
            if isinstance(item.optional_vars,ast.Name):
                self.shadowed.add(item.optional_vars.id)
                self.env.pop(item.optional_vars.id,None)
                if value:
                    self.env[item.optional_vars.id] = value
        for statement in node.body:
            self.visit(statement)
        self.env = saved

    visit_AsyncWith = visit_With

    def visit_If(self,node):
        self.visit(node.test)
        saved = dict(self.env)
        for body,condition in [(node.body,ast.unparse(node.test)),(node.orelse,'not ('+ast.unparse(node.test)+')')]:
            self.env = dict(saved)
            self.conditions.append(condition[:180])
            for statement in body:
                self.visit(statement)
            self.conditions.pop()
        # Any conditional assignment invalidates its previous definite binding.
        assigned = {n.id for n in ast.walk(node) if isinstance(n,ast.Name) and isinstance(n.ctx,ast.Store)}
        self.env = {k:v for k,v in saved.items() if k not in assigned}
        self.shadowed.update(assigned)

    def visit_For(self,node):
        saved = dict(self.env)
        self.visit(node.iter)
        assigned = {n.id for n in ast.walk(node.target) if isinstance(n,ast.Name)}
        for name in assigned:
            self.env.pop(name,None)
        self.shadowed.update(assigned)
        self.conditions.append('for each item in ' + ast.unparse(node.iter)[:120])
        for statement in node.body:
            self.visit(statement)
        self.conditions.pop()
        for statement in node.orelse:
            self.visit(statement)
        self.invalidate_optional(node,saved)

    visit_AsyncFor = visit_For

    def invalidate_optional(self,node,saved):
        assigned = {n.id for n in ast.walk(node) if isinstance(n,ast.Name) and isinstance(n.ctx,(ast.Store,ast.Del))}
        self.env = {k:v for k,v in saved.items() if k not in assigned}
        self.shadowed.update(assigned)

    def visit_While(self,node):
        saved = dict(self.env)
        self.visit(node.test)
        self.conditions.append('while '+ast.unparse(node.test)[:120])
        for statement in node.body:
            self.visit(statement)
        self.conditions.pop()
        for statement in node.orelse:
            self.visit(statement)
        self.invalidate_optional(node,saved)

    def visit_Try(self,node):
        saved = dict(self.env)
        branches = [(node.body,'try body'),(node.orelse,'try completes without exception'),
                    *[(h.body,'exception handler') for h in node.handlers]]
        for body,condition in branches:
            self.env = dict(saved)
            self.conditions.append(condition)
            for statement in body:
                self.visit(statement)
            self.conditions.pop()
        self.invalidate_optional(node,saved)
        for statement in node.finalbody:
            self.visit(statement)

    visit_TryStar = visit_Try

    def visit_Match(self,node):
        saved = dict(self.env)
        self.visit(node.subject)
        for case in node.cases:
            self.env = dict(saved)
            self.conditions.append('match '+ast.unparse(case.pattern)[:120])
            for statement in case.body:
                self.visit(statement)
            self.conditions.pop()
        self.invalidate_optional(node,saved)

    def visit_FunctionDef(self,node):
        pass  # Nested closures are not immediate execution of their parent.

    visit_AsyncFunctionDef = visit_FunctionDef
    visit_ClassDef = visit_FunctionDef
    visit_Lambda = visit_FunctionDef


def extract_python_relationships(items, known_paths):
    return PythonRelationships(items, known_paths).extract()

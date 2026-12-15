"""Library reduction for the existing semantic architecture model.

Consumes reconciled Evidence IR only. It neither parses sources nor acquires
files. Class ownership and typed implementation closure license components;
caller mediation is an explicit boundary, never a synthetic execution edge.
"""
from collections import defaultdict
from dataclasses import replace

from app.analyzers.evidence_ir_models import stable_record_id
from app.analyzers.semantic_architecture_models import (
    SemanticArchitecture, SemanticComponent, RuntimeUnit, VerifiedInterface,
    PrincipalFlow, FlowStep, FlowTransition, SemanticTransition,
)

STRUCTURAL = {'inherits', 'returns', 'configures', 're_exports', 'exports'}
ACTIVE = {'calls', 'context_enters', 'constructs', 'writes_state', 'output', 'callback_boundary', 'dispatches'}


def complete_package_runtime_units(model,ir):
    """Retain process/product units even without an acquisition anchor label."""
    placeholders = [u for u in model.runtime_units if u.type == 'runtime']
    if len(placeholders) != len(model.runtime_units) or not ir.reconciliation:
        return
    for p in ir.package_units:
        if p.get('auxiliary'):
            continue
        root = p['root']
        owns = lambda path: root == '.' or path.startswith(root+'/')
        entry_files = tuple(p.get('declared_entries',()))
        facts = [r for r in ir.relationships if owns(r.source_file)]
        kind = p['kind']
        if kind=='CLI' and entry_files:
            runtime_type = 'cli'
        elif any(r.relationship_type=='route_registration' for r in facts):
            runtime_type = 'application'
        elif any(r.relationship_type in {'event_registration','event_consumption'} for r in facts) and kind=='worker':
            runtime_type = 'worker'
        elif kind in {'public library','SDK'} and any(r.relationship_type=='re_exports' for r in facts):
            runtime_type = 'sdk' if kind=='SDK' else 'public_library'
        else:
            continue
        proof = {f.file_id for f in ir.files if f.path in p.get('manifests',())}
        proof.update(s.symbol_id for s in ir.symbols if s.file in entry_files)
        proof.update(r.evidence_id for r in facts if r.relationship_type in {'route_registration','event_registration','event_consumption','re_exports'})
        if not proof:
            continue
        owned = [c for c in model.components if any(owns(f) for f in c.files)]
        model.runtime_units.append(RuntimeUnit(p['node_id'],p['name'],runtime_type,
            'Verified package interface and implementation boundary',entry_files,
            tuple(c.component_id for c in owned),tuple(sorted(proof)),'high',p['surface_class']=='primary_product',root))
        model.components = [replace(c,runtime_unit_ids=tuple(sorted(set(c.runtime_unit_ids)|{p['node_id']}))) if c in owned else c for c in model.components]
    if len(model.runtime_units) > len(placeholders):
        replaced_ids = {u.unit_id for u in placeholders}
        model.runtime_units = [u for u in model.runtime_units if u.unit_id not in replaced_ids]
        model.components = [replace(c, runtime_unit_ids=tuple(u for u in c.runtime_unit_ids
                                                             if u not in replaced_ids)) for c in model.components]


def library_facts(ir):
    symbols = {(s.file,s.name):s for s in ir.symbols}
    module_declarations = defaultdict(set)
    for endpoint in symbols:
        if '.' not in endpoint[1]:
            module_declarations[endpoint[0]].add(endpoint)
    edges = [r for r in ir.relationships if r.semantic_state == 'semantically_verified'
             and (r.extraction_method == 'python_ast_typed' or
                  r.extraction_method == 'python_ast' and r.relationship_type == 'imports'
                  and r.semantic_contract == 'module_import')]
    public = {(r.target_file,r.target_symbol) for r in edges if r.relationship_type in {'re_exports','exports'}}
    reached = set(public)
    for _ in range(12):
        expanded = reached | {(s.file,s.name) for s in symbols.values()
                              if (s.file,s.name.rpartition('.')[0]) in reached}
        expanded.update((r.target_file,r.target_symbol) for r in edges
                        if (r.source_file,r.source_symbol) in expanded and r.target_file and r.target_symbol)
        # Exact imports from a reached implementation can admit declarations,
        # including bounded structural reads. This is ownership, not execution.
        reached_files = {p for p,n in expanded}
        for r in edges:
            if r.relationship_type == 'imports' and r.source_file in reached_files and r.target_file:
                endpoint = r.target_file,r.target_symbol
                if r.target_symbol and endpoint in symbols:
                    expanded.add(endpoint)
                elif not r.target_symbol:
                    expanded.update(module_declarations[r.target_file])
        if expanded == reached:
            break
        reached = expanded
    return symbols,edges,public,reached


def inherited_methods(cls, symbols, edges, seen=None):
    seen = set(seen or ())
    if cls in seen:
        return {}
    seen.add(cls)
    result, ambiguous = {}, set()
    unknown_base = any(r.relationship_type=='inheritance_boundary' and (r.source_file,r.source_symbol)==cls for r in edges)
    for r in edges:
        if unknown_base or r.relationship_type != 'inherits' or (r.source_file,r.source_symbol) != cls:
            continue
        for name,(endpoint,proof) in inherited_methods((r.target_file,r.target_symbol),symbols,edges,seen).items():
            value = (endpoint,(r.evidence_id,)+proof)
            if name in result and result[name][0] != endpoint:
                ambiguous.add(name)
            else:
                result[name] = value
    for name in ambiguous:
        result.pop(name,None)
    if unknown_base:
        first = next((r for r in edges if r.relationship_type=='inherits' and (r.source_file,r.source_symbol)==cls and r.receiver_identity=='base:0'),None)
        if first:
            prefix = first.target_symbol+'.'
            for endpoint,s in symbols.items():
                if endpoint[0]==first.target_file and s.name.startswith(prefix) and s.name.count('.')==first.target_symbol.count('.')+1 and not s.name[len(prefix):].startswith('_'):
                    result[s.name[len(prefix):]] = (endpoint,(first.evidence_id,s.symbol_id))
    prefix = cls[1] + '.'
    for endpoint,s in symbols.items():
        if endpoint[0] == cls[0] and s.name.startswith(prefix) and s.name.count('.') == cls[1].count('.')+1:
            name = s.name[len(prefix):]
            if not name.startswith('_') and s.kind in {'method','function','async_method','async_function'}:
                result[name] = (endpoint,(s.symbol_id,))
    return result


def public_callable(endpoint, symbols, public):
    """An exported function or a public method of an exported class."""
    symbol = symbols.get(endpoint)
    if not symbol or symbol.kind not in {'function', 'async_function', 'method', 'async_method'}:
        return False
    path, name = endpoint
    if any(part.startswith('_') for part in name.split('.')):
        return False
    return endpoint in public or (name.count('.') == 1 and (path, name.split('.')[0]) in public)


def build_library_architecture(ir):
    symbols,edges,public,reached = library_facts(ir)
    packages = [p for p in ir.package_units if not p.get('auxiliary')]
    primary = [p for p in packages if p.get('surface_class') == 'primary_product']
    if not public or not any(p['kind'] in {'public library','SDK'} for p in primary):
        return None

    def package(path):
        return max((p for p in packages if p['root'] == '.' or path.startswith(p['root']+'/')),
                   key=lambda p:len(p['root']),default=None)

    def root_endpoint(endpoint):
        p,n = endpoint
        if not n:
            return endpoint
        owner = p,n.split('.')[0]
        return owner if owner in symbols and symbols[owner].kind == 'class' else endpoint

    # A shared public facade does not make distinct implementations one family.
    # Module ownership groups declarations; exports retain public relevance.
    groups = defaultdict(set)
    for endpoint in reached:
        if endpoint in symbols:
            groups[endpoint[0]].add(endpoint)
    def executable_product(endpoint):
        if endpoint not in symbols or symbols[endpoint].kind != 'class':
            return False
        methods = {value[0] for value in inherited_methods(endpoint, symbols, edges).values()}
        return bool(methods) and any((r.source_file,r.source_symbol) in methods
                                         and r.relationship_type == 'calls' and r.direct for r in edges)

    returns = [r for r in edges if r.relationship_type == 'returns'
               and public_callable((r.source_file,r.source_symbol), symbols, public)
               and (r.target_file,r.target_symbol)!=root_endpoint((r.source_file,r.source_symbol))
               and executable_product((r.target_file,r.target_symbol))]
    builder_roots = {root_endpoint((r.source_file,r.source_symbol)) for r in returns}
    executable_roots = {(r.target_file,r.target_symbol) for r in returns}
    for _ in range(8):
        expanded = executable_roots | {(r.target_file,r.target_symbol) for r in edges if r.relationship_type=='inherits' and (r.source_file,r.source_symbol) in executable_roots}
        if expanded==executable_roots:
            break
        executable_roots=expanded
    components, endpoint_component = [], {}
    for group,members in sorted(groups.items()):
        owned = sorted(members)
        roots = {root_endpoint(e) for e in members}
        eligible = sorted(roots,key=lambda e:(e not in public,
                         -sum(50 if r.relationship_type=='inherits' and (r.target_file,r.target_symbol)==e else 1 if (r.source_file,r.source_symbol) in members and root_endpoint((r.source_file,r.source_symbol))==e else 0 for r in edges),e))
        root = eligible[0]
        evidence = {symbols[e].symbol_id for e in owned}
        evidence.update(r.evidence_id for r in edges if (r.source_file,r.source_symbol) in members
                        or (r.target_file,r.target_symbol) in members)
        unit = package(root[0])
        if unit is None:
            continue
        kind = 'library_executable' if root in executable_roots else 'library_builder' if roots & builder_roots else 'public_library_api' if roots & public else 'library_implementation'
        cid = stable_record_id('C', owner=group,contract='python_implementation_closure')
        declarations = sorted({n for p,n in roots if (p,n) in symbols
                               and symbols[p,n].kind in {'class','function','method','async_function','async_method'}},
                              key=lambda n:(not any((p,n) in public for p,_ in roots), n))[:4]
        if not declarations:
            declarations = sorted({n for p,n in roots if (p,n) in symbols})[:4]
        exposed = sorted({r.source_symbol for r in edges if r.relationship_type in {'exports','re_exports'}
                          and (r.target_file,r.target_symbol) in members and r.source_symbol})[:4]
        actions = sorted({r.relationship_type + ' ' + (r.target_symbol or r.external_target)
                          + (' (conditional)' if r.conditional else '')
                          for r in edges if (r.source_file,r.source_symbol) in members
                          and r.relationship_type in {'constructs','calls','returns','output','writes_state'}
                          and (r.target_symbol or r.external_target)})[:3]
        responsibility = 'Defines ' + ', '.join(declarations) + '.'
        if exposed:
            responsibility += ' Public exports: ' + ', '.join(exposed) + '.'
        if actions:
            responsibility += ' Verified operations: ' + '; '.join(actions) + '.'
        if any(f.path == group and f.read_mode != 'full' for f in ir.files):
            responsibility += ' Bodies are incomplete; execution is not established.'
        components.append(SemanticComponent(cid, root[1], kind,
            responsibility,
            (unit['node_id'],), tuple(sorted({e[0] for e in owned})), tuple(e[1] for e in owned),
            tuple(sorted(evidence)), 'high', 'python_implementation_closure', tuple(sorted(evidence)),
            tuple(p+'::'+n for p,n in owned)))
        for endpoint in owned:
            endpoint_component[endpoint] = cid
    units = []
    for p in sorted(packages,key=lambda p:(p['surface_class'] != 'primary_product',p['root'])):
        owned = [c for c in components if p['node_id'] in c.runtime_unit_ids]
        # Supporting package boundaries are retained when their manifests were
        # acquired, even when their implementation isn't in the selected closure.
        manifest_evidence = [f.file_id for f in ir.files if f.path in p.get('manifests',())]
        evidence = set(manifest_evidence) | {e for c in owned for e in c.evidence_ids}
        if not evidence:
            continue
        units.append(RuntimeUnit(p['node_id'],p['name'], {'public library':'public_library','CLI':'cli','backend/API':'application','SDK':'sdk','worker':'worker'}.get(p['kind'],p['kind']),
            'Public implementation and package boundary',tuple(p.get('declared_entries',())),
            tuple(c.component_id for c in owned),tuple(sorted(evidence)),'high',p['surface_class']=='primary_product',p['root']))
    interfaces = []
    for endpoint in sorted(public):
        if endpoint not in endpoint_component:
            continue
        p = package(endpoint[0])
        proof = tuple(r.evidence_id for r in edges if r.relationship_type in {'re_exports','exports'} and (r.target_file,r.target_symbol)==endpoint)
        interfaces.append(VerifiedInterface(stable_record_id('I',endpoint=endpoint),endpoint[1],'public_library_api',None,None,None,
            endpoint[0],endpoint[1],p['node_id'],endpoint_component[endpoint],(),proof,'high'))
    flows = _lifecycle_flows(returns, symbols,edges,public,endpoint_component,package)
    transitions = []
    for r in edges:
        source = endpoint_component.get((r.source_file,r.source_symbol))
        target = endpoint_component.get((r.target_file,r.target_symbol))
        if source and target and source != target:
            transitions.append(SemanticTransition(stable_record_id('T',evidence=r.evidence_id),source,target,r.relationship_type,(r.evidence_id,),int(r.relationship_type in ACTIVE),'high'))
    return SemanticArchitecture(profile='python_library',runtime_units=units,components=components,
        interfaces=interfaces,principal_flows=flows,semantic_transitions=transitions,
        raw_relationship_count=len(ir.relationships),architecturally_relevant_relationship_count=len(edges))


def _lifecycle_flows(returns,symbols,edges,public,ownership,package):
    outgoing = defaultdict(list)
    for r in edges:
        outgoing[r.source_file,r.source_symbol].append(r)

    def execution_paths(entry):
        """Shortest verified call paths to effects/protocol boundaries/output."""
        queue,seen,paths = [(entry,[])],set(),[]
        while queue:
            endpoint,chain = queue.pop(0)
            if endpoint in seen or len(chain)>5:
                continue
            seen.add(endpoint)
            for r in outgoing[endpoint]:
                if r.relationship_type in {'dispatches','writes_state','output','callback_boundary'}:
                    paths.append(chain+[r])
                if r.relationship_type in {'calls','context_enters'}:
                    queue.append(((r.target_file,r.target_symbol),chain+[r]))
        priority = {'dispatches':0,'writes_state':1,'output':2,'callback_boundary':3}
        return sorted(paths,key=lambda p:(priority[p[-1].relationship_type],len(p),p[-1].source_file,p[-1].source_line))
    candidates = []
    for returned in returns:
        builder = returned.source_file,returned.source_symbol
        product = returned.target_file,returned.target_symbol
        p = package(builder[0])
        if not p or p['surface_class'] != 'primary_product' or not public_callable(builder, symbols, public):
            continue
        constructs = [r for r in outgoing[builder] if r.relationship_type=='constructs' and (r.target_file,r.target_symbol)==product]
        if not constructs:
            continue
        methods = inherited_methods(product,symbols,edges)
        for name,(entry,proof) in methods.items():
            public_methods = {value[0] for value in methods.values()}
            incoming = [r for r in edges if r.relationship_type == 'calls' and r.direct
                        and (r.target_file, r.target_symbol) == entry
                        and (r.source_file, r.source_symbol) != entry
                        and ((r.source_file, r.source_symbol) in public_methods
                             or public_callable((r.source_file, r.source_symbol), symbols, public))
                        and package(r.source_file) == p]
            if not incoming:
                continue
            selected, queue, seen = [], [(entry,0)], set()
            while queue and len(selected)<48:
                endpoint,depth = queue.pop(0)
                if endpoint in seen or depth>5:
                    continue
                seen.add(endpoint)
                related = sorted(outgoing[endpoint], key=lambda r:(r.relationship_type not in {'calls','constructs','dispatches'},r.source_line,r.evidence_id))
                # Round-robin expansion retains depth across the execution
                # machinery instead of letting one wide setup method monopolize
                # the principal-flow evidence budget.
                if len(related)>12 and depth>0:
                    related = related[:12]
                for r in related:
                    if r.relationship_type not in ACTIVE | {'configures'}:
                        continue
                    if r.relationship_type=='callback_boundary' and '.' not in (r.external_target or ''):
                        continue
                    selected.append(r)
                    if r.relationship_type in {'calls','context_enters'}:
                        queue.append(((r.target_file,r.target_symbol),depth+1))
                    if len(selected)>=48:
                        break
            required,ids = [],set()
            terminals = set()
            for path in execution_paths(entry):
                terminal = path[-1]
                key = (terminal.relationship_type,terminal.target_file,terminal.target_symbol,terminal.external_target)
                if key in terminals:
                    continue
                new = [r for r in path if r.evidence_id not in ids]
                if len(required)+len(new)>32:
                    continue
                required.extend(new)
                ids.update(r.evidence_id for r in new)
                terminals.add(key)
            # Add only branches whose calling source is connected to the entry.
            connected = {entry} | {(r.target_file,r.target_symbol) for r in required if r.relationship_type in {'calls','context_enters'}}
            for r in selected:
                if len(required)>=48:
                    break
                if r.evidence_id in ids or (r.source_file,r.source_symbol) not in connected:
                    continue
                required.append(r); ids.add(r.evidence_id)
                if r.relationship_type in {'calls','context_enters'}:
                    connected.add((r.target_file,r.target_symbol))
            selected = [*incoming, *required]
            calls = [r for r in selected if r.relationship_type == 'calls' and r.direct]
            if not calls:
                continue
            # A wrapper calling another public method gets a modest preference;
            # topology, not the spellings "invoke", "compile" or "run", ranks it.
            wrapper = any(r.relationship_type=='calls' and (r.target_file,r.target_symbol) in {v[0] for v in methods.values()} for r in outgoing[entry])
            # A constructed subtype with its own inherited execution surface
            # gives a stronger builder-to-executable chain than a supporting
            # factory returning an already-public executor. Both endpoints and
            # the inheritance edge must be verified before this can rank it.
            distinct_executable = product != (builder[0],builder[1].partition('.')[0]) and any(
                r.relationship_type == 'inherits' and (r.source_file,r.source_symbol) == product
                for r in edges
            )
            score = (int(distinct_executable), len({(r.target_file,r.target_symbol) for r in calls}) + 6*wrapper)
            candidates.append((score,returned,constructs[0],entry,proof,selected))
    if not candidates:
        return []
    _,returned,constructed,entry,proof,selected = sorted(candidates,key=lambda c:(-c[0][0],-c[0][1],c[1].source_file,c[1].source_symbol,c[3]))[0]
    builder = returned.source_file,returned.source_symbol
    product = returned.target_file,returned.target_symbol
    steps,transitions = {},[]

    def step(endpoint, external=False):
        key = endpoint,external
        if key not in steps:
            sid = stable_record_id('P',endpoint=endpoint,external=external)
            steps[key] = FlowStep(sid,endpoint[1],None if external else endpoint[0],None if external else endpoint[1],ownership.get(endpoint),external)
        return steps[key].step_id

    relations = {r.evidence_id: r for r in edges}
    def edge(source,target,kind,evidence,mode='direct',conditional=False,condition=None):
        fact = relations.get(evidence[0])
        transitions.append(FlowTransition(source,target,kind,tuple(evidence),mode=='direct','high',
            control_flow_context=fact.control_flow_context if fact else 'normal_execution',
            control_flow_reason=fact.control_flow_reason if fact else '',
            mode=mode,conditional=conditional,condition=condition))

    author = builder[0],builder[1].rpartition('.')[0]
    if author in symbols and builder in symbols:
        edge(step(author),step(builder),'owns_method',[symbols[author].symbol_id,symbols[builder].symbol_id],'structural')
    edge(step(builder),step(product),'constructs',[constructed.evidence_id],conditional=constructed.conditional,condition=constructed.condition)
    edge(step(builder),step(product),'returns',[returned.evidence_id],'structural',returned.conditional,returned.condition)
    # A returned object and an available method do not prove who invokes it.
    # Retain the factory facts and the method's actual body calls separately.
    for r in edges:
        if r.relationship_type=='inherits' and r.evidence_id in proof:
            edge(step((r.source_file,r.source_symbol)),step((r.target_file,r.target_symbol)),'inherits',[r.evidence_id],'structural')
    selected = [*selected, *(r for r in outgoing[builder] if r.relationship_type=='configures')]
    for r in selected:
        target = (r.target_file,r.target_symbol) if r.target_file else ('',r.external_target)
        mode = 'structural' if r.relationship_type in STRUCTURAL else 'dynamic_boundary' if r.relationship_type in {'callback_boundary','dispatches'} else 'direct'
        edge(step((r.source_file,r.source_symbol)),step(target,not bool(r.target_file)),r.relationship_type,[r.evidence_id],mode,r.conditional,r.condition)
    missing = ('No caller site connects the returned object to this method; construction and return do not establish invocation.',)
    if any(r.relationship_type=='callback_boundary' for r in selected):
        missing += ('Dynamic dispatch targets remain unresolved; internal branches are not a total execution order.',)
    evidence = tuple(sorted({e for t in transitions for e in t.evidence_ids}))
    return [PrincipalFlow(stable_record_id('L',builder=builder,entry=entry),builder[1]+' / '+entry[1],
        'library_lifecycle',tuple(steps.values()),tuple(transitions),0.75,missing,evidence,'high')]


def validate_library_components(components,ir):
    symbols,edges,public,reached = library_facts(ir)
    errors = []
    for c in components:
        for endpoint in c.owned_endpoints:
            path,_,name = endpoint.partition('::')
            if (path,name) not in reached or (path,name) not in symbols:
                errors.append(c.component_id+':unlicensed_implementation_endpoint:'+endpoint)
            elif symbols[path,name].symbol_id not in c.role_evidence_ids:
                errors.append(c.component_id+':missing_implementation_provenance:'+endpoint)
    return errors


def validate_lifecycle_flow(flow,ir):
    """Validate boundary claims separately from direct typed syntax edges."""
    symbols,edges,public,_ = library_facts(ir)
    relations = {r.evidence_id:r for r in edges}
    steps = {s.step_id:s for s in flow.steps}
    errors = []
    for t in flow.transitions:
        source,target = steps.get(t.source_step_id),steps.get(t.target_step_id)
        if not source or not target or not t.evidence_ids or any(e not in ir.evidence_registry for e in t.evidence_ids):
            errors.append(flow.flow_id+':missing_transition_provenance')
            continue
        se,te = (source.file,source.symbol),(target.file,target.symbol)
        if t.relationship_type == 'owns_method':
            if se not in symbols or te not in symbols or te[0]!=se[0] or not te[1].startswith(se[1]+'.'):
                errors.append(flow.flow_id+':invalid_method_ownership')
            if t.mode!='structural' or t.direct:
                errors.append(flow.flow_id+':ownership_is_not_execution')
        elif t.relationship_type in {'external_handoff','caller_invokes'}:
            errors.append(flow.flow_id+':unproven_public_invocation')
        else:
            for eid in t.evidence_ids:
                r = relations.get(eid)
                if not r or r.relationship_type!=t.relationship_type or se!=(r.source_file,r.source_symbol):
                    errors.append(flow.flow_id+':typed_source_mismatch')
                    continue
                if r.target_file and te!=(r.target_file,r.target_symbol) or r.external_target and (not target.external or target.label!=r.external_target):
                    errors.append(flow.flow_id+':typed_target_mismatch')
                expected = 'structural' if r.relationship_type in STRUCTURAL else 'dynamic_boundary' if r.relationship_type in {'callback_boundary','dispatches'} else 'direct'
                if t.mode!=expected or t.direct!=(expected=='direct') or t.conditional!=r.conditional or t.condition!=r.condition:
                    errors.append(flow.flow_id+':transition_semantics_mismatch')
                if t.control_flow_context != r.control_flow_context or t.control_flow_reason != r.control_flow_reason:
                    errors.append(flow.flow_id+':transition_context_mismatch')
                if t.relationship_type == 'returns' and not public_callable(se, symbols, public):
                    errors.append(flow.flow_id+':non_public_factory')
    if not any(t.relationship_type=='calls' and t.direct for t in flow.transitions):
        errors.append(flow.flow_id+':missing_verified_call')
    return errors

"""One bounded, evidence-preserving presentation of the semantic model.

This module consumes the reconciled IR and Phase 2 architecture. It does not
parse implementation source, resolve imports, or add execution relationships.
"""
from __future__ import annotations

from collections import Counter, defaultdict, deque
from dataclasses import dataclass, field
from pathlib import PurePosixPath
import re
import tomllib

from app.analyzers.evidence_ir_models import stable_record_id


VISIBLE_EXECUTION = {'calls', 'constructs', 'context_enters', 'dispatches', 'writes_state', 'output'}
STRUCTURAL = {'returns', 'inherits', 'configures', 'exports', 're_exports', 'owns_method'}
MANIFESTS = {'pyproject.toml', 'package.json', 'go.mod', 'Cargo.toml'}
LOW_VALUE_PARTS = {'tests', 'test', 'docs', 'examples', 'generated', 'fixtures', '__pycache__'}


def _unique(values, limit=None):
    result = []
    for value in values:
        if value and value not in result:
            result.append(value)
            if limit and len(result) >= limit:
                break
    return result


def _references(ir, ids, limit=5):
    references = []
    for evidence_id in _unique(ids):
        record = ir.evidence_registry.get(evidence_id)
        if not record:
            continue
        path = record.get('source_file') or record.get('file') or record.get('path')
        if not path:
            continue
        ref = {'path':path, 'symbol':record.get('source_symbol') or record.get('name'),
               'line':record.get('source_line') or record.get('start_line'),
               'relationship':record.get('relationship_type'),
               'target':record.get('target_symbol') or record.get('external_target') or record.get('target_file'),
               'direct':bool(record.get('direct', True)), 'confidence':'high'}
        ref.update({key: record[key] for key in ('source_digest', 'provenance', 'conditional',
                    'condition', 'semantic_state', 'transition_mode', 'control_flow_context',
                    'control_flow_reason') if key in record})
        ref['evidence_id'] = evidence_id
        if ref not in references:
            references.append(ref)
        if len(references) >= limit:
            break
    return references


def _owned_api_symbols(ir, component, flow=None):
    owned = {tuple(e.split('::', 1)) for e in component.owned_endpoints}
    public = {(r.target_file, r.target_symbol) for r in ir.relationships
              if r.semantic_state == 'semantically_verified' and r.relationship_type in {'exports', 're_exports'}}
    relevant = {(s.file, s.symbol) for s in flow.steps} if flow else set()
    relevant.update((r.source_file, r.source_symbol) for r in ir.relationships
                    if r.semantic_state == 'semantically_verified' and r.relationship_type in {'calls', 'constructs', 'returns'})
    symbols = [s for s in ir.symbols if (s.file, s.name) in owned]
    symbols.sort(key=lambda s: ((s.file, s.name) not in public,
                               (s.file, s.name) not in relevant,
                               s.name.startswith('_'), s.name.count('.'), s.name))
    return _unique(s.name for s in symbols) or list(component.symbols)


def _library_evidence_map(ir, chosen, flow):
    """Project typed facts without fabricating paths across component boundaries."""
    ownership = {tuple(e.split('::', 1)): c.component_id for c in chosen for e in c.owned_endpoints}
    nodes = [{'id': c.component_id, 'type': c.type, 'label': c.name,
              'responsibility': c.responsibility, 'owned_files': list(c.files),
              'owned_symbols': _owned_api_symbols(ir, c, flow),
              'runtime_unit_id': c.runtime_unit_ids[0] if c.runtime_unit_ids else None,
              'group_ids': [], 'principal_flow_ids': [], 'confidence': c.confidence,
              'evidence': _references(ir, c.role_evidence_ids or c.evidence_ids)} for c in chosen]
    declarations = {(s.file, s.name): s.symbol_id for s in ir.symbols}
    complete_files = {f.path for f in ir.files if f.read_mode == 'full'}
    for node in nodes:
        proof = [declarations[path, name] for name in node['owned_symbols'][:3]
                 for path in node['owned_files'] if path in complete_files and (path, name) in declarations]
        proof.extend(r.evidence_id for r in ir.relationships
                     if r.semantic_state == 'semantically_verified' and r.relationship_type in {'exports', 're_exports'}
                     and r.target_file in node['owned_files'] and r.target_symbol in node['owned_symbols'][:3])
        node['evidence'] = _references(ir, proof) or node['evidence']
    active_ids = {e for t in flow.transitions if t.relationship_type == 'calls' for e in t.evidence_ids} if flow else set()
    returned = {(r.source_file, r.source_symbol, r.target_file, r.target_symbol) for r in ir.relationships
                if r.semantic_state == 'semantically_verified' and r.relationship_type == 'returns'}
    flow_ids = set(flow.evidence_ids) if flow else set()
    groups = {}
    for r in ir.relationships:
        if r.semantic_state != 'semantically_verified':
            continue
        if r.relationship_type not in {'returns', 'inherits', 'constructs', 'configures'} and r.evidence_id not in active_ids:
            continue
        if r.relationship_type == 'constructs' and r.evidence_id not in flow_ids and (
                r.source_file, r.source_symbol, r.target_file, r.target_symbol) not in returned:
            continue
        source = ownership.get((r.source_file, r.source_symbol))
        target = ownership.get((r.target_file, r.target_symbol))
        if not source or not target or source == target:
            continue
        # Component nodes are containers, not substitutes for symbol identity.
        key = (source, target, r.relationship_type, r.conditional, r.condition, r.direct,
               r.source_file, r.source_symbol, r.target_file, r.target_symbol)
        groups.setdefault(key, []).append(r)
    edges = []
    # Keep the existing map budget; never merge different branch predicates.
    for key, facts in sorted(groups.items(), key=lambda item: (
            item[0][2] != 'calls', item[0][0], item[0][1], item[0][2], str(item[0][4])))[:14]:
        source, target, kind, conditional, condition, direct, source_file, source_symbol, target_file, target_symbol = key
        proof = [r.evidence_id for r in facts]
        execution = kind == 'calls'
        edges.append({'id': stable_record_id('VE', facts=proof), 'source': source, 'target': target,
                      'source_file': source_file, 'source_symbol': source_symbol,
                      'target_file': target_file, 'target_symbol': target_symbol,
                      'relationship': kind, 'label': f'{source_symbol} {kind} {target_symbol}' + (' if ' + condition if condition else ' conditionally' if conditional else ''),
                      'direct': direct if kind in {'calls', 'constructs'} else False,
                      'conditional': conditional, 'condition': condition,
                      'mode': 'direct' if execution else 'structural',
                      'principal_flow_ids': [flow.flow_id] if execution else [], 'confidence': 'high',
                      'evidence': _references(ir, proof), 'evidence_ids': proof})
    execution_edges = [e for e in edges if e['principal_flow_ids']]
    graph_flows = [{'id': flow.flow_id, 'name': flow.name,
                    'node_ids': _unique(n for e in execution_edges for n in (e['source'], e['target'])),
                    'edge_ids': [e['id'] for e in execution_edges],
                    'coverage': flow.completeness, 'confidence': flow.confidence}] if execution_edges else []
    return {'nodes': nodes, 'edges': edges, 'groups': [], 'principal_flows': graph_flows}


def _manifest(primary, contents):
    root = primary.package_root.rstrip('/')
    prefix = '' if root == '.' else root + '/'
    candidates = [prefix + basename for basename in ('pyproject.toml','package.json','go.mod','Cargo.toml')]
    return next((path for path in candidates if path in contents), None)


def _declared(manifest, contents):
    if not manifest:
        return '', []
    content = contents[manifest]
    if manifest.endswith('pyproject.toml'):
        try:
            data = tomllib.loads(content)
        except (tomllib.TOMLDecodeError, ValueError):
            return '', []
        project = data.get('project', {})
        return str(project.get('description') or '').strip()[:160], list(project.get('dependencies') or [])
    return '', []


def _primary_unit(architecture, ir=None):
    units = sorted(architecture.runtime_units, key=lambda u:(not u.primary, u.type in {'cli','sdk'},u.package_root,u.name))
    if ir and any(u.type=='cli' for u in units):
        public_libraries=[u for u in units if u.type=='public_library' and any(
            r.relationship_type in {'exports','re_exports'} and
            (u.package_root=='.' or r.target_file and r.target_file.startswith(u.package_root+'/'))
            for r in ir.relationships)]
        if public_libraries:
            return sorted(public_libraries,key=lambda u:(-len(u.owned_component_ids),u.package_root))[0]
    return units[0] if units else None


def _component_selection(ir, architecture, primary, flow):
    components = {item.component_id:item for item in architecture.components}
    if not components:
        return []
    steps = {step.step_id:step for step in flow.steps} if flow else {}
    visits = Counter(step.component_id for step in steps.values() if step.component_id)
    active = Counter()
    conditional = Counter()
    for transition in flow.transitions if flow else ():
        source = steps.get(transition.source_step_id)
        target = steps.get(transition.target_step_id)
        for step in (source,target):
            if step and step.component_id:
                active[step.component_id] += int(transition.relationship_type in VISIBLE_EXECUTION)
        if target and target.component_id and transition.conditional:
            conditional[target.component_id] += int(transition.relationship_type == 'dispatches')
    flow_ids = set(visits)
    ranked = sorted(components.values(), key=lambda c:(
        -(120 if c.component_id in flow_ids else 0)
        -(75 if c.type in {'library_builder','library_executable'} else 0)
        -(40 if primary and primary.unit_id in c.runtime_unit_ids else 0)
        -min(50, active[c.component_id]*4)
        -min(35,conditional[c.component_id]*15)
        -(15 if c.type == 'public_library_api' else 0), c.name, c.component_id))
    chosen = []
    def include(component_id):
        component=components.get(component_id)
        if component and component not in chosen and len(chosen)<7:
            chosen.append(component)
    if not flow and ir and any(c.role_contract == 'python_implementation_closure' for c in ranked):
        ownership = {endpoint:c.component_id for c in ranked for endpoint in c.owned_endpoints}
        file_owners = {p:c.component_id for c in ranked for p in c.files}
        exports, references = defaultdict(set), defaultdict(set)
        dependencies = defaultdict(set)
        for r in ir.relationships:
            if r.semantic_state != 'semantically_verified' or not r.target_file:
                continue
            target = ownership.get(r.target_file + '::' + (r.target_symbol or ''))
            if not target and r.relationship_type == 'imports' and not r.target_symbol:
                target = file_owners.get(r.target_file)
            if not target:
                continue
            if r.relationship_type in {'exports','re_exports'}:
                exports[target].add((r.target_file,r.target_symbol))
            elif r.source_file != r.target_file:
                references[target].add((r.source_file,r.target_symbol))
                source = file_owners.get(r.source_file)
                if source and source != target:
                    dependencies[source].add(target)
        public = sorted((c for c in ranked if exports[c.component_id]
                         and (not primary or primary.unit_id in c.runtime_unit_ids)), key=lambda c:(
            -(10*len(exports[c.component_id]) + min(20,len(references[c.component_id]))), c.name))
        # Retain API owners plus their structural implementation dependencies,
        # within the existing seven-component bound, even without a flow.
        for c in public[:5]:
            include(c.component_id)
        direct_dependencies = set().union(*(dependencies[c.component_id] for c in chosen))
        callable_endpoints = {s.file + '::' + s.name for s in ir.symbols if s.kind in
                              {'class','function','method','async_function','async_method'}}
        supporting = sorted((components[cid] for cid in direct_dependencies if not exports[cid]),
                            key=lambda c:(not bool(set(c.owned_endpoints) & callable_endpoints),
                                          -len(references[c.component_id]), c.name))
        for c in supporting:
            include(c.component_id)
        for c in ranked:
            if not primary or primary.unit_id in c.runtime_unit_ids:
                include(c.component_id)
        return chosen
    if flow:
        for transition in flow.transitions:
            if transition.relationship_type in {'owns_method','returns'}:
                step=steps.get(transition.source_step_id)
                if step: include(step.component_id)
        for transition in flow.transitions:
            if transition.relationship_type=='caller_invokes':
                step=steps.get(transition.target_step_id)
                if step: include(step.component_id)
        external_boundaries=Counter()
        state_boundaries=Counter()
        for transition in flow.transitions:
            target=steps.get(transition.target_step_id)
            if not target or transition.relationship_type!='dispatches' or target.component_id not in components:
                continue
            component=components[target.component_id]
            if primary.unit_id not in component.runtime_unit_ids and transition.conditional:
                external_boundaries[target.component_id]+=1
            elif primary.unit_id in component.runtime_unit_ids:
                state_boundaries[target.component_id]+=1
        for bucket in (external_boundaries,state_boundaries):
            for cid,_ in bucket.most_common(1): include(cid)
        executable=next((c for c in chosen if c.type=='library_executable'),None)
        if executable:
            direct=Counter()
            for transition in flow.transitions:
                source,target=steps.get(transition.source_step_id),steps.get(transition.target_step_id)
                if source and target and source.component_id==executable.component_id and target.component_id!=source.component_id and transition.relationship_type in {'calls','constructs','context_enters'}:
                    direct[target.component_id]+=2 if transition.relationship_type=='calls' else 1
            for cid,_ in direct.most_common(3): include(cid)
    for component in ranked:
        if component.component_id not in flow_ids and chosen and len(chosen) >= 4:
            continue
        include(component.component_id)
        if len(chosen) >= 7:
            break
    return chosen


def _flow_map(ir, architecture, chosen, flow):
    if not flow:
        return {'nodes':[], 'edges':[], 'groups':[], 'principal_flows':[]}, []
    selected = {c.component_id:c for c in chosen}
    steps = {s.step_id:s for s in flow.steps}
    nodes = []
    for c in chosen:
        returned=next((steps.get(t.target_step_id) for t in flow.transitions
                       if t.relationship_type=='returns' and steps.get(t.source_step_id)
                       and steps[t.source_step_id].component_id==c.component_id
                       and steps.get(t.target_step_id)),None)
        compiled_name=returned.label if returned and returned.component_id==c.component_id and returned.label!=c.name else None
        label=c.name+' / '+compiled_name if c.type=='library_builder' and compiled_name else c.name
        responsibility=('Builds and compiles an executable object.' if compiled_name else _component_role(c))
        nodes.append({'id':c.component_id,'type':c.type,'label':label,
            'responsibility':responsibility,'owned_files':list(c.files[:3]),
            'owned_symbols':list(c.symbols[:4]),'runtime_unit_id':c.runtime_unit_ids[0] if c.runtime_unit_ids else None,
            'group_ids':[], 'principal_flow_ids':[flow.flow_id], 'confidence':c.confidence,
            'evidence':_references(ir,c.evidence_ids)})
    caller = next((s for s in flow.steps if s.external and s.label == 'External caller'), None)
    if caller:
        nodes.append({'id':caller.step_id,'type':'external_caller','label':'External caller',
            'responsibility':'The library consumer invokes the returned executable.',
            'owned_files':[],'owned_symbols':[],'runtime_unit_id':None,'group_ids':[],
            'principal_flow_ids':[flow.flow_id],'confidence':'high',
            'evidence':_references(ir, [e for t in flow.transitions if t.relationship_type=='caller_invokes' for e in t.evidence_ids])})
    node_ids = {n['id'] for n in nodes}
    primary=_primary_unit(architecture,ir)
    optional_ids={c.component_id for c in chosen if primary and primary.unit_id not in c.runtime_unit_ids and any(
        t.relationship_type=='dispatches' and t.conditional and steps.get(t.target_step_id)
        and steps[t.target_step_id].component_id==c.component_id for t in flow.transitions)}
    edges = {}
    adjacency = defaultdict(list)
    for t in flow.transitions:
        source,target = steps.get(t.source_step_id),steps.get(t.target_step_id)
        if not source or not target or not t.evidence_ids:
            continue
        source_id = caller.step_id if caller and source.step_id == caller.step_id else source.component_id
        target_id = caller.step_id if caller and target.step_id == caller.step_id else target.component_id
        if t.relationship_type in VISIBLE_EXECUTION and source.component_id and target.component_id and not source.external and not target.external:
            adjacency[source.component_id].append((target.component_id,t))
        if source_id not in node_ids or target_id not in node_ids or source_id==target_id:
            continue
        if t.relationship_type in {'imports','re_exports','exports','owns_method'}:
            continue
        key = (source_id,target_id,t.relationship_type)
        edges.setdefault(key,[]).extend(t.evidence_ids)
    # Compress only verified active paths across omitted implementation units.
    for source_id in selected:
        queue = deque([(source_id,(),False,0)])
        seen = {source_id}
        while queue:
            current,proof,conditional,depth = queue.popleft()
            if depth >= 3:
                continue
            for target_id,t in adjacency[current]:
                if target_id == source_id or target_id in seen:
                    continue
                new_proof = proof + tuple(t.evidence_ids)
                guarded = conditional or (t.conditional and target_id in optional_ids)
                if target_id in selected and depth >= 1:
                    edges.setdefault((source_id,target_id,'verified_path_conditional' if guarded else 'verified_path'),[]).extend(new_proof)
                elif target_id not in selected:
                    queue.append((target_id,new_proof,guarded,depth+1))
                seen.add(target_id)
    def edge_rank(item):
        (source,target,kind),ids = item
        return (0 if kind in {'constructs','returns','external_handoff','caller_invokes','inherits'} else 1,
                0 if kind in VISIBLE_EXECUTION else 1,source,target,kind)
    public_edges = []
    for (source,target,kind),ids in sorted(edges.items(), key=edge_rank)[:14]:
        proof = _unique(ids)
        refs = _references(ir,proof)
        if not refs:
            continue
        conditional = kind.endswith('_conditional') or (target in optional_ids and any(
            t.conditional and set(t.evidence_ids)&set(proof) for t in flow.transitions))
        label = {'constructs':'constructs','returns':'returns','external_handoff':'hands executable to caller',
                 'caller_invokes':'caller invokes','inherits':'inherits behavior from','calls':'calls',
                 'dispatches':'dispatches when configured' if conditional else 'dispatches',
                 'verified_path':'reaches through verified calls',
                 'verified_path_conditional':'reaches when configured'}.get(kind,kind.replace('_',' '))
        if conditional and 'when configured' not in label:
            label += ' when configured'
        if kind=='inherits' and selected.get(source) and selected[source].type=='library_builder':
            label='compiled result inherits behavior from'
        public_edges.append({'id':stable_record_id('VE',source=source,target=target,kind=kind),
            'source':source,'target':target,'relationship':kind,'label':label,
            'principal_flow_ids':[flow.flow_id], 'direct':kind in VISIBLE_EXECUTION and kind not in {'dispatches'},
            'conditional':conditional,'confidence':'high','evidence':refs,'evidence_ids':proof})
    path_edges=defaultdict(list)
    path_kinds={'external_handoff','caller_invokes','calls','dispatches','verified_path','verified_path_conditional'}
    for edge in public_edges:
        if edge['relationship'] in path_kinds:
            path_edges[edge['source']].append(edge['target'])
    roots=[node['id'] for node in nodes if node['type']=='library_builder']
    if not roots:
        roots=[node['id'] for node in nodes if node['id'] not in {e['target'] for e in public_edges}]
    if not roots:
        roots=[nodes[0]['id']] if nodes else []
    best_path=[]
    def visit(path):
        nonlocal best_path
        if len(path)>len(best_path):
            best_path=path
        if len(path)>=7:
            return
        for target in path_edges[path[-1]]:
            if target not in path:
                visit([*path,target])
    for root in roots[:3]:
        visit([root])
    graph = {'nodes':nodes,'edges':public_edges,'groups':[],
             'principal_flows':[{'id':flow.flow_id,'name':flow.name,
                                 'node_ids':best_path,
                                 'edge_ids':[e['id'] for e in public_edges],'coverage':flow.completeness,'confidence':flow.confidence}]}
    return graph, public_edges


def _component_role(component):
    if component.role_contract == 'python_implementation_closure':
        return component.responsibility
    return {'library_builder':'Public construction and compilation API.',
            'library_executable':'Runs the object returned to callers.',
            'public_library_api':'Public data or extension contract.',
            'library_implementation':'Implements the verified execution path.'}.get(component.type,
            component.responsibility.split(':')[0][:110] or 'Verified implementation component.')


def _visible_flow(ir, architecture, chosen, flow, graph):
    if not flow:
        return {'id':'','name':'','steps':[],'transitions':[],'completeness':0.0,'confidence':'low','limitations':[]}
    if flow.type == 'library_lifecycle':
        # Show only proven calls as execution. Factory and inheritance facts stay
        # on the map, never as invented stages leading to an external invocation.
        calls = [t for t in flow.transitions if t.relationship_type == 'calls']
        ids = {s for t in calls for s in (t.source_step_id, t.target_step_id)}
        return {'id': flow.flow_id, 'name': flow.name, 'type': flow.type,
                'steps': [{'id': s.step_id, 'label': s.label, 'file': s.file, 'symbol': s.symbol,
                           'component_id': s.component_id, 'external': s.external,
                           'evidence': _references(ir, [e for t in calls if s.step_id in
                              (t.source_step_id, t.target_step_id) for e in t.evidence_ids])}
                          for s in flow.steps if s.step_id in ids],
                'transitions': [{'source': t.source_step_id, 'target': t.target_step_id,
                                 'relationship': t.relationship_type, 'direct': t.direct,
                                 'conditional': t.conditional, 'condition': t.condition, 'mode': t.mode,
                                 'confidence': t.confidence, 'evidence': _references(ir, t.evidence_ids)} for t in calls],
                'completeness': flow.completeness, 'confidence': flow.confidence,
                'limitations': list(flow.missing_evidence)}
    steps_by_id = {s.step_id:s for s in flow.steps}
    return_edge = next((t for t in flow.transitions if t.relationship_type=='returns'),None)
    caller_edge = next((t for t in flow.transitions if t.relationship_type=='caller_invokes'),None)
    stages=[]
    def add(label, ids, component_id=None, external=False):
        refs=_references(ir,ids)
        if not label or not refs or any(s['label']==label for s in stages):
            return
        stages.append({'id':stable_record_id('VS',flow=flow.flow_id,label=label),'label':label,
                       'file':None,'symbol':None,'component_id':component_id,'external':external,
                       'evidence':refs})
    if return_edge:
        source=steps_by_id[return_edge.source_step_id]
        target=steps_by_id[return_edge.target_step_id]
        owner=source.label.rpartition('.')[0]
        if owner:
            owner_proof=[e for t in flow.transitions if t.relationship_type=='owns_method' for e in t.evidence_ids]
            add(owner,owner_proof or return_edge.evidence_ids,source.component_id)
        add(source.label + ' returns ' + target.label,return_edge.evidence_ids,source.component_id)
    if caller_edge:
        add('External caller',caller_edge.evidence_ids,external=True)
        target=steps_by_id[caller_edge.target_step_id]
        add(target.label,caller_edge.evidence_ids,target.component_id)
    primary=_primary_unit(architecture,ir)
    entry_component=next((s['component_id'] for s in stages if s['label']==(steps_by_id[caller_edge.target_step_id].label if caller_edge else '')),None)
    optional=[]
    dispatch_targets=Counter()
    direct_targets=Counter()
    call_targets=Counter()
    evidence_by_component=defaultdict(list)
    for t in flow.transitions:
        source,target=steps_by_id.get(t.source_step_id),steps_by_id.get(t.target_step_id)
        if target and target.component_id:
            evidence_by_component[target.component_id].extend(t.evidence_ids)
        if t.relationship_type=='dispatches' and target and target.component_id:
            dispatch_targets[target.component_id]+=1
            component=next((c for c in chosen if c.component_id==target.component_id),None)
            if component and primary and primary.unit_id not in component.runtime_unit_ids and t.conditional:
                optional.append(component)
        if t.relationship_type=='calls' and target and target.component_id:
            call_targets[target.component_id]+=1
        if source and target and source.component_id==entry_component and target.component_id and target.component_id!=entry_component and t.relationship_type in {'calls','constructs','context_enters'}:
            direct_targets[target.component_id]+=2 if t.relationship_type=='calls' else 1
    machines=[c for c in chosen if c.component_id in direct_targets and c.component_id not in {s['component_id'] for s in stages}]
    machines.sort(key=lambda c:(-call_targets[c.component_id],-direct_targets[c.component_id],c.name))
    if machines:
        pair=machines[:2]
        add(' / '.join(c.name for c in pair),[e for c in pair for e in evidence_by_component[c.component_id]],pair[0].component_id)
    for component in machines[2:3]:
        add(component.name,evidence_by_component[component.component_id],component.component_id)
    state=next((c for c in chosen if dispatch_targets[c.component_id] and primary and primary.unit_id in c.runtime_unit_ids and c.component_id not in {s['component_id'] for s in stages}),None)
    if state:
        add(state.name+' state updates',evidence_by_component[state.component_id],state.component_id)
    for component in _unique(optional,1):
        add('When configured, '+component.name,evidence_by_component[component.component_id],component.component_id)
    if len(stages)<9 and any(t.relationship_type=='output' for t in flow.transitions):
        add('Output streams or returns',[e for t in flow.transitions if t.relationship_type=='output' for e in t.evidence_ids],external=True)
    stages=stages[:9]
    return {'id':flow.flow_id,'name':flow.name,'type':flow.type,'steps':stages,
            'transitions':[{'source':e['source'],'target':e['target'],'relationship':e['relationship'],
                            'direct':e['direct'],'confidence':'high','evidence':e['evidence']} for e in graph['edges']],
            'completeness':flow.completeness,'confidence':flow.confidence,
            'limitations':['A caller invokes the returned object; construction alone does not run it.'] if caller_edge else []}


def _important_files(ir, architecture, chosen, flow, manifest, primary):
    readable={f.path:f for f in ir.files if f.read_status=='read'}
    steps=[s for s in flow.steps if s.file] if flow else []
    visits=Counter(s.file for s in steps)
    symbol_by_file=defaultdict(list)
    for symbol in ir.symbols:
        symbol_by_file[symbol.file].append(symbol.name)
    rows=[]
    if manifest in readable:
        rows.append((manifest,'Package boundary','Defines the primary package and declared dependencies.',None,50))
    for path in primary.entry_points:
        if path in readable and path != manifest:
            rows.append((path,'Runtime entry','Defines the verified entry interface for this package.',None,90))
    for component in chosen:
        files=[p for p in component.files if p in readable and not set(PurePosixPath(p).parts)&LOW_VALUE_PARTS]
        if not files:
            continue
        path=max(files,key=lambda p:(visits[p],sum(1 for e in component.owned_endpoints if e.startswith(p+'::')),-len(p)))
        if any(row[0]==path for row in rows):
            continue
        role={'library_builder':'Public API and builder','library_executable':'Execution engine',
              'public_library_api':'Public state or extension contract'}.get(component.type,'Execution subsystem')
        why='Defines '+component.name+' in the verified product flow.'
        if not flow:
            role='Public API implementation' if component.type=='public_library_api' else 'Verified implementation declarations'
            why=component.responsibility
        rows.append((path,role,why,component,100+visits[path]))
        if len(rows)>=8:
            break
    rows=rows[:8]
    output=[]
    for path,role,why,component,score in rows:
        ids=[readable[path].file_id]
        ids.extend(component.evidence_ids if component else ())
        output.append({'path':path,'role':role,'why_it_matters':why,
            'important_symbols':symbol_by_file[path][:3],
            'components':[component.name] if component else [],
            'principal_flows':[flow.name] if flow and visits[path] else [],
            'read_status':'read','confidence':'high','evidence':_references(ir,ids),
            'evidence_ids':_unique(ids,12),'score':score})
    return output


def _reading_path(ir, architecture, flow, manifest, important):
    by_path={i['path']:i for i in important}
    chosen=[]
    if manifest in by_path:
        chosen.append(manifest)
    if flow:
        step_by_id={s.step_id:s for s in flow.steps}
        ordered=[]
        for t in flow.transitions:
            if t.relationship_type in {'owns_method','constructs','returns','caller_invokes','calls','context_enters','dispatches'}:
                for sid in (t.source_step_id,t.target_step_id):
                    step=step_by_id.get(sid)
                    if step and step.file and step.file in by_path:
                        ordered.append(step.file)
        chosen.extend(_unique(ordered))
    chosen.extend(i['path'] for i in important)
    chosen=_unique(chosen)
    primary=_primary_unit(architecture,ir)
    components={c.component_id:c for c in architecture.components}
    optional_files={s.file for t in (flow.transitions if flow else ())
                    if t.relationship_type=='dispatches' and t.conditional
                    for s in flow.steps if s.step_id==t.target_step_id and s.file
                    and s.component_id in components and primary
                    and primary.unit_id not in components[s.component_id].runtime_unit_ids}
    if optional_files:
        required=[path for path in chosen if path not in optional_files]
        optional=[path for path in chosen if path in optional_files]
        chosen=required[:5]+optional[:1]
    else:
        chosen=chosen[:6]
    output=[]
    components_by_name={c.name:c for c in architecture.components}
    for index,path in enumerate(chosen):
        item=by_path[path]
        category='overview' if path==manifest else 'supporting' if not flow else 'entry_point' if index==1 else 'core_flow' if index<4 else 'supporting'
        previous=chosen[index-1] if index else None
        component=components_by_name.get(item['components'][0]) if item['components'] else None
        prior_item=by_path[previous] if previous else None
        prior=components_by_name.get(prior_item['components'][0]) if prior_item and prior_item['components'] else None
        if not previous:
            why='Start with the primary package boundary and declared dependencies.' if path==manifest else 'Start with the available public implementation.'
        elif path in optional_files:
            why='Read this after the main execution and state path because this subsystem is used only when configured.'
        elif previous==manifest:
            why='The package boundary identifies the public implementation to inspect next.'
        elif not flow:
            why='Inspect verified declarations and package relationships; an invocation path is not established.'
        elif prior and component and prior.type=='library_builder' and component.type=='library_executable':
            why='The builder returns an executable whose invocation behavior is implemented here.'
        elif component and component.type=='public_library_api':
            why='Read this contract after the execution machinery that uses it.'
        elif component and component.type=='library_implementation':
            why='Follow the principal flow from the public executable into this implementation.'
        else:
            why='Continue through the implementation files on the verified principal flow.'
        name=item['components'][0] if item['components'] else PurePosixPath(path).name
        if path==manifest:
            lesson='Identify the primary package and its declared dependencies.'
        elif not flow:
            lesson='Understand the declared ownership and verified relationships for '+name+'.'
        elif component and component.type=='library_builder':
            lesson='See how '+name+' constructs and returns an executable object.'
        elif component and component.type=='library_executable':
            lesson='Trace invocation through '+name+'.'
        elif path in optional_files:
            lesson='Understand the conditional contract provided by '+name+'.'
        elif component and component.type=='public_library_api':
            lesson='Understand the data or state contract exposed by '+name+'.'
        else:
            lesson='Trace the runtime responsibility of '+name+'.'
        output.append({'order':index+1,'path':path,'why_now':why,
            'what_to_understand':lesson,
            'connects_to_next':[chosen[index+1]] if index+1<len(chosen) else [],
            'category':category,'principal_flows':item['principal_flows'],
            'confidence':'high','evidence':item['evidence']})
    return output


def _technology_roles(ir, architecture, primary, manifest, dependencies, contents, import_relationships=()):
    if not primary:
        return []
    files={f.path:f for f in ir.files if f.read_status=='read'}
    root=primary.package_root
    owns=lambda p:root=='.' or p.startswith(root+'/')
    imports=[r for r in ir.relationships if r.relationship_type=='imports' and owns(r.source_file)]
    rows=[]
    language='Python' if any(owns(f.path) and f.path.endswith('.py') for f in ir.files) else None
    if language:
        paths=[f.path for f in ir.files if owns(f.path) and f.path.endswith('.py') and f.read_status=='read']
        evidence=[files[p].file_id for p in paths[:3]]
        rows.append({'id':stable_record_id('PT',name=language),'technology':language,'category':'languages',
            'repository_role':'Implementation language for the primary '+primary.type.replace('_',' ')+'.',
            'configured_in':[manifest] if manifest else [],'used_in':paths[:3],
            'components':[],'confidence':'high','evidence':_references(ir,evidence)})
        rows[-1]['usage_status']='implementation_confirmed'
    for dependency in dependencies[:12]:
        match=re.match(r'\s*([A-Za-z0-9_.-]+)',str(dependency))
        if not match:
            continue
        name=match.group(1)
        normalized=name.lower().replace('-','_').replace('.','_')
        dependency_unit=next((u for u in architecture.runtime_units if u.name.lower().replace('-','_')==normalized),None)
        matching=[r for r in imports if (r.external_target or '').lower().replace('-','_') in {normalized,normalized.replace('_','.')}
                  or (r.external_target or '').lower().replace('-','_').startswith(normalized+'.')
                  or (r.target_file or '').lower().replace('-','_').startswith(normalized+'/')
                  or dependency_unit and r.target_file and (
                      dependency_unit.package_root=='.' or r.target_file.startswith(dependency_unit.package_root+'/'))]
        inspected_imports=[r for r in import_relationships if r.get('type')=='external_import'
                           and r.get('source') in files and owns(r['source'])
                           and (r.get('raw_import','').lower().replace('-','_')==normalized
                                or r.get('raw_import','').lower().replace('-','_').startswith(normalized+'.'))]
        used=_unique([*(r.source_file for r in matching if r.source_file in files),
                      *(r['source'] for r in inspected_imports)],3)
        evidence=[files[manifest].file_id] if manifest in files else []
        evidence.extend(r.evidence_id for r in matching[:4])
        references=[{'path':r['source'],'symbol':None,'line':None,'relationship':'imports',
                     'target':r.get('raw_import'),'direct':True,'confidence':'high'}
                    for r in inspected_imports[:3]]
        rows.append({'id':stable_record_id('PT',name=name),'technology':name,'category':'backend',
            'repository_role':('Imported by inspected implementation modules.' if used else 'Declared runtime dependency; source usage was not established.'),
            'usage_status':'implementation_confirmed' if used else 'declared_runtime_dependency',
            'configured_in':[manifest] if manifest else [],'used_in':used,'components':[],
            'confidence':'high' if used else 'medium','evidence':_unique([*references,*_references(ir,evidence)])})
        if len(rows)>=7:
            break
    if manifest in files and manifest.endswith('pyproject.toml'):
        try:
            data=tomllib.loads(contents[manifest])
        except (tomllib.TOMLDecodeError, ValueError, KeyError):
            data={}
        groups=data.get('dependency-groups') or {}
        for group_name in ('dev','test','lint','docs'):
            members=groups.get(group_name)
            if not isinstance(members,list):
                continue
            names=_unique(re.match(r'\s*([A-Za-z0-9_.-]+)',str(item)).group(1)
                          for item in members if isinstance(item,str)
                          and re.match(r'\s*([A-Za-z0-9_.-]+)',item))
            for name in names[:2]:
                if any(row['technology'].lower()==name.lower() for row in rows):
                    continue
                rows.append({'id':stable_record_id('PT',name=name,group=group_name),
                    'technology':name,'category':'developer_tools',
                    'repository_role':'Declared in the '+group_name+' dependency group.',
                    'usage_status':'development_tooling','configured_in':[manifest],
                    'used_in':[],'components':[],'confidence':'medium',
                    'evidence':_references(ir,[files[manifest].file_id])})
                if len(rows)>=9: break
            if len(rows)>=9: break
    return rows


def _public_surface_projection(ir, architecture, primary, contents, manifest, declared, dependencies, import_relationships):
    """Compress the existing typed model across peer public construction APIs.

    Return/inheritance proofs describe compatibility, never temporal execution.
    Runtime edges still come from the reconciled relationships and principal flow.
    """
    from app.analyzers.library_lifecycle import library_facts, inherited_methods
    symbols, relationships, public, _ = library_facts(ir)
    flows=architecture.principal_flows
    if not flows:
        return None
    flow=flows[0]
    from app.analyzers.library_lifecycle import validate_lifecycle_flow
    if flow.type == 'library_lifecycle' and validate_lifecycle_flow(flow, ir):
        return None
    steps={s.step_id:s for s in flow.steps}
    invocation=next((t for t in flow.transitions if t.relationship_type=='caller_invokes'),None)
    if not invocation:
        return None
    # Legacy inferred caller boundaries cannot authorize execution grouping.
    caller_step = steps.get(invocation.source_step_id)
    if not caller_step or caller_step.external or not any(
            r.evidence_id in invocation.evidence_ids and r.relationship_type == 'calls' and r.direct
            and (r.source_file, r.source_symbol) == (caller_step.file, caller_step.symbol)
            and (r.target_file, r.target_symbol) ==
                (steps[invocation.target_step_id].file, steps[invocation.target_step_id].symbol)
            for r in relationships):
        return None
    executor_id=steps[invocation.target_step_id].component_id
    components={c.component_id:c for c in architecture.components}
    executor=components.get(executor_id)
    if not executor:
        return None
    ownership={(p,n):c.component_id for c in architecture.components
               for endpoint in c.owned_endpoints for p,_,n in [endpoint.partition('::')]}
    owns=lambda p: primary.package_root=='.' or p.startswith(primary.package_root+'/')
    surfaces={}
    for returned in relationships:
        if returned.relationship_type!='returns' or not owns(returned.source_file):
            continue
        root=(returned.source_file, returned.source_symbol.split('.')[0])
        if root not in public:
            continue
        product=(returned.target_file,returned.target_symbol)
        constructors=[r for r in relationships if r.relationship_type=='constructs'
                      and (r.source_file,r.source_symbol)==(returned.source_file,returned.source_symbol)
                      and (r.target_file,r.target_symbol)==product]
        methods=inherited_methods(product,symbols,relationships)
        matching=[proof for endpoint,proof in methods.values() if ownership.get(endpoint)==executor_id]
        cid=ownership.get(root)
        if not constructors or not matching or cid not in components:
            continue
        c=components[cid]
        names={s.name.rsplit('.',1)[-1] for s in ir.symbols if s.file==root[0]
               and s.name.startswith(root[1]+'.')}
        graph_api={'add_node','add_edge'} <= names
        label='Graph authoring' if graph_api else 'Functional authoring' if returned.source_symbol.endswith('.__call__') else c.name+' authoring'
        proof=[returned.evidence_id,constructors[0].evidence_id,*[e for p in matching for e in p]]
        row=surfaces.setdefault((cid,root[0]),{'component':c,'label':label,'proof':[], 'roots':[], 'path':returned.source_file})
        row['proof'].extend(proof); row['roots'].append(root[1])
    if not surfaces:
        return None
    surfaces=sorted(surfaces.values(),key=lambda s:(s['label']!='Graph authoring',s['path']))[:3]
    groups=[]; alias={}; flow_id=stable_record_id('PF',surfaces=[s['path'] for s in surfaces])
    def group(label,kind,members,proof,description):
        members=_unique(members)
        cs=[components[cid] for cid in members if cid in components]
        ids=_unique([*proof,*[e for c in cs for e in c.evidence_ids]])
        node={'id':stable_record_id('PC',label=label,members=members),'label':label,'type':kind,
              'responsibility':description,'owned_files':_unique(p for c in cs for p in c.files),
              'owned_symbols':_unique(s for c in cs for s in c.symbols),'runtime_unit_id':primary.unit_id,
              'group_ids':[],'principal_flow_ids':[flow_id],'confidence':'high','evidence':_references(ir,ids),
              'evidence_ids':ids}
        groups.append(node)
        for cid in members: alias[cid]=node['id']
        return node
    for surface in surfaces:
        c=surface['component']
        peers=_unique([*surface['roots'],*[n for p,n in sorted(public) if p==surface['path'] and '.' not in n]])[:3]
        surface['node']=group(surface['label'],'library_builder',[c.component_id],surface['proof'],
            ('Compose nodes and edges' if surface['label']=='Graph authoring' else 'Compose callable work' if surface['label']=='Functional authoring' else 'Construct executable objects')+
            ' through '+', '.join(peers)+'.')
        surface['node']['owned_files']=[surface['path']]
        surface['node']['owned_symbols']=[s.name for s in ir.symbols if s.file==surface['path']]
    dispatches=[t for t in flow.transitions if t.relationship_type=='dispatches' and steps.get(t.target_step_id)
                and steps[t.target_step_id].component_id in components]
    runtime_members={s.component_id for s in flow.steps if s.component_id}
    dispatch_records=[r for r in relationships if r.relationship_type=='dispatches'
                      and ownership.get((r.source_file,r.source_symbol)) in runtime_members
                      and ownership.get((r.target_file,r.target_symbol)) in components]
    optional=_unique(steps[t.target_step_id].component_id for t in dispatches if t.conditional
                     and primary.unit_id not in components[steps[t.target_step_id].component_id].runtime_unit_ids)
    state=_unique(steps[t.target_step_id].component_id for t in dispatches
                  if primary.unit_id in components[steps[t.target_step_id].component_id].runtime_unit_ids
                  and steps[t.target_step_id].component_id!=executor_id)
    optional=_unique([*optional,*[ownership[r.target_file,r.target_symbol] for r in dispatch_records
        if r.conditional and primary.unit_id not in components[ownership[r.target_file,r.target_symbol]].runtime_unit_ids]])
    contexts=[]
    context_edges=[]
    for r in relationships:
        target=ownership.get((r.target_file,r.target_symbol))
        if r.relationship_type in {'constructs','configures'} and ownership.get((r.source_file,r.source_symbol))==executor_id and target in components:
            # A runtime-created context value is a data dependency, not an entry API.
            if re.search(r'(?:^|_)(?:context|runtime)(?:$|_)',re.sub(r'(?<!^)(?=[A-Z])','_',r.target_symbol).lower()) and target!=executor_id:
                contexts.append(target); context_edges.append(r)
    excluded=set(alias)|set(optional)|set(state)|set(contexts)
    machinery=_unique([executor_id,*[s.component_id for s in flow.steps if s.component_id in components
        and s.component_id not in excluded and primary.unit_id in components[s.component_id].runtime_unit_ids]])
    engine=group('Execution engine','library_executable',machinery,flow.evidence_ids,
                 executor.name+' coordinates invocation and the internal execution machinery.')
    if state:
        group('State and channels','state_subsystem',state,[e for t in dispatches for e in t.evidence_ids],
              'Read and apply updates through the shared state interfaces.')
    if contexts:
        group('Runtime context','runtime_context',contexts,[r.evidence_id for r in context_edges],
              'Carry context and runtime services through execution.')
    if optional:
        checkpoint=any(s.rsplit('.',1)[-1] in {'get_tuple','put_writes'} for cid in optional for s in components[cid].symbols)
        group('Checkpoint persistence' if checkpoint else 'Persistence','persistence',optional,
              [r.evidence_id for r in dispatch_records if ownership[r.target_file,r.target_symbol] in optional],
              'Load and save execution state when a persistence implementation is configured.')
    streams=any(s.rsplit('.',1)[-1] in {'stream','astream'} for s in executor.symbols)
    caller=group('External caller','external_caller',[],invocation.evidence_ids,
                 'The library consumer invokes the returned executable.')
    edges={}
    def edge(source,target,kind,proof,label,conditional=False,direct=False):
        if source==target or not proof: return
        key=(source,target,kind)
        if key in edges:
            edges[key]['evidence_ids']=_unique([*edges[key]['evidence_ids'],*proof]); return
        edges[key]={'id':stable_record_id('PE',source=source,target=target,kind=kind),
            'source':source,'target':target,'relationship':kind,'label':label,
            'conditional':conditional,'direct':direct,'confidence':'high','principal_flow_ids':[flow_id],
            'evidence':_references(ir,proof),'evidence_ids':_unique(proof)}
    for surface in surfaces:
        edge(surface['node']['id'],engine['id'],'returns',surface['proof'],'returns executable using shared engine')
        edge(surface['node']['id'],caller['id'],'external_handoff',surface['proof'],'returns executable to caller')
    edge(caller['id'],engine['id'],'caller_invokes',invocation.evidence_ids,'invokes / streams' if streams else 'invokes')
    for t in flow.transitions:
        a,b=steps.get(t.source_step_id),steps.get(t.target_step_id)
        if not a or not b or t.relationship_type not in VISIBLE_EXECUTION|{'configures'}: continue
        source,target=alias.get(a.component_id),alias.get(b.component_id)
        if source and target:
            conditional=b.component_id in optional and t.conditional
            label='uses persistence when configured' if conditional else 'uses state / channels' if b.component_id in state else t.relationship_type.replace('_',' ')
            edge(source,target,t.relationship_type,t.evidence_ids,label,conditional,t.direct)
    for r in context_edges:
        edge(engine['id'],alias[ownership[r.target_file,r.target_symbol]],r.relationship_type,[r.evidence_id],'provides runtime context',direct=True)
    for r in dispatch_records:
        source,target=alias.get(ownership.get((r.source_file,r.source_symbol))),alias.get(ownership.get((r.target_file,r.target_symbol)))
        if source and target and ownership[r.target_file,r.target_symbol] in optional:
            edge(source,target,'dispatches',[r.evidence_id],'loads / saves when configured',conditional=True)
    graph={'nodes':groups,'edges':list(edges.values()),'groups':[],
           'principal_flows':[{'id':flow_id,'name':'Public APIs and shared execution','node_ids':[n['id'] for n in groups],
                              'edge_ids':[e['id'] for e in edges.values()],'coverage':flow.completeness,'confidence':'high'}]}
    labels=[' or '.join(s['label'] for s in surfaces)+' creates an executable','External caller invokes / streams' if streams else 'External caller invokes',
            'Shared execution engine coordinates work']
    if state: labels.append('State and channel updates')
    output_proof=[r.evidence_id for r in relationships if r.relationship_type=='output'
                  and ownership.get((r.source_file,r.source_symbol)) in machinery]
    if output_proof: labels.append('Results return or stream to the caller')
    if optional: labels.append('Persistence participates when configured')
    stage_proofs=[_unique(e for s in surfaces for e in s['proof']),list(invocation.evidence_ids),list(flow.evidence_ids)]
    if state: stage_proofs.append([e for t in dispatches if steps[t.target_step_id].component_id in state for e in t.evidence_ids])
    if output_proof: stage_proofs.append(output_proof)
    if optional: stage_proofs.append([r.evidence_id for r in dispatch_records if ownership[r.target_file,r.target_symbol] in optional])
    visible={'id':flow_id,'name':'Public APIs and shared execution','type':'library_lifecycle',
        'steps':[{'id':stable_record_id('PS',label=label),'label':label,'file':None,'symbol':None,
                  'component_id':None,'external':label.startswith('External caller'),
                  'evidence':_references(ir,stage_proofs[i])} for i,label in enumerate(labels)],
        'transitions':list(edges.values()),'completeness':flow.completeness,'confidence':'high','limitations':[]}
    readable={f.path:f for f in ir.files if f.read_status=='read'}
    indexed=defaultdict(list)
    for symbol in ir.symbols:
        indexed[symbol.file].append(symbol.symbol_id)
    file_counts=Counter(s.file for s in flow.steps if s.file)
    rows=[]
    def file_row(path,node,role=None):
        if path not in readable and path not in indexed or any(r['path']==path for r in rows): return
        proof=[readable[path].file_id] if path in readable else indexed[path]
        rows.append({'path':path,'role':role or node['label'],
            'why_it_matters':'Shows how the execution engine advances work.' if role=='Execution machinery' else node['responsibility'],'important_symbols':[],
            'components':[node['label']],'principal_flows':[visible['name']],
            'read_status':'read' if path in readable else 'indexed','confidence':'high','evidence':_references(ir,[*proof,*node['evidence_ids']]),
            'evidence_ids':[*proof[:3],*node['evidence_ids'][:8]],'score':100-len(rows)})
    for surface in surfaces: file_row(surface['path'],surface['node'])
    for node in groups:
        if node['type'] in {'library_builder','external_caller'}: continue
        candidates=[p for p in node['owned_files'] if (p in readable or p in indexed) and not set(PurePosixPath(p).parts)&LOW_VALUE_PARTS]
        persistence_ownership=Counter(r.target_file for r in dispatch_records if r.target_symbol.rsplit('.',1)[-1] in {'get_tuple','put_writes','aget_tuple','aput_writes'})
        candidates.sort(key=lambda p:(p not in executor.files if node is engine else False,-persistence_ownership[p] if node['type']=='persistence' else 0,-file_counts[p],len(p),p))
        if candidates: file_row(candidates[0],node)
    execution_weight=Counter(r.source_file for r in relationships if r.relationship_type in {'dispatches','writes_state','context_enters','callback_boundary'} and ownership.get((r.source_file,r.source_symbol)) in machinery)
    extra=sorted((p for p in engine['owned_files'] if (p in readable or p in indexed) and file_counts[p]),key=lambda p:(-execution_weight[p],-file_counts[p],p))
    for path in extra:
        if len(rows)>=7: break
        if '_internal' in PurePosixPath(path).parts: continue
        file_row(path,engine,'Execution machinery')
    if manifest in readable and len(rows)<8:
        file_row(manifest,{'label':'Package boundary','responsibility':'Defines package dependencies and distribution metadata.','evidence_ids':[]})
    rows=rows[:8]
    # Reading starts at the export boundary, then follows concepts rather than rank.
    orientation=next((r.source_file for r in relationships if r.relationship_type in {'exports','re_exports'}
                      and r.target_file==surfaces[0]['path'] and r.source_file!=r.target_file and r.source_file in readable),manifest)
    reading=[]
    def read(path,lesson,why,category):
        if path not in readable and path not in indexed or len(reading)>=6: return
        reading.append({'order':len(reading)+1,'path':path,'what_to_understand':lesson,'why_now':why,
            'category':category,'connects_to_next':[],'principal_flows':[visible['name']],
            'confidence':'high','evidence':_references(ir,[readable[path].file_id] if path in readable else indexed[path])})
    read(orientation,'Find the first public API export before reading its implementation.' if orientation!=manifest else 'Identify the package and its declared dependencies.',
         'Start with the package surface before following its implementations.','overview')
    for surface_index,surface in enumerate(surfaces):
        read(surface['path'],'Learn how '+', '.join(_unique(surface['roots']))+' composes work and returns an executable.',
             'Follow this public authoring choice into construction; invocation happens later.' if surface_index==0
             else 'Compare this peer authoring choice before following their shared execution path.','entry_point')
    for kind,lesson,why in [('library_executable','Trace caller invocation into the shared execution machinery.','Both authoring choices converge here.' if len(surfaces)>1 else 'Follow the executable returned by the authoring API.'),
        ('state_subsystem','Follow the state update contract used during execution.','After execution control, inspect the data it changes.'),
        ('persistence','Understand the persistence contract and when it is configured.','Read this optional subsystem after the core state path.')]:
        node=next((n for n in groups if n['type']==kind),None)
        item=next((r for r in rows if node and r['components']==[node['label']]),None)
        if item: read(item['path'],lesson,why,'supporting' if kind=='persistence' else 'core_flow')
    for i,row in enumerate(reading[:-1]): row['connects_to_next']=[reading[i+1]['path']]
    graph_api=any(s['label']=='Graph authoring' for s in surfaces)
    purpose=('A Python framework for building stateful graph workflows, with public authoring APIs that share an execution engine.'
             if graph_api and state else 'A Python library for composing executable work through '+
             ' and '.join(s['label'].lower() for s in surfaces)+', backed by a shared execution engine.')
    main_labels=[label for label in labels if label!='Persistence participates when configured']
    brief={'identity':purpose,'behavior':'','declared_purpose':declared,'users_and_triggers':'Python developers consuming its public API.',
           'runtime_model':'Reusable Python library/framework; callers construct an executable, then invoke'+(' or stream it.' if streams else ' it.'),
           'execution_model':' → '.join(main_labels[:5])+(' · Persistence is used when configured.' if optional else ''),
           'confidence':'high','evidence':_references(ir,[e for s in surfaces for e in s['proof']]+list(flow.evidence_ids))}
    questions=[f'How do {" and ".join(_unique(n for s in surfaces for n in s["roots"]))} reach {executor.name} execution?',
               'How are state updates applied during '+executor.name+' execution?' if state else 'What happens when callers invoke '+executor.name+'?',
               'How is persistence configured for '+executor.name+' execution?' if optional else 'How does '+executor.name+' return results to its caller?']
    limitations=[{'subject':'Optional persistence','reason':'Persistence participates only when a compatible implementation is configured.',
                  'related_paths':[],'affected_sections':['project_brief','architecture_graph']}] if optional else []
    result=ProductProjection(brief,groups,visible,rows,reading,graph,
        _technology_roles(ir,architecture,primary,manifest,dependencies,contents,import_relationships),
        [{'id':stable_record_id('PQ',question=q),'question':q,'basis':'Public APIs and execution','confidence':'high',
          'evidence':brief['evidence']} for q in questions],limitations)
    result.errors=[f'missing evidence for {e["id"]}' for e in graph['edges'] if not e['evidence']]
    result.errors.extend('import shown as execution' for edge in graph['edges'] if edge['relationship']=='imports')
    for section,records in (('component',result.components),('flow step',result.flow['steps']),
                            ('important file',result.important_files),('reading step',result.start_here),
                            ('technology',result.tech_stack),('question',result.questions)):
        result.errors.extend(f'missing evidence for {section} {item.get("id") or item.get("path")}'
                             for item in records if not item.get('evidence'))
    if not brief['evidence']:
        result.errors.append('missing evidence for project understanding')
    return result


def _questions(ir, flow, chosen, important, primary):
    names=[c.name for c in chosen]
    if flow and len(names)>=2:
        builder=next((c.name for c in chosen if c.type=='library_builder'),names[0])
        executable=next((c.name for c in chosen if c.type=='library_executable'),names[1])
        boundary=next((c.name for c in chosen if c.type=='public_library_api' and c.name not in {builder,executable}),names[-1])
        texts=[f'How does {builder} produce the executable used by callers?',
               f'What happens when a caller invokes {executable}?',
               f'How does {boundary} participate in that execution path?']
    elif names:
        texts=[f'What does {names[0]} expose to callers?',
               f'Which file implements {names[0]}?',
               f'How does {names[-1]} relate to the primary runtime?']
    else:
        texts=[f'What does {primary.name} expose to callers?',
               f'Which source file defines the {primary.name} entry?',
               f'What behavior follows the verified {primary.name} interface?']
    proofs=[c.evidence_ids or primary.evidence_ids for c in chosen[:3]] or [primary.evidence_ids]
    return [{'id':stable_record_id('PQ',question=q),'question':q,'basis':'Public API and implementation',
             'confidence':'high','evidence':_references(ir,proofs[min(i,len(proofs)-1)])}
            for i,q in enumerate(texts)]


@dataclass
class ProductProjection:
    brief: dict
    components: list[dict]
    flow: dict
    important_files: list[dict]
    start_here: list[dict]
    map: dict
    tech_stack: list[dict]
    questions: list[dict]
    limitations: list[dict]
    errors: list[str] = field(default_factory=list)


def _limited_projection(ir, raw_contents):
    """Render read evidence honestly when no semantic runtime was established."""
    readable=[file for file in ir.files if file.read_status=='read']
    if not readable:
        return None
    by_path={file.path:file for file in readable}
    contents={str(item.get('path') or ''):str(item.get('content') or '') for item in raw_contents}
    manifests=[file.path for file in readable if PurePosixPath(file.path).name in MANIFESTS]
    manifest=manifests[0] if len(manifests)==1 else None
    declared,_=_declared(manifest,contents)
    paths=sorted(by_path,key=lambda path:(
        PurePosixPath(path).suffix not in {'.py','.js','.ts','.tsx'},
        path!=manifest,path))[:4]
    proof=_references(ir,[file.file_id for file in readable[:5]])
    brief={'identity':'The inspected files do not establish this project’s implementation or usage model.',
           'behavior':'','declared_purpose':declared,
           'users_and_triggers':'A caller is not established from the inspected files.',
           'runtime_model':'No public runtime or library lifecycle is established.',
           'execution_model':'Available repository evidence is limited; no invocation path is established.',
           'confidence':'low','evidence':proof}
    important=[{'path':path,'role':'Available source' if PurePosixPath(path).suffix in {'.py','.js','.ts','.tsx'}
                else 'Package boundary' if path==manifest else 'Orientation document',
                'why_it_matters':'This is among the files available for inspection; implementation behavior remains unconfirmed.',
                'important_symbols':[],'components':[],'principal_flows':[],
                'read_status':'read','confidence':'low',
                'evidence':_references(ir,[by_path[path].file_id]),
                'evidence_ids':[by_path[path].file_id],'score':1} for path in paths]
    reading=[{'order':i+1,'path':item['path'],
              'why_now':'Read the available file before drawing conclusions about runtime behavior.',
              'what_to_understand':'Identify what this file actually documents or implements.',
              'connects_to_next':[important[i+1]['path']] if i+1<len(important) else [],
              'category':'overview' if i==0 else 'supporting','principal_flows':[],
              'confidence':'low','evidence':item['evidence']} for i,item in enumerate(important)]
    flow={'id':'','name':'','type':'','steps':[],'transitions':[],'completeness':0.0,
          'confidence':'low','limitations':[]}
    limitation={'subject':'Limited source','reason':'The inspected files do not establish a public call path.',
                'related_paths':paths[:2],'affected_sections':['project_brief','architecture_graph']}
    product=ProductProjection(brief,[],flow,important,reading,
        {'nodes':[],'edges':[],'groups':[],'principal_flows':[]},[],[],[limitation])
    product.errors=[f'missing evidence for {item["path"]}' for item in important if not item['evidence']]
    return product


def build_product_projection(repository, ir, architecture, raw_contents, import_relationships=()):
    """Return a shared visible contract, or None when no semantic ownership exists."""
    primary=_primary_unit(architecture,ir)
    if not primary:
        return _limited_projection(ir,raw_contents)
    contents={str(item.get('path') or ''):str(item.get('content') or '') for item in raw_contents}
    manifest=_manifest(primary,contents)
    declared,dependencies=_declared(manifest,contents)
    if primary.type in {'public_library','sdk'}:
        grouped=_public_surface_projection(ir,architecture,primary,contents,manifest,declared,dependencies,import_relationships)
        if grouped:
            return grouped
    flow=architecture.principal_flows[0] if architecture.principal_flows else None
    if flow and flow.type == 'library_lifecycle':
        from app.analyzers.library_lifecycle import validate_lifecycle_flow
        if validate_lifecycle_flow(flow, ir):
            flow = None
    chosen=_component_selection(ir,architecture,primary,flow)
    if architecture.profile == 'python_library':
        graph = _library_evidence_map(ir, chosen, flow)
    else:
        graph,_=_flow_map(ir,architecture,chosen,flow)
    if not graph['nodes'] and chosen:
        # Useful implementation facts do not require a verified invocation flow.
        graph['nodes']=[{'id':c.component_id,'type':c.type,'label':c.name,
            'responsibility':_component_role(c),'owned_files':list(c.files[:3]),
            'owned_symbols':list(c.symbols[:4]),
            'runtime_unit_id':c.runtime_unit_ids[0] if c.runtime_unit_ids else None,
            'group_ids':[],'principal_flow_ids':[],'confidence':c.confidence,
            'evidence':_references(ir,c.role_evidence_ids or c.evidence_ids)} for c in chosen]
    if not graph['nodes']:
        graph['nodes']=[{'id':primary.unit_id,'type':primary.type,'label':primary.name,
            'responsibility':'Verified runtime or public package boundary.',
            'owned_files':list(primary.entry_points),'owned_symbols':[],
            'runtime_unit_id':primary.unit_id,'group_ids':[],'principal_flow_ids':[],
            'confidence':primary.confidence,'evidence':_references(ir,primary.evidence_ids)}]
    visible=_visible_flow(ir,architecture,chosen,flow,graph)
    important=_important_files(ir,architecture,chosen,flow,manifest,primary)
    reading=_reading_path(ir,architecture,flow,manifest,important)
    technology=_technology_roles(ir,architecture,primary,manifest,dependencies,contents,import_relationships)
    public_names=[c.name for c in chosen if c.type in {'library_builder','library_executable','public_library_api'}]
    is_library=primary.type in {'public_library','sdk'}
    if is_library and flow:
        purpose='A reusable Python library with verified public API implementation calls.'
    elif is_library:
        purpose='A reusable Python library exposing '+(', '.join(public_names[:2]) or primary.name)+' to callers.'
    elif primary.type in {'cli','cli_runtime'}:
        purpose='A command-line application with a verified command entry point.'
    elif primary.type in {'worker','worker_runtime'}:
        purpose='A worker that processes verified background events.'
    else:
        purpose='An application with verified runtime interfaces and implementation components.'
    users=('Python developers consuming its public API.' if is_library else
           'Command-line users invoking its declared command.' if primary.type in {'cli','cli_runtime'} else
           'Producers of events handled by the registered worker.' if primary.type in {'worker','worker_runtime'} else
           'HTTP clients using its verified routes.' if any(i.type=='http_route' for i in architecture.interfaces) else
           'Callers of its verified runtime interface.')
    runtime=('Reusable Python library; inspected methods contain verified calls.' if is_library and flow else
             'Reusable Python library; no standalone process entry is required.' if is_library else
             'CLI application started through a declared command.' if primary.type in {'cli','cli_runtime'} else
             'Worker/service runtime.' if primary.type in {'worker','worker_runtime'} else
             'Application runtime with verified entry interfaces.')
    if flow:
        labels=[s['label'] for s in visible['steps']]
        how=('Verified calls within public API implementations; caller entry is not established.'
             if flow.type == 'library_lifecycle' else ' → '.join(labels))
    else:
        how='Public implementation is visible; a complete invocation path is not established.'
    proof=[e for t in flow.transitions for e in t.evidence_ids] if flow else []
    proof.extend(primary.evidence_ids)
    if manifest:
        file=next((f for f in ir.files if f.path==manifest),None)
        if file: proof.append(file.file_id)
    brief={'identity':purpose,'behavior':'',
           'declared_purpose':declared,'users_and_triggers':users,'runtime_model':runtime,
           'execution_model':how,'confidence':'high' if flow else 'medium','evidence':_references(ir,proof)}
    limitations=[]
    if flow:
        limitations.extend({'subject': 'Execution evidence', 'reason': reason, 'related_paths': [],
                            'affected_sections': ['project_brief', 'architecture_graph', 'architecture_summary']}
                           for reason in flow.missing_evidence)
    if not flow:
        limitations.append({'subject':'Execution coverage',
                            'reason':'A complete invocation path is not established; imports and exports describe structural ownership.',
                            'related_paths':_unique(p for c in chosen for p in c.files)[:3],
                            'affected_sections':['project_brief','architecture_graph','reading_plan']})
    conditional_nodes=[node for node in graph['nodes'] if any(edge['target']==node['id'] and edge['conditional']
                       for edge in graph['edges'])]
    if conditional_nodes and flow and architecture.profile != 'python_library':
        optional_name=conditional_nodes[0]['label']
        limitations.append({'subject':optional_name,
                            'reason':optional_name+' participates only when a compatible implementation is configured.',
                            'related_paths':_unique(s.file for s in flow.steps if s.file)[:3],
                            'affected_sections':['project_brief','architecture_graph']})
    if flow and any(t.mode=='dynamic_boundary' and not t.conditional for t in flow.transitions):
        limitations.append({'subject':'Dynamic calls','reason':'Some callback targets are selected at runtime and cannot be identified from the inspected code.',
                            'related_paths':[],'affected_sections':['architecture_graph']})
    product=ProductProjection(brief,graph['nodes'],visible,important,reading,graph,technology,
                              _questions(ir,flow,chosen,important,primary),limitations)
    product.errors=[f'missing evidence for {edge["id"]}' for edge in graph['edges'] if not edge['evidence']]
    product.errors.extend('import shown as execution' for edge in graph['edges'] if edge['relationship']=='imports')
    for section,records in (('component',product.components),('flow step',product.flow['steps']),
                            ('important file',product.important_files),('reading step',product.start_here),
                            ('technology',product.tech_stack),('question',product.questions)):
        product.errors.extend(f'missing evidence for {section} {item.get("id") or item.get("path")}'
                              for item in records if not item.get('evidence'))
    if not brief['evidence']:
        product.errors.append('missing evidence for project understanding')
    return product


def project_product_professional(public, product):
    """Replace the visible professional sections with one shared projection."""
    brief=product.brief
    public['project_brief']={key:brief[key] for key in ('identity','behavior','declared_purpose','users_and_triggers',
        'runtime_model','execution_model','confidence','evidence')}
    summary=public['architecture_summary']
    summary['summary']=brief['identity']+' '+brief['runtime_model']
    summary['components']=[{'id':node['id'],'name':node['label'],'type':node['type'],
        'responsibility':node['responsibility'],'runtime_unit_ids':[node['runtime_unit_id']] if node['runtime_unit_id'] else [],
        'files':node['owned_files'],'symbols':node['owned_symbols'],'confidence':node['confidence'],
        'evidence':node['evidence']} for node in product.components if node['type']!='external_caller']
    runtime_ids=_unique(node['runtime_unit_id'] for node in product.components
                        if node['type'] in {'library_builder','library_executable'} and node['runtime_unit_id'])
    if not runtime_ids:
        runtime_ids=_unique(node['runtime_unit_id'] for node in product.components if node['runtime_unit_id'])[:1]
    summary['runtime_units']=[unit for unit in summary.get('runtime_units',[]) if unit.get('id') in runtime_ids[:1]]
    available_interfaces=summary.get('interfaces',[])
    visible_interfaces=[]
    for node in product.components:
        candidates=[interface for interface in available_interfaces
                    if interface.get('component_id')==node['id']]
        names=set(node['label'].split(' / '))
        candidates.sort(key=lambda interface:(interface.get('name') not in names,
                     interface.get('name','').lower(),interface.get('id','')))
        if candidates:
            visible_interfaces.append(candidates[0])
    summary['interfaces']=visible_interfaces[:6]
    summary['confidence']=brief['confidence']
    summary['expected_surfaces']=[]
    summary['verified_surfaces']=[]
    summary['missing_surfaces']=[]
    summary['principal_flows']=[{**product.flow,'transitions':[]} ] if product.flow['steps'] else []
    public['important_files']=[{key:item[key] for key in ('path','role','why_it_matters','important_symbols',
        'components','principal_flows','read_status','confidence','evidence')} for item in product.important_files]
    public['reading_plan']=product.start_here
    public['architecture_graph']={key:value for key,value in product.map.items()}
    public['architecture_graph'].update({'disconnected_valid_component_ids':[],
        'limitations':product.limitations,'repository_coverage':public['architecture_graph'].get('repository_coverage',0.0),
        'repository_confidence':brief['confidence'],'expected_surfaces':[],
        'verified_surfaces':[],'missing_surfaces':[]})
    public['technology_roles']=product.tech_stack
    public['suggested_questions']=product.questions
    public['limitations']=product.limitations
    public['confidence']=brief['confidence']
    public['architecture_coverage']={
        'identity':brief['identity'],
        'project_kind':'library' if brief['runtime_model'].startswith('Reusable') else
                       'unknown' if brief['confidence']=='low' else 'application',
        'coverage':product.flow.get('completeness',0.0),'graph_coverage':product.flow.get('completeness',0.0),
        'evidence_confidence':brief['confidence'],'component_confidence':brief['confidence'],
        'repository_architecture_confidence':brief['confidence'],
        'expected_surfaces':[],'verified_surfaces':[],'missing_surfaces':[],'runtime_tracks':[],
    }
    public['section_confidence']={name:{'level':brief['confidence'],
        'limitations':[item['reason'] for item in product.limitations if name in item['affected_sections']],
        'evidence_confidence':brief['confidence'],'component_confidence':brief['confidence'],
        'repository_architecture_confidence':brief['confidence'],
        'repository_coverage':product.flow.get('completeness',0.0)}
        for name in ('project_brief','capabilities','important_files','reading_plan',
                     'architecture_summary','architecture_graph','technology_roles','suggested_questions')}
    public['capabilities']=[{'id':node['id'],'name':node['label'],'description':node['responsibility'],
        'components':[node['label']],'entry_points':node['owned_files'][:1],
        'interfaces':[],'principal_flow':product.flow['name'] if product.flow['steps'] else None,
        'confidence':node['confidence'],'evidence':node['evidence']}
        for node in product.components if node['type']!='external_caller']
    public['concerns']=[]
    return public


def project_product_brief(product):
    brief=product.brief
    return {'what_it_does':brief['identity'],'why_it_exists':brief['declared_purpose'],
        'who_it_is_for':brief['users_and_triggers'],'problem_it_solves':'',
        'how_it_works':brief['execution_model'],'what_matters_most':brief['runtime_model'],
        'most_important_thing':'','confidence':brief['confidence'],
        'evidence_files':_unique(ref['path'] for ref in brief['evidence'])}


def project_product_tech_stack(product):
    output={key:[] for key in ('frontend','backend','database','ai','languages','tools','infrastructure','testing','build_tools','developer_tools')}
    output['evidence']=[]
    for item in product.tech_stack:
        category=item['category'] if item['category'] in output else 'tools'
        output[category].append(item['technology'])
        output['evidence'].append({'name':item['technology'],'category':category,
            'evidence_state':'confirmed_implementation' if item['used_in'] else 'confirmed_manifest_config',
            'evidence_files':_unique([*item['used_in'],*item['configured_in']],4)})
    return output


def project_product_legacy_map(product):
    kind={node['id']:node for node in product.map['nodes']}
    nodes=[]
    for node in product.map['nodes']:
        legacy_type='storage' if node['id'] in {edge['target'] for edge in product.map['edges'] if edge['conditional']} else 'service'
        nodes.append({'id':node['id'],'label':node['label'],'type':legacy_type,
                      'description':node['responsibility'],'files':node['owned_files']})
    return {'summary':product.brief['identity'],'nodes':nodes,
            'edges':[{'source':edge['source'],'target':edge['target'],'relationship':edge['label'],
                      'evidence_files':_unique(ref['path'] for ref in edge['evidence'])} for edge in product.map['edges']]}

"""Reconcile the existing Code Index into Evidence IR, with source precedence."""
from dataclasses import fields, replace

from app.analyzers.evidence_ir_models import EvidenceRelationship, EvidenceSymbol
from app.analyzers.python_relationships import extract_python_relationships, source_digest
from app.analyzers.python_packages import build_python_package_model


def reconcile_python_index(items, known_paths, code_index=None):
    index = code_index or {}
    package_model = build_python_package_model(known_paths, items)
    local = {i['path']: i for i in items if i.get('content') is not None}
    provenance = index.get('source_provenance', {})
    stale = {p for p,i in local.items() if p in provenance and not i.get('structural_only')
             and i.get('source_complete') is not False and source_digest(i['content']) != provenance[p]['sha256']}
    records = []
    for r in index.get('relationships', []):
        path = r.get('source_file')
        if path in stale or r.get('target_file') in stale or path not in package_model.owners:
            continue
        if r.get('extraction_method') != 'python_ast_typed' or not r.get('resolved'):
            continue
        proof = provenance.get(path, {})
        if not proof.get('sha256') or proof['sha256'] != r.get('source_digest'):
            continue
        if not 1 <= r.get('source_line_start',0) <= proof.get('line_count',0):
            continue
        records.append(r)
    # Reconcile implementation closure only; tests/unrelated indexed packages do
    # not flood the bounded IR. Index does not trigger any additional downloads.
    reachable = set(local) & set(package_model.owners)
    for _ in range(8):
        expanded = reachable | {r['target_file'] for r in records if r['source_file'] in reachable and r.get('target_file')}
        if expanded == reachable:
            break
        reachable = expanded
    records = [r for r in records if r['source_file'] in reachable]
    relations = []
    for r in records:
        relations.append(EvidenceRelationship(
            evidence_id=r['id'], source_file=r['source_file'], source_symbol=r['source_symbol'],
            source_line=r['source_line_start'], target_file=r.get('target_file'), target_symbol=r.get('target_symbol'),
            external_target=r.get('external_target'), relationship_type=r['relationship_type'], evidence_type=r['evidence_type'],
            extraction_method=r['extraction_method'], direct=True, confidence='high', evidence_text=r['evidence_text'],
            semantic_state='semantically_verified', semantic_contract=r['relationship_semantics'], semantic_reason=r['semantic_reason'],
            provenance=tuple(r.get('provenance',())) + ('code_index:' + r['id'],), source_digest=r['source_digest'],
            conditional=r.get('conditional',False), condition=r.get('condition')))
        relations[-1] = replace(relations[-1],receiver_identity=r.get('receiver_identity'))
    indexed_paths = {r.source_file for r in relations}
    # Same bytes: the repository-wide catalog has more cross-file context and
    # wins. Changed complete bytes: local syntax wins and stale targets drop.
    relations.extend(r for r in extract_python_relationships(items, known_paths) if r.source_file not in indexed_paths)
    symbols = []
    for s in index.get('symbols', []):
        path = s['file_path']
        if path not in reachable or path in stale or path not in package_model.owners:
            continue
        if s['kind'] not in {'class','function','method','async_function','async_method'}:
            continue
        symbols.append(EvidenceSymbol(s['id'],s['local_qualified_name'],s['kind'],path,s['line_start'],s['line_end'],s['extraction_method']))
    return symbols, relations, {'stale_sources': sorted(stale), 'indexed_source_paths': sorted(indexed_paths),
                               'index_relationships_used': len(records), 'source_provenance': {p:provenance[p] for p in indexed_paths}}

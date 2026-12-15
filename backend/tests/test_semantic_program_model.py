from app.analyzers.semantic_program_model import build_program, slice_program


def test_python_branch_edges_and_dead_code():
    model = build_program('a.py', 'def f(x):\n    if x > 0:\n        return x\n    return 0\n    x = 99\n')
    fn = model['functions'][0]
    assert [n['kind'] for n in fn['nodes']] == ['condition', 'return', 'return']
    condition, yes, no = fn['nodes']
    assert condition['edges'] == [{'target': yes['id'], 'label': 'true'}, {'target': no['id'], 'label': 'false'}]
    assert yes['edges'] == []
    assert no['guards'] == [{'condition': condition['id'], 'outcome': False}]


def test_nested_definition_not_executed_in_owner():
    model = build_program('a.py', 'def f():\n    def g():\n        raise ValueError()\n    return 1\n')
    assert [f['symbol'] for f in model['functions']] == ['f', 'f.g']
    assert not any(n['kind'] == 'raise' for n in model['functions'][0]['nodes'])


def test_overload_and_unicode_exact_ranges():
    model = build_program('a.ts', 'export function f(x: string): string;\nexport function f(x: any) { if (x) { return "مرحبا"; } return null; }')
    assert len(model['functions']) == 1
    fn = model['functions'][0]
    assert fn['symbol'] == 'f'
    assert any(n['text'] == 'return "مرحبا";' for n in fn['nodes'])
    assert fn['range']['start_line'] == 2


def test_unresolved_calls_never_expand():
    model = build_program('a.py', 'def f(callback):\n    return callback()\n')
    result = slice_program(model, 'f')
    assert result['unresolved']
    assert len(result['functions']) == 1


def test_mutation_and_exception_are_typed():
    model = build_program('a.py', 'def f(x):\n    x.value = 1\n    raise RuntimeError("bad")\n')
    assert [n['kind'] for n in model['functions'][0]['nodes']] == ['mutation', 'raise']


def test_unsupported_control_flow_is_explicit():
    model = build_program('a.py', 'def f(xs):\n    for x in xs:\n        if x:\n            break\n    return 1\n')
    assert slice_program(model, 'f')['unresolved']


def test_resolved_call_expansion_bounded():
    model = build_program('a.py', 'def g():\n    return 2\ndef f():\n    return g()\n')
    result = slice_program(model, 'f', max_depth=1)
    assert [f['symbol'] for f in result['functions']] == ['f', 'g']
    assert len(slice_program(model, 'f', max_depth=0)['functions']) == 1


def test_parameter_shadowing_prevents_resolution():
    model = build_program('a.js', 'function g() { return 2; } function f(g) { return g(); }')
    result = slice_program(model, 'f')
    assert len(result['functions']) == 1
    assert result['unresolved']


def test_decorated_python_call_is_not_runtime_resolved():
    model = build_program('a.py', '@replace\ndef g():\n    return 1\ndef f():\n    return g()\n')
    result = slice_program(model, 'f')
    assert len(result['functions']) == 1
    assert result['unresolved']


def test_nested_function_shadows_module_function():
    model = build_program('a.py', 'def g():\n    return 1\ndef f():\n    def g():\n        return 2\n    return g()\n')
    assert len(slice_program(model, 'f')['functions']) == 1


def test_javascript_block_shadowing_and_reassignment_are_unresolved():
    model = build_program('a.js', 'function g() { return 1; } function f() { function g() { return 2; } return g(); }')
    assert len(slice_program(model, 'f')['functions']) == 1


def test_semantic_renderer_rejects_wrong_owner_and_is_bilingual():
    from app.analyzers.semantic_behavior_answers import render_semantic_behavior
    model = build_program('a.py', 'def f(x):\n    if x:\n        return 1\n    return 0\n')
    chunk = dict(behavior_primary=True, file_path='a.py', symbol='f', semantic_program_slice=slice_program(model, 'f'))
    assert render_semantic_behavior('How does `f` work?', [chunk], {'b.py'}) is None
    answer = render_semantic_behavior('كيف تعمل `f`؟', [chunk], {'a.py'})
    assert 'تعبير الإرجاع' in answer['answer']
    assert all(e['file_path'] == 'a.py' for e in answer['evidence'])


def test_join_preserves_possibly_unbound_definition():
    model = build_program('a.py', 'def f(x):\n    if x:\n        y = 1\n    return y\n')
    binding = model['functions'][0]['nodes'][-1]['reference_bindings'][0]
    assert binding['resolution'] == 'possibly_unbound'


def test_lambda_body_is_not_an_invoked_callee():
    model = build_program('a.py', 'def g():\n    return 1\ndef f():\n    return lambda: g()\n')
    assert len(slice_program(model, 'f')['functions']) == 1


def test_data_slice_omits_unrelated_local_write():
    model = build_program('a.py', 'def f(x):\n    unused = 9\n    y = x\n    return y\n')
    result = slice_program(model, 'f', focus_kinds=frozenset({'return'}))
    assert [n['text'] for n in result['functions'][0]['nodes']] == ['y = x', 'return y']


def test_retired_candidate_cannot_change_production_chat(monkeypatch):
    import asyncio
    from app.api import chat
    from app.analyzers import semantic_program_model
    from app.analyzers.repository_code_index import build_repository_code_index_from_contents
    from app.schemas.analyze_schema import ChatRequest, ChatRepositoryIdentifier
    source = 'def choose(value):\n    if value:\n        return 1\n    return 0\n'
    index = build_repository_code_index_from_contents([dict(path='a.py', content=source)],
        known_paths={'a.py'}, repository='owner/repo', ref='commit', lazy_relationships=True)
    original = chat.acquire_repository_code_index_evidence
    async def fetch(*args, **kwargs): return dict(ok=True, content=source)
    async def acquire(**kwargs): return await original(**kwargs, fetcher=fetch)
    async def forbidden(*args, **kwargs): raise AssertionError('LLM must not infer behavior')
    monkeypatch.setattr(semantic_program_model, 'ENABLED', True)
    monkeypatch.setattr(chat, 'acquire_repository_code_index_evidence', acquire)
    monkeypatch.setattr(chat, 'call_llm', forbidden)
    context = dict(repository=dict(owner='owner', name='repo', full_name='owner/repo'),
                   metadata=dict(default_branch='commit'), repository_code_index=index,
                   rag_indexing=dict(status='not_started'),
                   surface_selection=dict(analysis_mode='automatic', selected_surface_id=None, candidate_surfaces=[]))
    response = asyncio.run(chat.chat_with_repo(ChatRequest(
        question='How does `choose` in `a.py` choose its return value?',
        repository=ChatRepositoryIdentifier(owner='owner', name='repo', full_name='owner/repo'),
        analysis_context=context), user_id=None))
    assert response.grounding == 'partial'
    assert 'Implementation excerpt' in response.answer
    assert 'Return expression' not in response.answer
    assert response.sources and all(s.file_path == 'a.py' for s in response.sources)

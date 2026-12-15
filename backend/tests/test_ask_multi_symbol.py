"""Each requested identity must retain its own verified answer and proof."""
import asyncio
import hashlib
from unittest.mock import AsyncMock, patch

import pytest

from app.services import ask_retrieval
from app.services import github_service
from app.services import ask_evidence_bundle as bundles
from app.api import chat
from app.schemas.analyze_schema import ChatRequest
from starlette.requests import Request


QUESTION = "What is the difference between Command and command in Click? Where are they defined?"
REF = "2247b35ea1c47c727d7a06e51fa280e12a863ff6"


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    monkeypatch.setattr(github_service, 'fetch_query_source_content', AsyncMock(return_value=None))


def bundle():
    rows = [("Command", "class", "src/click/core.py", 989,
             'class Command:\n    """Commands are the basic building block of command line interfaces in\n    Click.\n'),
            ("command", "function", "src/click/decorators.py", 168,
             'def command(\n    name=None,\n    cls=None,\n    **attrs,\n):\n    r"""Creates a new :class:`Command` and uses the decorated function as\n    callback.\n')]
    b = {"repository": "pallets/click", "ref": REF, "symbol_evidence": {},
         "code_index": {"repository": "pallets/click", "ref": REF,
                        "files": [], "symbols": [], "source_provenance": {}},
         "selected_sources": [], "rag_indexing": {"status": "indexing_skipped", "indexed_chunks": 0}}
    for name, kind, path, line, text in rows:
        digest = hashlib.sha256(text.encode()).hexdigest()
        b["code_index"]["files"].append({"path": path})
        b["code_index"]["symbols"].append({"name": name, "local_qualified_name": name,
            "kind": kind, "file_path": path, "line_start": line, "line_end": line + 20})
        b["code_index"]["source_provenance"][path] = {"sha256": digest}
        b["symbol_evidence"][path + "::" + name] = [{"path": path, "symbol": name,
            "line": line, "line_end": line + 20, "relationship": "declares",
            "source_digest": digest, "provenance": "complete_source_read"}]
        b["selected_sources"].append({"file_path": path, "symbol": name, "text": text,
            "line_start": line, "line_end": line + len(text.splitlines()) - 1,
            "source_digest": digest, "slice_sha256": digest, "source_complete": True})
    return b


def answer(question=QUESTION, data=None):
    return asyncio.run(ask_retrieval.answer_bundle_question(question, data or bundle()))


def test_comparison_covers_both_case_sensitive_symbols_with_independent_proofs():
    response = answer()
    assert {s.symbol for s in response.sources} == {"Command", "command"}
    assert "class" in response.answer and "function" in response.answer
    assert "building block" in response.answer and "callback" in response.answer
    assert "difference" in response.answer.lower()
    assert f"/blob/{REF}/src/click/core.py#L989" in response.answer
    assert f"/blob/{REF}/src/click/decorators.py#L168" in response.answer


@pytest.mark.parametrize("question", ["Explain `Command`, `command`, and `Missing`.",
    "What is the difference between Command and Missing? Where are they defined?"])
def test_partial_evidence_keeps_supported_answers_and_names_missing(question):
    response = answer(question)
    assert any(s.symbol == "Command" for s in response.sources)
    assert "Missing" in response.answer and "missing" in response.answer.lower()
    assert response.confidence != "high"


def test_wrong_case_does_not_resolve_to_a_different_identity():
    response = answer("Compare `COMMAND` and `command`.")
    assert {s.symbol for s in response.sources} == {"command"}
    assert "COMMAND" in response.answer and "missing" in response.answer.lower()


def test_ambiguity_is_per_symbol_and_does_not_hide_supported_symbol():
    b = bundle()
    b["code_index"]["symbols"].append({**b["code_index"]["symbols"][0], "file_path": "other.py"})
    b["code_index"]["files"].append({"path": "other.py"})
    response = answer(data=b)
    assert response.clarification_required
    assert "command" in {s.symbol for s in response.sources}
    assert "Command" not in {s.symbol for s in response.sources}


def test_comparison_never_uses_vectors_even_when_available():
    b = bundle(); b["rag_indexing"] = {"status": "completed", "indexed_chunks": 100}
    with patch.object(ask_retrieval, "embed_texts", side_effect=AssertionError("vector lookup")):
        assert len(answer(data=b).sources) >= 2


def test_mismatched_revision_fails_closed():
    b = bundle(); b["code_index"]["ref"] = "b" * 40
    assert not answer(data=b).sources


def test_missing_responsibility_proof_is_explicit():
    b = bundle(); b["selected_sources"] = []
    response = answer(data=b)
    assert {s.symbol for s in response.sources} == {"Command", "command"}
    assert "responsibilit" in response.answer and "missing" in response.answer.lower()


def test_same_file_claims_keep_distinct_symbol_proofs():
    b = bundle(); path = 'src/click/core.py'
    b['code_index']['symbols'][1]['file_path'] = path
    b['code_index']['source_provenance'][path]['sha256'] = 'whole-file-digest'
    command = b['symbol_evidence'].pop('src/click/decorators.py::command')
    b['symbol_evidence'][path + '::command'] = command
    for proofs in b['symbol_evidence'].values():
        for proof in proofs:
            proof.update(path=path, source_digest='whole-file-digest')
    for source in b['selected_sources']:
        source.update(file_path=path, source_digest='whole-file-digest')
    response = answer(data=b)
    assert {(s.symbol, s.line_start) for s in response.sources} == {('Command', 989), ('command', 168)}
    assert 'building block' in response.answer and 'callback' in response.answer


def test_other_symbols_documentation_cannot_fill_a_missing_responsibility():
    b = bundle()
    b['selected_sources'][1]['symbol'] = 'unrelated'
    response = answer(data=b)
    assert 'callback' not in response.answer
    assert '`command`: responsibility evidence is missing' in response.answer


def test_definition_precedes_public_export():
    b = bundle(); path = "src/click/__init__.py"
    b["code_index"]["files"].append({"path": path})
    b["code_index"]["source_provenance"][path] = {"sha256": "export-digest"}
    b["symbol_evidence"]["src/click/core.py::Command"].insert(0, {
        "path": path, "symbol": "Command", "line": 11, "line_end": 11,
        "relationship": "re_exports", "target_file": "src/click/core.py", "target_symbol": "Command",
        "source_digest": "export-digest"})
    response = answer(data=b)
    assert all(s.file_path != path for s in response.sources)


def public_export_bundle(*, partial):
    b = bundle()
    path = 'src/click/__init__.py'
    b['code_index']['files'].append({'path': path})
    b['code_index']['source_provenance'][path] = {'sha256': 'export-digest'}
    proofs = b['symbol_evidence']['src/click/core.py::Command']
    if partial:
        proofs[0].update(source_digest='', provenance='structural_source_slice', declaration_only=True)
        b['code_index']['symbols'][0]['declaration_only'] = True
        b['selected_sources'] = [s for s in b['selected_sources'] if s['symbol'] != 'Command']
    proofs.insert(0, {'path': path, 'symbol': 'Command', 'line': 11, 'line_end': 11,
        'relationship': 're_exports', 'target_file': 'src/click/core.py', 'target_symbol': 'Command',
        'source_digest': 'export-digest'})
    return b


@pytest.mark.parametrize('partial', [False, True])
def test_architecture_question_preserves_public_export_evidence(partial):
    response = answer('How does `Command` fit into the architecture?', public_export_bundle(partial=partial))
    assert 'Public exports: Command' in response.answer
    source = response.sources[0]
    assert (source.symbol, source.file_path, source.line_start) == ('Command', 'src/click/__init__.py', 11)
    # Complete source may additionally supply its own explicitly cited excerpt.
    assert {s.symbol for s in response.sources} == {'Command'}
    assert 'Defines Command' not in response.answer
    assert 'callback' not in response.answer


def test_exact_comparison_keeps_partial_declaration_limit_and_lowercase_responsibility():
    response = answer(QUESTION, public_export_bundle(partial=True))
    assert {s.symbol for s in response.sources} == {'Command', 'command'}
    assert any(s.symbol == 'Command' and s.file_path == 'src/click/core.py' for s in response.sources)
    assert any(s.symbol == 'command' and s.file_path == 'src/click/decorators.py' for s in response.sources)
    assert 'Bodies are incomplete; execution is not established.' in response.answer
    assert '`Command`: responsibility evidence is missing' in response.answer
    assert 'callback' in response.answer and 'building block' not in response.answer
    assert response.confidence != 'high'


def test_partial_declaration_without_export_only_licenses_location():
    b = public_export_bundle(partial=True)
    b['symbol_evidence']['src/click/core.py::Command'].pop(0)
    response = answer('How does `Command` fit into the architecture?', b)
    assert 'Defines Command' in response.answer
    assert 'Bodies are incomplete; execution is not established.' in response.answer
    assert {s.file_path for s in response.sources} == {'src/click/core.py'}
    assert 'callback' not in response.answer and 'Public exports:' not in response.answer


def test_missing_bundle_proofs_are_recovered_from_pinned_source_with_overloads(monkeypatch):
    b = bundle(); path = 'src/click/decorators.py'
    content = ('from typing import overload\n@overload\ndef command(value: str): ...\n'
               'def command(value=None):\n    """Build a command using a callback."""\n    return value\n')
    b['symbol_evidence'].pop(path + '::command')
    b['code_index']['source_provenance'][path]['sha256'] = hashlib.sha256(content.encode()).hexdigest()
    fetch = AsyncMock(return_value={'content': content})
    monkeypatch.setattr(github_service, 'fetch_query_source_content', fetch)
    response = answer(data=b)
    assert 'Build a command using a callback.' in response.answer
    assert any(s.symbol == 'command' and s.line_start == 4 for s in response.sources)
    fetch.assert_awaited_once_with('pallets', 'click', REF, path)


def test_fetched_source_digest_mismatch_cannot_license_claims(monkeypatch):
    b = bundle(); b['symbol_evidence'].pop('src/click/decorators.py::command')
    monkeypatch.setattr(github_service, 'fetch_query_source_content', AsyncMock(return_value={
        'content': 'def command():\n    """Unverified responsibility."""\n    pass\n'}))
    response = answer(data=b)
    assert 'Unverified responsibility' not in response.answer
    assert 'command' not in {s.symbol for s in response.sources}


def test_case_sensitive_alias_has_its_own_export_proof():
    b = bundle(); path = 'src/click/__init__.py'
    b['code_index']['files'].append({'path': path})
    b['code_index']['source_provenance'][path] = {'sha256': 'export-digest'}
    b['code_index']['relationships'] = [{
        'source_file': path, 'source_symbol': 'make_command', 'source_line_start': 4,
        'target_file': 'src/click/decorators.py', 'target_symbol': 'command',
        'relationship_type': 're_exports', 'resolved': True,
        'semantic_state': 'semantically_verified', 'provenance': ['parser'], 'source_digest': 'export-digest'}]
    response = answer('Compare `Command` and `make_command`.', b)
    assert 'make_command' in response.answer and 'resolves to `command`' in response.answer
    assert any(s.file_path == path and s.line_start == 4 for s in response.sources)
    assert any(s.file_path.endswith('decorators.py') for s in response.sources)
    response = answer('Compare `Command` and `MAKE_COMMAND`.', b)
    assert not any(s.file_path.endswith('decorators.py') for s in response.sources)


def test_many_symbols_are_not_silently_dropped_by_answer_limit():
    b = bundle()
    for n in range(10):
        name = f'Widget{n}'
        row = {**b['code_index']['symbols'][0], 'name': name, 'local_qualified_name': name}
        b['code_index']['symbols'].append(row)
        b['symbol_evidence']['src/click/core.py::' + name] = [{
            **b['symbol_evidence']['src/click/core.py::Command'][0], 'symbol': name}]
    response = answer('Where are ' + ', '.join(f'`Widget{n}`' for n in range(10)) + ' defined?', b)
    assert {s.symbol for s in response.sources} == {f'Widget{n}' for n in range(10)}


@pytest.mark.parametrize('user,ref,repository', [
    ('mallory', REF, 'click'), ('alice', 'b' * 40, 'click'), ('alice', REF, 'other')])
def test_exact_question_authorization_and_revision_boundaries(tmp_path, monkeypatch, user, ref, repository):
    _local_store(tmp_path, monkeypatch)
    async def run():
        b = bundle(); b['version'] = bundles.BUNDLE_VERSION
        handle = await bundles.save_ask_evidence_bundle(b, principal='user:alice')
        request = ChatRequest(question=QUESTION, repository={'owner': 'pallets', 'name': repository},
            analysis_context_id=handle, analysis_context={'repository_code_index': {
                'descriptor': True, 'repository': 'pallets/' + repository, 'ref': ref}})
        with patch.object(chat, 'answer_bundle_question', new_callable=AsyncMock) as retrieve:
            response = await chat.chat_with_repo(request, user_id=user,
                request=Request({'type': 'http', 'headers': [], 'client': ('127.0.0.1', 42)}))
        assert not response.sources and response.grounding == 'insufficient'
        retrieve.assert_not_awaited()
        github_service.fetch_query_source_content.assert_not_awaited()
    asyncio.run(run())


def _local_store(tmp_path, monkeypatch):
    # Test-process isolation only; no persisted environment/configuration changes.
    monkeypatch.setenv('WAJEEZ_ASK_EVIDENCE_DIR', str(tmp_path))
    for key in ('SUPABASE_URL', 'SUPABASE_SERVICE_ROLE_KEY'):
        monkeypatch.setenv(key, '')
    for key in ('ENVIRONMENT', 'APP_ENV'):
        monkeypatch.setenv(key, 'development')
    monkeypatch.setattr(bundles, '_save_remote', AsyncMock(return_value=False))


def test_exact_question_through_authorized_handle_reload(tmp_path, monkeypatch):
    _local_store(tmp_path, monkeypatch)
    async def run():
        b = bundle(); b['version'] = bundles.BUNDLE_VERSION
        handle = await bundles.save_ask_evidence_bundle(b, principal='user:alice')
        request = ChatRequest(question=QUESTION, repository={'owner': 'pallets', 'name': 'click'},
            analysis_context_id=handle, analysis_context={'repository_code_index': {
                'descriptor': True, 'repository': 'pallets/click', 'ref': REF}})
        with patch.object(ask_retrieval, 'embed_texts', new_callable=AsyncMock) as embed:
            response = await chat.chat_with_repo(request, user_id='alice',
                request=Request({'type': 'http', 'headers': [], 'client': ('127.0.0.1', 42)}))
        embed.assert_not_awaited()
        assert {s.symbol for s in response.sources} == {'Command', 'command'}
        assert 'callback' in response.answer and 'building block' in response.answer
    asyncio.run(run())

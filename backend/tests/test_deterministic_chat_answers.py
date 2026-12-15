import unittest

from app.analyzers.deterministic_chat_answers import (
    deterministic_chat_answer,
    deterministic_factual_core,
)
from app.analyzers.query_modes import route_query
from app.analyzers.retrieval_grounding import (
    classify_query_intent,
    requested_symbols,
)
from app.api.chat import _answer_language
from app.schemas.analyze_schema import ChatRequest


def _symbol_chunk(name="Master", path="mitmproxy/master.py", line=19):
    return {
        "file_path": path,
        "chunk_index": 2_000_001,
        "text": f"Verified class definition {name} in {path}.",
        "score": 0.99,
        "source_type": "verified_symbol",
        "line_start": line,
        "line_end": line + 4,
        "symbol": name,
        "matched_symbol": name,
        "structured_evidence": True,
        "evidence_direct": True,
        "semantic_state": "semantically_verified",
        "exact_symbol_match": True,
    }


class DeterministicChatAnswerTests(unittest.TestCase):
    def test_exact_symbol_location_is_answered_without_synthesis(self):
        chunk = _symbol_chunk()
        result = deterministic_chat_answer(
            question="Where is `Master` defined?",
            intent="exact_symbol",
            chunks=[chunk],
            known_paths={"mitmproxy/master.py"},
        )

        self.assertIsNotNone(result)
        self.assertEqual(
            result.answer,
            "`Master` is defined in `mitmproxy/master.py` at lines 19-23.",
        )
        self.assertIs(result.evidence[0], chunk)

    def test_arabic_lookup_preserves_unicode_and_identifiers(self):
        question = "أين يُعرَّف الصنف Master؟"
        chunk = _symbol_chunk()
        result = deterministic_chat_answer(
            question=question,
            intent=classify_query_intent(question, {"mitmproxy/master.py"}),
            chunks=[chunk],
            known_paths={"mitmproxy/master.py"},
        )

        self.assertEqual(_answer_language(question), "Arabic")
        self.assertEqual(requested_symbols(question), ["Master"])
        self.assertEqual(
            result.answer,
            "الرمز `Master` يُعرّف في `mitmproxy/master.py` عند الأسطر 19-23.",
        )
        encoded = result.answer.encode("utf-8")
        self.assertEqual(encoded.decode("utf-8"), result.answer)

    def test_compound_symbol_role_question_remains_synthesis_only(self):
        result = deterministic_chat_answer(
            question="Where is `Master` defined, and what role does it have?",
            intent="exact_symbol",
            chunks=[_symbol_chunk()],
            known_paths={"mitmproxy/master.py"},
        )

        self.assertIsNone(result)

    def test_compound_symbol_refusal_can_return_exact_factual_core(self):
        result = deterministic_factual_core(
            question="أين يُعرَّف الصنف Master، وما دوره المثبت؟",
            intent="exact_symbol",
            chunks=[_symbol_chunk()],
            known_paths={"mitmproxy/master.py"},
        )

        self.assertEqual(
            result.answer,
            "الرمز `Master` يُعرّف في `mitmproxy/master.py` عند الأسطر 19-23.",
        )
        self.assertEqual(result.evidence[0]["line_start"], 19)

    def test_requested_symbol_never_degrades_to_generic_file_answer(self):
        question = "Where is `Missing` defined in `pkg/file.py`?"
        contract = route_query(question, {"pkg/file.py"})
        file_only = {
            "file_path": "pkg/file.py",
            "source_type": "selected_preview",
            "line_start": 1,
            "line_end": 4,
            "evidence_direct": True,
            "semantic_state": "semantically_verified",
        }

        self.assertEqual(contract.retrieval_intent, "exact_symbol")
        self.assertIsNone(deterministic_chat_answer(
            question=question,
            intent=contract.retrieval_intent,
            chunks=[file_only],
            known_paths={"pkg/file.py"},
            query_contract=contract,
        ))

    def test_simple_verified_relationship_uses_owning_source_line(self):
        chunk = {
            "file_path": "src/route.ts",
            "chunk_index": 2_000_002,
            "score": 0.94,
            "source_type": "verified_relationship",
            "line_start": 12,
            "line_end": 12,
            "structured_evidence": True,
            "evidence_direct": True,
            "semantic_state": "semantically_verified",
            "relationship_type": "invokes",
            "relationship_target_path": "src/service.ts",
        }
        result = deterministic_chat_answer(
            question="How do src/route.ts and src/service.ts relate?",
            intent="cross_file_relationship",
            chunks=[chunk],
            known_paths={"src/route.ts", "src/service.ts"},
        )

        self.assertEqual(
            result.answer,
            "`src/route.ts` invokes `src/service.ts`.",
        )
        self.assertEqual(result.evidence[0]["line_start"], 12)

    def test_import_record_cannot_become_architecture_direct_answer(self):
        chunk = {
            "file_path": "src/route.ts",
            "source_type": "verified_relationship",
            "line_start": 1,
            "line_end": 1,
            "structured_evidence": True,
            "evidence_direct": True,
            "semantic_state": "semantically_verified",
            "relationship_type": "imports",
            "relationship_target_path": "src/service.ts",
        }
        result = deterministic_chat_answer(
            question=(
                "Explain the architecture flow between src/route.ts and "
                "src/service.ts"
            ),
            intent="cross_file_relationship",
            chunks=[chunk],
            known_paths={"src/route.ts", "src/service.ts"},
        )

        self.assertIsNone(result)

    def test_repository_identity_requires_line_owned_excerpt(self):
        chunk = {
            "file_path": "README.md",
            "source_type": "repository_identity",
            "line_start": 3,
            "line_end": 3,
            "evidence_direct": True,
            "semantic_state": "semantically_verified",
            "evidence_excerpt": "Example is a verified request-processing toolkit.",
        }
        result = deterministic_chat_answer(
            question="What does this repository do?",
            intent="general_repository_purpose",
            chunks=[chunk],
            known_paths={"README.md"},
        )

        self.assertEqual(
            result.answer,
            "The repository's verified purpose is: Example is a verified "
            "request-processing toolkit.",
        )
        self.assertEqual(result.evidence[0]["line_start"], 3)

    def test_manifest_identity_is_rendered_as_natural_description(self):
        chunk = {
            "file_path": "pyproject.toml",
            "source_type": "repository_identity",
            "line_start": 7,
            "line_end": 10,
            "evidence_direct": True,
            "semantic_state": "semantically_verified",
            "evidence_excerpt": (
                '[project] name = "browser-use" '
                'description = "Make websites accessible for AI agents" '
                'authors = [{ name = "Example" }]'
            ),
        }
        result = deterministic_chat_answer(
            question="What does this repository do?",
            intent="general_repository_purpose",
            chunks=[chunk],
            known_paths={"pyproject.toml"},
        )

        self.assertEqual(
            result.answer,
            "The repository's verified purpose is: Make websites accessible for AI agents",
        )

    def test_chat_request_utf8_round_trip_is_lossless(self):
        question = "أين يُعرَّف الرمز initTRPC، وما دوره؟"
        request = ChatRequest(question=question)
        restored = ChatRequest.model_validate_json(request.model_dump_json())

        self.assertEqual(restored.question, question)
        self.assertIn("initTRPC", restored.question)
        self.assertNotIn("ط£", restored.question)


if __name__ == "__main__":
    unittest.main()

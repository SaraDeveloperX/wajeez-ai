"""Deterministic answers for fully licensed repository lookups.

The helpers in this module deliberately cover only closed factual lookups.
Architecture, execution, and explanatory questions remain model-synthesized
and continue through the normal claim validator.
"""

from __future__ import annotations

from dataclasses import dataclass
import re

from app.analyzers.evidence import normalize_repo_path
from app.analyzers.query_modes import QueryContract
from app.analyzers.retrieval_grounding import requested_paths, requested_symbols


@dataclass(frozen=True)
class DeterministicChatAnswer:
    answer: str
    category: str
    evidence: tuple[dict, ...]


def _is_arabic(value: str) -> bool:
    prose = re.sub(r"`[^`]*`", " ", value)
    return bool(re.search(r"[\u0600-\u06ff]", prose))


def _licensed_record(chunk: dict, known_paths: set[str]) -> bool:
    path = normalize_repo_path(chunk.get("file_path"))
    try:
        line_start = int(chunk.get("line_start", 0) or 0)
        line_end = int(chunk.get("line_end", 0) or 0)
    except (TypeError, ValueError):
        return False
    return bool(
        path in known_paths
        and line_start > 0
        and line_end >= line_start
        and chunk.get("evidence_direct") is True
    )


def _clean_identity_excerpt(value: str) -> str:
    """Turn a licensed README/manifest excerpt into concise repository prose."""
    excerpt = " ".join(value.split())
    manifest_description = re.search(
        r"\bdescription\s*=\s*(['\"])(?P<value>.+?)\1",
        excerpt,
        flags=re.IGNORECASE,
    )
    if manifest_description:
        return manifest_description.group("value").strip()
    excerpt = re.sub(
        r"\[!(?:IMPORTANT|NOTE|TIP|WARNING|CAUTION)\]",
        "",
        excerpt,
        flags=re.IGNORECASE,
    )
    excerpt = re.sub(r"\[([^\]]+)\]\([^\)]+\)", r"\1", excerpt)
    return re.sub(r"\s+", " ", excerpt).strip()


def _identity_answer(
    question: str,
    chunks: list[dict],
    known_paths: set[str],
) -> DeterministicChatAnswer | None:
    lowered = question.casefold()
    if any(marker in lowered for marker in (
        "architecture", "execution", "runtime", "who uses",
        "deliver it", "deliver the product", "\u0627\u0644\u0628\u0646\u064a\u0629",
        "\u0627\u0644\u062a\u0634\u063a\u064a\u0644",
    )):
        return None
    candidates = [
        chunk for chunk in chunks
        if chunk.get("source_type") == "repository_identity"
        and chunk.get("semantic_state") == "semantically_verified"
        and _licensed_record(chunk, known_paths)
        and str(chunk.get("evidence_excerpt") or "").strip()
    ]
    if not candidates:
        return None
    chunk = max(
        candidates,
        key=lambda item: (
            float(item.get("original_score", item.get("score", 0.0)) or 0.0),
            len(str(item.get("evidence_excerpt") or "")),
        ),
    )
    excerpt = _clean_identity_excerpt(re.sub(
        r"[*_`]+",
        "",
        " ".join(str(chunk["evidence_excerpt"]).split()),
    ).strip())
    sentences = re.split(r"(?<=[.!?])\s+", excerpt)
    concise_parts: list[str] = []
    for sentence in sentences:
        if not sentence:
            continue
        concise_parts.append(sentence)
        if len(" ".join(concise_parts)) >= 100 or len(concise_parts) >= 3:
            break
    excerpt = " ".join(concise_parts)[:520].rstrip()
    if not excerpt:
        return None
    if _is_arabic(question):
        answer = f"\u0627\u0644\u063a\u0631\u0636 \u0627\u0644\u0645\u0648\u062b\u0642 \u0644\u0644\u0645\u0633\u062a\u0648\u062f\u0639: {excerpt}"
    else:
        answer = f"The repository's verified purpose is: {excerpt}"
    return DeterministicChatAnswer(answer, "repository_identity", (chunk,))


def _symbol_answer(
    question: str,
    chunks: list[dict],
    known_paths: set[str],
    query_contract: QueryContract | None = None,
) -> DeterministicChatAnswer | None:
    lowered = question.casefold()
    if any(marker in lowered for marker in (
        "what does", "how does", "why", "role", "responsib", "purpose",
        "interface", "architecture", "execution", "flow", "calls", "called by",
        "used by", "\u062f\u0648\u0631", "\u0645\u0633\u0624\u0648\u0644", "\u0648\u0627\u062c\u0647\u0629", "\u0643\u064a\u0641",
        "\u0645\u0627\u0630\u0627 \u064a\u0641\u0639\u0644",
    )):
        return None
    return _symbol_location_core(question, chunks, known_paths, query_contract)


def _symbol_location_core(
    question: str,
    chunks: list[dict],
    known_paths: set[str],
    query_contract: QueryContract | None = None,
) -> DeterministicChatAnswer | None:
    """Return only the exact definition location, never an inferred role."""
    lowered = question.casefold()
    contract_symbol = query_contract.requested_symbol if query_contract else ""
    requested_values = [contract_symbol] if contract_symbol else requested_symbols(question)
    requested = {name.casefold(): name for name in requested_values}
    if len(requested) != 1:
        return None
    requested_name = next(iter(requested))

    def exact_requested_match(chunk: dict) -> bool:
        aliases = {
            str(chunk.get(key) or "").casefold().replace("/", ".").replace("::", ".")
            for key in ("matched_symbol", "symbol", "qualified_symbol")
            if chunk.get(key)
        }
        raw_aliases = chunk.get("symbols") or []
        if isinstance(raw_aliases, str):
            raw_aliases = [raw_aliases]
        aliases.update(
            str(value).casefold().replace("/", ".").replace("::", ".")
            for value in raw_aliases if value
        )
        normalized_requested = requested_name.replace("::", ".")
        return any(
            alias == normalized_requested
            or alias.endswith(f".{normalized_requested}")
            or normalized_requested.endswith(f".{alias}")
            for alias in aliases
        )

    definitions = [
        chunk for chunk in chunks
        if chunk.get("source_type") == "verified_symbol"
        and chunk.get("semantic_state") == "semantically_verified"
        and chunk.get("exact_symbol_match") is True
        and exact_requested_match(chunk)
        and _licensed_record(chunk, known_paths)
    ]
    exports = [
        chunk for chunk in chunks
        if chunk.get("source_type") == "verified_relationship"
        and chunk.get("semantic_state") == "semantically_verified"
        and chunk.get("relationship_type") == "re_exports"
        and exact_requested_match(chunk)
        and _licensed_record(chunk, known_paths)
    ]
    wants_export = bool(
        query_contract and query_contract.export_intent != "none"
    ) or any(marker in lowered for marker in (
        "export", "re-export", "reexport", "تصدير", "إعادة التصدير",
        "اعادة التصدير", "يعاد تصدير",
    ))
    definition: dict | None = None
    if definitions:
        export_targets = {
            normalize_repo_path(
                item.get("resolved_reexport_target_path")
                or item.get("relationship_target_path")
            )
            for item in exports
            if normalize_repo_path(
                item.get("resolved_reexport_target_path")
                or item.get("relationship_target_path")
            )
        }
        target_definitions = [
            item for item in definitions
            if normalize_repo_path(item.get("file_path")) in export_targets
        ]
        pool = target_definitions or definitions
        ranked = sorted(
            pool,
            key=lambda item: (
                0 if item.get("on_demand_verified") is True else 1,
                0 if str(item.get("source_type") or "") == "verified_symbol" else 1,
                normalize_repo_path(item.get("file_path")).count("/"),
                normalize_repo_path(item.get("file_path")),
                int(item.get("line_start", 0) or 0),
            ),
        )
        if ranked:
            best_key = (
                ranked[0].get("on_demand_verified") is True,
                normalize_repo_path(ranked[0].get("file_path")),
                int(ranked[0].get("line_start", 0) or 0),
            )
            equally_exact = [
                item for item in ranked
                if (
                    item.get("on_demand_verified") is True,
                    normalize_repo_path(item.get("file_path")),
                    int(item.get("line_start", 0) or 0),
                ) == best_key
            ]
            if len(equally_exact) == 1:
                definition = ranked[0]

    selected_export: dict | None = None
    if wants_export and exports:
        export_pool = [
            item for item in exports
            if definition is None
            or not normalize_repo_path(
                item.get("resolved_reexport_target_path")
                or item.get("relationship_target_path")
            )
            or normalize_repo_path(
                item.get("resolved_reexport_target_path")
                or item.get("relationship_target_path")
            )
            == normalize_repo_path(definition.get("file_path"))
        ]
        if export_pool:
            selected_export = min(
                export_pool,
                key=lambda item: (
                    0 if query_contract and normalize_repo_path(item.get("file_path"))
                    == query_contract.explicit_owner_file else 1,
                    0 if normalize_repo_path(item.get("file_path")).rsplit("/", 1)[-1]
                    in {"__init__.py", "index.ts", "index.tsx", "index.js"} else 1,
                    normalize_repo_path(item.get("file_path")).count("/"),
                    normalize_repo_path(item.get("file_path")),
                ),
            )

    if definition is None and selected_export is None:
        return None
    chunk = definition or selected_export
    assert chunk is not None
    path = normalize_repo_path(chunk.get("file_path"))
    symbol = str(
        chunk.get("matched_symbol")
        or chunk.get("symbol")
        or chunk.get("relationship_target")
        or requested[requested_name]
    )
    line = int(chunk.get("line_start", 0) or 0)
    line_end = int(chunk.get("line_end", 0) or line)
    range_text = str(line) if line_end == line else f"{line}-{line_end}"
    range_label = "line" if line_end == line else "lines"
    verb = "exported" if definition is None else "defined"
    if _is_arabic(question):
        arabic_verb = "\u064a\u064f\u0635\u062f\u0651\u0631" if verb == "exported" else "\u064a\u064f\u0639\u0631\u0651\u0641"
        arabic_range_label = "\u0627\u0644\u0633\u0637\u0631" if line_end == line else "\u0627\u0644\u0623\u0633\u0637\u0631"
        answer = f"\u0627\u0644\u0631\u0645\u0632 `{symbol}` {arabic_verb} \u0641\u064a `{path}` \u0639\u0646\u062f {arabic_range_label} {range_text}."
    else:
        answer = f"`{symbol}` is {verb} in `{path}` at {range_label} {range_text}."
    evidence: list[dict] = [chunk]
    if definition is not None and selected_export is not None:
        export_path = normalize_repo_path(selected_export.get("file_path"))
        export_line = int(selected_export.get("line_start", 0) or 0)
        if _is_arabic(question):
            answer += (
                f" ويُعاد تصديره من `{export_path}` عند السطر {export_line}."
            )
        else:
            answer += (
                f" It is re-exported from `{export_path}` at line {export_line}."
            )
        evidence.append(selected_export)
    elif definition is None and selected_export is not None:
        target_path = normalize_repo_path(
            selected_export.get("resolved_reexport_target_path")
            or selected_export.get("relationship_target_path")
        )
        if target_path:
            if _is_arabic(question):
                answer += f" وتنتهي إعادة التصدير عند `{target_path}`."
            else:
                answer += f" The re-export resolves to `{target_path}`."
    return DeterministicChatAnswer(
        answer,
        "symbol_definition_export_location" if len(evidence) > 1 else f"symbol_{verb}_location",
        tuple(evidence),
    )


def deterministic_factual_core(
    *,
    question: str,
    intent: str,
    chunks: list[dict],
    known_paths: set[str],
    query_contract: QueryContract | None = None,
) -> DeterministicChatAnswer | None:
    """Salvage a fully verified factual core after synthesis refusal.

    Compound symbol questions may ask for both a location and an explanatory
    role. If synthesis cannot validate the role, the exact definition remains
    independently answerable. No role or architecture prose is generated here.
    """
    if intent == "exact_symbol":
        return _symbol_location_core(question, chunks, known_paths, query_contract)
    return None


def _file_answer(
    question: str,
    chunks: list[dict],
    known_paths: set[str],
) -> DeterministicChatAnswer | None:
    lowered = question.casefold()
    if any(marker in lowered for marker in (
        "explain", "what is implemented", "what does", "how", "role",
        "responsib", "architecture", "execution", "flow",
        "\u0627\u0634\u0631\u062d", "\u0645\u0627 \u062f\u0648\u0631", "\u0643\u064a\u0641",
    )):
        return None
    paths = requested_paths(question, known_paths)
    if len(paths) != 1:
        return None
    requested_path = paths[0]
    candidates = [
        chunk for chunk in chunks
        if normalize_repo_path(chunk.get("file_path")) == requested_path
        and chunk.get("exact_path_match") is True
        and _licensed_record(chunk, known_paths)
    ]
    if not candidates:
        return None
    chunk = max(
        candidates,
        key=lambda item: float(
            item.get("original_score", item.get("score", 0.0)) or 0.0
        ),
    )
    if _is_arabic(question):
        answer = f"\u0627\u0644\u0645\u0644\u0641 \u0627\u0644\u0645\u0648\u062b\u0642 \u0647\u0648 `{requested_path}`."
    else:
        answer = f"The verified file is `{requested_path}`."
    return DeterministicChatAnswer(answer, "exact_file_location", (chunk,))


def _relationship_answer(
    question: str,
    chunks: list[dict],
    known_paths: set[str],
) -> DeterministicChatAnswer | None:
    lowered = question.casefold()
    if any(marker in lowered for marker in (
        "architecture", "execution", "flow", "why", "explain", "through",
        "from a verified", "downstream", "\u0627\u0644\u0628\u0646\u064a\u0629", "\u0627\u0644\u062a\u0634\u063a\u064a\u0644", "\u0644\u0645\u0627\u0630\u0627",
    )):
        return None
    paths = requested_paths(question, known_paths)
    if len(paths) != 2:
        return None
    requested_set = set(paths)
    candidates = []
    for chunk in chunks:
        source = normalize_repo_path(chunk.get("file_path"))
        target = normalize_repo_path(chunk.get("relationship_target_path"))
        if (
            {source, target} == requested_set
            and target
            and chunk.get("source_type") == "verified_relationship"
            and chunk.get("semantic_state") == "semantically_verified"
            and chunk.get("relationship_type")
            and _licensed_record(chunk, known_paths)
        ):
            candidates.append(chunk)
    if len(candidates) != 1:
        return None
    chunk = candidates[0]
    source = normalize_repo_path(chunk.get("file_path"))
    target = normalize_repo_path(chunk.get("relationship_target_path"))
    relationship = str(chunk.get("relationship_type") or "")
    english = {
        "imports": "imports",
        "re_exports": "re-exports",
        "invokes": "invokes",
        "route_registration": "registers a route to",
        "dependency_injection": "injects",
        "loader_composition": "loads",
        "module_registration": "registers",
        "plugin_registration": "registers the plugin",
        "workflow_registration": "registers the workflow",
    }.get(relationship, relationship.replace("_", " "))
    if not english:
        return None
    if _is_arabic(question):
        arabic = {
            "imports": "\u064a\u0633\u062a\u0648\u0631\u062f",
            "re_exports": "\u064a\u0639\u064a\u062f \u062a\u0635\u062f\u064a\u0631",
            "invokes": "\u064a\u0633\u062a\u062f\u0639\u064a",
        }.get(relationship, "\u064a\u0631\u062a\u0628\u0637 \u0645\u0628\u0627\u0634\u0631\u0629\u064b \u0628\u0640")
        answer = f"`{source}` {arabic} `{target}`."
    else:
        answer = f"`{source}` {english} `{target}`."
    return DeterministicChatAnswer(answer, "verified_relationship", (chunk,))


def deterministic_chat_answer(
    *,
    question: str,
    intent: str,
    chunks: list[dict],
    known_paths: set[str],
    query_mode: str = "factual_lookup",
    query_contract: QueryContract | None = None,
) -> DeterministicChatAnswer | None:
    """Return an answer only when one exact evidence record closes the lookup."""
    if query_mode != "factual_lookup":
        return None
    if intent == "general_repository_purpose":
        return _identity_answer(question, chunks, known_paths)
    if intent == "exact_symbol":
        return _symbol_answer(question, chunks, known_paths, query_contract)
    if intent == "exact_file":
        return _file_answer(question, chunks, known_paths)
    if intent == "cross_file_relationship":
        return _relationship_answer(question, chunks, known_paths)
    return None

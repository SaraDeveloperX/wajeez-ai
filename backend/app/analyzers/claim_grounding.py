"""Lightweight deterministic claim-to-source relevance validation."""

from __future__ import annotations

import re

from app.analyzers.evidence import (
    explicit_path_mentions,
    invalid_path_mentions,
    normalize_repo_path,
    valid_paths,
)

CLAIM_STOPWORDS = {
    "about", "also", "answer", "because", "component", "configuration",
    "does", "exact", "explain", "file", "from", "function", "implemented",
    "into", "project", "repository", "returns", "route", "that", "their",
    "then", "this", "through", "uses", "using", "what", "when", "where",
    "which", "with",
}
RELATIONSHIP_MARKERS = (
    " calls ", " called by ", " invokes ", " invoked by ", " imports ",
    " imported by ", " delegates to ", " registers ", " registered by ",
    " routes to ", " reads from ", " writes to ", " queries ",
    " authenticates with ", " authorizes ", " sends request to ",
    " publishes ", " consumes ", " transforms ",
)
EXISTENCE_MARKERS = (
    " implement", " support", " contain", " feature", " exist", " use ",
    " implemented", " supported", "where is auth", "where is authentication",
    "هل ", "يستخدم", "موجود", "أين توجد", "وين ",
)
EXISTENCE_STOPWORDS = CLAIM_STOPWORDS | {
    "application", "backend", "codebase", "frontend", "have", "has",
    "implementation", "implement", "implemented", "processing", "project",
    "support", "supported", "repository", "system",
}
CODE_SEMANTIC_GUARANTEE_TOKENS = frozenset({
    "atomic", "collision", "durable", "encrypted", "encryption",
    "guarantee", "guarantees", "inherited", "prototype", "securely",
    "thread-safe", "threadsafe",
})

ARABIC_CLAIM_ALIASES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("طلب", ("request", "requests")),
    ("استجاب", ("response", "responses")),
    ("معالج", ("process", "processing")),
    ("هيكل", ("structure", "structured")),
    ("تنسيق", ("format", "formatting")),
    ("موفر", ("provider", "providers")),
    ("تحقق", ("validate", "validation")),
    ("جلس", ("session",)),
    ("متصفح", ("browser",)),
    ("اتصال", ("connection",)),
    ("يرسل", ("send",)),
    ("يستدعي", ("call", "invoke")),
    ("تستدعي", ("call", "invoke")),
    ("استدع", ("call", "invoke")),
    ("ينفذ", ("execute", "run")),
    ("تنفذ", ("execute", "run")),
    ("يمرر", ("pass", "args")),
    ("تمرر", ("pass", "args")),
    ("ينش", ("create", "build")),
    ("تنش", ("create", "build")),
    ("تهي", ("initialize", "context")),
    ("سياق", ("context",)),
    ("أمر", ("command",)),
    ("يختار", ("choose", "select")),
    ("تختار", ("choose", "select")),
    ("يطبق", ("apply",)),
    ("تطبق", ("apply",)),
    ("يجمع", ("collect",)),
    ("تجمع", ("collect",)),
    ("يحسب", ("calculate",)),
    ("تحسب", ("calculate",)),
    ("مشكل", ("problem", "problems")),
    ("تعليم", ("directive", "directives")),
    ("معطل", ("disable",)),
    ("مفعل", ("enable",)),
    ("مستخدم", ("used", "user")),
    ("تتبع", ("track",)),
    ("تصفي", ("filter",)),
    ("مقارن", ("compare",)),
    ("تضيف", ("add", "push")),
    ("اضاف", ("add", "push")),
    ("قائم", ("list",)),
    ("ترجع", ("return",)),
    ("تعيد", ("return",)),
    ("تحتوي", ("contain",)),
    ("منطقي", ("boolean",)),
    ("صحيح", ("true",)),
    ("خاط", ("false",)),
    ("تطبيع", ("normalize",)),
    ("تحويل", ("convert",)),
    ("مخطط", ("schema",)),
    ("اصدار", ("version",)),
    ("إصدار", ("version",)),
    ("اكتش", ("detect",)),
    ("تستخرج", ("extract", "get")),
    ("يستخرج", ("extract", "get")),
    ("تولد", ("generate",)),
    ("يولد", ("generate",)),
    ("فهرس", ("index", "indices")),
    ("فهارس", ("index", "indices")),
    ("مجموع", ("group", "groups")),
    ("رمز", ("token",)),
)


def _claim_semantic_tokens(text: str) -> set[str]:
    tokens = {
        token.casefold()
        for token in re.findall(r"[A-Za-z_$][A-Za-z0-9_$-]{3,}", text)
        if token.casefold() not in CLAIM_STOPWORDS
    }
    for marker, aliases in ARABIC_CLAIM_ALIASES:
        if marker in text:
            tokens.update(aliases)
    return tokens


def invalid_requested_paths(question: str, known_paths: set[str]) -> list[str]:
    """Return explicit file-like paths that are absent from indexed evidence."""
    return [path for path in explicit_path_mentions(question) if path not in known_paths]


def unsupported_existence_question(question: str, chunks: list[dict]) -> bool:
    """Reject feature-existence guesses when defining terms are absent."""
    lowered = f" {question.lower()} "
    if any(
        chunk.get("exact_symbol_match") is True
        and chunk.get("source_type") == "licensed_source_slice"
        and chunk.get("evidence_direct") is True
        for chunk in chunks
    ):
        # A verified requested implementation closes symbol existence. Its
        # behavior still passes the strict per-claim validator below.
        return False
    if 'readme' in lowered and any(
        term in lowered for term in ('conflict', 'stronger', 'implementation')
    ):
        return False
    if not any(marker in lowered for marker in EXISTENCE_MARKERS):
        return False
    if any(
        marker in lowered
        for marker in (
            " architecture ", " command dispatch ", " configuration ",
            " data flow ", " main components ", " routing ",
        )
    ):
        return False
    if "where is authentication" in lowered or "where is auth" in lowered:
        auth_terms = ("auth", "login", "token", "session", "credential")
        for chunk in chunks:
            source_type = str(chunk.get("source_type") or "implementation")
            structured_auth = (
                chunk.get("structured_evidence")
                and chunk.get("semantic_state") == "semantically_verified"
                and source_type in {
                    "cross_cutting_concern", "verified_relationship",
                    "semantic_component", "verified_interface",
                }
            )
            if source_type != "implementation" and not structured_auth:
                continue
            path = str(chunk.get("file_path") or "").lower()
            raw_symbols = chunk.get("symbols") or []
            if isinstance(raw_symbols, str):
                raw_symbols = [raw_symbols]
            symbols = [str(symbol).lower() for symbol in raw_symbols]
            if any(term in path for term in auth_terms) or any(
                term in symbol for symbol in symbols for term in auth_terms
            ):
                return False
        return True
    terms = {
        token.lower()
        for token in re.findall(r"[A-Za-z_$][A-Za-z0-9_$-]{3,}", question)
        if token.lower() not in EXISTENCE_STOPWORDS
    }
    if not terms:
        return False
    evidence = "\n".join(
        f"{chunk.get('file_path', '')}\n{chunk.get('text', '')}".lower()
        for chunk in chunks
    )
    return any(term not in evidence for term in terms)


def validate_claim_sources(
    claims: object,
    chunks: list[dict],
    known_paths: set[str],
    *,
    intent: str = "",
    context: dict | None = None,
    requested_file_paths: set[str] | None = None,
    evidence_bindings: dict[str, dict] | None = None,
    query_mode: str = "",
) -> tuple[str, list[str]]:
    """Validate claims against the smallest directly relevant source set."""
    if not isinstance(claims, list):
        return "", []

    text_by_path: dict[str, str] = {}
    metadata_by_path: dict[str, list[dict]] = {}
    for chunk in chunks:
        path = normalize_repo_path(chunk.get("file_path"))
        if path in known_paths:
            text_by_path[path] = (
                f"{text_by_path.get(path, '')}\n{chunk.get('text', '')}"
            ).lower()
            metadata_by_path.setdefault(path, []).append(chunk)

    context = context or {}
    primary_paths = {
        normalize_repo_path(path)
        for path in (requested_file_paths or set())
        if normalize_repo_path(path) in known_paths
    }
    verified_edges: list[tuple[str, str, str, str, str]] = []

    def mode_record_allowed(chunk: dict) -> bool:
        if query_mode == "code_behavior":
            return bool(
                str(chunk.get("source_type") or "") in {
                    "licensed_source_slice", "verified_relationship", "verified_symbol",
                }
                and chunk.get("evidence_direct") is True
                and int(chunk.get("line_start", 0) or 0) > 0
            )
        if query_mode == "architecture":
            return bool(
                str(chunk.get("source_type") or "") in {
                    "architecture_closure_step",
                    "cross_cutting_concern", "runtime_unit", "semantic_component",
                    "structural_anchor", "verified_capability", "verified_interface",
                    "verified_relationship",
                }
                and chunk.get("structured_evidence") is True
                and chunk.get("semantic_state") == "semantically_verified"
                and chunk.get("evidence_direct") is True
                and (
                    chunk.get("on_demand_verified") is not True
                    or (
                        chunk.get("source_type") == "architecture_closure_step"
                        and chunk.get("architecture_closure_verified") is True
                        and chunk.get("architecture_chain_complete") is True
                    )
                )
                and int(chunk.get("line_start", 0) or 0) > 0
            )
        return True

    def component_claim_supported(text: str, path: str) -> bool:
        """A coarse question intent cannot override the claim's actual proof."""
        claim_tokens = _claim_semantic_tokens(text)
        for record in metadata_by_path.get(path, []):
            if (record.get("source_type") != "semantic_component"
                    or not mode_record_allowed(record)
                    or record.get("semantic_state") != "semantically_verified"
                    or not record.get("structured_evidence")
                    or record.get("evidence_direct") is not True):
                continue
            identifiers = set(re.findall(r"[a-z][a-z0-9_]{2,}", str(record.get("symbol") or "").casefold()))
            evidence_tokens = _claim_semantic_tokens(str(record.get("text") or ""))
            if len((claim_tokens & evidence_tokens) - identifiers) >= 2:
                return True
        return False

    def relation_family(value: object) -> str:
        relation = str(value or "").casefold().replace("-", "_").replace(" ", "_")
        if relation in {"imports", "import", "internal_import", "resolved_internal_import"}:
            return "import"
        if relation in {
            "calls", "call", "invokes", "invoke", "delegates_to",
            "handler_invocation", "service_invocation",
        }:
            return "invocation"
        if relation in {"routes_to", "route_registration", "registers_route"}:
            return "routing"
        if relation in {"reads_from", "database_read", "queries", "query"}:
            return "read"
        if relation in {"writes_to", "database_write"}:
            return "write"
        if relation in {"auth_usage", "authenticates_with", "authorizes"}:
            return "authentication"
        if relation in {"config_read", "loads_config_from", "reads_env"}:
            return "configuration"
        if relation in {
            "external_api_call", "external_http_call", "sends_request_to",
            "external_service_call",
        }:
            return "network"
        if relation in {"event_publication", "publishes"}:
            return "publish"
        if relation in {"event_handling", "consumes"}:
            return "consume"
        if relation in {
            "module_registration", "workflow_registration", "plugin_registration",
            "middleware_registration", "command_registration", "registers",
        }:
            return "registration"
        if relation == "delegates_to_native_runtime":
            return "native_delegation"
        if relation == "transforms":
            return "transform"
        return relation

    def add_edge(
        source: str,
        target: str,
        relationship: object,
        source_symbol: object = "",
        target_symbol: object = "",
    ) -> None:
        edge = (
            source,
            target,
            relation_family(relationship),
            str(source_symbol or ""),
            str(target_symbol or ""),
        )
        if (
            source in known_paths
            and (target in known_paths or target.startswith("external:"))
            and edge not in verified_edges
        ):
            verified_edges.append(edge)

    for chunk in chunks:
        if not isinstance(chunk, dict):
            continue
        if (
            chunk.get("structured_evidence")
            and chunk.get("semantic_state") == "semantically_verified"
            and chunk.get("evidence_direct") is True
        ):
            source = normalize_repo_path(chunk.get("file_path"))
            target = normalize_repo_path(chunk.get("relationship_target_path"))
            if not target and chunk.get("relationship_target"):
                target = f"external:{str(chunk.get('relationship_target')).strip()}"
            add_edge(
                source,
                target,
                chunk.get("relationship_type"),
                chunk.get("symbol"),
                chunk.get("relationship_target"),
            )
    # For an exact cross-file lookup the full scoped import registry can prove
    # a direct file relationship even when compact prompt selection omitted the
    # neighboring record. Architecture and execution claims, however, require
    # the exact semantic evidence record to be present in ``chunks`` so their
    # final citation cannot drift to a same-path preview.
    if intent in {"cross_file_relationship", "exact_file"}:
        relationships = context.get("import_relationships") or context.get(
            "import_relationships_sample"
        ) or []
        if isinstance(relationships, list):
            for edge in relationships[:60]:
                if not isinstance(edge, dict) or edge.get("resolved") is False:
                    continue
                source = normalize_repo_path(edge.get("source"))
                target = normalize_repo_path(edge.get("target"))
                if str(edge.get("type") or "internal_import") not in {
                    "internal_import", "resolved_internal_import", "import",
                }:
                    continue
                add_edge(source, target, "imports")

    def source_rank(path: str) -> tuple[int, str]:
        kinds = {
            str(chunk.get("source_type") or "implementation")
            for chunk in metadata_by_path.get(path, [])
        }
        tier = (
            0 if "implementation" in kinds
            else 1 if "configuration" in kinds
            else 2 if "manifest" in kinds
            else 3
        )
        return tier, path

    def claim_relation(text: str) -> tuple[str, bool]:
        lowered = f" {text.lower()} "
        checks = (
            (" imported by ", "import", True),
            (" called by ", "invocation", True),
            (" invoked by ", "invocation", True),
            (" registered by ", "registration", True),
            (" imports ", "import", False),
            (" calls ", "invocation", False),
            (" invokes ", "invocation", False),
            (" delegates to ", "invocation", False),
            (" dispatches to ", "invocation", False),
            (" forwards to ", "invocation", False),
            (" chooses ", "invocation", False),
            (" routes to ", "routing", False),
            (" routes through ", "routing", False),
            (" registers ", "registration", False),
            (" reads from ", "read", False),
            (" queries ", "read", False),
            (" writes to ", "write", False),
            (" authenticates with ", "authentication", False),
            (" authorizes ", "authentication", False),
            (" sends request to ", "network", False),
            (" publishes ", "publish", False),
            (" consumes ", "consume", False),
            (" transforms ", "transform", False),
            (" يستدعي ", "invocation", False),
            (" تستدعي ", "invocation", False),
            (" باستدعاء ", "invocation", False),
            (" استدعاء ", "invocation", False),
            (" يسجّل ", "registration", False),
            (" يسجل ", "registration", False),
            (" يربط ", "registration", False),
            (" يوجّه ", "routing", False),
            (" يوجه ", "routing", False),
        )
        for marker, family, inverse in checks:
            if marker == " queries " and any(
                phrase in lowered
                for phrase in (" sql queries ", " clickhouse queries ")
            ):
                continue
            if marker in lowered:
                return family, inverse
        return "", False

    def matching_edges(text: str, paths: list[str]) -> list[tuple[str, str, str, str, str]]:
        family, inverse = claim_relation(text)
        lowered = f" {text.casefold()} "
        mentioned = [
            path for path in explicit_path_mentions(text)
            if path in known_paths
        ]
        unique_mentioned = list(dict.fromkeys(mentioned))
        semantic_relationship_wording = (
            (intent in {
                "architecture", "cross_file_relationship", "routing",
                "execution_data_flow",
            } or query_mode == "architecture")
            and bool(paths)
            and any(marker in lowered for marker in (
                " connect", " dispatch", " flow", " routing", " through ",
                " hand", " forward",
            ))
        )
        requires_edge = bool(family) or semantic_relationship_wording or (
            (intent in {"cross_file_relationship", "routing", "execution_data_flow"}
             or query_mode == "architecture")
            and len(unique_mentioned) >= 2
        )
        if not requires_edge:
            return []

        if len(unique_mentioned) >= 2:
            claimed_source, claimed_target = unique_mentioned[:2]
            if inverse:
                claimed_source, claimed_target = claimed_target, claimed_source
            return [
                edge for edge in verified_edges
                if edge[0] == claimed_source
                and edge[1] == claimed_target
                and (not family or edge[2] == family)
                and not (
                    intent in {"architecture", "execution_data_flow", "routing"}
                    and edge[2] == "import"
                )
            ]

        identifiers = {
            token.lower()
            for token in re.findall(r"[A-Za-z_$][A-Za-z0-9_$-]{2,}", text)
            if token.lower() not in CLAIM_STOPWORDS
        }
        matches: list[tuple[str, str, str, str, str]] = []
        for edge in verified_edges:
            source, target, edge_family, source_symbol, target_symbol = edge
            if intent in {
                "architecture", "execution_data_flow", "routing",
            } and edge_family == "import":
                continue
            if family and edge_family != family:
                continue
            if source not in paths and target not in paths:
                continue
            other = target if source in paths else source
            basename = other.rsplit("/", 1)[-1].split(".", 1)[0].lower()
            symbols = {
                token.casefold()
                for value in (source_symbol, target_symbol)
                if value
                for token in re.findall(
                    r"[A-Za-z_$][A-Za-z0-9_$-]{2,}", value
                )
            }
            if (basename and basename in identifiers) or symbols.intersection(identifiers):
                matches.append(edge)
        return matches

    def relationship_supported(text: str, paths: list[str]) -> bool:
        family, inverse = claim_relation(text)
        lowered = f" {text.casefold()} "
        mentioned = set(explicit_path_mentions(text)).intersection(known_paths)
        anchor_statement = any(marker in lowered for marker in (
            " begins at ", " starts at ", " entry point ", " public interface ",
        ))
        anchor_evidence = any(
            chunk.get("structured_evidence")
            and chunk.get("source_type") in {"structural_anchor", "verified_interface"}
            for path in paths
            for chunk in metadata_by_path.get(path, [])
        )
        anchor_flow_wording = any(marker in lowered for marker in (
            " from the verified public entry", " from the public entry",
            " entry point through ", " entry reaches ",
            " command-line entry reaches ", " moves from the verified ",
        ))
        if anchor_flow_wording and len(mentioned) < 2:
            return False
        semantic_relationship_wording = (
            intent in {
                "architecture", "cross_file_relationship", "routing",
                "execution_data_flow",
            }
            and bool(paths)
            and any(marker in lowered for marker in (
                " connect", " dispatch", " flow", " routing", " through ",
                " hand", " forward",
            ))
        )
        requires_edge = bool(family) or semantic_relationship_wording or (
            intent in {"cross_file_relationship", "routing", "execution_data_flow"}
            and len(mentioned) >= 2
        )
        direct_code_call = False
        if query_mode == "code_behavior" and family == "invocation" and not inverse:
            claim_identifiers = {
                token.casefold()
                for token in re.findall(r"[A-Za-z_$][A-Za-z0-9_$]{2,}", text)
                if token.casefold() not in CLAIM_STOPWORDS
            }
            for path in paths:
                for chunk in metadata_by_path.get(path, []):
                    if chunk.get("source_type") != "licensed_source_slice":
                        continue
                    source = str(chunk.get("text") or "")
                    if any(
                        re.search(rf"\b{re.escape(identifier)}\s*\(", source, re.IGNORECASE)
                        for identifier in claim_identifiers
                    ):
                        direct_code_call = True
                        break
                if direct_code_call:
                    break
        return (
            not requires_edge
            or bool(matching_edges(text, paths))
            or direct_code_call
            or (not family and anchor_statement and anchor_evidence)
        )

    def infer_paths(text: str) -> list[str]:
        lowered = text.casefold()
        if intent == "general_repository_purpose" and not any(
            marker in lowered for marker in (
                " located ", " path ", " file ", " line ", " implemented ",
            )
        ):
            claim_tokens = {
                token for token in re.findall(r"[a-z][a-z0-9_-]{3,}", lowered)
                if token not in CLAIM_STOPWORDS
            }
            candidates: list[tuple[int, str]] = []
            for path, chunks_for_path in metadata_by_path.items():
                if not any(
                    chunk.get("source_type") == "repository_identity"
                    and chunk.get("structured_evidence")
                    for chunk in chunks_for_path
                ):
                    continue
                overlap = sum(
                    1 for token in claim_tokens
                    if token in text_by_path.get(path, "")
                )
                if overlap >= 2:
                    candidates.append((-overlap, path))
            return [path for _, path in sorted(candidates)[:1]]
        if intent == "exact_symbol":
            candidates = []
            for path, chunks_for_path in metadata_by_path.items():
                for chunk in chunks_for_path:
                    symbol = str(
                        chunk.get("matched_symbol") or chunk.get("symbol") or ""
                    )
                    if (
                        chunk.get("exact_symbol_match")
                        and symbol
                        and symbol.casefold() in lowered
                    ):
                        candidates.append(path)
                        break
            return list(dict.fromkeys(candidates))[:2]
        matches = matching_edges(text, [])
        return list(dict.fromkeys(
            source for source, _, _, _, _ in matches
            if source in text_by_path
        ))[:1]

    def exact_symbol_support(text: str, path: str) -> bool:
        for chunk in metadata_by_path.get(path, []):
            raw_symbols = chunk.get("symbols") or []
            if isinstance(raw_symbols, str):
                raw_symbols = [raw_symbols]
            symbols = [
                str(chunk.get("matched_symbol") or ""),
                str(chunk.get("symbol") or ""),
                *(str(value) for value in raw_symbols),
            ]
            if any(symbol and symbol in text for symbol in symbols):
                return True
        return False

    def technology_support(tokens: set[str], path: str) -> bool:
        if intent != "technology_usage":
            return False
        evidence = text_by_path[path]
        implementation = any(
            str(chunk.get("source_type") or "implementation") == "implementation"
            for chunk in metadata_by_path.get(path, [])
        )
        active_marker = any(
            marker in evidence for marker in ("import ", "from ", "require(", "use ")
        )
        return implementation and active_marker and any(
            token in evidence for token in tokens
        )

    def semantic_role_supported(
        text: str,
        path: str,
        relation_matches: list[tuple[str, str, str, str, str]],
    ) -> bool:
        """Require a typed evidence record for architectural meaning.

        A real path and overlapping prose can prove location or definition, but
        cannot by themselves prove that the file is a primary runtime, router,
        auth boundary, data layer, or network boundary.
        """
        lowered = f" {text.casefold()} "
        chunks_for_path = metadata_by_path.get(path, [])
        if query_mode == "code_behavior" and not any(
            marker in lowered for marker in (
                " is responsible ", " serves as ", " acts as ", " component ",
                " data layer ", " persistence layer ", " auth boundary ",
                " routing layer ", " primary runtime ",
            )
        ):
            # Concrete behavior is licensed by the exact implementation and
            # relationship checks. Architectural role language still requires
            # a typed semantic record below.
            return True
        types = {
            str(chunk.get("source_type") or "") for chunk in chunks_for_path
            if chunk.get("structured_evidence")
        }
        if relation_matches:
            return True
        if intent == "general_repository_purpose":
            architectural = any(marker in lowered for marker in (
                " primary runtime", " runtime surface", " product surface",
                " delivers it", " deployable", " server runtime",
            ))
            if architectural:
                runtime_records = [
                    chunk for chunk in chunks_for_path
                    if chunk.get("source_type") == "runtime_unit"
                ]
                if not runtime_records:
                    return False
                if any(
                    marker in lowered
                    for marker in (" primary ", " runtime surface", " delivers it")
                ) and not any(
                    "primary" in str(chunk.get("text") or "").casefold()
                    for chunk in runtime_records
                ):
                    return False
            else:
                return "repository_identity" in types or component_claim_supported(text, path)
        contracts = (
            (
                (" routing", " router", " route handling", " routes request"),
                {"verified_interface", "verified_relationship", "semantic_component"},
                {"routing"},
            ),
            (
                (" authentication", " authenticate", " authorization", " session guard"),
                {"cross_cutting_concern", "verified_relationship", "semantic_component"},
                {"authentication"},
            ),
            (
                (" persistence", " database", " data layer", " stores ", " queries "),
                {"cross_cutting_concern", "verified_relationship", "semantic_component"},
                {"read", "write"},
            ),
            (
                (" sends request", " external service", " network request"),
                {"cross_cutting_concern", "verified_relationship", "semantic_component"},
                {"network"},
            ),
        )
        for markers, allowed_types, edge_families in contracts:
            if not any(marker in lowered for marker in markers):
                continue
            if not types.intersection(allowed_types):
                return False
            relationship_chunks = [
                chunk for chunk in chunks_for_path
                if chunk.get("source_type") == "verified_relationship"
            ]
            if relationship_chunks and not any(
                relation_family(chunk.get("relationship_type")) in edge_families
                for chunk in relationship_chunks
            ):
                return False
        return True

    def binding_score(
        text: str,
        path: str,
        chunk: dict,
    ) -> tuple[int, int, int, int, int, int]:
        lowered = text.casefold()
        symbol = str(chunk.get("matched_symbol") or chunk.get("symbol") or "")
        target = str(chunk.get("relationship_target") or "")
        target_path = normalize_repo_path(chunk.get("relationship_target_path"))
        relation, _ = claim_relation(text)
        chunk_relation = relation_family(chunk.get("relationship_type"))
        target_identifiers = re.findall(
            r"[A-Za-z_$][A-Za-z0-9_$-]{2,}", target
        )
        target_leaf = target_identifiers[-1] if target_identifiers else ""
        endpoint_match = bool(
            target_leaf and target_leaf.casefold() in lowered
        )
        claim_tokens = _claim_semantic_tokens(text)
        chunk_tokens = {
            token.casefold() for token in re.findall(
                r"[A-Za-z_$][A-Za-z0-9_$-]{2,}", str(chunk.get("text") or "")
            )
        }
        source_type = str(chunk.get("source_type") or "")
        return (
            2 if relation and chunk_relation == relation and endpoint_match
            else 1 if relation and endpoint_match else 0,
            2 if not relation and source_type == "licensed_source_slice"
            else 1 if relation and source_type == "verified_relationship"
            else 0,
            1 if target_path and target_path.casefold() in lowered else 0,
            max(
                len(value) for value in (symbol, target)
                if value and value.casefold() in lowered
            ) if any(
                value and value.casefold() in lowered for value in (symbol, target)
            ) else 0,
            len(claim_tokens.intersection(chunk_tokens)),
            1 if int(chunk.get("line_start", 0) or 0) else 0,
        )

    def bind_evidence(text: str, path: str) -> None:
        if evidence_bindings is None:
            return
        candidates = [
            chunk for chunk in metadata_by_path.get(path, [])
            if mode_record_allowed(chunk)
        ]
        if not candidates:
            return
        claim_family, _ = claim_relation(text)
        lowered = text.casefold()
        claim_tokens = _claim_semantic_tokens(text)
        implementation_candidates = [
            candidate for candidate in candidates
            if candidate.get("source_type") == "licensed_source_slice"
        ]
        strong_implementations: list[dict] = []
        for candidate in implementation_candidates:
            candidate_text = str(candidate.get("text") or "").casefold()
            candidate_tokens = {
                token.casefold() for token in re.findall(
                    r"[A-Za-z_$][A-Za-z0-9_$-]{2,}", candidate_text
                )
            }
            target = str(candidate.get("relationship_target") or "")
            target_leaf = target.rsplit(".", 1)[-1].casefold()
            if (
                len(claim_tokens.intersection(candidate_tokens)) >= 2
                or target_leaf and target_leaf in lowered and target_leaf in candidate_text
            ):
                strong_implementations.append(candidate)
        relationship_candidates = []
        if claim_family:
            for candidate in candidates:
                target = str(candidate.get("relationship_target") or "")
                target_identifiers = re.findall(
                    r"[A-Za-z_$][A-Za-z0-9_$-]{2,}", target
                )
                target_leaf = target_identifiers[-1] if target_identifiers else ""
                if (
                    candidate.get("source_type") == "verified_relationship"
                    and relation_family(candidate.get("relationship_type"))
                    == claim_family
                    and target_leaf
                    and target_leaf.casefold() in lowered
                ):
                    relationship_candidates.append(candidate)
        # A complete requested implementation is the strongest citation owner
        # when it contains the behavior asserted by the claim. Relationship
        # records remain available for claims whose semantics are licensed only
        # by a narrow, exact edge.
        chosen_records = (
            [max(
                strong_implementations,
                key=lambda chunk: binding_score(text, path, chunk),
            )]
            if strong_implementations
            else relationship_candidates[:3] or [
                max(candidates, key=lambda chunk: binding_score(text, path, chunk))
            ]
        )
        for chosen in chosen_records:
            existing = evidence_bindings.get(path)
            binding = {**chosen, "_claim_text": text}
            existing_bindings = []
            if isinstance(existing, dict):
                existing_bindings = list(existing.get("_bindings") or [existing])
            binding_key = (
                str(binding.get("evidence_id") or ""),
                int(binding.get("line_start", 0) or 0),
                int(binding.get("line_end", 0) or 0),
                str(binding.get("source_type") or ""),
            )
            if not any(
                (
                    str(item.get("evidence_id") or ""),
                    int(item.get("line_start", 0) or 0),
                    int(item.get("line_end", 0) or 0),
                    str(item.get("source_type") or ""),
                ) == binding_key
                for item in existing_bindings
                if isinstance(item, dict)
            ):
                existing_bindings.append(binding)
            if existing is None or binding_score(text, path, chosen) > binding_score(
                str(existing.get("_claim_text") or ""), path, existing
            ):
                evidence_bindings[path] = {
                    **binding,
                    "_bindings": existing_bindings,
                }
            elif isinstance(existing, dict):
                evidence_bindings[path] = {
                    **existing,
                    "_bindings": existing_bindings,
                }

    kept: list[str] = []
    supporting_paths: list[str] = []
    for raw in claims[:12]:
        if not isinstance(raw, dict):
            continue
        text = str(raw.get("text") or "").strip()
        raw_source_paths = raw.get("source_paths") or []
        declared_paths = valid_paths(raw_source_paths, known_paths)
        if not declared_paths:
            # Models occasionally preserve the prompt's ``path:line-line``
            # evidence location in ``source_paths``. The suffix is not part of
            # the path; only retain it when the stripped path is known.
            declared_paths = valid_paths(
                [
                    re.sub(r":\d+(?:-\d+)?$", "", str(value).strip())
                    for value in raw_source_paths
                ],
                known_paths,
            )
        if not declared_paths:
            declared_paths = infer_paths(text)
        if intent == "general_repository_purpose" and not any(
            path.casefold() in text.casefold() for path in declared_paths
        ) and not any(component_claim_supported(text, path) for path in declared_paths):
            grounded_identity_paths = [
                path
                for path, records in metadata_by_path.items()
                if any(
                    record.get("source_type") == "repository_identity"
                    and record.get("structured_evidence")
                    and int(record.get("line_start", 0) or 0) > 0
                    for record in records
                )
            ]
            if grounded_identity_paths and not any(
                int(record.get("line_start", 0) or 0) > 0
                for path in declared_paths
                for record in metadata_by_path.get(path, [])
                if record.get("source_type") == "repository_identity"
            ):
                declared_paths = sorted(
                    grounded_identity_paths,
                    key=lambda path: (
                        -sum(
                            token in text_by_path.get(path, "")
                            for token in re.findall(r"[a-z][a-z0-9_-]{3,}", text.casefold())
                            if token not in CLAIM_STOPWORDS
                        ),
                        path,
                    ),
                )[:1]
        evidence_paths = [
            path for path in declared_paths
            if path in text_by_path
            and any(mode_record_allowed(item) for item in metadata_by_path.get(path, []))
        ]
        if not text or not evidence_paths or invalid_path_mentions(text, known_paths):
            continue
        if query_mode == "code_behavior":
            guarantee_terms = CODE_SEMANTIC_GUARANTEE_TOKENS.intersection(
                token.casefold()
                for token in re.findall(r"[A-Za-z_$][A-Za-z0-9_$-]{3,}", text)
            )
            direct_text = "\n".join(
                str(item.get("text") or "").casefold()
                for path in evidence_paths
                for item in metadata_by_path.get(path, [])
                if item.get("source_type") == "licensed_source_slice"
            )
            if any(term not in direct_text for term in guarantee_terms):
                continue
        if query_mode == "architecture" and any(
            item.get("source_type") == "architecture_closure_step"
            for path in evidence_paths
            for item in metadata_by_path.get(path, [])
        ):
            # A Phase 10I claim binds only to the exact complete-chain step on
            # its declared source path. Both relationship endpoints must be
            # named (the synthetic module node is the sole exception), and a
            # relationship verb, when present, must match the typed edge.
            claim_family, _ = claim_relation(text)
            exact_closure_paths: list[str] = []
            lowered_claim = text.casefold()
            for path in evidence_paths:
                for record in metadata_by_path.get(path, []):
                    if not mode_record_allowed(record) or record.get(
                        "source_type"
                    ) != "architecture_closure_step":
                        continue
                    source_symbol = str(record.get("symbol") or "")
                    target_symbol = str(record.get("relationship_target") or "")
                    target_leaf = target_symbol.rsplit(".", 1)[-1]
                    source_named = (
                        source_symbol == "<module>"
                        or source_symbol.casefold() in lowered_claim
                    )
                    target_named = bool(
                        target_leaf and target_leaf.casefold() in lowered_claim
                    )
                    record_family = relation_family(record.get("relationship_type"))
                    family_matches = not claim_family or claim_family == record_family
                    if source_named and target_named and family_matches:
                        exact_closure_paths.append(path)
                        break
            if exact_closure_paths:
                kept.append(text)
                for path in dict.fromkeys(exact_closure_paths):
                    if path not in supporting_paths and len(supporting_paths) < 5:
                        supporting_paths.append(path)
                    bind_evidence(text, path)
            # Never fall back to generic path/token licensing when a claim
            # declares a closure-step source but fails its endpoint contract.
            continue
        claim_tokens = _claim_semantic_tokens(text)
        relationship_claim = any(
            marker in f" {text.lower()} " for marker in RELATIONSHIP_MARKERS
        )
        if not relationship_supported(text, declared_paths):
            continue
        relation_matches = matching_edges(text, declared_paths)
        conditional_matches = [record for path in evidence_paths for record in metadata_by_path.get(path, [])
                               if record.get("conditional") is True
                               and record.get("source_type") == "verified_relationship"
                               and str(record.get("symbol") or "").casefold() in text.casefold()
                               and str(record.get("relationship_target") or "").casefold() in text.casefold()]
        if conditional_matches and not re.search(
            r"\b(?:when|if|unless|provided|conditional|optionally|configured)\b", text, re.IGNORECASE
        ):
            continue
        if conditional_matches and re.search(r"\b(?:always|unconditionally|every execution)\b", text, re.IGNORECASE):
            continue
        if intent == "execution_data_flow" and not relation_matches:
            anchor_evidence = any(
                chunk.get("structured_evidence")
                and chunk.get("source_type") in {
                    "structural_anchor", "verified_interface",
                }
                for path in evidence_paths
                for chunk in metadata_by_path.get(path, [])
            )
            anchor_statement = any(
                marker in f" {text.casefold()} "
                for marker in (
                    " begins at ", " starts at ", " entry point ",
                    " public interface ",
                )
            )
            if not (anchor_evidence and anchor_statement):
                continue
        relevant_paths: list[str] = []
        for path in sorted(
            evidence_paths,
            key=lambda value: (
                0 if value in primary_paths else 1,
                source_rank(value),
            ),
        ):
            if intent == "general_repository_purpose" and not component_claim_supported(text, path) and not any(
                chunk.get("structured_evidence")
                and chunk.get("source_type") in {
                    "repository_identity", "runtime_unit",
                    "structural_anchor", "verified_capability",
                }
                for chunk in metadata_by_path.get(path, [])
            ):
                continue
            evidence = text_by_path[path]
            overlap = {token for token in claim_tokens if token in evidence}
            path_mentioned = path.lower() in text.lower()
            symbol_supported = exact_symbol_support(text, path)
            direct_technology = technology_support(claim_tokens, path)
            threshold = (
                1
                if path_mentioned or (
                    query_mode == "code_behavior"
                    and bool(re.search(r"[\u0600-\u06ff]", text))
                )
                else 2
            )
            mode_semantic_support = True
            direct_semantic_overlap = 0
            if query_mode == "code_behavior":
                direct_records = [
                    item for item in metadata_by_path.get(path, [])
                    if mode_record_allowed(item)
                ]
                has_raw_slice = any(
                    item.get("source_type") == "licensed_source_slice"
                    for item in direct_records
                )
                record_identifiers: set[str] = set()
                for item in direct_records:
                    values = [item.get("matched_symbol"), item.get("symbol")]
                    raw_symbols = item.get("symbols") or []
                    values.extend(
                        [raw_symbols]
                        if isinstance(raw_symbols, str)
                        else raw_symbols
                    )
                    for value in values:
                        if value:
                            record_identifiers.update(
                                token.casefold()
                                for token in re.findall(
                                    r"[A-Za-z_$][A-Za-z0-9_$-]{2,}",
                                    str(value),
                                )
                            )
                raw_slice_tokens = {
                    token.casefold()
                    for item in direct_records
                    if item.get("source_type") == "licensed_source_slice"
                    for token in re.findall(
                        r"[A-Za-z_$][A-Za-z0-9_$-]{2,}",
                        str(item.get("text") or ""),
                    )
                }
                raw_slice_semantic_overlap = {
                    token for token in claim_tokens.difference(record_identifiers)
                    if any(
                        token == raw_token
                        or (
                            min(len(token), len(raw_token)) >= 4
                            and (
                                token.rstrip("s") in raw_token.rstrip("s")
                                or raw_token.rstrip("s") in token.rstrip("s")
                            )
                        )
                        for raw_token in raw_slice_tokens
                    )
                }
                direct_semantic_overlap = len(raw_slice_semantic_overlap)
                definition_only = any(marker in f" {text.casefold()} " for marker in (
                    " defined ", " declared ", " located ", " at line ",
                ))
                inheritance_direct = bool(
                    has_raw_slice
                    and any(marker in f" {text.casefold()} " for marker in (
                        " inherits ", " extends ",
                    ))
                    and len(overlap) >= 2
                )
                mode_semantic_support = bool(
                    relation_matches
                    or definition_only and symbol_supported
                    or inheritance_direct
                    or has_raw_slice and len(raw_slice_semantic_overlap) >= 2
                    or (
                        has_raw_slice
                        and bool(re.search(r"[\u0600-\u06ff]", text))
                        and len(raw_slice_semantic_overlap) >= 1
                    )
                )
            elif query_mode == "architecture":
                mode_semantic_support = bool(
                    relation_matches
                    or len(overlap) >= 2
                    and any(
                        mode_record_allowed(item)
                        for item in metadata_by_path.get(path, [])
                    )
                )
            if mode_semantic_support and (
                symbol_supported
                or direct_technology
                or len(overlap) >= threshold
                or query_mode == "code_behavior"
                and direct_semantic_overlap >= threshold
            ):
                relevant_paths.append(path)
            if len(relevant_paths) >= 2:
                break
        if not relevant_paths:
            # A semantically verified edge is itself sufficient evidence for a
            # faithful paraphrase of that relationship.  Cite the source side,
            # where the directional syntax was observed.
            relevant_paths = list(dict.fromkeys(
                source for source, _, _, _, _ in relation_matches
                if source in text_by_path
            ))[:1]
            if not relevant_paths:
                continue
        relevant_paths = [
            path for path in relevant_paths
            if semantic_role_supported(text, path, relation_matches)
        ]
        if not relevant_paths:
            continue
        if intent == "exact_file" and primary_paths:
            primary_relevant = [
                path for path in relevant_paths if path in primary_paths
            ]
            if not primary_relevant:
                # An exact-file answer should not drift into facts supported
                # only by a neighboring file.
                continue
            if relationship_claim:
                relevant_paths = [
                    *primary_relevant[:1],
                    *[
                        path
                        for path in relevant_paths
                        if path not in primary_paths
                    ][:1],
                ]
            else:
                relevant_paths = primary_relevant[:1]
        kept.append(text)
        for path in relevant_paths:
            if path not in supporting_paths and len(supporting_paths) < 3:
                supporting_paths.append(path)
            bind_evidence(text, path)

    return " ".join(kept), supporting_paths

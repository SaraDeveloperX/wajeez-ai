"""Retired lexical proof experiment, retained only for historical regressions.
Production must not import this module.
"""
from __future__ import annotations
import re
from app.analyzers.evidence import normalize_repo_path
from app.analyzers.query_modes import QueryContract
from app.analyzers.retrieval_grounding import requested_paths, requested_symbols
from app.schemas.analyze_schema import ChatSource

def _behavior_required_identifiers(
    question: str,
    query_contract: QueryContract | None = None,
) -> tuple[str, ...]:
    """Return explicit condition identifiers that answer prose must preserve."""
    requested = {value.casefold() for value in requested_symbols(question)}
    paths = {value.casefold() for value in requested_paths(question, set())}
    candidates = re.findall(r"\b[A-Za-z_$][A-Za-z0-9_$]*\b", question)
    required: list[str] = []
    for value in candidates:
        lowered = value.casefold()
        technical = (
            "_" in value
            or any(character.isupper() for character in value[1:])
            or (value.isupper() and len(value) > 1)
        )
        if (
            technical
            and lowered not in requested
            and lowered not in paths
            and value not in required
        ):
            required.append(value)
    contract_identifiers = (
        value
        for point in query_contract.behavior_points
        for value in point.identifiers
    ) if query_contract else ()
    return tuple(dict.fromkeys([*contract_identifiers, *required]))[:12]


def _behavior_contract_satisfied(
    result: dict,
    grounded_answer: str,
    question: str,
    query_contract: QueryContract | None = None,
) -> bool:
    if result.get("coverage_complete") is not True:
        return False
    lowered_answer = grounded_answer.casefold()
    return all(
        re.search(rf"(?<![A-Za-z0-9_$]){re.escape(value.casefold())}(?![A-Za-z0-9_$])", lowered_answer)
        for value in _behavior_required_identifiers(question, query_contract)
    )


def _normalized_code_fragment(value: object) -> str:
    text = str(value or "").strip().strip("`")
    text = re.sub(r"(?m)^\s*\d+:\s?", "", text)
    return re.sub(r"\s+", " ", text).strip()


def _inline_code_fragment(value: str) -> str:
    return value.replace("`", "\\`")


def _proof_match_key(value: str) -> str:
    return re.sub(r"\s+", "", value)


def _validated_behavior_proof(
    result: dict,
    query_contract: QueryContract,
    chunks: list[dict],
    behavior_binding: dict,
) -> tuple[str, list[ChatSource], list[dict], bool] | None:
    """Turn an exact source proof into the only retained behavior claims.

    Model prose is never retained. Every emitted proof is copied from a
    verified line range inside the one bound implementation, and every typed
    behavior point must satisfy its deterministic proof cardinality.
    """
    if not query_contract.behavior_points:
        return None
    raw_proofs = result.get("behavior_proof")
    if not isinstance(raw_proofs, list):
        return None
    expected = {point.point_id: point for point in query_contract.behavior_points}
    if not raw_proofs or len(raw_proofs) > max(32, len(expected) * 8):
        return None
    primary = next((
        chunk for chunk in chunks
        if chunk.get("behavior_primary") is True
        and chunk.get("behavior_binding_id") == behavior_binding.get("behavior_binding_id")
        and chunk.get("source_type") == "licensed_source_slice"
    ), None)
    if primary is None:
        return None
    owner_path = normalize_repo_path(behavior_binding.get("behavior_owner_path"))
    owner_symbol = str(behavior_binding.get("behavior_owner_symbol") or "")
    source_lines: dict[int, str] = {}
    for raw_line in str(primary.get("text") or "").splitlines():
        match = re.match(r"\s*(\d+):\s?(.*)$", raw_line)
        if match:
            source_lines[int(match.group(1))] = match.group(2)
    if not source_lines or not owner_path or not owner_symbol:
        return None

    ordered_lines = sorted(source_lines)

    def reported_range(proof: dict) -> tuple[int, int] | None:
        try:
            start = int(proof.get("line_start") or 0)
            end = int(proof.get("line_end") or 0)
        except (TypeError, ValueError):
            return None
        if (
            start <= 0
            or end < start
            or end - start > 120
            or any(line not in source_lines for line in range(start, end + 1))
        ):
            return None
        return start, end

    def expand_python_control_flow(start: int, end: int) -> tuple[int, int]:
        control_pattern = re.compile(
            r"^(\s*)(?:async\s+)?(?:if|elif|else|try|except|finally|match|case)\b.*:\s*$"
        )
        anchor = 0
        anchor_indent = 0
        for line in range(end, max(min(ordered_lines) - 1, start - 13), -1):
            match = control_pattern.match(source_lines.get(line, ""))
            if match:
                anchor = line
                anchor_indent = len(match.group(1).expandtabs(8))
                break
        if not anchor:
            return start, end
        anchor_keyword = source_lines[anchor].strip().split(None, 1)[0].rstrip(":")
        if anchor_keyword in {"elif", "else", "except", "finally", "case"}:
            for previous in range(anchor - 1, max(min(ordered_lines) - 1, anchor - 61), -1):
                match = control_pattern.match(source_lines.get(previous, ""))
                if not match or len(match.group(1).expandtabs(8)) != anchor_indent:
                    continue
                anchor = previous
                keyword = source_lines[previous].strip().split(None, 1)[0].rstrip(":")
                if keyword in {"if", "try", "match"}:
                    break
        expanded_end = max(end, anchor)
        sibling_pattern = re.compile(
            r"^(?:elif|else|except|finally|case)\b", re.IGNORECASE
        )
        for line in range(anchor + 1, max(ordered_lines) + 1):
            raw = source_lines.get(line, "")
            stripped = raw.strip()
            if not stripped or stripped.startswith("#"):
                expanded_end = line
                continue
            indent = len(raw) - len(raw.lstrip(" \t"))
            if indent < anchor_indent:
                break
            if indent == anchor_indent and not sibling_pattern.match(stripped):
                break
            expanded_end = line
        if expanded_end - anchor > 120:
            return start, end
        return anchor, expanded_end

    def locate_fragment(fragment: str) -> list[tuple[int, int]]:
        key = _proof_match_key(fragment)
        if not key:
            return []
        matches: list[tuple[int, int]] = []
        for start_index, start in enumerate(ordered_lines):
            parts: list[str] = []
            for end in ordered_lines[start_index:start_index + 61]:
                if end != start + len(parts):
                    break
                parts.append(source_lines[end])
                if key in _proof_match_key(_normalized_code_fragment("\n".join(parts))):
                    matches.append((start, end))
                    break
        return sorted(matches, key=lambda value: (value[1] - value[0], value[0]))

    def code_tokens(value: str) -> list[str]:
        return [
            token.casefold()
            for token in re.findall(
                r"[A-Za-z_$][A-Za-z0-9_$]*|\d+(?:\.\d+)?|"
                r"===|!==|==|!=|<=|>=|&&|\|\||=>|\+=|-=|\*=|/=|[!<>]",
                value,
            )
        ]

    def semantically_matches(point: object, evidence: str) -> bool:
        point_text = str(getattr(point, "text", "") or "")
        identifiers = tuple(getattr(point, "identifiers", ()) or ())
        # Natural-language Arabic labels cannot be independently licensed by
        # source spelling alone. Retain them only when the typed obligation
        # carries an explicit code identifier that the exact-range checks below
        # also require. Unanchored obligations remain visibly unverified.
        if re.search(r"[\u0600-\u06ff]", point_text):
            return bool(identifiers)

        def lexical_tokens(value: str) -> set[str]:
            separated = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", value)
            tokens = re.findall(r"[A-Za-z][A-Za-z0-9]*", separated.replace("_", " "))
            normalized: set[str] = set()
            for token in tokens:
                stem = token.casefold()
                for suffix in ("ingly", "ation", "ments", "ment", "ingly", "ing", "ied", "ed", "es", "s"):
                    if stem.endswith(suffix) and len(stem) - len(suffix) >= 4:
                        stem = stem[: -len(suffix)]
                        break
                normalized.add(stem[:6])
            return normalized

        if identifiers:
            return True
        ignored = {
            "about", "after", "also", "before", "between", "branch", "branches",
            "code", "concrete", "condition", "conditions", "does",
            "each", "every", "generic", "handle", "handles", "how", "input",
            "operation", "operations", "requested", "result", "results", "the",
            "then", "through", "value", "values", "versus", "what", "when",
            "with", "without",
        }
        action_anchors = {
            "apply": {"apply", "assign", "change", "set", "update"},
            "avoid": {"cache", "contains", "has", "if", "load", "not"},
            "carry": {"alias", "attr", "copy", "forward", "init"},
            "choose": {"case", "else", "if", "match", "switch"},
            "clean": {"clear", "cleanup", "discard", "pop", "remove", "unmount"},
            "construct": {"constructor", "new", "return"},
            "create": {"create", "make", "new", "spawn", "startsoon"},
            "derive": {"default", "option", "set"},
            "distinguish": {"case", "catch", "except", "if", "instanceof", "match"},
            "enforce": {"assert", "check", "if", "raise", "throw", "validate"},
            "expand": {"expand", "flatmap", "format", "map"},
            "expose": {"get", "proxy", "return"},
            "initialize": {"assign", "create", "init", "new", "set"},
            "load": {"fetch", "load", "read"},
            "produce": {"construct", "create", "new", "return"},
            "raise": {"raise", "throw"},
            "recover": {"cancel", "catch", "except", "finally", "shield"},
            "reject": {"error", "invalid", "raise", "throw"},
            "require": {"assert", "if", "raise", "throw"},
            "retry": {"catch", "continue", "except", "for", "return", "while"},
            "return": {"return"},
            "reuse": {"cache", "existing", "get", "load"},
            "select": {"choose", "filter", "select", "sort"},
            "spawn": {"create", "spawn", "startsoon", "taskgroup"},
            "subscribe": {"subscribe", "subscription"},
            "validate": {"assert", "check", "error", "if", "raise", "throw", "validate"},
        }
        normalized_action_anchors = {
            next(iter(lexical_tokens(action))): lexical_tokens(" ".join(anchors))
            for action, anchors in action_anchors.items()
        }
        point_tokens = lexical_tokens(point_text)
        evidence_tokens = lexical_tokens(evidence)
        actions = point_tokens & set(normalized_action_anchors)
        content = {
            token for token in point_tokens
            if token not in ignored
            and token not in normalized_action_anchors
            and len(token) >= 4
        }
        if actions:
            action_match = any(
                normalized_action_anchors[action] & evidence_tokens
                for action in actions
            )
            anchor_sufficient = lexical_tokens("subscribe spawn raise return")
            return action_match and (
                not content
                or bool(content & evidence_tokens)
                or bool(actions & anchor_sufficient)
            )
        matches = content & evidence_tokens
        return len(matches) >= 2 or any(len(token) >= 6 for token in matches)

    def is_subsequence(needle: list[str], haystack: list[str]) -> bool:
        if len(needle) < 2:
            return False
        position = 0
        for token in haystack:
            if token == needle[position]:
                position += 1
                if position == len(needle):
                    return True
        return False

    def locate_fragment_fuzzy(fragment: str) -> list[tuple[int, int]]:
        wanted = code_tokens(fragment)
        if len(wanted) < 2:
            return []
        matches: list[tuple[int, int]] = []
        for start_index, start in enumerate(ordered_lines):
            parts: list[str] = []
            for end in ordered_lines[start_index:start_index + 61]:
                if end != start + len(parts):
                    break
                parts.append(source_lines[end])
                if is_subsequence(wanted, code_tokens("\n".join(parts))):
                    matches.append((start, end))
                    break
        return sorted(matches, key=lambda value: (value[1] - value[0], value[0]))

    rendered: list[tuple[object, str, str, int, int]] = []
    seen_points: set[str] = set()
    seen_proofs: set[tuple[str, int, int, str, str]] = set()
    proof_counts: dict[str, int] = {}
    evidence_by_point: dict[str, str] = {}
    for proof in raw_proofs:
        if not isinstance(proof, dict):
            return None
        point_id = str(proof.get("point_id") or "")
        if point_id not in expected:
            return None
        point = expected[point_id]
        if normalize_repo_path(proof.get("source_path")) != owner_path:
            return None
        declared_range = reported_range(proof)
        condition = _normalized_code_fragment(proof.get("condition"))
        if condition.casefold() == (
            "exact condition expression, or empty string for an unconditional step"
        ):
            condition = ""
        consequence = _normalized_code_fragment(proof.get("consequence"))
        consequence_ranges = locate_fragment(consequence)
        if not consequence_ranges and not re.search(r"[\u0600-\u06ff]", consequence):
            consequence_ranges = locate_fragment_fuzzy(consequence)
        if not consequence_ranges:
            continue
        if declared_range is not None:
            contained = [
                value for value in consequence_ranges
                if declared_range[0] <= value[0] and value[1] <= declared_range[1]
            ]
            if contained:
                consequence_ranges = contained
        condition_ranges = locate_fragment(condition) if condition else [(0, 0)]
        if condition and not condition_ranges:
            continue
        elif condition and declared_range is not None:
            contained = [
                value for value in condition_ranges
                if declared_range[0] <= value[0] and value[1] <= declared_range[1]
            ]
            if contained:
                condition_ranges = contained
        range_candidates: list[tuple[int, int]] = []
        for consequence_start, consequence_end in consequence_ranges:
            for condition_start, condition_end in condition_ranges:
                line_start = min(
                    value for value in (consequence_start, condition_start) if value > 0
                )
                line_end = max(consequence_end, condition_end)
                if line_end - line_start <= 120:
                    range_candidates.append((line_start, line_end))
        if not range_candidates:
            return None
        line_start, line_end = min(
            range_candidates,
            key=lambda value: (value[1] - value[0], value[0]),
        )
        if (
            declared_range is not None
            and declared_range[0] <= line_start
            and line_end <= declared_range[1]
        ):
            line_start, line_end = declared_range
        if point.complete_control_flow:
            if max(ordered_lines) - min(ordered_lines) <= 120:
                line_start, line_end = min(ordered_lines), max(ordered_lines)
            else:
                line_start, line_end = expand_python_control_flow(line_start, line_end)
        exact_range = _normalized_code_fragment("\n".join(
            source_lines[line] for line in range(line_start, line_end + 1)
        ))
        if not semantically_matches(point, exact_range):
            continue
        proof_key = (point_id, line_start, line_end, condition, consequence)
        if proof_key in seen_proofs:
            return None
        seen_proofs.add(proof_key)
        seen_points.add(point_id)
        proof_counts[point_id] = proof_counts.get(point_id, 0) + 1
        evidence_by_point[point_id] = (
            f"{evidence_by_point.get(point_id, '')} {exact_range}"
        ).strip()
        # Never state a model-inferred condition/consequence relationship.
        # The answer exposes the exact contiguous source proof instead.
        rendered.append((point, "", exact_range, line_start, line_end))
    fulfilled_points = set(seen_points)
    for point_id, point in expected.items():
        if proof_counts.get(point_id, 0) >= point.minimum_proofs:
            continue
        evidence = evidence_by_point.get(point_id, "")
        branch_markers = re.findall(
            r"\b(?:if|elif|else|case|catch|except)\b|\?",
            evidence,
            flags=re.IGNORECASE,
        )
        if not point.complete_control_flow or len(branch_markers) < point.minimum_proofs:
            fulfilled_points.discard(point_id)
    for point_id, point in expected.items():
        evidence = evidence_by_point.get(point_id, "").casefold()
        for identifier in point.identifiers:
            if identifier.casefold() not in evidence:
                fulfilled_points.discard(point_id)
        if point.kind in {"branch", "condition"} and not re.search(
            r"\b(?:if|else|elif|switch|case|try|except|catch|finally)\b|\?",
            evidence_by_point.get(point_id, ""),
            flags=re.IGNORECASE,
        ):
            point_ranges = [
                (start, end)
                for rendered_point, _, _, start, end in rendered
                if rendered_point.point_id == point_id
            ]
            anchor_start = min((start for start, _ in point_ranges), default=0)
            control_line = next((
                line for line in range(anchor_start, max(0, anchor_start - 8), -1)
                if line in source_lines and re.search(
                    r"\b(?:if|else|elif|switch|case|try|except|catch|finally)\b|\?",
                    source_lines[line],
                    flags=re.IGNORECASE,
                )
            ), 0)
            if not control_line:
                fulfilled_points.discard(point_id)
                continue
            control_text = _normalized_code_fragment(source_lines[control_line])
            rendered.append((point, "", control_text, control_line, control_line))
            evidence_by_point[point_id] = (
                f"{evidence_by_point.get(point_id, '')} {control_text}"
            ).strip()

    rendered = [
        item for item in rendered if item[0].point_id in fulfilled_points
    ]
    if not rendered:
        return None
    missing_points = [
        point for point_id, point in expected.items()
        if point_id not in fulfilled_points
    ]
    proof_complete = not missing_points

    arabic = bool(re.search(r"[\u0600-\u06ff]", re.sub(r"`[^`]*`", "", query_contract.requested_symbol)))
    if not arabic:
        # The symbol is language-neutral; inspect the behavior-point prose.
        arabic = any(re.search(r"[\u0600-\u06ff]", point.text) for point in query_contract.behavior_points)
    grouped_rendered: dict[tuple[str, int, int], dict[str, object]] = {}
    for point, _, consequence, start, end in rendered:
        key = (consequence, start, end)
        group = grouped_rendered.setdefault(key, {})
        group[point.point_id] = point
    if arabic:
        statements = [
            f"{'; '.join(f'{point.point_id}: {point.text}' for point in points.values())}: "
            f"دليل المصدر المطابق هو `{_inline_code_fragment(consequence)}` "
            f"(الأسطر {start}-{end})."
            for (consequence, start, end), points in grouped_rendered.items()
        ]
        answer = (
            f"{'دليل سلوك جزئي موثق' if missing_points else 'التنفيذ المرتبط'} "
            f"هو `{owner_symbol}` في `{owner_path}`. "
            + " ".join(statements)
        )
        if missing_points:
            answer += " الأجزاء المطلوبة غير المتحققة: " + "; ".join(
                f"{point.point_id}: {point.text}" for point in missing_points
            ) + "."
    else:
        statements = [
            f"{'; '.join(f'{point.point_id}: {point.text}' for point in points.values())}: "
            f"the exact bound-source proof is `{_inline_code_fragment(consequence)}` "
            f"(lines {start}-{end})."
            for (consequence, start, end), points in grouped_rendered.items()
        ]
        answer = (
            f"{'Partial verified behavior' if missing_points else 'The bound implementation'} "
            f"is `{owner_symbol}` in `{owner_path}`. "
            + " ".join(statements)
        )
        if missing_points:
            answer += " Unverified requested obligations: " + "; ".join(
                f"{point.point_id}: {point.text}" for point in missing_points
            ) + "."
    sources: list[ChatSource] = []
    proof_evidence: list[dict] = []
    seen_ranges: set[tuple[int, int]] = set()
    for _, _, _, start, end in rendered:
        if (start, end) in seen_ranges:
            continue
        seen_ranges.add((start, end))
        sources.append(ChatSource(
            file_path=owner_path,
            chunk_index=start,
            score=float(primary.get("original_score", primary.get("score", 0.0)) or 0.0),
            symbol=owner_symbol,
            line_start=start,
            line_end=end,
            source_type="licensed_source_slice",
        ))
        numbered = "\n".join(
            f"{line}: {source_lines[line]}" for line in range(start, end + 1)
        )
        proof_evidence.append({
            **primary,
            "chunk_index": start,
            "line_start": start,
            "line_end": end,
            "text": numbered,
            "evidence_excerpt": numbered,
            "behavior_primary": False,
            "behavior_proof": True,
        })
    return answer, sources, proof_evidence, proof_complete



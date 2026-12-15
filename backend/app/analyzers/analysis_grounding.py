"""Evidence metadata and path gates for assembled analysis results."""

from __future__ import annotations

from collections import Counter, defaultdict

from app.analyzers.evidence import invalid_path_mentions, normalize_repo_path, valid_paths
from app.analyzers.file_filter import importance_evidence

MAX_IMPORTANT_DETAILS = 20
INVALID_PATH_LIMITATION = (
    "A generated detail was omitted because its referenced file path was not present "
    "in the verified repository tree."
)


def build_important_file_details(
    important_files: list[str],
    raw_contents: list[dict],
    relationships: list[dict],
    known_files: set[str],
) -> list[dict]:
    read_paths = {normalize_repo_path(item.get("path")) for item in raw_contents}
    dependents: Counter[str] = Counter()
    imports: Counter[str] = Counter()
    for relationship in relationships:
        source = normalize_repo_path(relationship.get("source"))
        target = normalize_repo_path(relationship.get("target"))
        if source in known_files and target in known_files:
            imports[source] += 1
            dependents[target] += 1

    details: list[dict] = []
    for path in valid_paths(important_files, known_files)[:MAX_IMPORTANT_DETAILS]:
        detail = importance_evidence(
            path,
            was_read=path in read_paths,
            internal_dependents=dependents[path],
            internal_imports=imports[path],
        )
        signal_labels = [signal.replace("_", " ") for signal in detail["signals"][:3]]
        detail["reason"] = (
            f"Verified repository file selected for {', '.join(signal_labels)}."
        )
        details.append(detail)
    return details


def enrich_start_here(
    items: list[dict],
    raw_contents: list[dict],
    relationships: list[dict],
    known_files: set[str],
) -> list[dict]:
    read_paths = {normalize_repo_path(item.get("path")) for item in raw_contents}
    outgoing: dict[str, list[str]] = defaultdict(list)
    incoming: dict[str, list[str]] = defaultdict(list)
    for relationship in relationships:
        source = normalize_repo_path(relationship.get("source"))
        target = normalize_repo_path(relationship.get("target"))
        if source in known_files and target in known_files:
            outgoing[source].append(target)
            incoming[target].append(source)

    output: list[dict] = []
    for raw in items:
        item = dict(raw)
        path = normalize_repo_path(item.get("path"))
        connections = valid_paths(outgoing[path] + incoming[path], known_files)[:3]
        item["connects_to"] = connections
        if path in read_paths and connections:
            item["evidence_strength"] = "strong"
        elif path in read_paths or path in known_files:
            item["evidence_strength"] = "partial"
        else:
            item["evidence_strength"] = "insufficient"
        output.append(item)
    return output


def gate_generated_analysis_paths(
    ai_raw: dict | None,
    known_files: set[str],
    known_directories: set[str],
) -> tuple[dict | None, list[str]]:
    if not isinstance(ai_raw, dict):
        return ai_raw, []
    guarded = dict(ai_raw)
    violations: list[str] = []

    def valid_text(value: object) -> str:
        text = str(value or "").strip()
        invalid = invalid_path_mentions(text, known_files, known_directories)
        if invalid:
            violations.extend(invalid)
            return INVALID_PATH_LIMITATION
        return text

    for key in ("overview", "architecture_summary"):
        guarded[key] = valid_text(guarded.get(key))
    for key in ("main_features", "suggestions", "health_notes"):
        values = guarded.get(key)
        guarded[key] = [
            text
            for value in values if (text := valid_text(value)) != INVALID_PATH_LIMITATION
        ] if isinstance(values, list) else []

    brief = guarded.get("project_brief")
    if isinstance(brief, dict):
        clean_brief = dict(brief)
        for key, value in brief.items():
            if key == "evidence_files":
                clean_brief[key] = valid_paths(value if isinstance(value, list) else [], known_files)[:4]
            elif isinstance(value, str) and key != "confidence":
                clean_brief[key] = valid_text(value)
        guarded["project_brief"] = clean_brief
    return guarded, list(dict.fromkeys(violations))

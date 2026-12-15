"""Query-ready evidence bundles for Ask Wajeez.

The professional analysis is already the projection of verified Evidence IR,
semantic components, interfaces, and principal flows.  This module makes that
projection retrievable without assigning any new architectural meaning.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable

from app.analyzers.evidence import normalize_repo_path


@dataclass(frozen=True)
class RetrievalScope:
    analysis_mode: str
    selected_surface_id: str | None
    selected_root: str
    allowed_paths: frozenset[str]
    identity_paths: frozenset[str]
    cross_surface_paths: frozenset[str]
    scoped: bool


def _professional(context: dict) -> dict:
    value = context.get("professional_evidence") or context.get(
        "professional_analysis"
    ) or context.get("unified_professional_analysis")
    return value if isinstance(value, dict) else {}


def _refs(value: object) -> list[dict]:
    if isinstance(value, dict):
        raw = value.get("evidence") or value.get("evidence_refs") or []
        return [item for item in raw if isinstance(item, dict)]
    return []


def _paths(values: Iterable[object]) -> set[str]:
    return {
        path
        for value in values
        if (path := normalize_repo_path(value))
    }


def _reference_paths(value: object) -> set[str]:
    return _paths(ref.get("path") for ref in _refs(value))


def professional_evidence_paths(context: dict) -> set[str]:
    """Return only paths explicitly carried by the professional projection."""
    model = _professional(context)
    if not model:
        return set()
    paths: set[str] = set()
    paths.update(_reference_paths(model.get("project_brief")))
    for key in (
        "capabilities", "important_files", "reading_plan", "technology_roles",
        "concerns", "verified_symbols",
    ):
        for item in model.get(key) or []:
            if not isinstance(item, dict):
                continue
            paths.update(_reference_paths(item))
            paths.update(_paths((item.get("path"), item.get("handler_file"))))
            paths.update(_paths(item.get("entry_points") or []))
            paths.update(_paths(item.get("configured_in") or []))
            paths.update(_paths(item.get("used_in") or []))
            paths.update(_paths(item.get("related_paths") or []))

    architecture = model.get("architecture_summary") or {}
    if isinstance(architecture, dict):
        paths.update(_reference_paths(architecture))
        for key in ("runtime_units", "components", "interfaces"):
            for item in architecture.get(key) or []:
                if not isinstance(item, dict):
                    continue
                paths.update(_reference_paths(item))
                paths.update(_paths(item.get("entry_points") or []))
                paths.update(_paths(item.get("files") or []))
                paths.update(_paths((item.get("handler_file"),)))
        for flow in architecture.get("principal_flows") or []:
            if not isinstance(flow, dict):
                continue
            for step in flow.get("steps") or []:
                if isinstance(step, dict):
                    paths.update(_paths((step.get("file"),)))
            for transition in flow.get("transitions") or []:
                if isinstance(transition, dict):
                    paths.update(_reference_paths(transition))

    graph = model.get("architecture_graph") or {}
    if isinstance(graph, dict):
        for key in ("nodes", "edges"):
            for item in graph.get(key) or []:
                if not isinstance(item, dict):
                    continue
                paths.update(_reference_paths(item))
                paths.update(_paths(item.get("owned_files") or []))
        for limitation in graph.get("limitations") or []:
            if isinstance(limitation, dict):
                paths.update(_paths(limitation.get("related_paths") or []))
    for limitation in model.get("limitations") or []:
        if isinstance(limitation, dict):
            paths.update(_paths(limitation.get("related_paths") or []))
    return paths


def _orientation_paths(paths: Iterable[str]) -> set[str]:
    manifests = {
        "package.json", "pyproject.toml", "setup.py", "setup.cfg",
        "requirements.txt", "cargo.toml", "go.mod", "pom.xml",
    }
    output: set[str] = set()
    for path in paths:
        lowered = path.lower()
        if "/" not in path and (
            lowered.startswith("readme") or lowered in manifests
        ):
            output.add(path)
    return output


def _surface_selection(context: dict) -> dict:
    value = context.get("surface_selection") or {}
    return value if isinstance(value, dict) else {}


def _surface_root(selection: dict, surface_id: str | None) -> str:
    if not surface_id:
        return ""
    for candidate in selection.get("candidate_surfaces") or []:
        if not isinstance(candidate, dict):
            continue
        if str(candidate.get("surface_id") or "") == surface_id:
            return normalize_repo_path(candidate.get("root"))
    return ""


def _within(path: str, root: str) -> bool:
    return not root or path == root or path.startswith(f"{root}/")


def _selected_surface_paths(
    selection: dict,
    selected_id: str,
    selected_root: str,
    known_paths: set[str],
) -> set[str]:
    if selected_root:
        return {path for path in known_paths if _within(path, selected_root)}
    competing_roots = {
        root
        for candidate in selection.get("candidate_surfaces") or []
        if isinstance(candidate, dict)
        and str(candidate.get("surface_id") or "") != selected_id
        and (root := normalize_repo_path(candidate.get("root")))
    }
    return {
        path for path in known_paths
        if not any(_within(path, root) for root in competing_roots)
    }


def _verified_cross_surface_paths(model: dict, selected_root: str) -> set[str]:
    if not selected_root:
        return set()
    graph = model.get("architecture_graph") or {}
    if not isinstance(graph, dict):
        return set()
    nodes = {
        str(item.get("id") or ""): item
        for item in graph.get("nodes") or []
        if isinstance(item, dict) and item.get("id")
    }
    output: set[str] = set()
    for edge in graph.get("edges") or []:
        if not isinstance(edge, dict) or edge.get("direct") is not True:
            continue
        refs = _refs(edge)
        if not refs or any(ref.get("direct") is not True for ref in refs):
            continue
        source = nodes.get(str(edge.get("source") or ""), {})
        target = nodes.get(str(edge.get("target") or ""), {})
        source_paths = _paths(source.get("owned_files") or [])
        target_paths = _paths(target.get("owned_files") or [])
        source_inside = any(_within(path, selected_root) for path in source_paths)
        target_inside = any(_within(path, selected_root) for path in target_paths)
        if source_inside == target_inside:
            continue
        output.update(source_paths)
        output.update(target_paths)
        output.update(_paths(ref.get("path") for ref in refs))
    return output


def build_retrieval_scope(context: dict, known_paths: set[str]) -> RetrievalScope:
    """Constrain retrieval to verified analysis scope and explicit boundaries."""
    selection = _surface_selection(context)
    mode = str(selection.get("analysis_mode") or "automatic")
    selected_id = str(selection.get("selected_surface_id") or "") or None
    selected_root = _surface_root(selection, selected_id)
    identity_paths = _orientation_paths(known_paths)
    model = _professional(context)
    professional_paths = professional_evidence_paths(context).intersection(known_paths)
    cross_surface = _verified_cross_surface_paths(model, selected_root).intersection(
        known_paths
    )

    if mode == "surface_selection_required" and not selected_id:
        allowed = identity_paths
        scoped = True
    elif selected_id:
        selected_paths = _selected_surface_paths(
            selection,
            selected_id,
            selected_root,
            known_paths,
        )
        allowed = identity_paths | selected_paths | cross_surface
        scoped = True
    elif model:
        # Without an explicit user-selected root, only paths already owned by
        # the verified professional model may participate. Raw selected files
        # can corroborate those paths but cannot widen the product scope.
        allowed = identity_paths | professional_paths
        scoped = True
    else:
        allowed = set(known_paths)
        scoped = False

    return RetrievalScope(
        analysis_mode=mode,
        selected_surface_id=selected_id,
        selected_root=selected_root,
        allowed_paths=frozenset(allowed),
        identity_paths=frozenset(identity_paths),
        cross_surface_paths=frozenset(cross_surface),
        scoped=scoped,
    )


def _ref_line(ref: dict) -> tuple[int, int]:
    try:
        line = max(0, int(ref.get("line") or ref.get("line_start") or 0))
        end = max(line, int(ref.get("line_end") or line))
    except (TypeError, ValueError):
        return 0, 0
    return line, end


def _best_ref(item: dict, allowed_paths: set[str]) -> dict | None:
    candidates = [
        ref for ref in _refs(item)
        if normalize_repo_path(ref.get("path")) in allowed_paths
    ]
    candidates.sort(key=lambda ref: (
        0 if ref.get("direct") is True else 1,
        0 if ref.get("line") else 1,
        normalize_repo_path(ref.get("path")),
    ))
    return candidates[0] if candidates else None


def _identity_ref(context: dict, allowed_paths: set[str]) -> dict | None:
    """Choose repository-level orientation evidence for identity claims.

    Project identity is intentionally separate from architecture evidence.  A
    code line can support a runtime claim, but it is not an appropriate source
    for the repository's stated purpose when a canonical README or root
    manifest was read.
    """
    candidates: list[str] = []
    previews: dict[str, str] = {}
    for key in (
        "important_files_content",
        "selected_source_previews",
        "selected_file_previews",
    ):
        for item in context.get(key) or []:
            if isinstance(item, dict):
                path = normalize_repo_path(item.get("path"))
                if path in allowed_paths:
                    candidates.append(path)
                    previews.setdefault(
                        path,
                        str(
                            item.get("content") or item.get("content_preview")
                            or item.get("preview") or ""
                        ),
                    )
    file_tree = context.get("file_tree") or {}
    if isinstance(file_tree, dict):
        candidates.extend(
            path
            for value in file_tree.get("important_files") or []
            if (path := normalize_repo_path(value)) in allowed_paths
        )

    def rank(path: str) -> tuple[int, int, str]:
        lowered = path.casefold()
        basename = lowered.rsplit("/", 1)[-1]
        is_root = "/" not in path
        return (
            0 if is_root and basename.startswith("readme") else
            1 if basename.startswith("readme") else
            2 if is_root else 3,
            path.count("/"),
            lowered,
        )

    if not candidates:
        candidates = list(_orientation_paths(allowed_paths))
    path = min(set(candidates), key=rank, default="")
    if not path:
        return None
    line = 0
    identity = str(
        (_professional(context).get("project_brief") or {}).get("identity") or ""
    )
    identity_tokens = {
        token.casefold() for token in re.findall(r"[A-Za-z][A-Za-z0-9_-]{3,}", identity)
        if token.casefold() not in {"this", "that", "with", "from", "project", "repository"}
    }
    preview_lines = previews.get(path, "").splitlines()
    best_overlap = 0
    best_text = ""
    for index, raw_line in enumerate(preview_lines, 1):
        if not raw_line.strip() or "img" in raw_line.casefold():
            continue
        line_tokens = {
            token.casefold() for token in re.findall(
                r"[A-Za-z][A-Za-z0-9_-]{3,}", raw_line
            )
        }
        overlap = len(identity_tokens.intersection(line_tokens))
        if overlap > best_overlap:
            best_overlap = overlap
            line = index
            best_text = re.sub(r"<[^>]+>", " ", raw_line).strip(" #>*_`-\t")
    if best_overlap < 2:
        line = 0
        best_text = ""
    line_end = line
    if line:
        # Identity prose is commonly hard-wrapped across adjacent README
        # lines. Preserve that exact paragraph and its owning range instead of
        # citing only the fragment with the greatest token overlap.
        low = line - 1
        high = line - 1
        while (
            low > 0
            and preview_lines[low - 1].strip()
            and not preview_lines[low - 1].lstrip().startswith("#")
            and high - (low - 1) < 4
        ):
            low -= 1
        while high + 1 < len(preview_lines) and preview_lines[high + 1].strip() and high + 1 - low < 4:
            high += 1
        paragraph = " ".join(
            re.sub(r"<[^>]+>", " ", raw).strip(" #>*_`-\t")
            for raw in preview_lines[low:high + 1]
            if raw.strip()
        ).strip()
        if paragraph:
            line = low + 1
            line_end = high + 1
            best_text = paragraph
    return {
        "path": path,
        "line": line or None,
        "line_end": line_end or None,
        "direct": True,
        "confidence": "high",
        "evidence_type": "repository_identity",
        "evidence_excerpt": best_text,
    }


def _identity_metadata_records(
    context: dict,
    allowed_paths: set[str],
) -> list[tuple[str, str]]:
    """Extract bounded repository identity fields from root manifests.

    This supplies canonical product naming/description evidence when a README
    preview is dominated by badges.  Only explicit root-manifest fields are
    returned; dependency declarations never become product identity claims.
    """
    manifest_names = {
        "package.json", "pyproject.toml", "setup.cfg", "setup.py",
        "cargo.toml", "go.mod",
    }
    previews: dict[str, str] = {}
    for key in (
        "important_files_content",
        "selected_source_previews",
        "selected_file_previews",
    ):
        for item in context.get(key) or []:
            if not isinstance(item, dict):
                continue
            path = normalize_repo_path(item.get("path"))
            if (
                path not in allowed_paths
                or "/" in path
                or path.casefold() not in manifest_names
                or path in previews
            ):
                continue
            previews[path] = str(
                item.get("content_preview")
                or item.get("preview")
                or item.get("content")
                or ""
            )[:4000]

    output: list[tuple[str, str]] = []
    field_pattern = re.compile(
        r"(?mi)^\s*[\"']?(name|description)[\"']?\s*[:=]\s*"
        r"[\"']([^\"'\r\n]{1,300})[\"']"
    )
    for path, preview in sorted(previews.items()):
        fields: dict[str, str] = {}
        for key, value in field_pattern.findall(preview):
            fields.setdefault(key.casefold(), " ".join(value.split()))
        if not fields:
            continue
        text = "; ".join(
            f"{key}: {fields[key]}"
            for key in ("name", "description")
            if fields.get(key)
        )
        if text:
            output.append((path, f"Repository metadata: {text}."))
    return output


def _chunk(
    *,
    path: str,
    index: int,
    text: str,
    source_type: str,
    score: float,
    ref: dict | None = None,
    symbol: str = "",
    relationship: str = "",
    target_path: str = "",
    entity_name: str = "",
    use_ref_symbol: bool = True,
) -> dict:
    ref = ref or {}
    line_start, line_end = _ref_line(ref)
    confidence = str(ref.get("confidence") or "medium")
    direct = ref.get("direct") is True
    value = {
        "file_path": path,
        "chunk_index": 1_000_000 + index,
        "text": text.strip(),
        "score": score,
        "source_type": source_type,
        "line_start": line_start,
        "line_end": line_end,
        "symbol": symbol or (
            str(ref.get("symbol") or "") if use_ref_symbol else ""
        ),
        "structured_evidence": True,
        "evidence_direct": direct,
        "evidence_confidence": confidence,
        "semantic_state": "semantically_verified",
    }
    if ref.get("evidence_excerpt"):
        value["evidence_excerpt"] = str(ref["evidence_excerpt"])
    if entity_name:
        value["entity_name"] = entity_name
    if relationship:
        value["relationship_type"] = relationship
        value["relationship_target_path"] = target_path
        value["relationship_target"] = str(ref.get("target") or "")
    return value


def structured_evidence_chunks(
    context: dict,
    allowed_paths: set[str],
) -> list[dict]:
    """Project verified professional records into compact retrievable chunks."""
    model = _professional(context)
    if not model or not allowed_paths:
        return []
    output: list[dict] = []
    seen: set[tuple[str, str, str]] = set()

    def add(
        item: dict,
        text: str,
        source_type: str,
        score: float,
        *,
        path: str = "",
        symbol: str = "",
        relationship: str = "",
        target_path: str = "",
        entity_name: str = "",
        use_ref_symbol: bool = True,
    ) -> None:
        ref = _best_ref(item, allowed_paths)
        resolved_path = normalize_repo_path(path) or normalize_repo_path(
            ref.get("path") if ref else ""
        )
        if resolved_path not in allowed_paths or not text.strip():
            return
        normalized_target = normalize_repo_path(target_path)
        if relationship and normalized_target and normalized_target not in allowed_paths:
            return
        signature = (resolved_path, source_type, " ".join(text.split()).lower())
        if signature in seen:
            return
        seen.add(signature)
        output.append(_chunk(
            path=resolved_path,
            index=len(output),
            text=text,
            source_type=source_type,
            score=score,
            ref=ref,
            symbol=symbol,
            relationship=relationship,
            target_path=target_path,
            entity_name=entity_name,
            use_ref_symbol=use_ref_symbol,
        ))

    brief = model.get("project_brief") or {}
    if isinstance(brief, dict):
        identity_ref = _identity_ref(context, allowed_paths)
        identity_item = (
            {"evidence": [identity_ref]}
            if identity_ref
            else brief
        )
        add(
            identity_item,
            "Project identity: " + "; ".join(
                str(brief.get(key) or "")
                for key in ("identity", "behavior", "users_and_triggers")
                if brief.get(key)
            ),
            "repository_identity",
            0.46,
            use_ref_symbol=False,
        )
        for metadata_path, metadata_text in _identity_metadata_records(
            context,
            allowed_paths,
        ):
            add(
                {"evidence": [{
                    "path": metadata_path,
                    "direct": True,
                    "confidence": "high",
                    "evidence_type": "repository_identity",
                }]},
                metadata_text,
                "repository_identity",
                0.49,
                path=metadata_path,
                use_ref_symbol=False,
            )

    for capability in model.get("capabilities") or []:
        if isinstance(capability, dict):
            add(
                capability,
                f"Capability {capability.get('name', '')}: {capability.get('description', '')}. "
                f"Components: {', '.join(capability.get('components') or [])}. "
                f"Entry points: {', '.join(capability.get('entry_points') or [])}.",
                "verified_capability",
                0.48,
                entity_name=str(capability.get("name") or ""),
                use_ref_symbol=False,
            )

    raw_symbols = model.get("verified_symbols") or context.get("symbols") or []
    for symbol_record in raw_symbols:
        if not isinstance(symbol_record, dict):
            continue
        path = normalize_repo_path(symbol_record.get("path"))
        if path not in allowed_paths:
            continue
        name = str(symbol_record.get("name") or "")
        try:
            line = max(0, int(symbol_record.get("line") or 0))
        except (TypeError, ValueError):
            line = 0
        pseudo = {"evidence": [{
            "path": path,
            "symbol": name,
            "line": line,
            "direct": True,
            "confidence": "high" if line else "medium",
        }]}
        add(
            pseudo,
            f"Verified symbol {name} ({symbol_record.get('kind', 'symbol')}) is defined in {path}"
            + (f" at line {line}." if line else "."),
            "verified_symbol",
            0.60,
            path=path,
            symbol=name,
        )

    for item in model.get("important_files") or []:
        if isinstance(item, dict):
            path = normalize_repo_path(item.get("path"))
            add(
                item,
                f"Important file {path}: {item.get('why_it_matters', '')}. "
                f"Role: {item.get('role', '')}. Symbols: {', '.join(item.get('important_symbols') or [])}.",
                "important_file",
                0.50,
                path=path,
                symbol=next(iter(item.get("important_symbols") or []), ""),
            )

    for item in model.get("reading_plan") or []:
        if isinstance(item, dict):
            path = normalize_repo_path(item.get("path"))
            add(
                item,
                f"Reading step {item.get('order', '')} for {path}: {item.get('why_now', '')}. "
                f"Understand: {item.get('what_to_understand', '')}. "
                f"Next: {', '.join(item.get('connects_to_next') or [])}.",
                "reading_plan",
                0.50,
                path=path,
                use_ref_symbol=False,
            )

    architecture = model.get("architecture_summary") or {}
    if isinstance(architecture, dict):
        for runtime in architecture.get("runtime_units") or []:
            if isinstance(runtime, dict):
                path = min(_paths(runtime.get("entry_points") or []), default="")
                if not path:
                    # A runtime label without a verified entry path must not
                    # license a claim that the runtime is "located" at an
                    # arbitrary supporting evidence file.
                    continue
                add(
                    runtime,
                    f"Runtime {runtime.get('name', '')} ({runtime.get('type', '')}): "
                    f"{runtime.get('responsibility', '')}. Entries: {', '.join(runtime.get('entry_points') or [])}.",
                    "runtime_unit",
                    0.52,
                    path=path,
                    entity_name=str(runtime.get("name") or ""),
                    use_ref_symbol=False,
                )
        for component in architecture.get("components") or []:
            if isinstance(component, dict):
                path = min(_paths(component.get("files") or []), default="")
                add(
                    component,
                    f"Component {component.get('name', '')} ({component.get('type', '')}): "
                    f"{component.get('responsibility', '')}. Files: {', '.join(component.get('files') or [])}. "
                    f"Symbols: {', '.join(component.get('symbols') or [])}.",
                    "semantic_component",
                    0.55,
                    path=path,
                    symbol=next(iter(component.get("symbols") or []), ""),
                    entity_name=str(component.get("name") or ""),
                )
        for interface in architecture.get("interfaces") or []:
            if isinstance(interface, dict):
                path = normalize_repo_path(interface.get("handler_file"))
                add(
                    interface,
                    f"Verified interface {interface.get('name', '')} ({interface.get('type', '')}): "
                    f"trigger {interface.get('trigger') or ''} method {interface.get('method') or ''} "
                    f"path {interface.get('path') or ''}; handler {interface.get('handler_symbol') or ''} in {path}.",
                    "verified_interface",
                    0.62,
                    path=path,
                    symbol=str(interface.get("handler_symbol") or ""),
                    entity_name=str(interface.get("name") or ""),
                )
        for flow in architecture.get("principal_flows") or []:
            if not isinstance(flow, dict):
                continue
            steps = {
                str(step.get("id") or ""): step
                for step in flow.get("steps") or []
                if isinstance(step, dict)
            }
            for transition in flow.get("transitions") or []:
                if not isinstance(transition, dict) or transition.get("direct") is not True:
                    continue
                source = steps.get(str(transition.get("source") or ""), {})
                target = steps.get(str(transition.get("target") or ""), {})
                source_path = normalize_repo_path(source.get("file"))
                target_path = normalize_repo_path(target.get("file"))
                add(
                    transition,
                    f"Principal flow {flow.get('name', '')}: {source.get('label', transition.get('source', ''))} "
                    f"{transition.get('relationship', '')} {target.get('label', transition.get('target', ''))}. "
                    f"Source file: {source_path}. Target file: {target_path}.",
                    "verified_relationship",
                    0.72,
                    path=source_path,
                    symbol=str(source.get("symbol") or ""),
                    relationship=str(transition.get("relationship") or ""),
                    target_path=target_path,
                )

    graph = model.get("architecture_graph") or {}
    if isinstance(graph, dict):
        nodes = {
            str(item.get("id") or ""): item
            for item in graph.get("nodes") or []
            if isinstance(item, dict)
        }
        for edge in graph.get("edges") or []:
            if not isinstance(edge, dict) or edge.get("direct") is not True:
                continue
            source = nodes.get(str(edge.get("source") or ""), {})
            target = nodes.get(str(edge.get("target") or ""), {})
            source_path = min(_paths(source.get("owned_files") or []), default="")
            target_path = min(_paths(target.get("owned_files") or []), default="")
            add(
                edge,
                f"Verified architecture relationship: {source.get('label', edge.get('source', ''))} "
                f"{edge.get('label') or edge.get('relationship', '')} "
                f"{target.get('label', edge.get('target', ''))}. Source file: {source_path}. "
                f"Target file: {target_path}.",
                "verified_relationship",
                0.70,
                path=source_path,
                relationship=str(edge.get("relationship") or ""),
                target_path=target_path,
            )

    for concern in model.get("concerns") or []:
        if isinstance(concern, dict):
            add(
                concern,
                f"Verified {concern.get('type', '')} concern: {concern.get('mechanism', '')}. "
                f"Owners: {', '.join(concern.get('owning_components') or [])}. "
                f"Consumers: {', '.join(concern.get('consumers') or [])}.",
                "cross_cutting_concern",
                0.60,
            )

    for technology in model.get("technology_roles") or []:
        if isinstance(technology, dict):
            path = min(_paths(technology.get("used_in") or []), default="")
            add(
                technology,
                f"Technology {technology.get('technology', '')}: {technology.get('repository_role', '')}. "
                f"Configured in: {', '.join(technology.get('configured_in') or [])}. "
                f"Used in: {', '.join(technology.get('used_in') or [])}.",
                "technology_role",
                0.52,
                path=path,
                use_ref_symbol=False,
            )

    selection = _surface_selection(context)
    selected_id = str(selection.get("selected_surface_id") or "")
    for candidate in selection.get("candidate_surfaces") or []:
        if not isinstance(candidate, dict):
            continue
        if selected_id and str(candidate.get("surface_id") or "") != selected_id:
            continue
        for anchor in candidate.get("verified_anchors") or []:
            if not isinstance(anchor, dict):
                continue
            path = normalize_repo_path(anchor.get("path"))
            if path not in allowed_paths:
                continue
            pseudo = {"evidence": [{
                "path": path,
                "symbol": anchor.get("symbol"),
                "direct": True,
                "confidence": candidate.get("confidence") or "medium",
            }]}
            add(
                pseudo,
                f"Structural anchor {anchor.get('anchor_type', '')} for {candidate.get('label', '')}: "
                f"{path} {anchor.get('evidence', '')}.",
                "structural_anchor",
                0.64,
                path=path,
                symbol=str(anchor.get("symbol") or ""),
            )

    for limitation in model.get("limitations") or []:
        if not isinstance(limitation, dict):
            continue
        paths = sorted(_paths(limitation.get("related_paths") or []).intersection(allowed_paths))
        if not paths:
            continue
        pseudo = {"evidence": [{
            "path": paths[0], "direct": True, "confidence": "medium"
        }]}
        add(
            pseudo,
            f"Verified analysis limitation for {limitation.get('subject', '')}: {limitation.get('reason', '')}. "
            f"Affected sections: {', '.join(limitation.get('affected_sections') or [])}.",
            "analysis_limitation",
            0.58,
            path=paths[0],
            use_ref_symbol=False,
        )

    symbols_by_path: dict[str, dict[str, int]] = {}
    for symbol_record in raw_symbols:
        if not isinstance(symbol_record, dict):
            continue
        path = normalize_repo_path(symbol_record.get("path"))
        name = str(symbol_record.get("name") or "")
        if path not in allowed_paths or not name:
            continue
        try:
            line = max(
                0,
                int(
                    symbol_record.get("line")
                    or symbol_record.get("line_start")
                    or 0
                ),
            )
        except (TypeError, ValueError):
            line = 0
        if line:
            symbols_by_path.setdefault(path, {})[name] = line
    for chunk in output:
        symbol_lines = symbols_by_path.get(
            normalize_repo_path(chunk.get("file_path")),
            {},
        )
        if symbol_lines:
            chunk["symbols"] = sorted(symbol_lines)
            chunk["symbol_lines"] = dict(symbol_lines)
    return output


def exact_verified_relationship_chunks(
    context: dict,
    requested_file_paths: Iterable[str],
    allowed_paths: set[str],
) -> list[dict]:
    """Expose a requested, resolved internal import as exact evidence.

    This is deliberately query-scoped.  It does not promote imports into the
    professional architecture graph; it only lets Ask Wajeez answer an exact
    relationship question without guessing from two co-occurring files.
    """
    requested = _paths(requested_file_paths).intersection(allowed_paths)
    if len(requested) < 2:
        return []

    previews: dict[str, str] = {}
    for key in (
        "important_files_content",
        "selected_source_previews",
        "selected_file_previews",
    ):
        for item in context.get(key) or []:
            if not isinstance(item, dict):
                continue
            path = normalize_repo_path(item.get("path"))
            if path not in requested or path in previews:
                continue
            previews[path] = str(
                item.get("content_preview")
                or item.get("preview")
                or item.get("content")
                or ""
            )

    output: list[dict] = []
    relationships = context.get("import_relationships") or context.get(
        "import_relationships_sample"
    ) or []
    for edge in relationships:
        if not isinstance(edge, dict) or edge.get("resolved") is False:
            continue
        if str(edge.get("type") or "internal_import") not in {
            "internal_import", "resolved_internal_import", "import",
        }:
            continue
        source = normalize_repo_path(edge.get("source"))
        target = normalize_repo_path(edge.get("target"))
        if source not in requested or target not in requested:
            continue
        raw_import = str(edge.get("raw_import") or "").strip()
        line = 0
        if raw_import and previews.get(source):
            for index, text_line in enumerate(previews[source].splitlines(), 1):
                if raw_import in text_line:
                    line = index
                    break
        ref = {
            "path": source,
            "line": line or None,
            "relationship": "imports",
            "target": target,
            "direct": True,
            "confidence": "high",
        }
        output.append(_chunk(
            path=source,
            index=len(output) + 900_000,
            text=f"Verified internal import: {source} imports {target}.",
            source_type="verified_relationship",
            score=0.82,
            ref=ref,
            relationship="imports",
            target_path=target,
        ))
    return output

"""Shadow-only global adjudication of ambiguous repository surfaces.

Phase 8A remains the production source of product-surface decisions.  This
module performs one bounded comparison across the strongest repository-map
candidates and returns an evaluation-only recommendation.  Model output is a
ranking judgment, never architecture evidence.  Every factual path, manifest,
entry, workspace edge, and anchor used to admit the judgment is rechecked
against the deterministic repository map and anchor contracts.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
import re
from typing import Any, Awaitable, Callable, Iterable, Mapping

from app.analyzers.repository_anchors import RepositoryAnchorModel, RepositoryIdentity
from app.analyzers.repository_map_models import PackageRuntimeNode, RepositoryMap
from app.analyzers.shadow_surface_exploration import (
    AmbiguityAssessment,
    _under,
    assess_surface_ambiguity,
)


MAX_ADJUDICATOR_CALLS = 1
MAX_ADJUDICATOR_TOOL_CALLS = 0
MAX_CANDIDATE_SURFACES = 12
MAX_GRAPH_EDGES = 120
MAX_ANCHORS = 48
MAX_RANKING_REASONS = 24
MAX_CONTRADICTIONS = 12
MAX_EVIDENCE_CLAIMS = 24
MAX_PROMPT_BYTES = 128 * 1024

AdjudicatorCallable = Callable[[dict[str, Any]], Awaitable[dict[str, Any] | None]]


@dataclass(frozen=True)
class GlobalAdjudicationBounds:
    model_calls: int = MAX_ADJUDICATOR_CALLS
    tool_calls: int = MAX_ADJUDICATOR_TOOL_CALLS
    candidate_surfaces: int = MAX_CANDIDATE_SURFACES
    package_graph_edges: int = MAX_GRAPH_EDGES
    structural_anchors: int = MAX_ANCHORS
    ranking_reasons: int = MAX_RANKING_REASONS
    contradictions: int = MAX_CONTRADICTIONS
    evidence_claims: int = MAX_EVIDENCE_CLAIMS
    prompt_bytes: int = MAX_PROMPT_BYTES

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class GlobalAdjudicatorProposal:
    primary_surfaces: tuple[str, ...]
    secondary_surfaces: tuple[str, ...]
    auxiliary_surfaces: tuple[str, ...]
    ranking_reasons: tuple[dict[str, Any], ...]
    contradictions: tuple[dict[str, Any], ...]
    evidence_requiring_verification: tuple[dict[str, str], ...]
    confidence: str
    parse_errors: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class VerifiedGlobalAdjudication:
    primary_surface_ids: tuple[str, ...]
    secondary_surface_ids: tuple[str, ...]
    auxiliary_surface_ids: tuple[str, ...]
    verified_ranking_reasons: tuple[dict[str, Any], ...]
    verified_contradictions: tuple[dict[str, Any], ...]
    verified_evidence: tuple[dict[str, str], ...]
    rejected_claims: tuple[dict[str, str], ...]
    confidence: str
    valid: bool
    diagnostics: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ShadowGlobalRecommendation:
    mode: str
    ambiguity: AmbiguityAssessment
    baseline_surface_ids: tuple[str, ...]
    assisted_surface_ids: tuple[str, ...]
    primary_surface_ids: tuple[str, ...]
    secondary_surface_ids: tuple[str, ...]
    auxiliary_surface_ids: tuple[str, ...]
    adjudication: VerifiedGlobalAdjudication | None
    adjudicator_calls: int
    adjudicator_tool_calls: int
    prompt_bytes: int
    bounds: GlobalAdjudicationBounds = field(default_factory=GlobalAdjudicationBounds)
    diagnostics: tuple[str, ...] = ()

    @property
    def production_changed(self) -> bool:
        return False

    def to_dict(self) -> dict[str, Any]:
        return {
            **asdict(self),
            "production_changed": False,
            "adjudication": self.adjudication.to_dict() if self.adjudication else None,
        }


def _normalized_name(value: str) -> str:
    tokens = [
        token for token in re.findall(r"[a-z0-9]+", str(value or "").lower())
        if token not in {"apache", "official", "project", "the", "what", "s"}
    ]
    return " ".join(tokens)


def assess_global_surface_ambiguity(
    repository_map: RepositoryMap,
    identity: RepositoryIdentity,
    anchor_model: RepositoryAnchorModel,
) -> AmbiguityAssessment:
    """Extend the Phase 8A.1 gate with global-comparison uncertainty.

    The extra signals are repository-agnostic: mixed product/package choices
    and a sole nested package whose name disagrees with the canonical product.
    They do not change Phase 8A or the earlier independent-worker experiment.
    """

    base = assess_surface_ambiguity(repository_map, identity, anchor_model)
    selected = [
        node for node in repository_map.packages
        if node.node_id in repository_map.primary_surface_ids
    ]
    score = base.score
    reasons = list(base.reasons)
    product_like = identity.project_kind.lower() in {
        "application", "application/product", "application/platform",
        "backend/api", "platform", "monorepo/product",
    }
    product_roles = {"deployable application", "backend/API", "frontend", "worker"}
    package_roles = {"CLI", "SDK", "public library", "framework", "package/runtime"}
    if (
        product_like
        and any(node.root == "." or node.kind in product_roles for node in selected)
        and any(node.root != "." and node.kind in package_roles for node in selected)
    ):
        score += 45
        reasons.append("product runtime and narrower package surface are both marked primary")

    identity_name = _normalized_name(identity.project_name)
    exact_identity_match = any(
        node.root == "." or _normalized_name(node.name) == identity_name
        for node in selected
    )
    if selected and identity_name and not exact_identity_match:
        score += 25
        reasons.append("selected nested surface name does not match the canonical project identity")

    candidates = _candidate_nodes(repository_map)
    triggered = score >= 45 and bool(candidates)
    return AmbiguityAssessment(
        triggered=triggered,
        score=score,
        reasons=tuple(dict.fromkeys(reasons)),
        candidate_surface_ids=tuple(node.node_id for node in candidates) if triggered else (),
    )


def _candidate_nodes(repository_map: RepositoryMap) -> tuple[PackageRuntimeNode, ...]:
    """Include every baseline plus the strongest globally comparable surfaces."""

    primary = set(repository_map.primary_surface_ids)
    anchors = set(repository_map.structural_anchor_candidates)

    def anchor_count(node: PackageRuntimeNode) -> int:
        return sum(_under(path, node.root) for path in anchors)

    ordered = sorted(
        (node for node in repository_map.packages if node.source_file_count > 0),
        key=lambda node: (
            node.root != ".",
            -anchor_count(node),
            -int(node.deployable),
            -int(node.public),
            -int(bool(node.declared_entries)),
            -node.score,
            node.root.count("/"),
            node.root,
        ),
    )
    selected: list[PackageRuntimeNode] = []
    for node in ordered:
        if len(selected) >= MAX_CANDIDATE_SURFACES:
            break
        if (
            node.node_id in primary
            or node.root == "."
            or node.declared_entries
            or node.deployable
            or node.public
            or node.score >= 20
        ):
            selected.append(node)
    # A malformed or unusual map must still expose all existing baseline
    # choices to the comparison, even when their source count is incomplete.
    by_id = {node.node_id: node for node in repository_map.packages}
    for surface_id in repository_map.primary_surface_ids:
        node = by_id.get(surface_id)
        if node and node not in selected:
            if len(selected) >= MAX_CANDIDATE_SURFACES:
                selected.pop()
            selected.append(node)
    deduplicated: list[PackageRuntimeNode] = []
    seen: set[str] = set()
    for node in selected[:MAX_CANDIDATE_SURFACES]:
        if node.node_id in seen:
            continue
        seen.add(node.node_id)
        deduplicated.append(node)
    return tuple(deduplicated)


def build_global_adjudicator_request(
    repository: str,
    repository_map: RepositoryMap,
    identity: RepositoryIdentity,
    anchor_model: RepositoryAnchorModel,
) -> dict[str, Any]:
    candidates = _candidate_nodes(repository_map)
    candidate_ids = {node.node_id for node in candidates}
    anchors = [
        anchor for anchor in anchor_model.anchors
        if any(_under(anchor.path, node.root) for node in candidates)
    ][:MAX_ANCHORS]
    edges = [
        edge for edge in repository_map.package_edges
        if edge.source in candidate_ids or edge.target in candidate_ids
    ][:MAX_GRAPH_EDGES]
    request = {
        "repository": repository,
        "canonical_identity": {
            "project_name": identity.project_name,
            "purpose": identity.purpose,
            "project_kind": identity.project_kind,
            "runtime_surfaces": list(identity.runtime_surfaces),
            "canonical_document_path": identity.canonical_document_path,
            "confidence": identity.confidence,
        },
        "repository_kind": repository_map.repository_kind,
        "language_distribution": repository_map.language_distribution,
        "deterministic_baseline_under_review": list(repository_map.primary_surface_ids),
        "candidate_surfaces": [
            {
                "id": node.node_id,
                "root": node.root,
                "name": node.name,
                "deterministic_kind": node.kind,
                "description": node.description[:500],
                "score": node.score,
                "score_reasons": list(node.score_reasons)[:12],
                "rejection_reasons": list(node.rejection_reasons)[:8],
                "manifests": list(node.manifests),
                "source_roots": list(node.source_roots)[:8],
                "languages": node.languages,
                "source_file_count": node.source_file_count,
                "scripts": list(node.scripts)[:20],
                "bins": list(node.bins)[:12],
                "exports": list(node.exports)[:20],
                "declared_entries": list(node.declared_entries)[:20],
                "dependencies": list(node.dependencies)[:60],
                "workspace_members": list(node.workspace_members)[:60],
                "deployable": node.deployable,
                "public": node.public,
                "deterministic_auxiliary": node.auxiliary,
            }
            for node in candidates
        ],
        "package_runtime_graph": [edge.to_dict() for edge in edges],
        "structural_anchors": [
            {
                "anchor_id": anchor.anchor_id,
                "path": anchor.path,
                "anchor_type": anchor.anchor_type,
                "runtime_id": anchor.runtime_id,
                "symbol": anchor.symbol,
                "primary": anchor.primary,
                "public": anchor.public,
                "evidence": list(anchor.evidence),
                "confidence": anchor.confidence,
            }
            for anchor in anchors
        ],
        "output_contract": {
            "primary_surfaces": ["candidate surface id"],
            "secondary_surfaces": ["candidate surface id"],
            "auxiliary_surfaces": ["candidate surface id"],
            "ranking_reasons": [
                {
                    "surface": "candidate surface id",
                    "reason": "comparative ranking reason",
                    "evidence_paths": ["repository-relative path"],
                }
            ],
            "contradictions": [
                {
                    "surface": "candidate surface id",
                    "claim": "conflicting evidence or identity mismatch",
                    "evidence_paths": ["repository-relative path"],
                }
            ],
            "evidence_requiring_verification": [
                {
                    "surface": "candidate surface id",
                    "path": "repository-relative path",
                    "evidence_type": "manifest|runtime_entry|workspace_edge|structural_anchor",
                    "anchor_type": "required only for structural_anchor",
                }
            ],
            "confidence": "high|medium|low",
        },
        "bounds": GlobalAdjudicationBounds().to_dict(),
    }
    encoded = json.dumps(request, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(encoded) > MAX_PROMPT_BYTES:
        # Candidate ordering is deterministic.  Reduce only verbose graph and
        # dependency context; never drop a baseline surface.
        request["package_runtime_graph"] = request["package_runtime_graph"][:40]
        for node in request["candidate_surfaces"]:
            node["dependencies"] = node["dependencies"][:20]
            node["workspace_members"] = node["workspace_members"][:20]
            node["score_reasons"] = node["score_reasons"][:6]
    return request


def adjudicator_system_prompt() -> str:
    return (
        "You compare all supplied repository package/runtime candidates together. "
        "Classify every candidate exactly once as primary, secondary, or auxiliary, using canonical product "
        "identity plus manifest, entry, anchor, and package-graph evidence. A CLI, SDK, docs app, dev harness, "
        "vendored package, or tooling package is primary only when the repository identity proves it is the "
        "actual product. The deterministic baseline is explicitly under review and is not evidence of primacy; "
        "do not preserve it unless identity and structural evidence independently support it. Prefer the complete "
        "product or public framework surface over a narrow, cleanly packaged subsystem. Return exactly one JSON "
        "object matching output_contract and no prose. Include at least "
        "one evidence_requiring_verification item and one path-grounded ranking reason for every proposed primary. "
        "Do not create architecture, components, flows, relationships, runtime behavior, or paths."
    )


def adjudicator_user_prompt(request: Mapping[str, Any]) -> str:
    return json.dumps(request, ensure_ascii=False, separators=(",", ":"))


def adjudicator_response_schema() -> dict[str, Any]:
    """Strict structured-output schema for the single bounded model call."""

    surface_array = {
        "type": "array",
        "items": {"type": "string"},
    }
    return {
        "name": "global_surface_adjudication",
        "strict": True,
        "schema": {
            "type": "object",
            "additionalProperties": False,
            "required": [
                "primary_surfaces", "secondary_surfaces", "auxiliary_surfaces",
                "ranking_reasons", "contradictions",
                "evidence_requiring_verification", "confidence",
            ],
            "properties": {
                "primary_surfaces": surface_array,
                "secondary_surfaces": surface_array,
                "auxiliary_surfaces": surface_array,
                "ranking_reasons": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["surface", "reason", "evidence_paths"],
                        "properties": {
                            "surface": {"type": "string"},
                            "reason": {"type": "string"},
                            "evidence_paths": surface_array,
                        },
                    },
                },
                "contradictions": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["surface", "claim", "evidence_paths"],
                        "properties": {
                            "surface": {"type": "string"},
                            "claim": {"type": "string"},
                            "evidence_paths": surface_array,
                        },
                    },
                },
                "evidence_requiring_verification": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["surface", "path", "evidence_type", "anchor_type"],
                        "properties": {
                            "surface": {"type": "string"},
                            "path": {"type": "string"},
                            "evidence_type": {
                                "type": "string",
                                "enum": [
                                    "manifest", "runtime_entry", "workspace_edge",
                                    "structural_anchor",
                                ],
                            },
                            "anchor_type": {"type": "string"},
                        },
                    },
                },
                "confidence": {"type": "string", "enum": ["high", "medium", "low"]},
            },
        },
    }


def _surface_list(data: Mapping[str, Any], key: str, errors: list[str]) -> tuple[str, ...]:
    raw = data.get(key)
    if not isinstance(raw, list):
        errors.append(f"{key} must be a list")
        return ()
    values = tuple(dict.fromkeys(str(item or "") for item in raw if str(item or "")))
    if len(values) != len(raw):
        errors.append(f"{key} contains duplicates or empty values")
    return values


def parse_global_adjudicator_proposal(
    payload: Mapping[str, Any] | None,
    candidate_surface_ids: Iterable[str],
) -> GlobalAdjudicatorProposal:
    data = payload if isinstance(payload, Mapping) else {}
    errors: list[str] = []
    candidates = set(candidate_surface_ids)
    primary = _surface_list(data, "primary_surfaces", errors)
    secondary = _surface_list(data, "secondary_surfaces", errors)
    auxiliary = _surface_list(data, "auxiliary_surfaces", errors)
    classified = list(primary + secondary + auxiliary)
    if not primary:
        errors.append("at least one primary surface is required")
    if len(set(classified)) != len(classified):
        errors.append("surface classifications overlap")
    unknown = set(classified) - candidates
    if unknown:
        errors.append("classification contains a surface outside the bounded candidate set")
    # Omitted candidates cannot become primary by omission. Conservatively
    # retain them as secondary evaluation context without invalidating an
    # otherwise grounded comparative recommendation.
    missing = tuple(sorted(candidates - set(classified)))
    secondary = tuple(dict.fromkeys(secondary + missing))

    reasons: list[dict[str, Any]] = []
    raw_reasons = data.get("ranking_reasons")
    if isinstance(raw_reasons, list):
        for item in raw_reasons[:MAX_RANKING_REASONS]:
            if not isinstance(item, Mapping):
                continue
            paths = item.get("evidence_paths")
            reasons.append({
                "surface": str(item.get("surface") or ""),
                "reason": str(item.get("reason") or "")[:500],
                "evidence_paths": [
                    str(path).replace("\\", "/").strip("/")
                    for path in paths[:6]
                ] if isinstance(paths, list) else [],
            })

    contradictions: list[dict[str, Any]] = []
    raw_contradictions = data.get("contradictions")
    if isinstance(raw_contradictions, list):
        for item in raw_contradictions[:MAX_CONTRADICTIONS]:
            if not isinstance(item, Mapping):
                continue
            paths = item.get("evidence_paths")
            contradictions.append({
                "surface": str(item.get("surface") or ""),
                "claim": str(item.get("claim") or "")[:500],
                "evidence_paths": [
                    str(path).replace("\\", "/").strip("/")
                    for path in paths[:6]
                ] if isinstance(paths, list) else [],
            })

    evidence: list[dict[str, str]] = []
    raw_evidence = data.get("evidence_requiring_verification")
    if isinstance(raw_evidence, list):
        for item in raw_evidence[:MAX_EVIDENCE_CLAIMS]:
            if not isinstance(item, Mapping):
                continue
            evidence.append({
                "surface": str(item.get("surface") or ""),
                "path": str(item.get("path") or "").replace("\\", "/").strip("/"),
                "evidence_type": str(item.get("evidence_type") or ""),
                "anchor_type": str(item.get("anchor_type") or "")[:80],
            })
    confidence = str(data.get("confidence") or "low").lower()
    if confidence not in {"high", "medium", "low"}:
        confidence = "low"
        errors.append("confidence is outside the bounded vocabulary")
    return GlobalAdjudicatorProposal(
        primary_surfaces=primary,
        secondary_surfaces=secondary,
        auxiliary_surfaces=auxiliary,
        ranking_reasons=tuple(reasons),
        contradictions=tuple(contradictions),
        evidence_requiring_verification=tuple(evidence),
        confidence=confidence,
        parse_errors=tuple(errors),
    )


def _related_path(path: str, node: PackageRuntimeNode) -> bool:
    return bool(path) and (
        _under(path, node.root)
        or path in node.manifests
        or path in node.declared_entries
    )


def _verify_evidence(
    claim: Mapping[str, str],
    nodes: Mapping[str, PackageRuntimeNode],
    repository_map: RepositoryMap,
    anchor_model: RepositoryAnchorModel,
    known_paths: set[str],
) -> dict[str, str] | None:
    surface = str(claim.get("surface") or "")
    path = str(claim.get("path") or "")
    evidence_type = str(claim.get("evidence_type") or "")
    node = nodes.get(surface)
    if not node or path not in known_paths or not _related_path(path, node):
        return None
    anchors = [anchor for anchor in anchor_model.anchors if anchor.path == path and _under(path, node.root)]
    if evidence_type == "manifest" and path in node.manifests:
        verified_by = "package manifest ownership"
    elif evidence_type == "runtime_entry" and (path in node.declared_entries or anchors):
        verified_by = "resolved manifest entry or positive structural anchor"
    elif evidence_type == "workspace_edge" and any(
        edge.manifest == path and (edge.source == surface or edge.target == surface)
        for edge in repository_map.package_edges
    ):
        verified_by = "manifest package/workspace graph edge"
    elif evidence_type == "structural_anchor" and any(
        not claim.get("anchor_type") or anchor.anchor_type == claim.get("anchor_type")
        for anchor in anchors
    ):
        verified_by = "positive structural anchor contract"
    else:
        return None
    return {
        "surface": surface,
        "path": path,
        "evidence_type": evidence_type,
        "verified_by": verified_by,
    }


def verify_global_adjudication(
    proposal: GlobalAdjudicatorProposal,
    repository_map: RepositoryMap,
    anchor_model: RepositoryAnchorModel,
    known_paths: Iterable[str],
    candidate_surface_ids: Iterable[str],
) -> VerifiedGlobalAdjudication:
    candidates = tuple(candidate_surface_ids)
    candidate_set = set(candidates)
    nodes = {node.node_id: node for node in repository_map.packages if node.node_id in candidate_set}
    known = {str(path).replace("\\", "/").strip("/") for path in known_paths if path}
    rejected: list[dict[str, str]] = []
    diagnostics = list(proposal.parse_errors)

    verified_evidence: list[dict[str, str]] = []
    for claim in proposal.evidence_requiring_verification:
        verified = _verify_evidence(claim, nodes, repository_map, anchor_model, known)
        if verified:
            verified_evidence.append(verified)
        else:
            rejected.append({
                "claim_type": str(claim.get("evidence_type") or "evidence"),
                "surface": str(claim.get("surface") or ""),
                "path": str(claim.get("path") or ""),
                "reason": "not licensed by deterministic manifest, graph, entry, or anchor evidence",
            })

    verified_reasons: list[dict[str, Any]] = []
    for reason in proposal.ranking_reasons:
        surface = str(reason.get("surface") or "")
        paths = list(reason.get("evidence_paths") or [])
        node = nodes.get(surface)
        if node and paths and all(path in known and _related_path(path, node) for path in paths):
            verified_reasons.append({
                **reason,
                "state": "evidence_paths_verified_ranking_judgment",
            })
        else:
            rejected.append({
                "claim_type": "ranking_reason",
                "surface": surface,
                "path": ",".join(paths),
                "reason": "ranking reason lacked valid surface-owned evidence paths",
            })

    verified_contradictions: list[dict[str, Any]] = []
    for contradiction in proposal.contradictions:
        surface = str(contradiction.get("surface") or "")
        paths = list(contradiction.get("evidence_paths") or [])
        node = nodes.get(surface)
        if node and paths and all(path in known and _related_path(path, node) for path in paths):
            verified_contradictions.append({
                **contradiction,
                "state": "evidence_paths_verified_claim_unscored",
            })
        else:
            rejected.append({
                "claim_type": "contradiction",
                "surface": surface,
                "path": ",".join(paths),
                "reason": "contradiction lacked valid surface-owned evidence paths",
            })

    reason_surfaces = {item["surface"] for item in verified_reasons}
    anchors_by_surface = {
        surface: any(_under(anchor.path, nodes[surface].root) for anchor in anchor_model.anchors)
        for surface in nodes
    }
    graph_surfaces = {
        endpoint
        for edge in repository_map.package_edges
        for endpoint in (edge.source, edge.target)
        if endpoint in nodes
    }
    structurally_supported = {
        surface for surface, node in nodes.items()
        if (
            node.manifests
            or node.declared_entries
            or node.deployable
            or node.public
            or anchors_by_surface.get(surface)
            or surface in graph_surfaces
        )
    }
    ungrounded_primary = [
        surface for surface in proposal.primary_surfaces
        if surface not in reason_surfaces or surface not in structurally_supported
    ]
    if ungrounded_primary:
        diagnostics.append(
            "primary surfaces lacked deterministic structure or a path-grounded comparative reason:"
            + ",".join(ungrounded_primary)
        )

    valid = not proposal.parse_errors and not ungrounded_primary
    if any(surface not in nodes for surface in (
        proposal.primary_surfaces + proposal.secondary_surfaces + proposal.auxiliary_surfaces
    )):
        valid = False
        diagnostics.append("classification referenced a surface outside the bounded candidate set")
    return VerifiedGlobalAdjudication(
        primary_surface_ids=proposal.primary_surfaces if valid else (),
        secondary_surface_ids=proposal.secondary_surfaces if valid else (),
        auxiliary_surface_ids=proposal.auxiliary_surfaces if valid else (),
        verified_ranking_reasons=tuple(verified_reasons),
        verified_contradictions=tuple(verified_contradictions),
        verified_evidence=tuple(verified_evidence),
        rejected_claims=tuple(rejected),
        confidence=proposal.confidence,
        valid=valid,
        diagnostics=tuple(diagnostics),
    )


async def run_shadow_global_adjudication(
    repository: str,
    repository_map: RepositoryMap,
    identity: RepositoryIdentity,
    anchor_model: RepositoryAnchorModel,
    known_paths: Iterable[str],
    adjudicator: AdjudicatorCallable,
) -> ShadowGlobalRecommendation:
    """Run at most one global comparison without changing Phase 8A output."""

    ambiguity = assess_global_surface_ambiguity(repository_map, identity, anchor_model)
    baseline = tuple(repository_map.primary_surface_ids)
    if not ambiguity.triggered:
        return ShadowGlobalRecommendation(
            mode="shadow_evaluation_only",
            ambiguity=ambiguity,
            baseline_surface_ids=baseline,
            assisted_surface_ids=baseline,
            primary_surface_ids=baseline,
            secondary_surface_ids=(),
            auxiliary_surface_ids=(),
            adjudication=None,
            adjudicator_calls=0,
            adjudicator_tool_calls=0,
            prompt_bytes=0,
            diagnostics=("deterministic ambiguity gate did not trigger",),
        )

    request = build_global_adjudicator_request(repository, repository_map, identity, anchor_model)
    candidates = tuple(item["id"] for item in request["candidate_surfaces"])
    prompt_bytes = len(adjudicator_user_prompt(request).encode("utf-8"))
    if prompt_bytes > MAX_PROMPT_BYTES:
        return ShadowGlobalRecommendation(
            mode="shadow_evaluation_only",
            ambiguity=ambiguity,
            baseline_surface_ids=baseline,
            assisted_surface_ids=baseline,
            primary_surface_ids=baseline,
            secondary_surface_ids=(),
            auxiliary_surface_ids=(),
            adjudication=None,
            adjudicator_calls=0,
            adjudicator_tool_calls=0,
            prompt_bytes=prompt_bytes,
            diagnostics=("bounded adjudicator prompt exceeded the hard byte limit",),
        )
    try:
        payload = await adjudicator(request)
    except Exception as error:  # pragma: no cover - exercised by evaluator failure records
        return ShadowGlobalRecommendation(
            mode="shadow_evaluation_only",
            ambiguity=ambiguity,
            baseline_surface_ids=baseline,
            assisted_surface_ids=baseline,
            primary_surface_ids=baseline,
            secondary_surface_ids=(),
            auxiliary_surface_ids=(),
            adjudication=None,
            adjudicator_calls=1,
            adjudicator_tool_calls=0,
            prompt_bytes=prompt_bytes,
            diagnostics=(f"adjudicator failed closed:{type(error).__name__}",),
        )
    proposal = parse_global_adjudicator_proposal(payload, candidates)
    verified = verify_global_adjudication(
        proposal,
        repository_map,
        anchor_model,
        known_paths,
        candidates,
    )
    assisted = verified.primary_surface_ids if verified.valid else baseline
    return ShadowGlobalRecommendation(
        mode="shadow_evaluation_only",
        ambiguity=ambiguity,
        baseline_surface_ids=baseline,
        assisted_surface_ids=assisted,
        primary_surface_ids=verified.primary_surface_ids if verified.valid else baseline,
        secondary_surface_ids=verified.secondary_surface_ids,
        auxiliary_surface_ids=verified.auxiliary_surface_ids,
        adjudication=verified,
        adjudicator_calls=1,
        adjudicator_tool_calls=0,
        prompt_bytes=prompt_bytes,
        diagnostics=verified.diagnostics,
    )

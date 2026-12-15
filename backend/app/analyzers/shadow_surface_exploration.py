"""Bounded, evaluation-only exploration of ambiguous repository surfaces.

Phase 8A remains the production source of repository-map decisions.  This
module is intentionally not imported by the analysis API or file reader.  It
lets an evaluator ask a small number of independent workers where additional
evidence may exist, then admits only claims that the deterministic repository
map and anchor contracts can prove.

Workers never create architecture facts.  Their confidence and prose do not
affect scoring; only verified manifests, entries, workspace edges, and
structural anchors can change the shadow recommendation.
"""

from __future__ import annotations

import asyncio
from dataclasses import asdict, dataclass, field, replace
import json
import os
import re
from typing import Any, Awaitable, Callable, Iterable, Mapping

from app.analyzers.repository_anchors import (
    RepositoryAnchor,
    RepositoryAnchorModel,
    RepositoryIdentity,
    build_repository_anchor_model,
)
from app.analyzers.repository_map import primary_runtime_records
from app.analyzers.repository_map_models import PackageRuntimeNode, RepositoryMap


MAX_EXPLORE_WORKERS = 3
MAX_WORKER_TURNS = 1
MAX_WORKER_CONTEXT_FILES = 8
MAX_WORKER_CONTEXT_BYTES = 64 * 1024
MAX_WORKER_TREE_PATHS = 180
MAX_PROPOSED_EVIDENCE = 6
MAX_PROPOSED_ANCHORS = 4
MAX_VERIFICATION_READS_PER_WORKER = 3
MAX_VERIFICATION_BYTES_PER_WORKER = 96 * 1024
MAX_WORKER_TOOL_CALLS = 0
MAX_MODEL_CALLS_PER_WORKER = 1
AMBIGUITY_TRIGGER_SCORE = 45

PRODUCT_KINDS = {
    "application",
    "application/product",
    "application/platform",
    "backend/api",
    "platform",
    "monorepo/product",
}
PRODUCT_RUNTIME_ROLES = {
    "deployable application",
    "backend/API",
    "frontend",
    "worker",
}
ALLOWED_ROLES = {
    "deployable application",
    "backend/API",
    "frontend",
    "worker",
    "CLI",
    "public library",
    "framework",
    "SDK",
    "native package",
    "package/runtime",
}
ROLE_ALIASES = {
    "application": "deployable application",
    "app": "deployable application",
    "backend": "backend/API",
    "api": "backend/API",
    "backend/api": "backend/API",
    "command line": "CLI",
    "command-line": "CLI",
    "cli": "CLI",
    "library": "public library",
    "library/package": "public library",
    "web": "frontend",
}
ROLE_ANCHORS = {
    "deployable application": {
        "http_server", "server_startup", "framework_application",
        "user_facing_web_runtime", "primary_package_entry",
    },
    "backend/API": {"http_server", "server_startup", "api_router_root", "graphql_root"},
    "frontend": {"user_facing_web_runtime"},
    "worker": {"worker_runtime", "event_runtime"},
    "CLI": {"cli_dispatcher", "primary_package_entry"},
    "public library": {"public_library_api", "framework_application"},
    "framework": {"public_library_api", "framework_application"},
    "SDK": {"public_library_api"},
    "native package": {"primary_package_entry"},
}


WorkerCallable = Callable[[dict[str, Any]], Awaitable[dict[str, Any] | None]]
PathLoader = Callable[[tuple[str, ...]], Awaitable[list[dict[str, Any]]]]


@dataclass(frozen=True)
class ShadowExplorationBounds:
    maximum_workers: int = MAX_EXPLORE_WORKERS
    turns_per_worker: int = MAX_WORKER_TURNS
    context_files_per_worker: int = MAX_WORKER_CONTEXT_FILES
    context_bytes_per_worker: int = MAX_WORKER_CONTEXT_BYTES
    tree_paths_per_worker: int = MAX_WORKER_TREE_PATHS
    proposed_evidence_per_worker: int = MAX_PROPOSED_EVIDENCE
    proposed_anchors_per_worker: int = MAX_PROPOSED_ANCHORS
    verification_reads_per_worker: int = MAX_VERIFICATION_READS_PER_WORKER
    verification_bytes_per_worker: int = MAX_VERIFICATION_BYTES_PER_WORKER
    worker_tool_calls: int = MAX_WORKER_TOOL_CALLS
    model_calls_per_worker: int = MAX_MODEL_CALLS_PER_WORKER

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class AmbiguityAssessment:
    triggered: bool
    score: int
    reasons: tuple[str, ...]
    candidate_surface_ids: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ExploreWorkerProposal:
    surface: str
    proposed_role: str
    evidence_to_verify: tuple[dict[str, str], ...]
    expected_anchors: tuple[dict[str, str], ...]
    contradictions: tuple[dict[str, Any], ...]
    confidence: str
    parse_errors: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class VerifiedExploreProposal:
    surface_id: str
    proposed_role: str
    role_verified: bool
    verified_evidence: tuple[dict[str, str], ...]
    verified_anchors: tuple[dict[str, Any], ...]
    rejected_claims: tuple[dict[str, str], ...]
    contradictions: tuple[dict[str, Any], ...]
    worker_confidence: str
    advisory_score: int
    verification_files_read: tuple[str, ...] = ()
    verification_bytes: int = 0

    @property
    def eligible(self) -> bool:
        return self.role_verified and bool(self.verified_anchors or self.verified_evidence)

    def to_dict(self) -> dict[str, Any]:
        return {**asdict(self), "eligible": self.eligible}


@dataclass(frozen=True)
class ShadowSurfaceRecommendation:
    mode: str
    ambiguity: AmbiguityAssessment
    baseline_surface_ids: tuple[str, ...]
    assisted_surface_ids: tuple[str, ...]
    proposals: tuple[VerifiedExploreProposal, ...]
    worker_count: int
    model_calls: int
    worker_tool_calls: int
    verification_read_calls: int
    prompt_bytes: int
    verification_bytes: int
    bounds: ShadowExplorationBounds = field(default_factory=ShadowExplorationBounds)
    diagnostics: tuple[str, ...] = ()

    @property
    def production_changed(self) -> bool:
        return False

    def to_dict(self) -> dict[str, Any]:
        return {
            **asdict(self),
            "production_changed": False,
            "proposals": [item.to_dict() for item in self.proposals],
        }


def _under(path: str, root: str) -> bool:
    normalized = str(path or "").replace("\\", "/").strip("/")
    root = str(root or ".").replace("\\", "/").strip("/") or "."
    return root == "." or normalized == root or normalized.startswith(f"{root}/")


def _auxiliary_path(path: str) -> bool:
    tokens = set(re.findall(r"[a-z0-9]+", str(path or "").lower()))
    return bool(tokens.intersection({
        "acceptance", "bench", "benchmark", "benchmarks", "devel", "dev",
        "doc", "docs", "example", "examples", "fixture", "fixtures",
        "release", "script", "scripts", "storybook", "test", "tests",
        "testing", "tooling",
    }))


def _canonical_role(value: Any) -> str:
    raw = str(value or "").strip()
    if raw in ALLOWED_ROLES:
        return raw
    lowered = raw.lower().replace("_", " ").replace("-", " ")
    if lowered in ROLE_ALIASES:
        return ROLE_ALIASES[lowered]
    # Workers occasionally add a harmless qualifier to one of the enumerated
    # roles.  Canonicalization may remove that prose, but it cannot license the
    # role: `_verify_role` still requires the exact deterministic contract.
    if "frontend" in lowered or "browser" in lowered or "web client" in lowered:
        return "frontend"
    if "backend" in lowered or "api server" in lowered or "server runtime" in lowered:
        return "backend/API"
    if "worker" in lowered or "job runtime" in lowered:
        return "worker"
    if "command" in lowered or re.search(r"\bcli\b", lowered):
        return "CLI"
    if "framework" in lowered:
        return "framework"
    if re.search(r"\bsdk\b", lowered):
        return "SDK"
    if "library" in lowered:
        return "public library"
    if "native" in lowered:
        return "native package"
    if "application" in lowered or "product runtime" in lowered:
        return "deployable application"
    return ""


def assess_surface_ambiguity(
    repository_map: RepositoryMap,
    identity: RepositoryIdentity,
    anchor_model: RepositoryAnchorModel | None = None,
) -> AmbiguityAssessment:
    """Gate exploration using repository-level uncertainty, not repo names."""

    packages = [
        item for item in repository_map.packages
        if not item.auxiliary and item.source_file_count > 0
    ]
    selected = [item for item in packages if item.node_id in repository_map.primary_surface_ids]
    rejected = [item for item in packages if item.node_id not in repository_map.primary_surface_ids]
    reasons: list[str] = []
    score = 0
    product_like = identity.project_kind.lower() in PRODUCT_KINDS

    if not selected:
        score += 100
        reasons.append("no primary product surface was selected")
    if len(packages) >= 8:
        score += 15
        reasons.append("many non-auxiliary package/runtime candidates")
    if len(packages) >= 20:
        score += 10
        reasons.append("large heterogeneous package graph")

    ordered = sorted(packages, key=lambda item: (-item.score, item.root.count("/"), item.root))
    if selected and rejected:
        selected_floor = min(item.score for item in selected)
        best_rejected = max(rejected, key=lambda item: item.score)
        margin = selected_floor - best_rejected.score
        if margin < 35:
            score += 30
            reasons.append("selected and rejected surface scores are near tied")
        elif margin < 80:
            score += 15
            reasons.append("surface score margin is narrow")

    primary_anchor_paths = set(anchor_model.primary_anchor_paths if anchor_model else ())
    for node in selected:
        has_anchor = any(_under(path, node.root) for path in primary_anchor_paths)
        has_declared_entry = bool(node.declared_entries)
        if not has_anchor and not has_declared_entry:
            score += 25
            reasons.append(f"selected surface {node.root} lacks a verified structural entry")

    if product_like and selected and all(
        item.kind in {"CLI", "SDK", "public library", "package/runtime"}
        for item in selected
    ):
        score += 45
        reasons.append("selected surface role conflicts with product identity")

    complementary = [
        item for item in rejected
        if item.deployable
        and item.kind in PRODUCT_RUNTIME_ROLES
        and item.kind not in {selected_item.kind for selected_item in selected}
    ]
    if product_like and complementary:
        score += 25
        reasons.append("a rejected complementary deployable surface remains plausible")

    root_aggregator = next(
        (
            item for item in packages
            if item.root == "." and item.workspace_members and not item.declared_entries
        ),
        None,
    )
    deployable_children = [item for item in packages if item.root != "." and item.deployable]
    if root_aggregator and len(deployable_children) >= 2:
        score += 20
        reasons.append("workspace aggregator contains multiple deployable children")

    # Small repositories with a manifest-bound primary entry are deliberately
    # kept out of the shadow experiment.
    if (
        len(packages) <= 3
        and selected
        and all(item.declared_entries or any(_under(path, item.root) for path in primary_anchor_paths) for item in selected)
        and not complementary
    ):
        score = max(0, score - 50)
        reasons.append("small repository has a decisive manifest or anchor signal")

    candidates: list[PackageRuntimeNode] = []
    for node in sorted(
        selected + rejected,
        key=lambda item: (
            item.node_id not in repository_map.primary_surface_ids,
            -item.score,
            item.root.count("/"),
            item.root,
        ),
    ):
        if len(candidates) >= MAX_EXPLORE_WORKERS:
            break
        if node in candidates:
            continue
        if node.node_id not in repository_map.primary_surface_ids:
            best_score = ordered[0].score if ordered else node.score
            structurally_interesting = bool(node.declared_entries or node.deployable or node.public)
            if node.score < best_score - 180 or not structurally_interesting:
                continue
        candidates.append(node)

    triggered = score >= AMBIGUITY_TRIGGER_SCORE and bool(candidates)
    return AmbiguityAssessment(
        triggered=triggered,
        score=score,
        reasons=tuple(dict.fromkeys(reasons)),
        candidate_surface_ids=tuple(item.node_id for item in candidates) if triggered else (),
    )


def _surface_paths(
    node: PackageRuntimeNode,
    known_paths: Iterable[str],
) -> tuple[str, ...]:
    paths = [path for path in known_paths if _under(path, node.root)]

    def rank(path: str) -> tuple[int, int, str]:
        basename = os.path.basename(path).lower()
        important = (
            0 if path in node.declared_entries
            else 1 if path in node.manifests
            else 2 if basename in {"main.py", "__main__.py", "main.ts", "main.js", "main.go", "main.rs", "asgi.py", "wsgi.py"}
            else 3 if basename in {"server.ts", "server.js", "server.py", "app.py", "urls.py", "routes.py", "router.py", "schema.py"}
            else 4
        )
        return important, path.count("/"), path

    return tuple(sorted(paths, key=rank)[:MAX_WORKER_TREE_PATHS])


def build_worker_request(
    repository: str,
    repository_map: RepositoryMap,
    identity: RepositoryIdentity,
    node: PackageRuntimeNode,
    items: Iterable[dict[str, Any]],
    known_paths: Iterable[str],
) -> dict[str, Any]:
    content_items: list[dict[str, str]] = []
    used_bytes = 0
    preferred = sorted(
        (
            item for item in items
            if item.get("content") is not None and _under(str(item.get("path") or ""), node.root)
        ),
        key=lambda item: (
            str(item.get("path")) not in node.manifests,
            str(item.get("path")) not in node.declared_entries,
            str(item.get("path")).count("/"),
            str(item.get("path")),
        ),
    )
    for item in preferred:
        if len(content_items) >= MAX_WORKER_CONTEXT_FILES:
            break
        content = str(item.get("content") or "")
        encoded = content.encode("utf-8")
        remaining = MAX_WORKER_CONTEXT_BYTES - used_bytes
        if remaining <= 0:
            break
        clipped = encoded[:remaining].decode("utf-8", errors="ignore")
        content_items.append({"path": str(item.get("path")), "content": clipped})
        used_bytes += len(clipped.encode("utf-8"))

    return {
        "repository": repository,
        "identity": {
            "project_name": identity.project_name,
            "purpose": identity.purpose,
            "project_kind": identity.project_kind,
            "runtime_surfaces": list(identity.runtime_surfaces),
        },
        "candidate_surface": {
            "id": node.node_id,
            "root": node.root,
            "name": node.name,
            "deterministic_kind": node.kind,
            "score": node.score,
            "manifests": list(node.manifests),
            "scripts": list(node.scripts),
            "bins": list(node.bins),
            "exports": list(node.exports),
            "declared_entries": list(node.declared_entries),
            "dependencies": list(node.dependencies)[:80],
            "workspace_members": list(node.workspace_members)[:80],
            "deployable": node.deployable,
            "public": node.public,
        },
        "manifest_graph_edges": [
            edge.to_dict()
            for edge in repository_map.package_edges
            if edge.source == node.node_id or edge.target == node.node_id
        ][:80],
        "candidate_tree_paths": list(_surface_paths(node, known_paths)),
        "bounded_file_contents": content_items,
        "output_contract": {
            "surface": "exact candidate surface id",
            "proposed_role": sorted(ALLOWED_ROLES),
            "evidence_to_verify": [
                {
                    "path": "repository-relative path",
                    "evidence_type": "manifest|runtime_entry|workspace_edge|source_anchor",
                    "claim": "short statement to verify",
                }
            ],
            "expected_anchors": [
                {"path": "repository-relative path", "anchor_type": "structural anchor type"}
            ],
            "contradictions": [
                {"claim": "short contradiction", "evidence_paths": ["repository-relative path"]}
            ],
            "confidence": "high|medium|low",
        },
        "bounds": ShadowExplorationBounds().to_dict(),
    }


def worker_system_prompt() -> str:
    return (
        "You are a bounded repository-surface exploration worker. Assess only the supplied candidate surface. "
        "Return one JSON object matching output_contract exactly. Propose evidence for deterministic verification; "
        "do not create architecture, flows, graph edges, or facts not represented by supplied metadata/tree paths. "
        "Use only repository-relative paths present in candidate_tree_paths or bounded_file_contents. "
        "A promising filename alone is not an anchor. Keep lists short and return no prose outside JSON."
    )


def worker_user_prompt(request: Mapping[str, Any]) -> str:
    return json.dumps(request, ensure_ascii=False, separators=(",", ":"))


def parse_worker_proposal(payload: Mapping[str, Any] | None, expected_surface: str) -> ExploreWorkerProposal:
    errors: list[str] = []
    data = payload if isinstance(payload, Mapping) else {}
    surface = str(data.get("surface") or "")
    if surface != expected_surface:
        errors.append("surface does not match the assigned candidate")
    proposed_role = _canonical_role(data.get("proposed_role"))
    if not proposed_role:
        errors.append("proposed role is not in the bounded role vocabulary")

    evidence: list[dict[str, str]] = []
    raw_evidence = data.get("evidence_to_verify")
    if isinstance(raw_evidence, list):
        for item in raw_evidence[:MAX_PROPOSED_EVIDENCE]:
            if not isinstance(item, Mapping):
                continue
            evidence.append({
                "path": str(item.get("path") or "").replace("\\", "/").strip("/"),
                "evidence_type": str(item.get("evidence_type") or ""),
                "claim": str(item.get("claim") or "")[:300],
            })

    anchors: list[dict[str, str]] = []
    raw_anchors = data.get("expected_anchors")
    if isinstance(raw_anchors, list):
        for item in raw_anchors[:MAX_PROPOSED_ANCHORS]:
            if not isinstance(item, Mapping):
                continue
            anchors.append({
                "path": str(item.get("path") or "").replace("\\", "/").strip("/"),
                "anchor_type": str(item.get("anchor_type") or "")[:80],
            })

    contradictions: list[dict[str, Any]] = []
    raw_contradictions = data.get("contradictions")
    if isinstance(raw_contradictions, list):
        for item in raw_contradictions[:4]:
            if not isinstance(item, Mapping):
                continue
            paths = item.get("evidence_paths")
            contradictions.append({
                "claim": str(item.get("claim") or "")[:300],
                "evidence_paths": [
                    str(path).replace("\\", "/").strip("/")
                    for path in paths[:4]
                ] if isinstance(paths, list) else [],
            })

    confidence = str(data.get("confidence") or "low").lower()
    if confidence not in {"high", "medium", "low"}:
        confidence = "low"
        errors.append("worker confidence was outside the bounded vocabulary")
    return ExploreWorkerProposal(
        surface=surface,
        proposed_role=proposed_role,
        evidence_to_verify=tuple(evidence),
        expected_anchors=tuple(anchors),
        contradictions=tuple(contradictions),
        confidence=confidence,
        parse_errors=tuple(errors),
    )


def _node_anchor_model(
    repository_map: RepositoryMap,
    identity: RepositoryIdentity,
    node: PackageRuntimeNode,
    items: Iterable[dict[str, Any]],
    known_paths: Iterable[str],
) -> RepositoryAnchorModel:
    runtimes = []
    for record in primary_runtime_records(repository_map):
        runtimes.append({**record, "primary": record["runtime_id"] == f"runtime:{node.root}"})
    return build_repository_anchor_model(identity, items, known_paths, runtimes)


def _verify_role(
    node: PackageRuntimeNode,
    role: str,
    identity: RepositoryIdentity,
    anchors: Iterable[RepositoryAnchor],
) -> bool:
    anchor_types = {item.anchor_type for item in anchors if _under(item.path, node.root)}
    if role == node.kind:
        if role in ROLE_ANCHORS:
            if anchor_types.intersection(ROLE_ANCHORS[role]):
                return True
            if role in {"CLI", "native package"}:
                return any(not _auxiliary_path(path) for path in node.declared_entries)
            return False
        return bool(node.declared_entries or node.deployable or node.public)
    if anchor_types.intersection(ROLE_ANCHORS.get(role, set())):
        if role == "CLI":
            return bool(node.bins or node.declared_entries) and identity.project_kind == "CLI"
        if role in {"public library", "framework", "SDK"}:
            expected_identity = {
                "public library": {"library", "library/package", "framework"},
                "framework": {"framework"},
                "SDK": {"SDK", "library", "library/package"},
            }[role]
            return identity.project_kind in expected_identity or node.public
        return True
    return False


def _verify_evidence_claim(
    claim: Mapping[str, str],
    node: PackageRuntimeNode,
    repository_map: RepositoryMap,
    anchors_by_path: Mapping[str, list[RepositoryAnchor]],
    known: set[str],
) -> dict[str, str] | None:
    path = str(claim.get("path") or "")
    evidence_type = str(claim.get("evidence_type") or "")
    if not path or path not in known or not _under(path, node.root) or _auxiliary_path(path):
        return None
    if evidence_type == "manifest" and path in node.manifests:
        return {"path": path, "evidence_type": evidence_type, "verified_by": "package manifest ownership"}
    if evidence_type == "runtime_entry" and (
        path in node.declared_entries or path in anchors_by_path
    ):
        return {"path": path, "evidence_type": evidence_type, "verified_by": "resolved entry or structural anchor"}
    if evidence_type == "source_anchor" and path in anchors_by_path:
        return {"path": path, "evidence_type": evidence_type, "verified_by": "positive structural anchor contract"}
    if evidence_type == "workspace_edge" and any(
        edge.manifest == path and (edge.source == node.node_id or edge.target == node.node_id)
        for edge in repository_map.package_edges
    ):
        return {"path": path, "evidence_type": evidence_type, "verified_by": "manifest workspace/dependency edge"}
    return None


async def _verify_proposal(
    proposal: ExploreWorkerProposal,
    node: PackageRuntimeNode,
    repository_map: RepositoryMap,
    identity: RepositoryIdentity,
    items: list[dict[str, Any]],
    known_paths: Iterable[str],
    path_sizes: Mapping[str, int],
    path_loader: PathLoader | None,
) -> VerifiedExploreProposal:
    known = set(known_paths)
    existing = {str(item.get("path") or "") for item in items}
    requested: list[str] = []
    proposed_paths = [
        str(item.get("path") or "")
        for item in list(proposal.expected_anchors) + list(proposal.evidence_to_verify)
    ]
    for path in proposed_paths:
        if (
            path
            and path in known
            and _under(path, node.root)
            and path not in existing
            and path not in requested
            and len(requested) < MAX_VERIFICATION_READS_PER_WORKER
        ):
            declared_size = int(path_sizes.get(path, 0) or 0)
            if declared_size and declared_size > MAX_VERIFICATION_BYTES_PER_WORKER:
                continue
            requested.append(path)

    loaded: list[dict[str, Any]] = []
    if requested and path_loader:
        loaded = list(await path_loader(tuple(requested)))
    admitted_loaded: list[dict[str, Any]] = []
    used_bytes = 0
    for item in loaded:
        path = str(item.get("path") or "")
        if path not in requested or path not in known or not _under(path, node.root):
            continue
        content = str(item.get("content") or "")
        size = len(content.encode("utf-8"))
        if used_bytes + size > MAX_VERIFICATION_BYTES_PER_WORKER:
            continue
        used_bytes += size
        admitted_loaded.append({"path": path, "content": content})

    verification_items = items + admitted_loaded
    anchor_model = _node_anchor_model(repository_map, identity, node, verification_items, known)
    anchors_by_path: dict[str, list[RepositoryAnchor]] = {}
    for anchor in anchor_model.anchors:
        anchors_by_path.setdefault(anchor.path, []).append(anchor)

    verified_anchors: list[dict[str, Any]] = []
    rejected: list[dict[str, str]] = []
    for claim in proposal.expected_anchors:
        path = claim.get("path", "")
        expected_type = claim.get("anchor_type", "")
        match = next(
            (
                anchor for anchor in anchors_by_path.get(path, [])
                if anchor.anchor_type == expected_type and _under(anchor.path, node.root)
            ),
            None,
        )
        if match:
            verified_anchors.append({
                "path": match.path,
                "anchor_type": match.anchor_type,
                "symbol": match.symbol,
                "evidence": list(match.evidence),
                "confidence": match.confidence,
            })
        else:
            rejected.append({"claim_type": "anchor", "path": path, "reason": "no matching positive structural contract"})

    verified_evidence: list[dict[str, str]] = []
    for claim in proposal.evidence_to_verify:
        verified = _verify_evidence_claim(claim, node, repository_map, anchors_by_path, known)
        if verified:
            verified_evidence.append(verified)
        else:
            rejected.append({
                "claim_type": str(claim.get("evidence_type") or "evidence"),
                "path": str(claim.get("path") or ""),
                "reason": "claim was not licensed by deterministic metadata or anchor syntax",
            })

    verified_contradictions: list[dict[str, Any]] = []
    for contradiction in proposal.contradictions:
        paths = contradiction.get("evidence_paths", [])
        if paths and all(path in known and _under(path, node.root) for path in paths):
            verified_contradictions.append({
                "claim": contradiction.get("claim", ""),
                "evidence_paths": list(paths),
                "state": "paths_verified_claim_unscored",
            })

    role_verified = not proposal.parse_errors and _verify_role(
        node,
        proposal.proposed_role,
        identity,
        [anchor for values in anchors_by_path.values() for anchor in values],
    )
    advisory_score = (
        node.score
        + (40 if role_verified else 0)
        + min(70, len(verified_anchors) * 35)
        + min(30, len(verified_evidence) * 10)
    )
    return VerifiedExploreProposal(
        surface_id=node.node_id,
        proposed_role=proposal.proposed_role,
        role_verified=role_verified,
        verified_evidence=tuple(verified_evidence),
        verified_anchors=tuple(verified_anchors),
        rejected_claims=tuple(rejected),
        contradictions=tuple(verified_contradictions),
        worker_confidence=proposal.confidence,
        advisory_score=advisory_score,
        verification_files_read=tuple(item["path"] for item in admitted_loaded),
        verification_bytes=used_bytes,
    )


def _assisted_selection(
    repository_map: RepositoryMap,
    identity: RepositoryIdentity,
    proposals: Iterable[VerifiedExploreProposal],
) -> tuple[str, ...]:
    baseline = list(repository_map.primary_surface_ids)
    nodes = {item.node_id: item for item in repository_map.packages}
    eligible = sorted(
        (item for item in proposals if item.eligible and item.surface_id in nodes),
        key=lambda item: (-item.advisory_score, nodes[item.surface_id].root),
    )
    if not eligible:
        return tuple(baseline)

    product_like = identity.project_kind.lower() in PRODUCT_KINDS
    assisted = list(baseline)
    proposal_by_id = {item.surface_id: item for item in proposals}
    # A baseline surface is removable only when it has no manifest-bound entry,
    # its assigned worker could not verify a role/anchor, and another candidate
    # has positive verified evidence.  Missing or failed workers therefore
    # never subtract a deterministic Phase 8A decision.
    if eligible and len(assisted) > 1:
        assisted = [
            surface_id
            for surface_id in assisted
            if not (
                surface_id in proposal_by_id
                and not proposal_by_id[surface_id].eligible
                and not nodes[surface_id].declared_entries
                and any(
                    alternative.surface_id != surface_id
                    and alternative.advisory_score >= nodes[surface_id].score + 40
                    and alternative.proposed_role in PRODUCT_RUNTIME_ROLES
                    for alternative in eligible
                )
            )
        ] or list(baseline)
    for proposal in eligible:
        node = nodes[proposal.surface_id]
        if proposal.surface_id in assisted:
            continue
        current_nodes = [nodes[item] for item in assisted if item in nodes]
        complementary = proposal.proposed_role not in {
            current.kind for current in current_nodes
        }
        best_score = max((item.score for item in current_nodes), default=node.score)
        if (
            len(assisted) < 3
            and node.score >= best_score - 180
            and (not product_like or complementary or proposal.proposed_role in PRODUCT_RUNTIME_ROLES)
        ):
            assisted.append(proposal.surface_id)

    # Replace a structurally unverified baseline only when the verified
    # candidate is materially stronger.  No worker confidence is consulted.
    verified_by_id = {item.surface_id: item for item in eligible}
    if eligible and assisted:
        strongest = eligible[0]
        weakest_id = min(assisted, key=lambda item: nodes[item].score if item in nodes else -10_000)
        weakest = nodes.get(weakest_id)
        if (
            strongest.surface_id not in assisted
            and weakest
            and not weakest.declared_entries
            and strongest.advisory_score >= weakest.score + 80
        ):
            assisted[assisted.index(weakest_id)] = strongest.surface_id
    return tuple(dict.fromkeys(assisted[:3]))


async def run_shadow_surface_exploration(
    repository: str,
    repository_map: RepositoryMap,
    identity: RepositoryIdentity,
    anchor_model: RepositoryAnchorModel,
    items: Iterable[dict[str, Any]],
    known_paths: Iterable[str],
    worker: WorkerCallable,
    *,
    path_sizes: Mapping[str, int] | None = None,
    path_loader: PathLoader | None = None,
) -> ShadowSurfaceRecommendation:
    """Run 0-3 independent workers and return a verified shadow recommendation."""

    ambiguity = assess_surface_ambiguity(repository_map, identity, anchor_model)
    baseline = tuple(repository_map.primary_surface_ids)
    if not ambiguity.triggered:
        return ShadowSurfaceRecommendation(
            mode="shadow_evaluation_only",
            ambiguity=ambiguity,
            baseline_surface_ids=baseline,
            assisted_surface_ids=baseline,
            proposals=(),
            worker_count=0,
            model_calls=0,
            worker_tool_calls=0,
            verification_read_calls=0,
            prompt_bytes=0,
            verification_bytes=0,
            diagnostics=("deterministic ambiguity gate did not trigger",),
        )

    node_by_id = {item.node_id: item for item in repository_map.packages}
    item_list = list(items)
    known = tuple(dict.fromkeys(str(path).replace("\\", "/").strip("/") for path in known_paths if path))
    requests: list[tuple[PackageRuntimeNode, dict[str, Any]]] = []
    for surface_id in ambiguity.candidate_surface_ids[:MAX_EXPLORE_WORKERS]:
        node = node_by_id.get(surface_id)
        if not node:
            continue
        requests.append((node, build_worker_request(repository, repository_map, identity, node, item_list, known)))

    raw_payloads = await asyncio.gather(
        *(worker(request) for _, request in requests),
        return_exceptions=True,
    )
    parsed: list[tuple[PackageRuntimeNode, ExploreWorkerProposal]] = []
    diagnostics: list[str] = []
    for (node, _), payload in zip(requests, raw_payloads):
        if isinstance(payload, BaseException):
            diagnostics.append(f"worker for {node.node_id} failed closed:{type(payload).__name__}")
            payload = None
        parsed.append((node, parse_worker_proposal(payload, node.node_id)))

    verified = await asyncio.gather(
        *(
            _verify_proposal(
                proposal,
                node,
                repository_map,
                identity,
                item_list,
                known,
                path_sizes or {},
                path_loader,
            )
            for node, proposal in parsed
        )
    )
    assisted = _assisted_selection(repository_map, identity, verified)
    prompt_bytes = sum(
        len(worker_user_prompt(request).encode("utf-8"))
        for _, request in requests
    )
    return ShadowSurfaceRecommendation(
        mode="shadow_evaluation_only",
        ambiguity=ambiguity,
        baseline_surface_ids=baseline,
        assisted_surface_ids=assisted,
        proposals=tuple(verified),
        worker_count=len(requests),
        model_calls=len(requests),
        worker_tool_calls=0,
        verification_read_calls=sum(len(item.verification_files_read) for item in verified),
        prompt_bytes=prompt_bytes,
        verification_bytes=sum(item.verification_bytes for item in verified),
        diagnostics=tuple(diagnostics),
    )

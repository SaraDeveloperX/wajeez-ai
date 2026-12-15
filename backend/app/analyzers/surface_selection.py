"""Deterministic ambiguity handling for repository product surfaces.

This module consumes the verified repository map and manifest bindings.  It
does not rank repositories again and it never creates semantic architecture.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, replace
from typing import Any, Iterable, Literal

from app.analyzers.repository_anchors import manifest_anchor_bindings
from app.analyzers.repository_map_models import PackageRuntimeNode, RepositoryMap


AnalysisMode = Literal["automatic", "surface_selection_required"]


class SurfaceSelectionError(ValueError):
    """Raised when a requested surface is not one of the verified choices."""


@dataclass(frozen=True)
class VerifiedSurfaceAnchor:
    path: str
    anchor_type: str
    evidence: str
    symbol: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class SurfaceChoice:
    surface_id: str
    label: str
    product_role: str
    root: str
    verified_anchors: tuple[VerifiedSurfaceAnchor, ...]
    reason: str
    confidence: Literal["high", "medium", "low"]

    def to_dict(self) -> dict[str, Any]:
        value = asdict(self)
        value["verified_anchors"] = [item.to_dict() for item in self.verified_anchors]
        return value


@dataclass(frozen=True)
class SurfaceSelectionDecision:
    analysis_mode: AnalysisMode
    candidate_surfaces: tuple[SurfaceChoice, ...]
    selected_surface_id: str | None
    reason: str
    confidence: Literal["high", "medium", "low"]

    def to_dict(self) -> dict[str, Any]:
        return {
            "analysis_mode": self.analysis_mode,
            "candidate_surfaces": [item.to_dict() for item in self.candidate_surfaces],
            "selected_surface_id": self.selected_surface_id,
            "reason": self.reason,
            "confidence": self.confidence,
        }


_ROLE_LABELS = {
    "backend/api": "Backend / API application",
    "deployable application": "Application runtime",
    "frontend": "Web application",
    "worker": "Background worker",
    "cli": "Command-line interface",
    "framework": "Framework surface",
    "public library": "Library API",
    "sdk": "SDK",
    "native package": "Native runtime",
}


def _product_role(node: PackageRuntimeNode) -> str:
    return _ROLE_LABELS.get(node.kind.lower(), node.kind or "Product runtime")


def _choice_label(node: PackageRuntimeNode) -> str:
    role = _product_role(node)
    raw_name = node.name.strip()
    normalized_name = raw_name.removeprefix("@").replace("/", " ").replace("-", " ")
    normalized_name = " ".join(part for part in normalized_name.split() if part)
    generic_names = {
        "api", "app", "application", "backend", "cli", "core", "frontend",
        "main", "server", "service", "web", "worker",
    }
    if not normalized_name or normalized_name.lower() in generic_names:
        return role
    return f"{normalized_name} — {role}"


def _manifest_anchors_by_surface(
    repository_map: RepositoryMap,
    orientation_items: Iterable[dict],
    known_paths: Iterable[str],
) -> dict[str, tuple[VerifiedSurfaceAnchor, ...]]:
    grouped: dict[str, list[VerifiedSurfaceAnchor]] = {}
    for records in manifest_anchor_bindings(orientation_items, known_paths).values():
        for record in records:
            path = str(record.get("path") or "")
            node = repository_map.package_for_path(path)
            if not node:
                continue
            grouped.setdefault(node.node_id, []).append(
                VerifiedSurfaceAnchor(
                    path=path,
                    anchor_type=str(record.get("anchor_type") or "runtime_entry"),
                    evidence=str(record.get("evidence") or "manifest binding"),
                    symbol=(str(record["symbol"]) if record.get("symbol") else None),
                )
            )
    return {
        surface_id: tuple(
            sorted(
                {(
                    item.path,
                    item.anchor_type,
                    item.evidence,
                    item.symbol,
                ): item for item in anchors}.values(),
                key=lambda item: (item.path, item.anchor_type, item.symbol or ""),
            )[:3]
        )
        for surface_id, anchors in grouped.items()
    }


def derive_surface_selection(
    repository_map: RepositoryMap,
    orientation_items: Iterable[dict],
    known_paths: Iterable[str],
    *,
    selected_surface_id: str | None = None,
) -> SurfaceSelectionDecision:
    """Require a choice only for an existing verified same-role ambiguity."""
    nodes = {item.node_id: item for item in repository_map.packages}
    anchors_by_surface = _manifest_anchors_by_surface(
        repository_map, orientation_items, known_paths
    )
    ambiguous_groups: list[tuple[str, ...]] = []
    for uncertainty in repository_map.surface_uncertainties:
        if uncertainty.get("kind") != "indistinguishable_same_role_surfaces":
            continue
        ids = tuple(dict.fromkeys(str(item) for item in uncertainty.get("candidate_ids", ())))
        if len(ids) < 2:
            continue

        ambiguous_groups.append(ids)

    choice_by_id: dict[str, SurfaceChoice] = {}
    for surface_id in {item for group in ambiguous_groups for item in group}:
        node = nodes.get(surface_id)
        anchors = anchors_by_surface.get(surface_id, ())
        if (
            not node
            or node.auxiliary
            or node.surface_class == "auxiliary_tooling"
            or not anchors
            or not (node.deployable or node.public or node.declared_entries)
        ):
            continue
        manifest = anchors[0].evidence.split(":", 1)[0]
        choice_by_id[surface_id] = SurfaceChoice(
            surface_id=node.node_id,
            label=_choice_label(node),
            product_role=_product_role(node),
            root=node.root,
            verified_anchors=anchors,
            reason=(
                f"{_product_role(node)} with a repository-local entry bound by {manifest}; "
                "the verified repository metadata does not establish that it outranks the comparable alternative."
            ),
            confidence="high",
        )

    # An ambiguity record is actionable only when at least two choices in that
    # same verified comparison survive and one is already in the deterministic
    # primary set. Never combine unrelated one-sided uncertainties into a new
    # user choice that the repository map itself did not make.
    primary_ids = set(repository_map.primary_surface_ids)
    qualified_ids: set[str] = set()
    for group in ambiguous_groups:
        verified = tuple(surface_id for surface_id in group if surface_id in choice_by_id)
        if len(verified) >= 2 and primary_ids.intersection(verified):
            qualified_ids.update(verified)
    choices = [choice_by_id[surface_id] for surface_id in qualified_ids]
    choices.sort(key=lambda item: (-nodes[item.surface_id].score, item.root))
    choices = choices[:4]

    if len(choices) < 2:
        if selected_surface_id:
            raise SurfaceSelectionError(
                "This repository does not require product-surface selection."
            )
        return SurfaceSelectionDecision(
            analysis_mode="automatic",
            candidate_surfaces=(),
            selected_surface_id=None,
            reason="Verified repository metadata identifies an unambiguous primary product-surface set.",
            confidence="high",
        )

    allowed = {item.surface_id for item in choices}
    if selected_surface_id:
        if selected_surface_id not in allowed:
            raise SurfaceSelectionError(
                "The requested product surface is not one of the verified repository choices."
            )
        return SurfaceSelectionDecision(
            analysis_mode="automatic",
            candidate_surfaces=tuple(choices),
            selected_surface_id=selected_surface_id,
            reason="Deep analysis is scoped to the verified product surface selected by the user.",
            confidence="high",
        )
    return SurfaceSelectionDecision(
        analysis_mode="surface_selection_required",
        candidate_surfaces=tuple(choices),
        selected_surface_id=None,
        reason=(
            "Multiple comparable product-critical surfaces have verified runtime entries, "
            "but repository evidence cannot deterministically establish one as primary."
        ),
        confidence="medium",
    )


def scope_repository_map(
    repository_map: RepositoryMap,
    selected_surface_id: str,
) -> RepositoryMap:
    """Scope deep acquisition without changing repository identity or metadata."""
    if selected_surface_id not in {item.node_id for item in repository_map.packages}:
        raise SurfaceSelectionError("The selected product surface is not present in the repository map.")
    packages = tuple(
        replace(
            node,
            primary=node.node_id == selected_surface_id,
            surface_class=(
                "primary_product"
                if node.node_id == selected_surface_id
                else node.surface_class
                if node.surface_class == "auxiliary_tooling"
                else "secondary_supporting"
            ),
        )
        for node in repository_map.packages
    )
    secondary_ids = tuple(
        node.node_id
        for node in packages
        if node.node_id != selected_surface_id
        and node.surface_class == "secondary_supporting"
    )
    return replace(
        repository_map,
        packages=packages,
        primary_surface_ids=(selected_surface_id,),
        secondary_surface_ids=secondary_ids,
        rejected_surface_ids=tuple(
            node.node_id for node in packages if node.node_id != selected_surface_id
        ),
        diagnostics={
            **repository_map.diagnostics,
            "selected_surface_scope": selected_surface_id,
        },
    )

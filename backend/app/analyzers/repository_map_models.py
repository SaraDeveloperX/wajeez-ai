"""Deterministic repository-orientation models used before deep code analysis.

These records intentionally describe package and runtime *candidates*.  They are
selection metadata, not semantic architecture, and therefore never license an
Evidence IR relationship or a professional graph edge.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass(frozen=True)
class RepositoryArea:
    path: str
    category: str
    file_count: int
    source_file_count: int
    languages: dict[str, int]
    manifests: tuple[str, ...] = ()
    auxiliary: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class PackageRuntimeNode:
    node_id: str
    root: str
    name: str
    kind: str
    manifests: tuple[str, ...]
    source_roots: tuple[str, ...]
    languages: dict[str, int]
    source_file_count: int
    scripts: tuple[str, ...] = ()
    bins: tuple[str, ...] = ()
    exports: tuple[str, ...] = ()
    declared_entries: tuple[str, ...] = ()
    dependencies: tuple[str, ...] = ()
    workspace_members: tuple[str, ...] = ()
    description: str = ""
    deployable: bool = False
    public: bool = False
    auxiliary: bool = False
    primary: bool = False
    surface_class: str = "secondary_supporting"
    score: int = 0
    score_reasons: tuple[str, ...] = ()
    rejection_reasons: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class PackageRuntimeEdge:
    source: str
    target: str
    relationship_type: str
    manifest: str
    declaration: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class RepositoryMap:
    repository: str
    repository_kind: str
    language_distribution: dict[str, int]
    top_level_areas: tuple[RepositoryArea, ...]
    packages: tuple[PackageRuntimeNode, ...]
    package_edges: tuple[PackageRuntimeEdge, ...]
    manifests: tuple[str, ...]
    orientation_candidates: tuple[str, ...]
    structural_anchor_candidates: tuple[str, ...]
    primary_surface_ids: tuple[str, ...]
    rejected_surface_ids: tuple[str, ...]
    diagnostics: dict[str, Any] = field(default_factory=dict)
    secondary_surface_ids: tuple[str, ...] = ()
    auxiliary_surface_ids: tuple[str, ...] = ()
    surface_uncertainties: tuple[dict[str, Any], ...] = ()

    @property
    def primary_surfaces(self) -> tuple[PackageRuntimeNode, ...]:
        selected = set(self.primary_surface_ids)
        return tuple(node for node in self.packages if node.node_id in selected)

    @property
    def secondary_surfaces(self) -> tuple[PackageRuntimeNode, ...]:
        selected = set(self.secondary_surface_ids)
        return tuple(node for node in self.packages if node.node_id in selected)

    @property
    def auxiliary_surfaces(self) -> tuple[PackageRuntimeNode, ...]:
        selected = set(self.auxiliary_surface_ids)
        return tuple(node for node in self.packages if node.node_id in selected)

    def package_for_path(self, path: str) -> PackageRuntimeNode | None:
        matches = [
            node
            for node in self.packages
            if node.root == "."
            or path == node.root
            or path.startswith(f"{node.root}/")
        ]
        return max(matches, key=lambda node: len(node.root), default=None)

    def to_dict(self) -> dict[str, Any]:
        return {
            "repository": self.repository,
            "repository_kind": self.repository_kind,
            "language_distribution": dict(self.language_distribution),
            "top_level_areas": [item.to_dict() for item in self.top_level_areas],
            "packages": [item.to_dict() for item in self.packages],
            "package_edges": [item.to_dict() for item in self.package_edges],
            "manifests": list(self.manifests),
            "orientation_candidates": list(self.orientation_candidates),
            "structural_anchor_candidates": list(self.structural_anchor_candidates),
            "primary_surface_ids": list(self.primary_surface_ids),
            "secondary_surface_ids": list(self.secondary_surface_ids),
            "auxiliary_surface_ids": list(self.auxiliary_surface_ids),
            "surface_uncertainties": [dict(item) for item in self.surface_uncertainties],
            "rejected_surface_ids": list(self.rejected_surface_ids),
            "diagnostics": self.diagnostics,
        }

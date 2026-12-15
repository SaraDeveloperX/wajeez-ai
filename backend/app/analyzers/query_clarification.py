"""Deterministic query resolution and verified ambiguity reporting.

This module never calls a model. It derives the typed query contract from the
question, checks symbol and ownership candidates against the parser-backed
repository index, and exposes ambiguity only through verified index records.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, replace
from typing import Literal

from app.analyzers.evidence import normalize_repo_path
from app.analyzers.query_modes import QueryContract, route_query


ResolutionStatus = Literal[
    "deterministic_resolved",
    "deterministic_unresolved",
    "clarification_required",
    "index_unavailable",
]


@dataclass(frozen=True)
class VerifiedQueryCandidate:
    file_path: str
    symbol: str
    qualified_symbol: str
    kind: str
    line_start: int
    line_end: int

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class QueryResolutionOutcome:
    contract: QueryContract
    status: ResolutionStatus
    candidates: tuple[VerifiedQueryCandidate, ...] = ()
    diagnostics: tuple[str, ...] = ()


def _module_aliases(path: str) -> set[str]:
    stem = path.rsplit(".", 1)[0] if "." in path.rsplit("/", 1)[-1] else path
    aliases = {stem, stem.replace("/", ".")}
    for suffix in ("/__init__", "/index"):
        if stem.endswith(suffix):
            parent = stem[: -len(suffix)]
            aliases.update((parent, parent.replace("/", ".")))
    return {value.casefold().replace("/", ".") for value in aliases if value}


def _is_excluded_symbol(record: dict, excluded: tuple[str, ...]) -> bool:
    names = {
        str(record.get("name") or "").casefold().replace("::", "."),
        str(record.get("local_qualified_name") or "").casefold().replace("::", "."),
        str(record.get("qualified_name") or "").casefold().replace("/", ".").replace("::", "."),
    }
    for value in excluded:
        wanted = value.casefold().replace("/", ".").replace("::", ".")
        if wanted in names or any(name.endswith(f".{wanted}") for name in names):
            return True
    return False


def _matching_records(
    index: dict,
    permitted_paths: set[str],
    contract: QueryContract,
) -> list[dict]:
    symbol = contract.requested_symbol
    wanted_raw = symbol.replace("::", ".").replace("/", ".")
    wanted = wanted_raw.casefold()
    if not wanted:
        return []
    excluded_paths = {
        normalize_repo_path(path) for path in contract.excluded_paths if path
    }
    owner_file = normalize_repo_path(contract.explicit_owner_file)
    owner_module = contract.explicit_owner_module.casefold().replace("/", ".")
    owner_package = contract.explicit_owner_package.casefold().rstrip("/.")
    ranked: list[tuple[int, dict]] = []
    for record in index.get("symbols") or []:
        if not isinstance(record, dict):
            continue
        path = normalize_repo_path(record.get("file_path"))
        if (
            not path
            or path not in permitted_paths
            or path in excluded_paths
            or (owner_file and path != owner_file)
            or _is_excluded_symbol(record, contract.excluded_symbols)
        ):
            continue
        module = str(record.get("module") or "").casefold().replace("/", ".")
        if owner_module and owner_module not in ({module} | _module_aliases(path)):
            continue
        if owner_package and not (
            path.casefold() == owner_package
            or path.casefold().startswith(f"{owner_package}/")
            or module == owner_package
            or module.startswith(f"{owner_package}.")
        ):
            continue

        raw_name = str(record.get("name") or "")
        raw_local = str(record.get("local_qualified_name") or "").replace("::", ".")
        raw_qualified = (
            str(record.get("qualified_name") or "")
            .replace("/", ".")
            .replace("::", ".")
        )
        name = raw_name.casefold()
        local = raw_local.casefold()
        qualified = raw_qualified.casefold()
        if wanted_raw == raw_local or wanted_raw == raw_qualified:
            quality = 0
        elif raw_local.endswith(f".{wanted_raw}") or raw_qualified.endswith(f".{wanted_raw}"):
            quality = 1
        elif "." not in wanted_raw and raw_name == wanted_raw:
            quality = 2
        elif wanted in {local, qualified}:
            quality = 3
        elif local.endswith(f".{wanted}") or qualified.endswith(f".{wanted}"):
            quality = 4
        elif "." not in wanted and name == wanted:
            quality = 5
        else:
            continue
        ranked.append((quality, record))
    if not ranked:
        return []
    best_quality = min(rank for rank, _ in ranked)
    best = [record for rank, record in ranked if rank == best_quality]

    # Overloads and their concrete body are one symbol owner, not an
    # ambiguity. Prefer the concrete record for clarification display.
    collapsed: dict[tuple[str, str], dict] = {}
    for record in best:
        key = (
            normalize_repo_path(record.get("file_path")),
            str(record.get("local_qualified_name") or record.get("name") or ""),
        )
        current = collapsed.get(key)
        current_overload = bool(
            current and str(current.get("kind") or "").endswith("_overload")
        )
        candidate_overload = str(record.get("kind") or "").endswith("_overload")
        if current is None or (current_overload and not candidate_overload):
            collapsed[key] = record
    return sorted(
        collapsed.values(),
        key=lambda item: (
            normalize_repo_path(item.get("file_path")),
            str(item.get("local_qualified_name") or ""),
            int(item.get("line_start", 0) or 0),
        ),
    )


def verified_query_candidates(
    index: dict,
    permitted_paths: set[str],
    contract: QueryContract,
) -> tuple[VerifiedQueryCandidate, ...]:
    if contract.export_intent == "reexport_endpoint":
        wanted = contract.requested_symbol.casefold().replace("::", ".").rsplit(".", 1)[-1]
        excluded_paths = {
            normalize_repo_path(path) for path in contract.excluded_paths if path
        }
        owner_file = normalize_repo_path(contract.explicit_owner_file)
        owner_module = contract.explicit_owner_module.casefold().replace("/", ".")
        owner_package = contract.explicit_owner_package.casefold().rstrip("/.")
        excluded_symbols = {
            symbol.casefold().replace("::", ".").rsplit(".", 1)[-1]
            for symbol in contract.excluded_symbols
        }
        reexports: dict[tuple[str, str, int], VerifiedQueryCandidate] = {}
        for relationship in index.get("relationships") or []:
            if (
                not isinstance(relationship, dict)
                or relationship.get("relationship_type") != "re_exports"
                or relationship.get("semantic_state") != "semantically_verified"
            ):
                continue
            source = normalize_repo_path(relationship.get("source_file"))
            target = normalize_repo_path(relationship.get("target_file"))
            target_symbol = str(relationship.get("target_symbol") or "")
            source_symbol = str(relationship.get("source_symbol") or "")
            exported_name = (
                target_symbol
                or re.sub(r"^export\s+", "", source_symbol, flags=re.IGNORECASE)
            ).replace("::", ".").rsplit(".", 1)[-1]
            if (
                not source
                or source not in permitted_paths
                or target not in permitted_paths
                or source in excluded_paths
                or (owner_file and source != owner_file)
                or exported_name.casefold() != wanted
                or exported_name.casefold() in excluded_symbols
            ):
                continue
            aliases = _module_aliases(source)
            if owner_module and owner_module not in aliases:
                continue
            if owner_package and not (
                source.casefold() == owner_package
                or source.casefold().startswith(f"{owner_package}/")
                or any(
                    alias == owner_package or alias.startswith(f"{owner_package}.")
                    for alias in aliases
                )
            ):
                continue
            start = max(1, int(relationship.get("source_line_start", 0) or 0))
            end = max(start, int(relationship.get("source_line_end", 0) or 0))
            candidate = VerifiedQueryCandidate(
                file_path=source,
                symbol=exported_name,
                qualified_symbol=f"{source}::{exported_name}",
                kind="re_export",
                line_start=start,
                line_end=end,
            )
            reexports[(source, exported_name, start)] = candidate
        if reexports:
            return tuple(
                candidate for _, candidate in sorted(reexports.items())
            )
    return tuple(
        VerifiedQueryCandidate(
            file_path=normalize_repo_path(record.get("file_path")),
            symbol=str(record.get("local_qualified_name") or record.get("name") or ""),
            qualified_symbol=str(
                record.get("qualified_name")
                or record.get("local_qualified_name")
                or record.get("name")
                or ""
            ),
            kind=str(record.get("kind") or "symbol"),
            line_start=max(1, int(record.get("line_start", 0) or 0)),
            line_end=max(
                int(record.get("line_start", 0) or 0),
                int(record.get("line_end", 0) or 0),
            ),
        )
        for record in _matching_records(index, permitted_paths, contract)
    )


def resolve_query_contract(
    question: str,
    *,
    known_paths: set[str],
    repository_index: dict | None,
    permitted_paths: set[str],
) -> QueryResolutionOutcome:
    """Resolve a typed contract without an interpretation-model call."""
    contract = route_query(question, known_paths)
    if not isinstance(repository_index, dict) or not permitted_paths:
        return QueryResolutionOutcome(
            contract=contract,
            status="index_unavailable",
            diagnostics=("repository_index_unavailable",),
        )
    candidates = verified_query_candidates(repository_index, permitted_paths, contract)
    if not contract.requested_symbol:
        return QueryResolutionOutcome(
            contract=replace(contract, ambiguity_state="not_applicable"),
            status="deterministic_resolved",
        )

    # The explicit owner of a re-export is the public edge, not the final
    # definition. Re-export traversal validates that edge after resolution.
    if contract.export_intent != "none" and contract.explicit_owner_file:
        return QueryResolutionOutcome(
            contract=replace(contract, ambiguity_state="unresolved"),
            status="deterministic_unresolved",
            candidates=candidates,
        )
    if len(candidates) > 1:
        return QueryResolutionOutcome(
            contract=replace(contract, ambiguity_state="ambiguous"),
            status="clarification_required",
            candidates=candidates,
        )
    if len(candidates) == 1:
        return QueryResolutionOutcome(
            contract=replace(contract, ambiguity_state="resolved"),
            status="deterministic_resolved",
            candidates=candidates,
        )
    return QueryResolutionOutcome(
        contract=replace(contract, ambiguity_state="unresolved"),
        status="deterministic_unresolved",
        diagnostics=("exact_symbol_missing",),
    )

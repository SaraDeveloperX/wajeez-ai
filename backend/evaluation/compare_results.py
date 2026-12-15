"""Compare stored baseline/after artifacts using the current exact-path metrics."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.analyzers.evidence import looks_like_file_path

RESULTS_DIR = Path(__file__).with_name("results")


def _load(name: str) -> dict[str, Any]:
    return json.loads((RESULTS_DIR / f"{name}.json").read_text(encoding="utf-8"))


def _current_summary(artifact: dict[str, Any]) -> dict[str, Any]:
    summary = dict(artifact["summary"])
    repositories = artifact.get("repositories") or []
    invalid_paths: set[tuple[str, str]] = set()
    unsupported_cases = 0
    total_cases = 0
    for row in repositories:
        repo = str(row.get("repo") or "")
        analysis = row.get("analysis") or {}
        for path in analysis.get("invalid_output_paths") or []:
            invalid_paths.add((repo, str(path)))
        for path in analysis.get("invalid_claim_paths") or []:
            if looks_like_file_path(str(path)):
                invalid_paths.add((repo, str(path)))
        for case in row.get("chat") or []:
            total_cases += 1
            invalid_answer_paths = case.get("invalid_answer_paths") or []
            for path in invalid_answer_paths:
                invalid_paths.add((repo, str(path)))
            if invalid_answer_paths or (
                not case.get("answerable") and not case.get("unsupported_handling")
            ):
                unsupported_cases += 1
    summary["invalid_path_count"] = len(invalid_paths)
    summary["unsupported_claim_rate"] = round(
        unsupported_cases / max(1, total_cases), 4
    )
    return summary


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--baseline", default="baseline")
    parser.add_argument("--after", default="after")
    parser.add_argument("--output", default="comparison")
    args = parser.parse_args()
    baseline_artifact = _load(args.baseline)
    after_artifact = _load(args.after)
    baseline = _current_summary(baseline_artifact)
    after = _current_summary(after_artifact)
    keys = sorted(set(baseline) & set(after))
    delta = {
        key: round(float(after[key]) - float(baseline[key]), 4)
        for key in keys
        if isinstance(baseline[key], (int, float))
        and isinstance(after[key], (int, float))
    }
    comparison = {
        "metric_definition": (
            "Exact file-like repository paths plus structured output/source paths; "
            "directory names and protocol/version strings are not file-path claims."
        ),
        "baseline_artifact": args.baseline,
        "after_artifact": args.after,
        "baseline_content_mode": baseline_artifact.get("content_mode", "legacy-live"),
        "after_content_mode": after_artifact.get("content_mode", "legacy-live"),
        "baseline": baseline,
        "after": after,
        "delta_after_minus_baseline": delta,
    }
    output = RESULTS_DIR / f"{args.output}.json"
    output.write_text(json.dumps(comparison, indent=2), encoding="utf-8")
    print(json.dumps(comparison, indent=2))
    print(f"wrote {output}")


if __name__ == "__main__":
    main()

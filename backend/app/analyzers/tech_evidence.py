"""Evidence states and non-overlapping technology categories."""

from __future__ import annotations

from app.analyzers.evidence import normalize_repo_path, source_type

TECH_MARKERS: dict[str, tuple[str, ...]] = {
    "Next.js": ("next", "next/"),
    "React": ("react", "react-dom"),
    "Vite": ("vite",),
    "Vue": ("vue",),
    "Django": ("django",),
    "Flask": ("flask",),
    "FastAPI": ("fastapi",),
    "NestJS": ("@nestjs/",),
    "Express": ("express",),
    "SQLAlchemy": ("sqlalchemy",),
    "SQLModel": ("sqlmodel",),
    "Prisma": ("prisma", "@prisma/client"),
    "Drizzle": ("drizzle",),
    "OpenAI": ("openai",),
    "LangChain": ("langchain",),
    "Pytest": ("pytest",),
    "Jest": ("jest",),
    "Vitest": ("vitest",),
    "Playwright": ("playwright",),
    "Docker": ("docker",),
    "Docker Compose": ("docker-compose", "docker compose"),
    "TypeScript": ("typescript", ".ts", ".tsx"),
    "Python": ("python", ".py"),
    "Rust": ("rust", ".rs", "cargo"),
    "Go": ("golang", ".go", "go.mod"),
}
TESTING = {"Pytest", "Jest", "Vitest", "Playwright", "Cypress"}
INFRASTRUCTURE = {"Docker", "Docker Compose"}
BUILD_TOOLS = {"Vite", "Webpack", "esbuild", "Turborepo", "Maven", "Gradle", "Cargo", "Go Modules", "PostCSS"}
DEVELOPER_TOOLS = {"ESLint", "Prettier", "Mypy", "Ruff", "Black", "Zod", "Pydantic", "Axios", "Sass", "Uvicorn", "Gunicorn"}


def _marker_hits(content: str, technology: str) -> bool:
    lowered = content.lower()
    markers = TECH_MARKERS.get(technology, (technology.lower(),))
    return any(marker.lower() in lowered for marker in markers)


def enrich_technology_stack(
    files_content: list[dict],
    stack: dict[str, set[str]],
) -> dict[str, list]:
    evidence: list[dict] = []
    all_names = sorted({name for values in stack.values() for name in values})
    normalized_files = [
        {
            "path": normalize_repo_path(item.get("path")),
            "content": str(item.get("content") or item.get("content_preview") or ""),
        }
        for item in files_content
    ]

    for name in all_names:
        implementation: list[str] = []
        manifest_or_config: list[str] = []
        for item in normalized_files:
            path = item["path"]
            if not path or not _marker_hits(item["content"], name):
                continue
            if source_type(path) == "implementation":
                implementation.append(path)
            else:
                manifest_or_config.append(path)
        if implementation:
            state = "confirmed_implementation"
            files = implementation[:3] + manifest_or_config[:1]
        elif manifest_or_config:
            state = "confirmed_manifest_config" if any(source_type(path) == "configuration" for path in manifest_or_config) else "dependency_only"
            files = manifest_or_config[:4]
        else:
            state = "unconfirmed"
            files = []
        category = next((key for key, values in stack.items() if name in values), "developer_tools")
        evidence.append(
            {
                "name": name,
                "category": category,
                "evidence_state": state,
                "evidence_files": list(dict.fromkeys(files)),
            }
        )

    tools = set(stack.get("tools", set()))
    testing = sorted(tools & TESTING)
    infrastructure = sorted(tools & INFRASTRUCTURE)
    build_tools = sorted(tools & BUILD_TOOLS)
    developer_tools = sorted(tools - TESTING - INFRASTRUCTURE - BUILD_TOOLS)
    output: dict[str, list] = {
        key: sorted(values)
        for key, values in stack.items()
    }
    output.update(
        {
            "infrastructure": infrastructure,
            "testing": testing,
            "build_tools": build_tools,
            "developer_tools": developer_tools,
            "evidence": evidence,
        }
    )
    return output

"""Deterministic tech-stack detection from important file contents."""

from __future__ import annotations

import json
from typing import Any

from app.analyzers.tech_evidence import enrich_technology_stack

_NPM_RULES: dict[str, tuple[str, str]] = {
    "next": ("Next.js", "frontend"),
    "react": ("React", "frontend"),
    "react-dom": ("React", "frontend"),
    "vue": ("Vue", "frontend"),
    "nuxt": ("Nuxt", "frontend"),
    "svelte": ("Svelte", "frontend"),
    "@angular/core": ("Angular", "frontend"),
    "vite": ("Vite", "tools"),
    "webpack": ("Webpack", "tools"),
    "esbuild": ("esbuild", "tools"),
    "turbo": ("Turborepo", "tools"),
    "tailwindcss": ("Tailwind CSS", "frontend"),
    "@tailwindcss/postcss": ("Tailwind CSS", "frontend"),
    "sass": ("Sass", "tools"),
    "styled-components": ("Styled Components", "frontend"),
    "express": ("Express", "backend"),
    "@nestjs/core": ("NestJS", "backend"),
    "fastify": ("Fastify", "backend"),
    "hono": ("Hono", "backend"),
    "prisma": ("Prisma", "database"),
    "@prisma/client": ("Prisma", "database"),
    "drizzle-orm": ("Drizzle", "database"),
    "mongoose": ("Mongoose", "database"),
    "typeorm": ("TypeORM", "database"),
    "zod": ("Zod", "tools"),
    "axios": ("Axios", "tools"),
    "openai": ("OpenAI", "ai"),
    "langchain": ("LangChain", "ai"),
    "@huggingface/inference": ("Hugging Face", "ai"),
    "jest": ("Jest", "tools"),
    "vitest": ("Vitest", "tools"),
    "@playwright/test": ("Playwright", "tools"),
    "cypress": ("Cypress", "tools"),
    "eslint": ("ESLint", "tools"),
    "prettier": ("Prettier", "tools"),
    "typescript": ("TypeScript", "languages"),
}

_PYTHON_RULES: dict[str, tuple[str, str]] = {
    "fastapi": ("FastAPI", "backend"),
    "flask": ("Flask", "backend"),
    "django": ("Django", "backend"),
    "starlette": ("Starlette", "backend"),
    "uvicorn": ("Uvicorn", "tools"),
    "gunicorn": ("Gunicorn", "tools"),
    "pandas": ("Pandas", "tools"),
    "numpy": ("NumPy", "tools"),
    "scipy": ("SciPy", "tools"),
    "openai": ("OpenAI", "ai"),
    "langchain": ("LangChain", "ai"),
    "transformers": ("Transformers", "ai"),
    "torch": ("PyTorch", "ai"),
    "tensorflow": ("TensorFlow", "ai"),
    "sqlalchemy": ("SQLAlchemy", "database"),
    "sqlmodel": ("SQLModel", "database"),
    "alembic": ("Alembic", "database"),
    "pymongo": ("PyMongo", "database"),
    "prisma": ("Prisma", "database"),
    "pydantic": ("Pydantic", "tools"),
    "pytest": ("Pytest", "tools"),
    "mypy": ("Mypy", "tools"),
    "ruff": ("Ruff", "tools"),
    "black": ("Black", "tools"),
}

_CONFIG_HINTS: dict[str, list[tuple[str, str]]] = {
    "next.config": [("Next.js", "frontend"), ("React", "frontend")],
    "vite.config": [("Vite", "tools")],
    "tsconfig.json": [("TypeScript", "languages")],
    "tailwind.config": [("Tailwind CSS", "frontend")],
    "postcss.config": [("PostCSS", "tools")],
}

_CATEGORIES = ("frontend", "backend", "database", "ai", "languages", "tools")


def _add(stack: dict[str, set[str]], name: str, category: str) -> None:
    stack.setdefault(category, set()).add(name)


def _detect_from_package_json(content: str, stack: dict[str, set[str]]) -> None:
    try:
        data: dict[str, Any] = json.loads(content)
    except (json.JSONDecodeError, ValueError):
        return

    all_deps: dict[str, str] = {}
    for key in ("dependencies", "devDependencies", "peerDependencies"):
        deps = data.get(key)
        if isinstance(deps, dict):
            all_deps.update(deps)

    for pkg, (name, cat) in _NPM_RULES.items():
        if pkg in all_deps:
            _add(stack, name, cat)

    _add(stack, "JavaScript", "languages")
    if "typescript" in all_deps or "ts-loader" in all_deps:
        _add(stack, "TypeScript", "languages")


def _detect_from_requirements_txt(content: str, stack: dict[str, set[str]]) -> None:
    _add(stack, "Python", "languages")
    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or line.startswith("-"):
            continue
        pkg = line.split("[")[0].split("==")[0].split(">=")[0].split("<=")[0]
        pkg = pkg.split("!=")[0].split("~=")[0].split(">")[0].split("<")[0]
        pkg = pkg.strip().lower().replace("-", "").replace("_", "")
        for rule_pkg, (name, cat) in _PYTHON_RULES.items():
            if pkg == rule_pkg.replace("-", "").replace("_", ""):
                _add(stack, name, cat)


def _detect_from_pyproject_toml(content: str, stack: dict[str, set[str]]) -> None:
    _add(stack, "Python", "languages")
    lowered = content.lower()
    for rule_pkg, (name, cat) in _PYTHON_RULES.items():
        if rule_pkg in lowered:
            _add(stack, name, cat)


def _detect_from_go_mod(_content: str, stack: dict[str, set[str]]) -> None:
    _add(stack, "Go", "languages")
    _add(stack, "Go Modules", "tools")


def _detect_from_cargo_toml(_content: str, stack: dict[str, set[str]]) -> None:
    _add(stack, "Rust", "languages")
    _add(stack, "Cargo", "tools")


def _detect_from_java_build_file(path: str, content: str, stack: dict[str, set[str]]) -> None:
    _add(stack, "Java", "languages")
    basename = path.rsplit("/", 1)[-1].lower()
    if basename == "pom.xml":
        _add(stack, "Maven", "tools")
    if basename == "build.gradle":
        _add(stack, "Gradle", "tools")
    if "spring-boot" in content.lower():
        _add(stack, "Spring Boot", "backend")


def _detect_from_container_file(path: str, _content: str, stack: dict[str, set[str]]) -> None:
    basename = path.rsplit("/", 1)[-1].lower()
    if basename == "dockerfile":
        _add(stack, "Docker", "tools")
    if basename.startswith("docker-compose."):
        _add(stack, "Docker Compose", "tools")


def _detect_from_config_files(path: str, _content: str, stack: dict[str, set[str]]) -> None:
    basename = path.rsplit("/", 1)[-1].lower()
    for prefix, hints in _CONFIG_HINTS.items():
        if basename.startswith(prefix) or basename == prefix:
            for name, cat in hints:
                _add(stack, name, cat)


def analyze_tech_stack(files_content: list[dict]) -> dict[str, list[str]]:
    """Analyse important-file contents and return a categorised tech stack."""
    stack: dict[str, set[str]] = {cat: set() for cat in _CATEGORIES}

    for item in files_content:
        path: str = item.get("path", "")
        content: str = item.get("content") or item.get("content_preview", "")
        basename = path.rsplit("/", 1)[-1]
        basename_lower = basename.lower()

        if basename_lower == "package.json":
            _detect_from_package_json(content, stack)
        elif basename_lower == "requirements.txt" or ("/requirements/" in f"/{path.lower()}" and basename_lower.endswith(".txt")):
            _detect_from_requirements_txt(content, stack)
        elif basename_lower == "pyproject.toml":
            _detect_from_pyproject_toml(content, stack)
        elif basename_lower in ("pipfile", "poetry.lock"):
            _add(stack, "Python", "languages")
        elif basename_lower == "go.mod":
            _detect_from_go_mod(content, stack)
        elif basename_lower == "cargo.toml":
            _detect_from_cargo_toml(content, stack)
        elif basename_lower in ("pom.xml", "build.gradle"):
            _detect_from_java_build_file(path, content, stack)
        elif basename_lower == "dockerfile" or basename_lower.startswith("docker-compose."):
            _detect_from_container_file(path, content, stack)
        else:
            _detect_from_config_files(path, content, stack)

    return enrich_technology_stack(files_content, stack)

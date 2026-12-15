"""Full-tree repository mapping and product-surface ranking.

The map is deliberately cheap: paths and sizes come from the filtered Git tree,
while only bounded orientation metadata is parsed.  It guides file acquisition
but is never treated as proof of a semantic code relationship.
"""

from __future__ import annotations

from app.analyzers.python_packages import build_python_package_model

from collections import Counter, defaultdict
from dataclasses import replace
import fnmatch
import json
import math
import os
import posixpath
import re
import tomllib
from typing import Any, Iterable
from app.services.analysis_cache import memoize

from app.analyzers.repository_map_models import (
    PackageRuntimeEdge,
    PackageRuntimeNode,
    RepositoryArea,
    RepositoryMap,
)


MANIFEST_NAMES = {
    "package.json",
    "pyproject.toml",
    "setup.py",
    "setup.cfg",
    "cargo.toml",
    "go.mod",
    "composer.json",
    "gemfile",
}
WORKSPACE_NAMES = {
    "pnpm-workspace.yaml",
    "pnpm-workspace.yml",
    "turbo.json",
    "nx.json",
    "lerna.json",
    "rush.json",
    "cargo.toml",
    "go.work",
}
ORIENTATION_CONFIG_NAMES = {
    "next.config.js",
    "next.config.mjs",
    "next.config.ts",
    "vite.config.js",
    "vite.config.ts",
    "nuxt.config.js",
    "nuxt.config.ts",
    "astro.config.mjs",
    "docker-compose.yml",
    "docker-compose.yaml",
    "compose.yml",
    "compose.yaml",
    "manage.py",
    "asgi.py",
    "wsgi.py",
}
SOURCE_SUFFIXES = {
    ".py",
    ".pyi",
    ".js",
    ".jsx",
    ".mjs",
    ".cjs",
    ".ts",
    ".tsx",
    ".mts",
    ".cts",
    ".go",
    ".rs",
}
LANGUAGE_BY_SUFFIX = {
    ".py": "Python",
    ".pyi": "Python",
    ".js": "JavaScript",
    ".jsx": "JavaScript",
    ".mjs": "JavaScript",
    ".cjs": "JavaScript",
    ".ts": "TypeScript",
    ".tsx": "TypeScript",
    ".mts": "TypeScript",
    ".cts": "TypeScript",
    ".go": "Go",
    ".rs": "Rust",
}
AUXILIARY_SEGMENTS = {
    ".github",
    "bench",
    "benches",
    "benchmark",
    "benchmarks",
    "acceptance",
    "devcontainer",
    "demo",
    "demos",
    "doc",
    "docs",
    "example",
    "examples",
    "fixture",
    "fixtures",
    "generated",
    "idea",
    "playground",
    "playwright",
    "release",
    "releases",
    "sample",
    "samples",
    "storybook",
    "script",
    "scripts",
    "test",
    "tests",
    "testing",
    "vscode",
    "website",
    "worktree",
    "www",
}
TOOLING_SEGMENTS = {"build", "ci", "devtools", "scripts", "tooling", "tools"}
SOURCE_ROOT_NAMES = {"app", "backend", "cmd", "frontend", "lib", "server", "src", "worker", "workers"}
BACKEND_FRAMEWORK_DEPENDENCIES = {
    "django", "fastapi", "flask", "starlette", "uvicorn", "gunicorn",
    "express", "fastify", "koa", "@nestjs/core",
}
PRODUCT_REPOSITORY_KINDS = {
    "application",
    "application/product",
    "application/platform",
    "backend/api",
    "platform",
    "monorepo/product",
}
GENERIC_IDENTITY_TOKENS = {
    "api", "app", "application", "backend", "client", "core", "framework",
    "frontend", "library", "package", "platform", "product", "project",
    "repository", "runtime", "server", "service", "tool", "web",
}
AUXILIARY_SURFACE_TOKENS = {
    "acceptance", "benchmark", "benchmarks", "build", "builder", "buildtool",
    "buildutils", "demo", "demos", "dev", "devtool",
    "devtools", "docs", "documentation", "e2e", "eslint", "example",
    "examples", "fixture", "fixtures", "generated", "lint", "playground",
    "cloud", "help", "integration", "integrations", "mcp", "optional",
    "prettier", "provider",
    "providers", "release", "releases", "sample", "samples", "storybook",
    "template", "templates", "test", "tests", "testing", "tooling", "tools",
    "tsconfig", "util", "utils", "vendor", "vendored", "website",
}


def normalize_path(value: str | None) -> str:
    path = str(value or "").strip().replace("\\", "/")
    while path.startswith("./"):
        path = path[2:]
    while "//" in path:
        path = path.replace("//", "/")
    return path.strip("/")


def _basename(path: str) -> str:
    return posixpath.basename(path).lower()


def _root(path: str) -> str:
    return posixpath.dirname(path) or "."


def _is_manifest_path(path: str, known: set[str]) -> bool:
    basename = _basename(path)
    if basename not in MANIFEST_NAMES:
        return False
    if basename not in {"setup.py", "setup.cfg"} or path.count("/") == 0:
        return True
    directory = posixpath.dirname(path)
    sibling_names = {"pyproject.toml", "setup.py", "setup.cfg"} - {basename}
    return any(
        normalize_path(posixpath.join(directory, sibling)) in known
        for sibling in sibling_names
    )


def _under(path: str, root: str) -> bool:
    return root == "." or path == root or path.startswith(f"{root}/")


def _parts(path: str) -> tuple[str, ...]:
    return tuple(part.lower() for part in normalize_path(path).split("/") if part)


def _is_auxiliary(path: str) -> bool:
    tokens = set(re.findall(r"[a-z0-9]+", normalize_path(path).lower()))
    return bool(tokens.intersection(AUXILIARY_SEGMENTS))


def _area_category(path: str) -> str:
    parts = set(_parts(path))
    if parts.intersection({"docs", "doc", "website", "www"}):
        return "docs"
    if parts.intersection({"test", "tests", "testing", "fixtures"}):
        return "tests"
    if parts.intersection({"example", "examples", "demo", "samples", "playground"}):
        return "examples"
    if parts.intersection({"generated", "dist", "build"}):
        return "generated/tooling"
    if parts.intersection({"ci", "release", "releases", "scripts", "tooling", "tools"}):
        return "tooling"
    return "product/source"


def _item_map(items: Iterable[dict]) -> dict[str, str]:
    return {
        normalize_path(item.get("path")): str(item.get("content") or "")
        for item in items
        if normalize_path(item.get("path"))
    }


def _resolve_relative(manifest_path: str, raw: str, known: set[str]) -> str | None:
    value = str(raw or "").strip().split("#", 1)[0]
    if (
        not value
        or posixpath.isabs(value)
        or re.match(r"^[a-z][a-z0-9+.-]*:", value, re.IGNORECASE)
        or value.startswith(("#", "@"))
    ):
        return None
    joined = posixpath.normpath(posixpath.join(posixpath.dirname(manifest_path), value))
    if joined == ".." or joined.startswith("../"):
        return None
    base = normalize_path(joined)
    candidates = [base]
    for suffix in SOURCE_SUFFIXES:
        candidates.extend((base + suffix, f"{base}/index{suffix}"))
    return next((candidate for candidate in candidates if candidate in known), None)


def _resolve_python_target(module: str, known: set[str], root: str) -> str | None:
    module_path = module.replace(".", "/")
    prefixes = ("", "src/", f"{root}/" if root != "." else "", f"{root}/src/" if root != "." else "src/")
    candidates: list[str] = []
    for prefix in prefixes:
        if not prefix and root != ".":
            continue
        base = normalize_path(f"{prefix}{module_path}")
        candidates.extend((f"{base}.py", f"{base}/__init__.py"))
    return next((candidate for candidate in dict.fromkeys(candidates) if candidate in known), None)


def _parse_package_json(path: str, content: str, known: set[str]) -> dict[str, Any]:
    try:
        data = json.loads(content)
    except (TypeError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    scripts = data.get("scripts") if isinstance(data.get("scripts"), dict) else {}
    bins_value = data.get("bin")
    bins: list[str] = []
    if isinstance(bins_value, str):
        bins.append(bins_value)
    elif isinstance(bins_value, dict):
        bins.extend(str(value) for value in bins_value.values())
    exports_value = data.get("exports")
    exports: list[str] = []
    root_exports: list[str] = []
    if isinstance(exports_value, str):
        exports.append(exports_value)
        root_exports.append(exports_value)
    elif isinstance(exports_value, dict):
        for value in exports_value.values():
            if isinstance(value, str):
                exports.append(value)
            elif isinstance(value, dict):
                exports.extend(str(target) for target in value.values() if isinstance(target, str))
        # Only the package-root export is an entry declaration. Subpath
        # exports remain useful package metadata, but promoting each of them
        # to a runtime anchor lets narrow helpers (for example, a version
        # endpoint) displace the actual application or public package entry.
        root_export = exports_value.get(".") if "." in exports_value else (
            exports_value if all(not str(key).startswith(".") for key in exports_value) else None
        )
        values = (root_export,) if root_export is not None else ()
        for value in values:
            if isinstance(value, str):
                root_exports.append(value)
            elif isinstance(value, dict):
                root_exports.extend(str(target) for target in value.values() if isinstance(target, str))
    for field in ("main", "module"):
        if isinstance(data.get(field), str):
            exports.append(data[field])
            root_exports.append(data[field])
    raw_entries = bins + root_exports
    for name in ("start", "serve", "dev", "worker"):
        command = scripts.get(name)
        if not isinstance(command, str):
            continue
        match = re.search(r"(?:node|tsx|ts-node|bun)\s+([^\s]+)", command)
        if match:
            raw_entries.append(match.group(1))
    dependencies: set[str] = set()
    for field in ("dependencies", "optionalDependencies", "peerDependencies"):
        value = data.get(field)
        if isinstance(value, dict):
            dependencies.update(str(name) for name in value)
    workspaces: list[str] = []
    workspace_value = data.get("workspaces")
    if isinstance(workspace_value, list):
        workspaces.extend(str(value) for value in workspace_value)
    elif isinstance(workspace_value, dict) and isinstance(workspace_value.get("packages"), list):
        workspaces.extend(str(value) for value in workspace_value["packages"])
    return {
        "name": str(data.get("name") or ""),
        "description": str(data.get("description") or ""),
        "scripts": tuple(sorted(str(name) for name in scripts)),
        "bins": tuple(sorted(dict.fromkeys(bins))),
        "exports": tuple(sorted(dict.fromkeys(exports))),
        "declared_entries": tuple(
            target
            for raw in raw_entries
            if (target := _resolve_relative(path, raw, known))
        ),
        "dependencies": tuple(sorted(dependencies)),
        "workspaces": tuple(sorted(dict.fromkeys(workspaces))),
        "private": bool(data.get("private")),
    }


def _parse_pyproject(path: str, content: str, known: set[str]) -> dict[str, Any]:
    root = _root(path)
    try:
        parsed = tomllib.loads(content)
    except (TypeError, ValueError, tomllib.TOMLDecodeError):
        parsed = {}
    project = parsed.get("project") if isinstance(parsed.get("project"), dict) else {}
    tool = parsed.get("tool") if isinstance(parsed.get("tool"), dict) else {}
    poetry = tool.get("poetry") if isinstance(tool.get("poetry"), dict) else {}
    name = str(project.get("name") or poetry.get("name") or "")
    description = str(project.get("description") or poetry.get("description") or "")
    scripts: list[str] = []
    entries: list[str] = []
    dependencies: set[str] = set()
    script_tables = [
        value
        for value in (project.get("scripts"), poetry.get("scripts"))
        if isinstance(value, dict)
    ]
    for table in script_tables:
        for script_name, declaration in table.items():
            if not isinstance(declaration, str):
                continue
            scripts.append(str(script_name))
            module = declaration.split("[", 1)[0].partition(":")[0]
            target = build_python_package_model(known, [{"path": path, "content": content}]).resolve(path, module)
            if target:
                entries.append(target)
    project_dependencies = project.get("dependencies")
    if isinstance(project_dependencies, list):
        for declaration in project_dependencies:
            match = re.match(r"\s*([A-Za-z0-9_.-]+)", str(declaration))
            if match:
                dependencies.add(match.group(1))
    poetry_dependencies = poetry.get("dependencies")
    if isinstance(poetry_dependencies, dict):
        dependencies.update(
            str(dependency)
            for dependency in poetry_dependencies
            if str(dependency).lower() != "python"
        )
    return {
        "name": name,
        "description": description,
        "scripts": tuple(sorted(scripts)),
        "bins": tuple(sorted(scripts)),
        "exports": (),
        "declared_entries": tuple(sorted(dict.fromkeys(entries))),
        "dependencies": tuple(sorted(dependencies)),
        "workspaces": (),
        "private": False,
    }


def _parse_cargo(path: str, content: str, known: set[str]) -> dict[str, Any]:
    root = _root(path)
    name_match = re.search(r"(?m)^\s*name\s*=\s*['\"]([^'\"]+)", content)
    description_match = re.search(r"(?m)^\s*description\s*=\s*['\"]([^'\"]+)", content)
    entries: list[str] = []
    for block in re.finditer(
        r"(?ms)^\s*\[\[bin\]\]\s*(.*?)(?=^\s*\[|\Z)", content
    ):
        raw_match = re.search(
            r"(?m)^\s*path\s*=\s*['\"]([^'\"]+\.rs)", block.group(1)
        )
        if raw_match:
            target = normalize_path(
                posixpath.join(posixpath.dirname(path), raw_match.group(1))
            )
            if target in known:
                entries.append(target)
    default_main = normalize_path(posixpath.join("" if root == "." else root, "src/main.rs"))
    if default_main in known:
        entries.append(default_main)
    workspace_members: list[str] = []
    workspace_block = re.search(r"(?ms)^\s*\[workspace\]\s*(.*?)(?=^\s*\[|\Z)", content)
    if workspace_block:
        members = re.search(r"(?ms)members\s*=\s*\[(.*?)\]", workspace_block.group(1))
        if members:
            workspace_members.extend(re.findall(r"['\"]([^'\"]+)['\"]", members.group(1)))
    dependencies: set[str] = set()
    for block in re.finditer(r"(?ms)^\s*\[(?:workspace\.)?dependencies\]\s*(.*?)(?=^\s*\[|\Z)", content):
        dependencies.update(re.findall(r"(?m)^\s*([A-Za-z0-9_-]+)\s*=", block.group(1)))
    return {
        "name": name_match.group(1) if name_match else "",
        "description": description_match.group(1) if description_match else "",
        "scripts": (),
        "bins": tuple(entries),
        "exports": (),
        "declared_entries": tuple(sorted(dict.fromkeys(entries))),
        "dependencies": tuple(sorted(dependencies)),
        "workspaces": tuple(sorted(dict.fromkeys(workspace_members))),
        "private": False,
    }


def _parse_go(path: str, content: str, known: set[str]) -> dict[str, Any]:
    module = re.search(r"(?m)^\s*module\s+([^\s]+)", content)
    root = _root(path)
    entries = [
        candidate
        for candidate in known
        if candidate.endswith(".go")
        and _under(candidate, root)
        and (
            candidate == normalize_path(posixpath.join("" if root == "." else root, "main.go"))
            or re.match(r"(?:^|.*/)cmd/[^/]+/(?:main|[^/]+)\.go$", candidate)
        )
    ]
    return {
        "name": module.group(1).rsplit("/", 1)[-1] if module else "",
        "description": "",
        "scripts": (),
        "bins": tuple(sorted(entries)),
        "exports": (),
        "declared_entries": tuple(sorted(entries)),
        "dependencies": tuple(sorted(set(re.findall(r"(?m)^\s*([A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+)\s+v", content)))),
        "workspaces": (),
        "private": False,
    }


def _manifest_info(path: str, content: str, known: set[str]) -> dict[str, Any]:
    basename = _basename(path)
    if basename == "package.json":
        return _parse_package_json(path, content, known)
    if basename == "pyproject.toml":
        return _parse_pyproject(path, content, known)
    if basename == "cargo.toml":
        return _parse_cargo(path, content, known)
    if basename == "go.mod":
        return _parse_go(path, content, known)
    return {
        "name": "",
        "description": "",
        "scripts": (),
        "bins": (),
        "exports": (),
        "declared_entries": (),
        "dependencies": (),
        "workspaces": (),
        "private": False,
    }


def _workspace_patterns(path: str, content: str) -> tuple[str, ...]:
    """Parse bounded workspace membership metadata without executing config."""
    basename = _basename(path)
    patterns: list[str] = []
    if basename in {"pnpm-workspace.yaml", "pnpm-workspace.yml"}:
        in_packages = False
        packages_indent = 0
        for line in content.splitlines():
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            key = re.match(r"^(\s*)packages\s*:\s*$", line)
            if key:
                in_packages = True
                packages_indent = len(key.group(1))
                continue
            if in_packages:
                indent = len(line) - len(line.lstrip())
                if indent <= packages_indent and not line.lstrip().startswith("-"):
                    in_packages = False
                    continue
                member = re.match(r"^\s*-\s*['\"]?([^'\"#]+?)['\"]?\s*$", line)
                if member:
                    patterns.append(member.group(1).strip())
    elif basename in {"lerna.json", "rush.json"}:
        try:
            data = json.loads(content)
        except (TypeError, ValueError):
            data = {}
        if basename == "lerna.json" and isinstance(data.get("packages"), list):
            patterns.extend(str(value) for value in data["packages"])
        if basename == "rush.json" and isinstance(data.get("projects"), list):
            patterns.extend(
                str(record.get("projectFolder"))
                for record in data["projects"]
                if isinstance(record, dict) and record.get("projectFolder")
            )
    elif basename == "go.work":
        use_block = re.search(r"(?ms)^\s*use\s*\((.*?)\)", content)
        if use_block:
            patterns.extend(
                line.strip().strip("'\"")
                for line in use_block.group(1).splitlines()
                if line.strip() and not line.lstrip().startswith("//")
            )
        else:
            patterns.extend(
                match.group(1).strip().strip("'\"")
                for match in re.finditer(r"(?m)^\s*use\s+([^\s]+)", content)
            )
    return tuple(sorted(dict.fromkeys(pattern for pattern in patterns if pattern)))


def _node_kind(root: str, info: dict[str, Any], languages: Counter[str], paths: list[str]) -> str:
    lowered = f"{root} {info.get('name', '')}".lower()
    lexical_tokens = set(re.findall(r"[a-z0-9]+", lowered))
    scripts = set(info.get("scripts", ()))
    entries = set(info.get("declared_entries", ()))
    dependencies = {value.lower() for value in info.get("dependencies", ())}
    if _is_auxiliary(root):
        return _area_category(root)
    if info.get("bins") and languages["Python"]:
        return "CLI"
    if "sdk" in lexical_tokens:
        return "SDK"
    if lexical_tokens.intersection({"server", "backend", "api"}):
        return "backend/API"
    if any(token in lowered for token in ("worker", "celery", "temporal")) or "worker" in scripts:
        return "worker"
    if info.get("bins"):
        return "CLI"
    if lexical_tokens.intersection({"ui", "components", "component"}) and info.get("exports"):
        return "public library"
    if lexical_tokens.intersection({"front", "frontend", "web"}):
        return "frontend"
    if any(
        "/cli/" in f"/{path.lower()}/"
        and os.path.basename(path).lower() in {"main.py", "cli.py", "__main__.py"}
        for path in paths
    ):
        return "CLI"
    if dependencies.intersection(BACKEND_FRAMEWORK_DEPENDENCIES):
        return "backend/API"
    if any(token in dependencies for token in ("next", "react", "react-dom", "nuxt", "@angular/core", "vue")):
        return "frontend"
    if any(os.path.basename(path).lower() in {"asgi.py", "wsgi.py"} for path in paths):
        return "backend/API"
    if scripts.intersection({"start", "serve", "dev"}) and any("server" in path.lower() or "/app/" in f"/{path.lower()}/" for path in paths):
        return "deployable application"
    if info.get("bins") or any(os.path.basename(path).lower() in {"__main__.py", "main.rs", "main.go"} for path in entries):
        return "CLI"
    if info.get("exports") or (languages["Python"] and not info.get("private")):
        return "public library"
    if languages["Go"] or languages["Rust"]:
        return "native package"
    return "package/runtime"


def _tree_score(node: PackageRuntimeNode, repository_leaf: str) -> tuple[int, tuple[str, ...]]:
    score = 20
    reasons: list[str] = []
    if node.root == ".":
        score += 35
        reasons.append("root package metadata")
    if node.deployable:
        score += 70
        reasons.append("run/start or deployable entry declaration")
    if node.public:
        score += 45
        reasons.append("public/bin/export declaration")
    if node.declared_entries:
        score += 60
        reasons.append("resolved manifest entry")
    score += min(45, int(math.log2(max(1, node.source_file_count))) * 8)
    repo_key = re.sub(r"[^a-z0-9]+", "", repository_leaf.lower())
    name_key = re.sub(r"[^a-z0-9]+", "", node.name.lower())
    repo_tokens = {
        token
        for token in re.findall(r"[a-z0-9]+", repository_leaf.lower())
        if len(token) >= 3
    }
    name_tokens = {
        token
        for token in re.findall(r"[a-z0-9]+", node.name.lower())
        if len(token) >= 3
    }
    canonical_root_name = bool(
        node.root == "."
        and repo_tokens
        and repo_tokens.issubset(name_tokens)
    )
    if repo_key and name_key and (repo_key == name_key or canonical_root_name):
        score += 90
        reasons.append("package identity matches repository")
    if node.auxiliary:
        score -= 220
        reasons.append("auxiliary docs/test/example/tooling area")
    if node.kind == "SDK":
        score -= 25
    if node.source_file_count == 0:
        score -= 50
    if node.workspace_members and not node.declared_entries and node.root == ".":
        score -= 110
        reasons.append("workspace aggregator without a resolved runtime entry")
    return score, tuple(reasons)


def _glob_roots(pattern: str, manifest_root: str, roots: Iterable[str]) -> list[str]:
    resolved = normalize_path(posixpath.join("" if manifest_root == "." else manifest_root, pattern))
    return sorted(root for root in roots if root != manifest_root and fnmatch.fnmatchcase(root, resolved))


def _choose_primary(
    packages: list[PackageRuntimeNode],
    repository_kind: str,
    identity_text: str = "",
    identity_brand_tokens: set[str] | None = None,
) -> tuple[
    tuple[str, ...],
    tuple[str, ...],
    tuple[str, ...],
    tuple[dict[str, Any], ...],
]:
    """Choose a bounded set of distinct, product-critical package surfaces.

    This is repository orientation, not semantic architecture.  Membership is
    licensed by manifest/runtime evidence plus repository identity.  A second
    package is admitted only when it contributes a distinct product surface;
    score proximity alone is never enough.
    """
    product_like = repository_kind.lower() in {
        "application",
        "application/product",
        "application/platform",
        "backend/api",
        "platform",
        "monorepo/product",
    }
    identity_role_tokens = set(re.findall(r"[a-z0-9]+", identity_text)) - {
        "api",
        "app",
        "application",
        "backend",
        "core",
        "frontend",
        "platform",
        "product",
        "project",
        "repository",
        "runtime",
        "server",
        "service",
        "web",
    } - set(identity_brand_tokens or ())

    def identity_aligned(node: PackageRuntimeNode) -> bool:
        node_role_tokens = set(
            re.findall(r"[a-z0-9]+", f"{node.name} {node.root}".lower())
        )
        return bool(node_role_tokens.intersection(identity_role_tokens))

    def advertised_surface_role(node: PackageRuntimeNode) -> bool:
        node_tokens = set(
            re.findall(r"[a-z0-9]+", f"{node.name} {node.root}".lower())
        )
        identity_tokens = set(re.findall(r"[a-z0-9]+", identity_text))
        role_tokens = {
            "api",
            "application",
            "backend",
            "cli",
            "engine",
            "frontend",
            "main",
            "runtime",
            "server",
            "web",
            "worker",
        }
        return bool(node_tokens.intersection(identity_tokens).intersection(role_tokens))

    def surface_family(node: PackageRuntimeNode) -> str:
        kind = node.kind.lower()
        node_tokens = set(
            re.findall(r"[a-z0-9]+", f"{node.root} {node.name}".lower())
        )
        if (
            product_like
            and kind == "public library"
            and (node.deployable or node.declared_entries)
            and node_tokens.intersection(
                {"app", "application", "editor", "frontend", "studio", "web"}
            )
        ):
            return "frontend"
        if kind == "frontend":
            return "frontend"
        if kind in {"backend/api", "deployable application"}:
            return "server_application"
        if kind == "worker":
            return "worker_event"
        if kind == "cli":
            return "cli"
        if kind in {"framework", "public library"}:
            return "library_framework"
        if kind == "sdk":
            return "sdk"
        if kind == "native package":
            return "native_runtime"
        return "package_runtime"

    def native_product_surface(node: PackageRuntimeNode) -> bool:
        if surface_family(node) != "native_runtime":
            return False
        if repository_kind.lower() not in {
            "backend/api",
            "cli",
            "framework",
            "library",
            "library/package",
        }:
            return False
        tokens = set(
            re.findall(r"[a-z0-9]+", f"{node.root} {node.name}".lower())
        )
        has_workspace_membership = any(
            "workspace member" in reason for reason in node.score_reasons
        )
        return bool(
            node.root == "."
            or "package identity matches repository" in node.score_reasons
            or has_workspace_membership
            and tokens.intersection({"engine", "main", "runtime"})
            and advertised_surface_role(node)
        )

    def coverage_facets(node: PackageRuntimeNode) -> set[str]:
        tokens = set(
            re.findall(r"[a-z0-9]+", f"{node.root} {node.name}".lower())
        )
        facets = {surface_family(node)}
        base_family_facets = {
            "cli": "cli_surface",
            "frontend": "frontend_surface",
            "server_application": "request_surface",
            "worker_event": "worker_surface",
        }
        if base_facet := base_family_facets.get(surface_family(node)):
            facets.add(base_facet)
        role_groups = {
            "application_surface": {"application"},
            "cli_surface": {"cli", "command"},
            "engine_runtime": {"engine", "runtime"},
            "main_runtime": {"main"},
            "frontend_surface": {"editor", "frontend", "studio", "web"},
            "request_surface": {"api", "backend", "server"},
            "worker_surface": {"job", "queue", "worker"},
        }
        for facet, role_tokens in role_groups.items():
            if tokens.intersection(role_tokens):
                facets.add(facet)
        return facets

    def hard_auxiliary(node: PackageRuntimeNode) -> bool:
        tokens = set(
            re.findall(
                r"[a-z0-9]+",
                f"{node.root} {node.name} {node.kind}".lower(),
            )
        )
        auxiliary_tokens = tokens.intersection(AUXILIARY_SURFACE_TOKENS)
        identity_tokens = set(re.findall(r"[a-z0-9]+", identity_text))
        identity_licenses_auxiliary_role = bool(auxiliary_tokens.intersection(identity_tokens))
        canonical_product_package = "package identity matches repository" in node.score_reasons
        product_tool_surface = bool(
            product_like
            and not canonical_product_package
            and set(re.findall(r"[a-z0-9]+", f"{node.root} {node.name}".lower())).intersection(
                {"cli", "command"}
            )
            and not advertised_surface_role(node)
        )
        return bool(
            node.auxiliary
            or auxiliary_tokens
            and not identity_licenses_auxiliary_role
            and not canonical_product_package
            or product_tool_surface
            or node.kind.lower() in {
                "docs",
                "examples",
                "tests",
                "tooling",
                "generated/tooling",
            }
        )

    def positive_surface_evidence(node: PackageRuntimeNode) -> bool:
        family = surface_family(node)
        identity_kind = repository_kind.lower()
        node_tokens = set(
            re.findall(r"[a-z0-9]+", f"{node.root} {node.name}".lower())
        )
        canonical_package = "package identity matches repository" in node.score_reasons
        if family == "cli" and identity_kind != "cli":
            return bool(canonical_package or advertised_surface_role(node))
        if family == "native_runtime" and product_like:
            return bool(canonical_package or identity_aligned(node))
        if node.declared_entries or node.deployable:
            return True
        if (
            product_like
            and node.root == "."
            and "package identity matches repository" in node.score_reasons
        ):
            return True
        if (
            product_like
            and family == "library_framework"
            and "application" in node_tokens
            and node.public
        ):
            return True
        if family == "library_framework" and identity_kind in {
            "framework",
            "library",
            "library/package",
        }:
            return bool(
                node.root == "."
                or canonical_package
                or node.public
                and identity_aligned(node)
                and any(
                    reason == "explicit root workspace member"
                    for reason in node.score_reasons
                )
            )
        if family == "cli" and identity_kind == "cli":
            return bool(node.bins or node.public)
        if family == "native_runtime" and identity_kind in {
            "backend/api",
            "cli",
            "framework",
            "library",
            "library/package",
        }:
            return bool(
                node.public
                or native_product_surface(node)
                or (
                    identity_aligned(node)
                    or advertised_surface_role(node)
                )
                and any(
                    reason == "explicit root workspace member"
                    for reason in node.score_reasons
                )
            )
        if family in {"frontend", "server_application", "worker_event"}:
            if product_like:
                product_ui_dependency = bool(
                    family == "frontend"
                    and set(
                        re.findall(r"[a-z0-9]+", f"{node.root} {node.name}".lower())
                    ).intersection({"app", "application", "editor", "frontend", "studio", "web"})
                    and "depended on by workspace packages" in node.score_reasons
                )
                return bool(
                    node.deployable
                    or node.declared_entries
                    or product_ui_dependency
                    or family == "server_application"
                    and set(node.dependencies).intersection(
                        BACKEND_FRAMEWORK_DEPENDENCIES
                    )
                )
            return bool(node.public or node.scripts)
        return bool(node.public and identity_aligned(node))

    def identity_fit(node: PackageRuntimeNode) -> int:
        identity_kind = repository_kind.lower()
        family = surface_family(node)
        tokens = set(re.findall(r"[a-z0-9]+", f"{node.root} {node.name}".lower()))
        fit = 0
        if "package identity matches repository" in node.score_reasons:
            fit += 120
        if identity_aligned(node):
            fit += 20
        if identity_kind == "framework" and node.kind.lower() == "framework":
            fit += 110
        elif identity_kind in {"library", "library/package"} and family == "library_framework":
            fit += 90
        elif identity_kind == "cli" and family == "cli":
            fit += 90
        elif identity_kind == "cli" and native_product_surface(node):
            fit += 100
        elif product_like and family in {"server_application", "frontend", "worker_event"}:
            fit += 60
        if product_like and "application" in tokens:
            fit += 45
        if node.root == "." and positive_surface_evidence(node):
            fit += 35
        return fit

    eligible = [
        node
        for node in packages
        if not hard_auxiliary(node) and node.source_file_count > 0
    ]
    canonical_package_children = [
        node
        for node in eligible
        if node.root != "."
        and "package identity matches repository" in node.score_reasons
        and node.manifests
    ]
    if canonical_package_children:
        largest_canonical_child = max(
            canonical_package_children,
            key=lambda item: item.source_file_count,
        )
        eligible = [
            node
            for node in eligible
            if not (
                node.root == "."
                and not node.manifests
                and node.source_file_count < largest_canonical_child.source_file_count
            )
        ]
    workspace_runtime_children = [
        node
        for node in eligible
        if node.root != "."
        and node.deployable
        and any("workspace member" in reason for reason in node.score_reasons)
    ]
    canonical_workspace_children = [
        node
        for node in eligible
        if node.root != "."
        and "package identity matches repository" in node.score_reasons
        and any("workspace member" in reason for reason in node.score_reasons)
    ]
    if workspace_runtime_children or canonical_workspace_children:
        eligible = [
            node
            for node in eligible
            if not (
                node.root == "."
                and node.workspace_members
                and not any(
                    not _is_auxiliary(entry) for entry in node.declared_entries
                )
                and (
                    bool(canonical_workspace_children)
                    or node.source_file_count < 200
                )
            )
        ]
    root_runtime = next(
        (node for node in eligible if node.root == "." and node.deployable), None
    )
    if product_like and root_runtime:
        eligible = [
            node
            for node in eligible
            if node.root == "."
            or node.kind != root_runtime.kind
            or identity_aligned(node)
        ]
    positively_licensed = [node for node in eligible if positive_surface_evidence(node)]
    if positively_licensed:
        eligible = positively_licensed
    if not eligible:
        auxiliary_ids = tuple(
            node.node_id
            for node in sorted(packages, key=lambda item: (-item.score, item.root))
        )
        return (), (), auxiliary_ids, ()
    ordered = sorted(
        eligible,
        key=lambda node: (
            -identity_fit(node),
            -node.score,
            node.root.count("/"),
            node.root,
        ),
    )
    best = ordered[0]
    chosen = [best]
    worker_is_advertised = bool(
        re.search(
            r"\b(?:background\s+(?:job|task)s?|job\s+processing|task\s+queue|worker)s?\b",
            identity_text,
        )
    )
    covered_facets = coverage_facets(best)
    for node in ordered[1:]:
        workspace_connected = any(
            "workspace member" in reason for reason in node.score_reasons
        )
        verified_runtime_package = bool(
            node.kind == "backend/API"
            and set(node.dependencies).intersection(BACKEND_FRAMEWORK_DEPENDENCIES)
        )
        complementary_deployable = bool(
            product_like
            and (node.deployable or verified_runtime_package)
            and node.kind in {"frontend", "backend/API", "deployable application", "worker"}
            and node.kind not in {item.kind for item in chosen}
        )
        linked_product_ui = bool(
            product_like
            and surface_family(node) == "frontend"
            and "depended on by workspace packages" in node.score_reasons
            and set(
                re.findall(r"[a-z0-9]+", f"{node.root} {node.name}".lower())
            ).intersection({"app", "application", "editor", "frontend", "studio", "web"})
        )
        native_primary_runtime = native_product_surface(node)
        score_window = (
            10_000
            if linked_product_ui
            else 140
            if native_primary_runtime
            else 200
            if complementary_deployable and workspace_connected
            else 110
            if complementary_deployable
            else 65
            if product_like
            else 40
        )
        family = surface_family(node)
        node_facets = coverage_facets(node)
        distinct_family = bool(node_facets - covered_facets)
        if len(chosen) >= 3 or node.score < best.score - score_window:
            continue
        if not positive_surface_evidence(node):
            continue
        if (
            product_like
            and node.kind == "worker"
            and not worker_is_advertised
        ):
            continue
        if not distinct_family and not identity_aligned(node):
            continue
        # Same-family packages are supporting implementations unless identity
        # independently establishes their product role.  This prevents two
        # generic servers, clients, or package barrels from filling the set.
        if not distinct_family and family not in {"worker_event"}:
            explicit_identity_runtime = bool(
                (
                    identity_aligned(node)
                    or advertised_surface_role(node)
                )
                and any(
                    reason == "explicit root workspace member"
                    for reason in node.score_reasons
                )
            )
            if not explicit_identity_runtime:
                continue
        if product_like and node.kind in {"SDK", "public library", "CLI"} and not node.deployable:
            node_tokens = set(
                re.findall(r"[a-z0-9]+", f"{node.root} {node.name}".lower())
            )
            primary_application_package = bool(
                node.kind == "public library"
                and "application" in node_tokens
                and node.public
            )
            manifest_entry_surface = bool(node.declared_entries)
            if not primary_application_package and not manifest_entry_surface:
                continue
        if (
            product_like
            and node.root != "."
            and node.kind in {"frontend", "backend/API", "deployable application", "worker"}
            and not node.deployable
            and not node.bins
            and not verified_runtime_package
            and not linked_product_ui
        ):
            continue
        chosen.append(node)
        covered_facets.update(node_facets)

    chosen_ids = tuple(node.node_id for node in chosen)
    chosen_set = set(chosen_ids)
    auxiliary_ids = tuple(
        node.node_id
        for node in sorted(packages, key=lambda item: (-item.score, item.root))
        if hard_auxiliary(node)
    )
    auxiliary_set = set(auxiliary_ids)
    secondary_ids = tuple(
        node.node_id
        for node in sorted(packages, key=lambda item: (-item.score, item.root))
        if node.node_id not in chosen_set and node.node_id not in auxiliary_set
    )

    uncertainties: list[dict[str, Any]] = []
    for node in ordered[1:]:
        if node.node_id in chosen_set or not positive_surface_evidence(node):
            continue
        same_family = [item for item in chosen if surface_family(item) == surface_family(node)]
        if not same_family:
            continue
        incumbent = min(same_family, key=lambda item: abs(item.score - node.score))
        if abs(incumbent.score - node.score) > 15:
            continue
        uncertainties.append(
            {
                "kind": "indistinguishable_same_role_surfaces",
                "surface_family": surface_family(node),
                "candidate_ids": [incumbent.node_id, node.node_id],
                "scores": [incumbent.score, node.score],
                "reason": (
                    "Both packages have comparable positive runtime evidence but do not "
                    "add distinct product-surface coverage; the higher deterministic score "
                    "remains primary."
                ),
            }
        )
    return chosen_ids, secondary_ids, auxiliary_ids, tuple(uncertainties)


def _structural_candidates(known: set[str], packages: list[PackageRuntimeNode], primary_ids: set[str]) -> tuple[str, ...]:
    proposed_by_surface: dict[str, dict[str, int]] = defaultdict(dict)
    central_names = {
        "__main__.py": 2,
        "asgi.py": 2,
        "wsgi.py": 2,
        "main.py": 3,
        "main.ts": 3,
        "main.tsx": 3,
        "main.js": 3,
        "main.go": 2,
        "main.rs": 2,
        "server.py": 4,
        "server.ts": 4,
        "server.js": 4,
        "app.py": 5,
        "applications.py": 5,
        "cli.py": 4,
        "_main.py": 4,
        "views.py": 7,
        "routing.py": 7,
        "routers.py": 7,
        "urls.py": 8,
        "schema.py": 8,
        "core.py": 8,
        "runner.py": 8,
        "index.ts": 7,
        "index.tsx": 6,
        "index.js": 7,
        "index.jsx": 6,
    }
    for node in packages:
        if node.node_id not in primary_ids:
            continue
        proposed = proposed_by_surface[node.node_id]
        entries = [entry for entry in node.declared_entries if not _is_auxiliary(entry)]
        if node.languages.get("Go") or node.languages.get("Rust"):
            identity_tokens = {
                token
                for token in re.findall(r"[a-z0-9]+", node.name.lower())
                if len(token) >= 3
            }
            identity_aligned = [
                entry
                for entry in entries
                if identity_tokens.intersection(_parts(entry))
                or posixpath.basename(entry).lower() in {"main.go", "main.rs"}
                and "/cmd/" not in f"/{entry.lower()}"
            ]
            if identity_aligned:
                entries = identity_aligned
            else:
                entries = entries[:3]
        for entry in entries:
            proposed[entry] = min(proposed.get(entry, 99), 0)
        for path in known:
            if not _under(path, node.root) or _is_auxiliary(path):
                continue
            basename = _basename(path)
            rank = central_names.get(basename)
            if rank is not None:
                relative_depth = path.count("/") - (0 if node.root == "." else node.root.count("/") + 1)
                if not basename.startswith("index.") or relative_depth <= 1:
                    feature_penalty = 20 if set(_parts(path)).intersection({"components", "integrations", "plugins"}) else 0
                    proposed[path] = min(
                        proposed.get(path, 99),
                        rank + path.count("/") + feature_penalty,
                    )
            stem, suffix = os.path.splitext(basename)
            if suffix.lower() in {".py", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts"}:
                # This broad shape only schedules a bounded probe. It never
                # licenses an anchor without positive source/manifest syntax.
                compact_stem = re.sub(r"[^a-z0-9]+", "", stem.lower())
                if re.search(
                    r"(?:server|worker|cli|command|application|runtime).*(?:main|entry|start)$|"
                    r"(?:main|entry|start).*(?:server|worker|cli|application|runtime)$",
                    compact_stem,
                ):
                    proposed[path] = min(
                        proposed.get(path, 99),
                        6 + path.count("/"),
                    )
            lowered = path.lower()
            if re.search(r"(?:^|/)app/(?:page|layout)\.(?:ts|tsx|js|jsx)$", lowered):
                proposed[path] = min(proposed.get(path, 99), 3 + path.count("/"))
            if re.search(r"(?:^|/)app/api/(?:[^/]+/)*route\.(?:ts|tsx|js|jsx)$", lowered):
                proposed[path] = min(proposed.get(path, 99), 7 + path.count("/"))
    # Reserve structural coverage for every primary product surface before
    # filling the remaining probe budget. This avoids a large frontend (or any
    # other prolific surface) consuming all anchor probes ahead of a backend or
    # worker that is independently product-critical.
    ordered_groups = {
        node.node_id: sorted(
            proposed_by_surface.get(node.node_id, {}).items(),
            key=lambda item: (item[1], item[0]),
        )
        for node in packages
        if node.node_id in primary_ids
    }
    selected: list[str] = []
    depth = 0
    while len(selected) < 24:
        progressed = False
        for node in packages:
            if node.node_id not in primary_ids:
                continue
            group = ordered_groups.get(node.node_id, [])
            if depth < len(group):
                selected.append(group[depth][0])
                progressed = True
                if len(selected) >= 24:
                    break
        if not progressed:
            break
        depth += 1
    return tuple(selected)


@memoize('repository_map', shared=True)
def build_repository_map(
    repository: str,
    known_paths: Iterable[str],
    *,
    candidate_sizes: dict[str, int] | None = None,
    folders: Iterable[str] = (),
    orientation_items: Iterable[dict] = (),
    repository_identity: Any | None = None,
) -> RepositoryMap:
    """Build or enrich the full-tree repository map deterministically."""
    del folders  # Directory paths are derivable from the complete filtered tree.
    known = {normalize_path(path) for path in known_paths if normalize_path(path)}
    sizes = {normalize_path(path): int(size or 0) for path, size in (candidate_sizes or {}).items()}
    content_by_path = _item_map(orientation_items)
    manifests = sorted(path for path in known if _is_manifest_path(path, known))
    roots = sorted({_root(path) for path in manifests}, key=lambda value: (value.count("/"), value))
    if not roots:
        roots = ["."]
    elif "." not in roots and any(path.count("/") == 0 for path in known):
        roots.insert(0, ".")

    ownership: dict[str, str] = {}
    for path in known:
        matches = [root for root in roots if _under(path, root)]
        ownership[path] = max(matches, key=len, default=".")

    language_distribution: Counter[str] = Counter()
    node_languages: dict[str, Counter[str]] = defaultdict(Counter)
    node_paths: dict[str, list[str]] = defaultdict(list)
    for path in known:
        language = LANGUAGE_BY_SUFFIX.get(os.path.splitext(path)[1].lower())
        if language:
            language_distribution[language] += 1
            node_languages[ownership[path]][language] += 1
            node_paths[ownership[path]].append(path)

    manifest_info: dict[str, dict[str, Any]] = {
        path: _manifest_info(path, content_by_path.get(path, ""), known)
        for path in manifests
    }
    workspace_info = {
        path: _workspace_patterns(path, content_by_path.get(path, ""))
        for path in known
        if _basename(path) in WORKSPACE_NAMES
    }
    python_model = build_python_package_model(known, [{"path": p, "content": c} for p,c in content_by_path.items()])
    preliminary_nodes: list[PackageRuntimeNode] = []
    repository_leaf = repository.split("/")[-1]
    for root in roots:
        root_manifests = tuple(path for path in manifests if _root(path) == root)
        merged: dict[str, Any] = {
            "name": "",
            "description": "",
            "scripts": set(),
            "bins": set(),
            "exports": set(),
            "declared_entries": set(),
            "dependencies": set(),
            "workspaces": set(),
            "private": False,
        }
        for manifest in root_manifests:
            info = manifest_info[manifest]
            merged["name"] = merged["name"] or info.get("name", "")
            merged["description"] = merged["description"] or info.get("description", "")
            for field in ("scripts", "bins", "exports", "declared_entries", "dependencies", "workspaces"):
                merged[field].update(info.get(field, ()))
            merged["private"] = merged["private"] or info.get("private", False)
        for workspace_path, patterns in workspace_info.items():
            if _root(workspace_path) == root:
                merged["workspaces"].update(patterns)
        languages = node_languages[root]
        kind = _node_kind(root, merged, languages, node_paths[root])
        deployable_script = any(
            name in {"start", "serve", "worker"}
            or name.startswith(("start:", "serve:", "worker:"))
            for name in merged["scripts"]
        )
        deployable = (
            deployable_script
            or kind in {"deployable application", "worker"}
            or bool(merged["bins"] and kind == "backend/API" and (languages["Go"] or languages["Rust"]))
        )
        public = bool(merged["bins"] or merged["exports"]) or kind in {"public library", "CLI", "SDK"}
        source_roots = sorted(
            {
                normalize_path(posixpath.join("" if root == "." else root, relative))
                for path in node_paths[root]
                for relative in [path[len(root) + 1 :].split("/", 1)[0] if root != "." and path.startswith(f"{root}/") else path.split("/", 1)[0]]
                if relative.lower() in SOURCE_ROOT_NAMES
            }
        )
        source_roots = sorted(set(source_roots) | {r.directory for r in python_model.roots if r.owner == root})
        node = PackageRuntimeNode(
            node_id=f"package:{root}",
            root=root,
            name=str(merged["name"] or (repository_leaf if root == "." else posixpath.basename(root))),
            kind=kind,
            manifests=root_manifests,
            source_roots=tuple(source_roots),
            languages=dict(languages),
            source_file_count=sum(languages.values()),
            scripts=tuple(sorted(merged["scripts"])),
            bins=tuple(sorted(merged["bins"])),
            exports=tuple(sorted(merged["exports"])),
            declared_entries=tuple(sorted(merged["declared_entries"])),
            dependencies=tuple(sorted(merged["dependencies"])),
            workspace_members=tuple(sorted(merged["workspaces"])),
            description=str(merged["description"]),
            deployable=deployable,
            public=public,
            auxiliary=_is_auxiliary(root),
        )
        score, reasons = _tree_score(node, repository_leaf)
        preliminary_nodes.append(replace(node, score=score, score_reasons=reasons))

    name_to_node = {node.name: node.node_id for node in preliminary_nodes if node.name}
    root_to_node = {node.root: node.node_id for node in preliminary_nodes}
    edges: list[PackageRuntimeEdge] = []
    for node in preliminary_nodes:
        for dependency in node.dependencies:
            if dependency in name_to_node and name_to_node[dependency] != node.node_id:
                manifest = node.manifests[0] if node.manifests else ""
                edges.append(PackageRuntimeEdge(node.node_id, name_to_node[dependency], "manifest_dependency", manifest, dependency))
        for pattern in node.workspace_members:
            for member_root in _glob_roots(pattern, node.root, root_to_node):
                edges.append(PackageRuntimeEdge(node.node_id, root_to_node[member_root], "workspace_contains", node.manifests[0] if node.manifests else "", pattern))

    incoming = Counter(edge.target for edge in edges if edge.relationship_type == "manifest_dependency")
    outgoing = Counter(edge.source for edge in edges if edge.relationship_type == "manifest_dependency")
    workspace_members = {
        edge.target
        for edge in edges
        if edge.relationship_type == "workspace_contains"
    }
    explicit_workspace_members = {
        edge.target
        for edge in edges
        if edge.relationship_type == "workspace_contains"
        and not any(token in edge.declaration for token in ("*", "?", "["))
    }
    packages: list[PackageRuntimeNode] = []
    identity_text = ""
    identity_brand_tokens: set[str] = {
        token
        for token in re.findall(r"[a-z0-9]+", repository_leaf.lower())
        if len(token) >= 3
    }
    repository_kind = "multi-package" if len(preliminary_nodes) > 1 else preliminary_nodes[0].kind
    if repository_identity is not None:
        identity_text = f"{getattr(repository_identity, 'project_name', '')} {getattr(repository_identity, 'purpose', '')}".lower()
        identity_brand_tokens.update(
            token
            for token in re.findall(
                r"[a-z0-9]+", str(getattr(repository_identity, "project_name", "")).lower()
            )
            if len(token) >= 3
        )
        repository_kind = str(getattr(repository_identity, "project_kind", repository_kind))
    product_like = repository_kind.lower() in {
        "application",
        "application/product",
        "application/platform",
        "backend/api",
        "platform",
        "monorepo/product",
    }
    for node in preliminary_nodes:
        score = (
            node.score
            + min(50, incoming[node.node_id] * 12)
            + min(50, outgoing[node.node_id] * 12)
        )
        reasons = list(node.score_reasons)
        if outgoing[node.node_id]:
            reasons.append("downstream workspace package reach")
        if incoming[node.node_id]:
            reasons.append("depended on by workspace packages")
        if node.node_id in explicit_workspace_members:
            score += 50
            reasons.append("explicit root workspace member")
        elif node.node_id in workspace_members:
            score += 25
            reasons.append("root workspace member")
        node_tokens = set(re.findall(r"[a-z0-9]+", f"{node.name} {node.root}".lower()))
        identity_tokens = set(re.findall(r"[a-z0-9]+", identity_text)) - identity_brand_tokens
        overlap = node_tokens.intersection(identity_tokens) - {"app", "api", "core", "package", "server", "web"}
        if overlap:
            score += min(45, len(overlap) * 15)
            reasons.append("package role aligns with canonical identity")
        identity_kind = repository_kind.lower()
        if node.kind == "SDK" and "sdk" not in identity_text:
            score -= 95
            reasons.append("SDK is not the canonical repository product")
        native_executable = bool(node.bins and (node.languages.get("Go") or node.languages.get("Rust")))
        if node.kind == "CLI" and identity_kind in {"application", "application/product", "application/platform", "backend/api", "platform"} and "command-line" not in identity_text and " cli " not in f" {identity_text} ":
            if native_executable and node.root == ".":
                score += 45
                reasons.append("root native executable matches the repository product runtime")
            else:
                score -= 70
                reasons.append("CLI is auxiliary to the canonical product identity")
        elif node.kind == "CLI" and identity_kind == "cli":
            score += 60
            reasons.append("CLI surface matches canonical project identity")
        if node.deployable and node.kind in {"frontend", "backend/API", "deployable application", "worker"} and identity_kind in {"application", "application/product", "application/platform", "backend/api", "platform", "monorepo/product"}:
            score += 45
            reasons.append("deployable surface matches product identity")
        if (
            node.root == "."
            and node.deployable
            and identity_kind
            in {"application", "application/product", "application/platform", "backend/api", "platform", "monorepo/product"}
        ):
            score += 75
            reasons.append("root deployable metadata owns the repository product runtime")
        role_tokens = set(re.findall(r"[a-z0-9]+", f"{node.root} {node.name}".lower()))
        optional_surface = bool(
            role_tokens.intersection({"integration", "integrations", "plugin", "plugins", "marketplace"})
            or {"app", "store"}.issubset(role_tokens)
        )
        identity_names_optional_surface = bool(
            re.search(r"\b(?:integration|plugin|marketplace|app[ -]?store)\b", identity_text)
        )
        if optional_surface and not identity_names_optional_surface:
            score -= 90
            reasons.append("optional integration/package surface is not the canonical product")
        if identity_kind == "cli" and node.kind == "CLI":
            if "main" in role_tokens:
                score += 70
                reasons.append("main executable package aligns with CLI product identity")
            identity_role_tokens = set(re.findall(r"[a-z0-9]+", identity_text))
            secondary_cli_tokens = role_tokens.intersection(
                {"adapter", "adbc", "compat", "compatibility", "ci", "repl", "sync"}
            )
            if secondary_cli_tokens and not secondary_cli_tokens.intersection(identity_role_tokens):
                score -= 85
                reasons.append("specialized CLI/helper package is not the canonical product dispatcher")
        if identity_kind in {"application", "application/product", "application/platform", "backend/api", "platform", "monorepo/product"}:
            if role_tokens.intersection({"server", "backend", "api"}) and node.deployable:
                score += 65
                reasons.append("server/backend package is a deployable product surface")
            if role_tokens.intersection({"front", "frontend", "web"}) and node.deployable:
                score += 55
                reasons.append("frontend/web package is a deployable product surface")
        effective_kind = node.kind
        if (
            product_like
            and effective_kind == "CLI"
            and set(node.dependencies).intersection(BACKEND_FRAMEWORK_DEPENDENCIES)
        ):
            effective_kind = "backend/API"
        if node.root == ".":
            if identity_kind in {"framework"}:
                effective_kind = "framework"
            elif identity_kind in {"library", "library/package"}:
                effective_kind = "public library"
            elif identity_kind == "cli" and (node.bins or node.declared_entries):
                effective_kind = "CLI"
            elif (
                identity_kind
                in {
                    "application",
                    "application/product",
                    "application/platform",
                    "backend/api",
                    "platform",
                    "monorepo/product",
                }
                and effective_kind == "CLI"
            ):
                effective_kind = (
                    "backend/API"
                    if set(node.dependencies).intersection(BACKEND_FRAMEWORK_DEPENDENCIES)
                    else "deployable application"
                )
        packages.append(
            replace(
                node,
                kind=effective_kind,
                score=score,
                score_reasons=tuple(reasons),
            )
        )

    root_product = next(
        (
            node
            for node in packages
            if node.root == "." and node.deployable and product_like
        ),
        None,
    )
    if root_product:
        connected_to_root = {
            edge.target
            for edge in edges
            if edge.source == root_product.node_id
            and edge.relationship_type in {"workspace_contains", "manifest_dependency"}
        }
        packages = [
            replace(
                node,
                score=node.score - 100,
                score_reasons=node.score_reasons
                + ("isolated subordinate deployable is outside the root package graph",),
            )
            if node.root != "."
            and node.deployable
            and node.node_id not in connected_to_root
            else node
            for node in packages
        ]

    (
        primary_ids,
        secondary_ids,
        auxiliary_ids,
        surface_uncertainties,
    ) = _choose_primary(
        packages,
        repository_kind,
        identity_text,
        identity_brand_tokens,
    )
    primary_set = set(primary_ids)
    secondary_set = set(secondary_ids)
    auxiliary_set = set(auxiliary_ids)
    packages = [
        replace(
            node,
            primary=node.node_id in primary_set,
            surface_class=(
                "primary_product"
                if node.node_id in primary_set
                else "auxiliary_tooling"
                if node.node_id in auxiliary_set
                else "secondary_supporting"
            ),
            rejection_reasons=()
            if node.node_id in primary_set
            else (
                ("auxiliary/tooling surface is not product-critical",)
                if node.node_id in auxiliary_set
                else ("supporting surface did not add distinct primary product coverage",)
                if node.node_id in secondary_set
                else ("lower product-surface score",)
            ),
        )
        for node in packages
    ]

    area_paths: dict[str, list[str]] = defaultdict(list)
    for path in known:
        area_paths[path.split("/", 1)[0] if "/" in path else "."].append(path)
    areas: list[RepositoryArea] = []
    for area, paths in sorted(area_paths.items()):
        languages = Counter(
            LANGUAGE_BY_SUFFIX.get(os.path.splitext(path)[1].lower())
            for path in paths
            if LANGUAGE_BY_SUFFIX.get(os.path.splitext(path)[1].lower())
        )
        area_path = area
        areas.append(
            RepositoryArea(
                path=area_path,
                category=_area_category(area_path),
                file_count=len(paths),
                source_file_count=sum(languages.values()),
                languages=dict(languages),
                manifests=tuple(path for path in manifests if path in paths),
                auxiliary=_is_auxiliary(area_path),
            )
        )

    root_readmes = sorted(
        (path for path in known if _basename(path).startswith("readme") and path.count("/") == 0),
        key=lambda path: (path.lower() != "readme.md", path.lower()),
    )
    root_metadata = [path for path in manifests if path.count("/") == 0]
    workspace_metadata = [path for path in known if _basename(path) in WORKSPACE_NAMES]
    ranked_manifests = sorted(
        manifests,
        key=lambda path: (
            not bool(next((node for node in packages if node.root == _root(path) and node.primary), None)),
            -next((node.score for node in packages if node.root == _root(path)), 0),
            path.count("/"),
            path,
        ),
    )
    configs = sorted(
        (
            path
            for path in known
            if not _is_auxiliary(path)
            and (
                _basename(path) in ORIENTATION_CONFIG_NAMES
                or _basename(path).startswith(("next.config.", "vite.config.", "nuxt.config."))
            )
        ),
        key=lambda path: (
            not bool(next((node for node in packages if node.primary and _under(path, node.root)), None)),
            path.count("/"),
            path,
        ),
    )
    orientation_candidates = tuple(
        dict.fromkeys(root_readmes + root_metadata + workspace_metadata + ranked_manifests + configs)
    )
    structural = _structural_candidates(known, packages, primary_set)
    rejected_ids = tuple(
        node.node_id
        for node in sorted(packages, key=lambda item: (-item.score, item.root))
        if not node.primary
    )
    diagnostics = {
        "complete_tree_file_count": len(known),
        "complete_tree_source_file_count": sum(language_distribution.values()),
        "known_size_bytes": sum(sizes.get(path, 0) for path in known),
        "package_count": len(packages),
        "metadata_files_available": len(orientation_candidates),
        "selection_source": "complete_filtered_tree_plus_bounded_metadata",
        "surface_set": {
            "maximum_primary_surfaces": 3,
            "primary_surface_ids": list(primary_ids),
            "secondary_surface_ids": list(secondary_ids),
            "auxiliary_surface_ids": list(auxiliary_ids),
            "uncertainty_count": len(surface_uncertainties),
            "selection_rule": (
                "bounded distinct product-critical surfaces with positive manifest, "
                "runtime-entry, public/deployable, identity, and workspace evidence"
            ),
        },
    }
    return RepositoryMap(
        repository=repository,
        repository_kind=repository_kind,
        language_distribution=dict(language_distribution),
        top_level_areas=tuple(areas),
        packages=tuple(sorted(packages, key=lambda node: (-node.score, node.root))),
        package_edges=tuple(sorted(edges, key=lambda edge: (edge.source, edge.target, edge.relationship_type))),
        manifests=tuple(manifests),
        orientation_candidates=orientation_candidates,
        structural_anchor_candidates=structural,
        primary_surface_ids=primary_ids,
        secondary_surface_ids=secondary_ids,
        auxiliary_surface_ids=auxiliary_ids,
        surface_uncertainties=surface_uncertainties,
        rejected_surface_ids=rejected_ids,
        diagnostics=diagnostics,
    )


def primary_runtime_records(repository_map: RepositoryMap) -> list[dict[str, Any]]:
    """Project product surfaces into the legacy RuntimeCandidate input shape."""
    records: list[dict[str, Any]] = []
    for node in repository_map.packages:
        records.append(
            {
                "runtime_id": f"runtime:{node.root}",
                "root": node.root,
                "runtime_type": node.kind.lower().replace("/", "_").replace(" ", "_"),
                "score": node.score,
                "reasons": node.score_reasons,
                "manifest_paths": node.manifests,
                "entry_points": node.declared_entries,
                "primary": node.primary,
                "surface_class": node.surface_class,
                "auxiliary": node.auxiliary
                or node.surface_class == "auxiliary_tooling",
                "connected_to_primary": any(
                    edge.source == node.node_id and edge.target in repository_map.primary_surface_ids
                    or edge.target == node.node_id and edge.source in repository_map.primary_surface_ids
                    for edge in repository_map.package_edges
                ),
            }
        )
    return records

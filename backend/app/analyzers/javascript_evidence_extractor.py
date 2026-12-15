"""Conservative JavaScript/TypeScript static extraction for Evidence IR."""

from __future__ import annotations

from dataclasses import dataclass
import posixpath
import re
from app.services.analysis_cache import memoize

from app.analyzers.evidence import normalize_repo_path
from app.analyzers.evidence_ir_models import (
    EvidenceRelationship,
    EvidenceSymbol,
    make_relationship,
    make_symbol,
)
from app.analyzers.evidence_semantics import (
    is_auth_candidate,
    is_recognized_database_call,
)


JS_EXTENSIONS = (".js", ".jsx", ".mjs", ".mts", ".ts", ".tsx")
HTTP_METHODS = {"DELETE", "GET", "HEAD", "OPTIONS", "PATCH", "POST", "PUT"}
ROUTE_METHODS = {method.lower() for method in HTTP_METHODS}
HTTP_PACKAGES = {
    "@aws-sdk",
    "@google-cloud",
    "axios",
    "node-fetch",
    "openai",
    "stripe",
    "undici",
}
CONFIG_PATTERN = re.compile(r"(?:config|environment|settings)", re.IGNORECASE)
NODE_BUILTINS = {
    "assert",
    "buffer",
    "child_process",
    "crypto",
    "events",
    "fs",
    "http",
    "https",
    "module",
    "os",
    "path",
    "perf_hooks",
    "process",
    "stream",
    "url",
    "util",
    "worker_threads",
    "zlib",
}
DB_READ_METHODS = {"all", "execute", "findfirst", "findmany", "findunique", "get", "query", "select"}
DB_WRITE_METHODS = {"create", "delete", "insert", "save", "update", "upsert"}
CALL_PATTERN = re.compile(
    r"(?<![\w$])([A-Za-z_$][\w$]*(?:\s*\?*\.\s*[A-Za-z_$][\w$]*){0,5})\s*\("
)
JSX_PATTERN = re.compile(r"<\s*([A-Z][A-Za-z0-9_$]*(?:\.[A-Za-z_$][\w$]*)?)\b")


@dataclass(frozen=True)
class JavaScriptBinding:
    local_name: str
    imported_name: str | None
    target_file: str | None
    external_target: str | None
    namespace: bool = False
    declaration_line: int = 1


@dataclass(frozen=True)
class _SymbolSpan:
    name: str
    kind: str
    start: int
    end: int
    start_line: int
    end_line: int


@dataclass
class JavaScriptExtraction:
    symbols: list[EvidenceSymbol]
    relationships: list[EvidenceRelationship]


def _mask_javascript(content: str) -> str:
    """Mask comments and strings while preserving offsets and newlines."""
    chars = list(content)
    output = list(content)
    state = "code"
    quote = ""
    regex_class = False
    index = 0

    def regex_starts(at: int) -> bool:
        prefix = content[max(0, at - 48):at]
        significant = re.search(r"(?:^|\s)(return|case|throw|yield|await|typeof|instanceof|in|of)\s*$", prefix)
        if significant:
            return True
        previous = next((char for char in reversed(prefix) if not char.isspace()), "")
        return not previous or previous in "=([{,:;!?&|+-*%^~<>"

    while index < len(chars):
        current = chars[index]
        following = chars[index + 1] if index + 1 < len(chars) else ""
        if state == "code":
            if current == "/" and following == "/":
                output[index] = output[index + 1] = " "
                state = "line_comment"
                index += 2
                continue
            if current == "/" and following == "*":
                output[index] = output[index + 1] = " "
                state = "block_comment"
                index += 2
                continue
            if current == "/" and regex_starts(index):
                output[index] = " "
                regex_class = False
                state = "regex"
            if current in {"'", '"', "`"}:
                quote = current
                output[index] = " "
                state = "string"
        elif state == "line_comment":
            if current == "\n":
                state = "code"
            else:
                output[index] = " "
        elif state == "block_comment":
            if current == "*" and following == "/":
                output[index] = output[index + 1] = " "
                state = "code"
                index += 2
                continue
            if current != "\n":
                output[index] = " "
        elif state == "string":
            if current == "\\":
                output[index] = " "
                if index + 1 < len(chars) and chars[index + 1] != "\n":
                    output[index + 1] = " "
                    index += 2
                    continue
            elif current == quote:
                output[index] = " "
                state = "code"
            elif current != "\n":
                output[index] = " "
        elif state == "regex":
            if current == "\\":
                output[index] = " "
                if index + 1 < len(chars) and chars[index + 1] != "\n":
                    output[index + 1] = " "
                    index += 2
                    continue
            elif current == "[":
                regex_class = True
                output[index] = " "
            elif current == "]":
                regex_class = False
                output[index] = " "
            elif current == "/" and not regex_class:
                output[index] = " "
                state = "code"
            elif current == "\n":
                # JavaScript regular-expression literals cannot contain an
                # unescaped newline. Fail back to code instead of masking the
                # remainder of a large source file.
                state = "code"
            else:
                output[index] = " "
        index += 1
    return "".join(output)


def _line_number(content: str, offset: int) -> int:
    return content.count("\n", 0, max(0, offset)) + 1


def _line_text(lines: list[str], line: int) -> str:
    return lines[line - 1].strip() if 1 <= line <= len(lines) else ""


def _matching_delimiter(masked: str, opening: int, left: str, right: str) -> int:
    depth = 0
    for index in range(opening, len(masked)):
        if masked[index] == left:
            depth += 1
        elif masked[index] == right:
            depth -= 1
            if depth == 0:
                return index
    return opening


def _skip_space(masked: str, offset: int) -> int:
    while offset < len(masked) and masked[offset].isspace():
        offset += 1
    return offset


def _matching_angle(masked: str, opening: int) -> int:
    """Match a declaration-level TypeScript generic parameter list."""
    depth = 0
    for index in range(opening, len(masked)):
        char = masked[index]
        if char == "<":
            depth += 1
        elif char == ">":
            depth -= 1
            if depth == 0:
                return index
    return opening


def _parameter_open(masked: str, offset: int) -> int:
    offset = _skip_space(masked, offset)
    if offset < len(masked) and masked[offset] in "?!":
        offset = _skip_space(masked, offset + 1)
    if offset < len(masked) and masked[offset] == "<":
        closing = _matching_angle(masked, offset)
        if closing == offset:
            return -1
        offset = _skip_space(masked, closing + 1)
    return offset if offset < len(masked) and masked[offset] == "(" else -1


def _signature_terminator(masked: str, params_close: int) -> tuple[int, int, bool]:
    """Return body opening/end and whether a signature is overload-only."""
    index = params_close + 1
    parentheses = brackets = angles = 0
    while index < len(masked):
        char = masked[index]
        if char == "(":
            parentheses += 1
        elif char == ")":
            parentheses = max(0, parentheses - 1)
        elif char == "[":
            brackets += 1
        elif char == "]":
            brackets = max(0, brackets - 1)
        elif char == "<":
            angles += 1
        elif char == ">":
            angles = max(0, angles - 1)
        elif not (parentheses or brackets or angles):
            if char == ";":
                return -1, index + 1, True
            if char == "\n":
                following = masked[index + 1:index + 400]
                if re.match(
                    r"[ \t]*(?:(?:export|default|declare|async|public|private|"
                    r"protected|static|override|abstract)\s+)*(?:function\s+)?"
                    r"[A-Za-z_$][\w$]*\s*(?:<[^\n{;]*>)?\s*\(",
                    following,
                ):
                    return -1, index, True
            if char == "{":
                closing = _matching_delimiter(masked, index, "{", "}")
                following = _skip_space(masked, closing + 1)
                # A structural return type may be followed by the real body.
                if following < len(masked) and masked[following] == "{":
                    index = following
                    continue
                return index, closing + 1, False
        index += 1
    return -1, params_close + 1, True


def _assignment_operator(masked: str, offset: int) -> int:
    parentheses = brackets = braces = angles = 0
    for index in range(offset, min(len(masked), offset + 32_000)):
        char = masked[index]
        if char == "(":
            parentheses += 1
        elif char == ")":
            parentheses = max(0, parentheses - 1)
        elif char == "[":
            brackets += 1
        elif char == "]":
            brackets = max(0, brackets - 1)
        elif char == "{":
            braces += 1
        elif char == "}":
            braces = max(0, braces - 1)
        elif char == "<":
            angles += 1
        elif char == ">":
            angles = max(0, angles - 1)
        elif not (parentheses or brackets or braces or angles):
            if char == ";":
                return -1
            if char == "=" and masked[index:index + 2] not in {"==", "=>"}:
                return index
    return -1


def _arrow_after_parameters(masked: str, params_close: int) -> int:
    parentheses = brackets = braces = angles = 0
    index = params_close + 1
    while index < min(len(masked), params_close + 16_000):
        char = masked[index]
        following = masked[index + 1] if index + 1 < len(masked) else ""
        if not (parentheses or brackets or braces or angles) and char == "=" and following == ">":
            return index
        if not (parentheses or brackets or braces or angles) and char == ";":
            return -1
        if char == "(":
            parentheses += 1
        elif char == ")":
            parentheses = max(0, parentheses - 1)
        elif char == "[":
            brackets += 1
        elif char == "]":
            brackets = max(0, brackets - 1)
        elif char == "{":
            braces += 1
        elif char == "}":
            braces = max(0, braces - 1)
        elif char == "<":
            angles += 1
        elif char == ">":
            angles = max(0, angles - 1)
        index += 1
    return -1


def _block_range(masked: str, start: int) -> tuple[int, int]:
    opening = masked.find("{", start)
    if opening < 0:
        line_end = masked.find("\n", start)
        return start, len(masked) if line_end < 0 else line_end
    return start, _matching_delimiter(masked, opening, "{", "}") + 1


def _body_range(masked: str, start: int, opening: int) -> tuple[int, int]:
    if opening < 0 or opening >= len(masked) or masked[opening] != "{":
        line_end = masked.find("\n", start)
        return start, len(masked) if line_end < 0 else line_end
    return start, _matching_delimiter(masked, opening, "{", "}") + 1


def _arrow_expression_end(masked: str, expression_start: int) -> int:
    """Return the deterministic end of a declaration arrow's expression body."""
    parentheses = brackets = braces = 0
    index = expression_start
    while index < len(masked):
        current = masked[index]
        if current == "(":
            parentheses += 1
        elif current == ")":
            parentheses = max(0, parentheses - 1)
        elif current == "[":
            brackets += 1
        elif current == "]":
            brackets = max(0, brackets - 1)
        elif current == "{":
            braces += 1
        elif current == "}":
            braces = max(0, braces - 1)
        elif current == ";" and not (parentheses or brackets or braces):
            return index + 1
        index += 1
    return len(masked)


def _resolve_js_module(source: str, target: str, known_paths: set[str]) -> str | None:
    if target.startswith(("@/", "~/")):
        base = target[2:]
    elif target.startswith("/"):
        base = target.lstrip("/")
    elif target.startswith("."):
        base = posixpath.normpath(posixpath.join(posixpath.dirname(source), target))
    else:
        return None
    candidates: list[str] = []
    target_extension = posixpath.splitext(base)[1].lower()
    if target_extension in {".js", ".jsx", ".mjs"}:
        # TypeScript source commonly keeps the emitted JavaScript extension in
        # import specifiers. Resolve it only when the sibling source path is
        # present in the repository tree.
        source_base = base[: -len(target_extension)]
        candidates.append(base)
        for extension in (".ts", ".tsx", ".mts"):
            candidates.append(f"{source_base}{extension}")
        for extension in (".ts", ".tsx", ".mts", ".js", ".jsx", ".mjs"):
            candidates.append(posixpath.join(source_base, f"index{extension}"))
    for extension in ("", *JS_EXTENSIONS, ".json"):
        candidates.append(f"{base}{extension}")
    for extension in JS_EXTENSIONS:
        candidates.append(posixpath.join(base, f"index{extension}"))
    for candidate in candidates:
        normalized = normalize_repo_path(candidate)
        if normalized in known_paths:
            return normalized
    if target.startswith(("@/", "~/")):
        suffixes = {normalize_repo_path(candidate) for candidate in candidates}
        matches = {
            path
            for path in known_paths
            if any(path == suffix or path.endswith(f"/{suffix}") for suffix in suffixes)
        }
        if len(matches) == 1:
            return next(iter(matches))
    return None


def _verified_js_external(target: str, external_modules: set[str]) -> str | None:
    if target.startswith("node:"):
        return target
    if target.startswith("@"):
        root = "/".join(target.split("/")[:2])
    else:
        root = target.split("/", 1)[0]
    if root in external_modules or root in NODE_BUILTINS:
        return target
    return None


def _parse_import_clause(clause: str) -> list[tuple[str, str, bool]]:
    values: list[tuple[str, str, bool]] = []
    clause = clause.strip()
    if not clause:
        return values
    namespace = re.search(r"\*\s+as\s+([A-Za-z_$][\w$]*)", clause)
    if namespace:
        values.append((namespace.group(1), "*", True))
    named = re.search(r"\{([^}]*)\}", clause, re.DOTALL)
    if named:
        for part in named.group(1).split(","):
            cleaned = re.sub(r"\btype\s+", "", part).strip()
            if not cleaned:
                continue
            pieces = re.split(r"\s+as\s+", cleaned)
            imported = pieces[0].strip()
            local = pieces[-1].strip()
            if re.fullmatch(r"[A-Za-z_$][\w$]*", local):
                values.append((local, imported, False))
    default_part = clause.split(",", 1)[0].strip()
    if (
        not default_part.startswith(("{", "*"))
        and re.fullmatch(r"[A-Za-z_$][\w$]*", default_part)
    ):
        values.insert(0, (default_part, "default", False))
    deduped: dict[str, tuple[str, str, bool]] = {}
    for value in values:
        deduped[value[0]] = value
    return list(deduped.values())


def _parse_export_specifiers(clause: str) -> list[tuple[str, str]]:
    values: list[tuple[str, str]] = []
    for part in clause.split(","):
        cleaned = part.strip()
        if re.match(r"^type\b", cleaned):
            continue
        if not cleaned:
            continue
        pieces = re.split(r"\s+as\s+", cleaned)
        imported = pieces[0].strip()
        exported = pieces[-1].strip()
        if all(
            re.fullmatch(r"[A-Za-z_$][\w$]*", value)
            for value in (imported, exported)
        ):
            values.append((imported, exported))
    return values


def _extract_imports(
    *,
    path: str,
    content: str,
    known_paths: set[str],
    external_modules: set[str],
    lines: list[str],
) -> tuple[dict[str, JavaScriptBinding], list[EvidenceRelationship]]:
    bindings: dict[str, JavaScriptBinding] = {}
    relationships: list[EvidenceRelationship] = []

    import_pattern = re.compile(
        r"\bimport\s+(?!\()(?:(?:type\s+)?(.+?)\s+from\s+)?['\"]([^'\"]+)['\"]",
        re.DOTALL,
    )
    for match in import_pattern.finditer(content):
        if "\n\n" in match.group(0):
            continue
        clause = match.group(1) or ""
        raw_target = match.group(2)
        target_file = _resolve_js_module(path, raw_target, known_paths)
        external = None if target_file else _verified_js_external(raw_target, external_modules)
        if not target_file and not external:
            continue
        line = _line_number(content, match.start())
        relationships.append(
            make_relationship(
                source_file=path,
                source_symbol=None,
                source_line=line,
                target_file=target_file,
                external_target=external,
                relationship_type="imports",
                evidence_type="import_statement",
                extraction_method="javascript_static",
                evidence_text=_line_text(lines, line),
            )
        )
        for local, imported, namespace in _parse_import_clause(clause):
            bindings[local] = JavaScriptBinding(
                local_name=local,
                imported_name=imported,
                target_file=target_file,
                external_target=external,
                namespace=namespace,
                declaration_line=line,
            )
    dynamic_pattern = re.compile(
        r"\b(?:const|let|var)\s+(?:\{([^}]+)\}|([A-Za-z_$][\w$]*))\s*=\s*"
        r"(?:await\s+)?import\s*\(\s*['\"]([^'\"]+)['\"]\s*\)",
        re.DOTALL,
    )
    for match in dynamic_pattern.finditer(content):
        raw_target = match.group(3)
        target_file = _resolve_js_module(path, raw_target, known_paths)
        external = None if target_file else _verified_js_external(raw_target, external_modules)
        if not target_file and not external:
            continue
        line = _line_number(content, match.start())
        relationships.append(
            make_relationship(
                source_file=path,
                source_symbol=None,
                source_line=line,
                target_file=target_file,
                external_target=external,
                relationship_type="imports",
                evidence_type="dynamic_import_expression",
                extraction_method="javascript_static",
                evidence_text=_line_text(lines, line),
            )
        )
        if match.group(1):
            clause = "{" + match.group(1) + "}"
            imported_values = _parse_import_clause(clause)
        else:
            imported_values = [(match.group(2), "*", True)]
        for local, imported, namespace in imported_values:
            bindings[local] = JavaScriptBinding(
                local_name=local,
                imported_name=imported,
                target_file=target_file,
                external_target=external,
                namespace=namespace,
                declaration_line=line,
            )
    return bindings, relationships


def _collect_symbols(
    *,
    path: str,
    content: str,
    masked: str,
) -> tuple[list[EvidenceSymbol], list[_SymbolSpan]]:
    spans: list[_SymbolSpan] = []
    is_tsx = path.lower().endswith((".jsx", ".tsx"))
    use_server = bool(re.search(r"^[ \t]*['\"]use server['\"];?", content, re.MULTILINE))
    basename = path.rsplit("/", 1)[-1].lower()
    function_pattern = re.compile(
        r"\b(export\s+)?(?:default\s+)?(?:async\s+)?function\s+"
        r"([A-Za-z_$][\w$]*)\b"
    )
    variable_pattern = re.compile(
        r"\b(export\s+)?(?:default\s+)?(?:declare\s+)?"
        r"(?:const|let|var)\s+([A-Za-z_$][\w$]*)\b"
    )
    class_pattern = re.compile(
        r"\b(export\s+)?(?:default\s+)?class\s+([A-Za-z_$][\w$]*)"
    )
    namespace_pattern = re.compile(
        r"\b(export\s+)?(?:declare\s+)?(?:namespace|module)\s+"
        r"([A-Za-z_$][\w$]*)\b"
    )

    def add(
        match: re.Match[str],
        name: str,
        base_kind: str,
        exported: bool,
        body_opening: int,
        explicit_end: int | None = None,
    ) -> None:
        if explicit_end is None:
            start, end = _body_range(masked, match.start(), body_opening)
        else:
            start, end = match.start(), max(match.end(), explicit_end)
        if name in HTTP_METHODS and basename.startswith("route.") and exported:
            kind = "route_handler"
        elif use_server and exported and base_kind == "function":
            kind = "server_action"
        elif name[:1].isupper() and is_tsx and base_kind == "function":
            kind = "react_component"
        elif exported and name.lower().endswith("handler"):
            kind = "exported_handler"
        else:
            kind = base_kind
        spans.append(
            _SymbolSpan(
                name=name,
                kind=kind,
                start=start,
                end=end,
                start_line=_line_number(content, start),
                end_line=_line_number(content, max(start, end - 1)),
            )
        )

    for match in function_pattern.finditer(masked):
        params_open = _parameter_open(masked, match.end())
        if params_open < 0:
            continue
        params_close = _matching_delimiter(masked, params_open, "(", ")")
        body_open, signature_end, overload = _signature_terminator(masked, params_close)
        if overload:
            spans.append(_SymbolSpan(
                name=match.group(2),
                kind="function_overload",
                start=match.start(),
                end=max(match.end(), signature_end),
                start_line=_line_number(content, match.start()),
                end_line=_line_number(content, max(match.start(), signature_end - 1)),
            ))
        else:
            add(match, match.group(2), "function", bool(match.group(1)), body_open)
        if re.match(r"export\s+default\b", masked[match.start():match.end()]):
            exported = spans[-1]
            spans.append(
                _SymbolSpan(
                    name="default",
                    kind=exported.kind,
                    start=exported.start,
                    end=exported.end,
                    start_line=exported.start_line,
                    end_line=exported.end_line,
                )
            )
    for match in variable_pattern.finditer(masked):
        assignment = _assignment_operator(masked, match.end())
        if assignment < 0:
            continue
        expression_start = _skip_space(masked, assignment + 1)
        if re.match(r"async\b", masked[expression_start:]):
            expression_start = _skip_space(masked, expression_start + len("async"))

        function_expression = re.match(r"function(?:\s+[A-Za-z_$][\w$]*)?\b", masked[expression_start:])
        if function_expression:
            signature_start = expression_start + function_expression.end()
            params_open = _parameter_open(masked, signature_start)
            if params_open >= 0:
                params_close = _matching_delimiter(masked, params_open, "(", ")")
                body_open, _, overload = _signature_terminator(masked, params_close)
                if not overload:
                    add(match, match.group(2), "function", bool(match.group(1)), body_open)
                    continue

        params_open = _parameter_open(masked, expression_start)
        arrow = -1
        if params_open >= 0:
            params_close = _matching_delimiter(masked, params_open, "(", ")")
            arrow = _arrow_after_parameters(masked, params_close)
        else:
            single = re.match(r"[A-Za-z_$][\w$]*\s*=>", masked[expression_start:])
            if single:
                arrow = expression_start + single.group(0).rfind("=>")
        if arrow >= 0:
            body_start = _skip_space(masked, arrow + 2)
            if body_start < len(masked) and masked[body_start] == "{":
                add(match, match.group(2), "function", bool(match.group(1)), body_start)
            else:
                add(
                    match, match.group(2), "function", bool(match.group(1)), -1,
                    explicit_end=_arrow_expression_end(masked, body_start),
                )
            continue

        # Public values are structural symbols as well. Their range owns the
        # initializer, but no behavioral meaning is inferred from the name.
        if match.group(1):
            end = _arrow_expression_end(masked, expression_start)
            spans.append(_SymbolSpan(
                name=match.group(2),
                kind=("config_object" if CONFIG_PATTERN.search(match.group(2)) else "constant"),
                start=match.start(),
                end=max(match.end(), end),
                start_line=_line_number(content, match.start()),
                end_line=_line_number(content, max(match.start(), end - 1)),
            ))
    default_arrow_pattern = re.compile(r"\bexport\s+default\s+(?:async\s+)?\(")
    for match in default_arrow_pattern.finditer(masked):
        opening = masked.rfind("(", match.start(), match.end())
        closing = _matching_delimiter(masked, opening, "(", ")")
        arrow = re.search(r"=>\s*\{", masked[closing + 1:])
        if not arrow:
            continue
        arrow_start = closing + 1 + arrow.start()
        if _line_number(content, arrow_start) - _line_number(content, match.start()) > 60:
            continue
        body_open = masked.find("{", arrow_start, closing + 1 + arrow.end())
        start, end = _body_range(masked, match.start(), body_open)
        spans.append(
            _SymbolSpan(
                name="default",
                kind="function",
                start=start,
                end=end,
                start_line=_line_number(content, start),
                end_line=_line_number(content, max(start, end - 1)),
            )
        )
    class_spans: list[_SymbolSpan] = []
    class_body_starts: dict[tuple[str, int], int] = {}
    for match in class_pattern.finditer(masked):
        scan = match.end()
        angles = brackets = parentheses = 0
        body_open = -1
        while scan < len(masked):
            char = masked[scan]
            if char == "<":
                angles += 1
            elif char == ">":
                angles = max(0, angles - 1)
            elif char == "[":
                brackets += 1
            elif char == "]":
                brackets = max(0, brackets - 1)
            elif char == "(":
                parentheses += 1
            elif char == ")":
                parentheses = max(0, parentheses - 1)
            elif char == "{" and not (angles or brackets or parentheses):
                body_open = scan
                break
            elif char == ";" and not (angles or brackets or parentheses):
                break
            scan += 1
        if body_open < 0:
            continue
        add(
            match,
            match.group(2),
            "class",
            bool(match.group(1)),
            body_open,
        )
        class_spans.append(spans[-1])
        class_body_starts[(spans[-1].name, spans[-1].start)] = body_open

    method_pattern = re.compile(
        r"(?m)^[ \t]+(?:(?:public|private|protected|static|override|async|"
        r"abstract|declare|readonly|get|set)\s+)*([A-Za-z_$][\w$]*)\b"
    )
    for class_span in class_spans:
        class_open = class_body_starts[(class_span.name, class_span.start)]
        for match in method_pattern.finditer(masked, class_span.start, class_span.end):
            method = match.group(1)
            if method in {"catch", "constructor", "for", "if", "switch", "while"}:
                continue
            prefix = masked[class_open + 1:match.start()]
            if prefix.count("{") - prefix.count("}") != 0:
                continue
            params_open = _parameter_open(masked, match.end())
            if params_open < 0:
                continue
            params_close = _matching_delimiter(masked, params_open, "(", ")")
            body_open, signature_end, overload = _signature_terminator(masked, params_close)
            if overload:
                start, end = match.start(), signature_end
                kind = "method_overload"
            else:
                start, end = _body_range(masked, match.start(), body_open)
                kind = "method"
            end = min(max(match.end(), end), class_span.end)
            spans.append(
                _SymbolSpan(
                    name=f"{class_span.name}.{method}",
                    kind=kind,
                    start=start,
                    end=end,
                    start_line=_line_number(content, start),
                    end_line=_line_number(content, max(start, end - 1)),
                )
            )

        field_pattern = re.compile(
            r"(?m)^[ \t]+(?:(?:public|private|protected|static|override|async|"
            r"abstract|declare|readonly)\s+)*([A-Za-z_$][\w$]*)\b"
        )
        for match in field_pattern.finditer(masked, class_span.start, class_span.end):
            prefix = masked[class_open + 1:match.start()]
            if prefix.count("{") - prefix.count("}") != 0:
                continue
            line_end = masked.find("\n", match.end())
            first_line = masked[match.end():len(masked) if line_end < 0 else line_end]
            if "=" not in first_line:
                continue
            assignment = _assignment_operator(masked, match.end())
            if assignment < 0:
                continue
            expression_start = _skip_space(masked, assignment + 1)
            if re.match(r"async\b", masked[expression_start:]):
                expression_start = _skip_space(masked, expression_start + len("async"))
            params_open = _parameter_open(masked, expression_start)
            if params_open < 0:
                continue
            params_close = _matching_delimiter(masked, params_open, "(", ")")
            arrow = _arrow_after_parameters(masked, params_close)
            if arrow < 0:
                continue
            body_start = _skip_space(masked, arrow + 2)
            end = (
                _matching_delimiter(masked, body_start, "{", "}") + 1
                if body_start < len(masked) and masked[body_start] == "{"
                else _arrow_expression_end(masked, body_start)
            )
            spans.append(_SymbolSpan(
                name=f"{class_span.name}.{match.group(1)}",
                kind="method",
                start=match.start(),
                end=min(end, class_span.end),
                start_line=_line_number(content, match.start()),
                end_line=_line_number(content, max(match.start(), min(end, class_span.end) - 1)),
            ))

    namespace_spans: list[_SymbolSpan] = []
    for match in namespace_pattern.finditer(masked):
        body_open = masked.find("{", match.end())
        if body_open < 0:
            continue
        start, end = _body_range(masked, match.start(), body_open)
        namespace_spans.append(_SymbolSpan(
            name=match.group(2), kind="namespace", start=start, end=end,
            start_line=_line_number(content, start),
            end_line=_line_number(content, max(start, end - 1)),
        ))
    spans.extend(namespace_spans)

    qualified_spans: list[_SymbolSpan] = []
    for span in spans:
        owners = [
            owner for owner in namespace_spans
            if owner is not span and owner.start < span.start < span.end <= owner.end
        ]
        if owners:
            owner = min(owners, key=lambda item: item.end - item.start)
            span = _SymbolSpan(
                name=f"{owner.name}.{span.name}", kind=span.kind,
                start=span.start, end=span.end,
                start_line=span.start_line, end_line=span.end_line,
            )
        qualified_spans.append(span)
    spans = qualified_spans

    unique: dict[tuple[str, int], _SymbolSpan] = {}
    for span in spans:
        unique[(span.name, span.start_line)] = span
    ordered = sorted(unique.values(), key=lambda item: (item.start, item.end, item.name))
    symbols = [
        make_symbol(
            name=span.name,
            kind=span.kind,
            file=path,
            start_line=span.start_line,
            end_line=span.end_line,
            extraction_method="javascript_static",
        )
        for span in ordered
    ]
    return symbols, ordered


def extract_javascript_symbols(*, path: str, content: str) -> list[EvidenceSymbol]:
    """Parse only declaration records for the persistent code-intelligence catalog."""
    masked = _mask_javascript(content)
    return _collect_symbols(path=path, content=content, masked=masked)[0]


def _enclosing_symbol(spans: list[_SymbolSpan], offset: int) -> str | None:
    matches = [span for span in spans if span.start <= offset < span.end]
    if not matches:
        return None
    return min(matches, key=lambda span: span.end - span.start).name


def _clean_callee(value: str) -> str:
    return re.sub(r"\s+|\?", "", value)


def _environment_access_is_write(masked: str, start: int, end: int) -> bool:
    """Return whether a concrete environment property occurrence is a write."""
    before = masked[max(0, start - 16):start]
    after = masked[end:min(len(masked), end + 12)]
    if re.search(r"(?:\+\+|--|\bdelete)\s*$", before):
        return True
    return bool(
        re.match(
            r"\s*(?:(?:\+\+|--)|(?:\*\*|&&|\|\||\?\?|<<|>>>|>>|[+\-*/%&|^])?=(?!=|>))",
            after,
        )
    )


def _resolve_callee(
    callee: str,
    *,
    path: str,
    bindings: dict[str, JavaScriptBinding],
    symbol_names: set[str],
    class_name: str | None = None,
) -> tuple[str | None, str | None, str | None]:
    parts = callee.split(".")
    root = parts[0]
    binding = bindings.get(root)
    if binding:
        suffix = ".".join(parts[1:])
        if binding.namespace:
            target_symbol = suffix or None
        elif suffix:
            imported = None if binding.imported_name in {None, "default"} else binding.imported_name
            target_symbol = ".".join(value for value in (imported, suffix) if value)
        else:
            target_symbol = binding.imported_name or root
        external = None
        if binding.external_target:
            external = ".".join(
                value for value in (binding.external_target, suffix or target_symbol) if value
            )
        return binding.target_file, target_symbol, external
    if root == "this" and len(parts) == 2 and class_name:
        return path, f"{class_name}.{parts[-1]}", None
    if root in symbol_names:
        return path, root, None
    return None, None, None


def _argument_ranges(masked: str, opening: int, closing: int) -> list[tuple[int, int]]:
    ranges: list[tuple[int, int]] = []
    start = opening + 1
    depths = {"(": 0, "[": 0, "{": 0}
    pairs = {")": "(", "]": "[", "}": "{"}
    for index in range(opening + 1, closing):
        char = masked[index]
        if char in depths:
            depths[char] += 1
        elif char in pairs:
            depths[pairs[char]] = max(0, depths[pairs[char]] - 1)
        elif char == "," and not any(depths.values()):
            ranges.append((start, index))
            start = index + 1
    if start < closing:
        ranges.append((start, closing))
    return ranges


def _relationship_type(
    *,
    callee: str,
    target_file: str | None,
    target_symbol: str | None,
    external: str | None,
) -> tuple[str, str, str]:
    method = callee.rsplit(".", 1)[-1].lower()
    external_package = (external or "").split(".", 1)[0]
    target_name = (target_symbol or method).rsplit(".", 1)[-1].lower()
    database_operation = (
        method in DB_READ_METHODS | DB_WRITE_METHODS
        or target_name.startswith(
            (
                "create",
                "delete",
                "find",
                "get",
                "insert",
                "list",
                "load",
                "read",
                "remove",
                "save",
                "select",
                "update",
                "upsert",
            )
        )
    )
    if database_operation and is_recognized_database_call(
        receiver=callee,
        method=target_name,
        target_file=target_file,
        external_target=external,
    ):
        if method in DB_WRITE_METHODS or target_name.startswith(
            ("create", "delete", "insert", "remove", "save", "update", "upsert")
        ):
            return "database_write", "database_call", "high"
        if method in DB_READ_METHODS or target_name.startswith(
            ("find", "get", "list", "load", "read", "select")
        ):
            return "database_read", "database_call", "high"
        return "database_query", "database_query_expression", "medium"
    if is_auth_candidate(callee, target_file, target_symbol, external) and (
        target_file or external
    ):
        return "auth_usage", "auth_call", "high"
    if external and (
        external_package in HTTP_PACKAGES
        or any(external.startswith(f"{package}.") for package in HTTP_PACKAGES)
    ):
        return "external_api_call", "imported_external_call", "high"
    if target_file:
        return "invokes", "resolved_call", "high"
    return "", "", "high"


FRAMEWORK_REGISTRATION_LOADERS = {
    "ApiLoader",
    "JobLoader",
    "LinkLoader",
    "MedusaAppLoader",
    "ModuleLoader",
    "PluginLoader",
    "SubscriberLoader",
    "WorkflowLoader",
}


def _loader_registration_type(
    binding: JavaScriptBinding, class_name: str
) -> str | None:
    if (
        class_name not in FRAMEWORK_REGISTRATION_LOADERS
        or not (binding.external_target or "").startswith("@medusajs/framework")
    ):
        return None
    lowered = class_name.lower()
    if "workflow" in lowered:
        return "workflow_registration"
    if "plugin" in lowered:
        return "plugin_registration"
    if lowered in {"linkloader", "medusaapploader", "moduleloader"}:
        return "module_registration"
    return "loader_composition"


@memoize('javascript_extraction')
def extract_javascript_evidence(
    *,
    path: str,
    content: str,
    known_paths: set[str],
    external_modules: set[str] | None = None,
) -> JavaScriptExtraction:
    masked = _mask_javascript(content)
    lines = content.splitlines()
    symbols, spans = _collect_symbols(path=path, content=content, masked=masked)
    declared_external_modules = external_modules or set()
    bindings, relationships = _extract_imports(
        path=path,
        content=content,
        known_paths=known_paths,
        external_modules=declared_external_modules,
        lines=lines,
    )
    symbol_names = {symbol.name for symbol in symbols if "." not in symbol.name}

    def append(
        *,
        offset: int,
        relationship_type: str,
        evidence_type: str,
        target_file: str | None = None,
        target_symbol: str | None = None,
        external_target: str | None = None,
        source_symbol: str | None = None,
        confidence: str = "high",
        receiver_identity: str | None = None,
        receiver_kind: str | None = None,
        target_kind: str | None = None,
    ) -> None:
        if not target_file and not target_symbol and not external_target:
            return
        line = _line_number(content, offset)
        relationships.append(
            make_relationship(
                source_file=path,
                source_symbol=source_symbol or _enclosing_symbol(spans, offset),
                source_line=line,
                target_file=target_file,
                target_symbol=target_symbol,
                external_target=external_target,
                relationship_type=relationship_type,
                evidence_type=evidence_type,
                extraction_method="javascript_static",
                evidence_text=_line_text(lines, line),
                confidence=confidence,
                receiver_identity=receiver_identity,
                receiver_kind=receiver_kind,
                target_kind=target_kind,
            )
        )

    basename = path.rsplit("/", 1)[-1].lower()
    for symbol in symbols:
        if symbol.kind == "route_handler" and basename.startswith("route."):
            append(
                offset=sum(len(line) + 1 for line in lines[: symbol.start_line - 1]),
                source_symbol=f"export {symbol.name}",
                target_file=path,
                target_symbol=symbol.name,
                relationship_type="route_registration",
                evidence_type="next_exported_route_handler",
            )

    direct_export_ranges: list[tuple[int, int]] = []
    direct_export_pattern = re.compile(
        r"(?m)^[ \t]*export\s*\{([^}]*)\}\s*from\s*['\"]([^'\"]+)['\"]\s*;?"
    )
    for match in direct_export_pattern.finditer(content):
        if not re.match(r"[ \t]*export\b", masked[match.start():match.start() + 32]):
            continue
        direct_export_ranges.append((match.start(), match.end()))
        raw_target = match.group(2)
        target_file = _resolve_js_module(path, raw_target, known_paths)
        external = (
            None
            if target_file
            else _verified_js_external(raw_target, declared_external_modules)
        )
        if not target_file and not external:
            continue
        for imported, exported in _parse_export_specifiers(match.group(1)):
            append(
                offset=match.start(),
                source_symbol=f"export {exported}",
                target_file=target_file,
                target_symbol=imported,
                external_target=external,
                relationship_type="re_exports",
                evidence_type="named_reexport",
            )
            if basename.startswith("route.") and exported in HTTP_METHODS:
                line = _line_number(content, match.start())
                symbols.append(
                    make_symbol(
                        name=exported,
                        kind="route_handler",
                        file=path,
                        start_line=line,
                        end_line=line,
                        extraction_method="javascript_static",
                    )
                )
                append(
                    offset=match.start(),
                    source_symbol=f"export {exported}",
                    target_file=target_file,
                    target_symbol=imported,
                    external_target=external,
                    relationship_type="route_registration",
                    evidence_type="next_reexported_route_handler",
                )

    wildcard_export_pattern = re.compile(
        r"(?m)^[ \t]*export\s*\*\s*from\s*['\"]([^'\"]+)['\"]\s*;?"
    )
    for match in wildcard_export_pattern.finditer(content):
        if not re.match(r"[ \t]*export\b", masked[match.start():match.start() + 32]):
            continue
        raw_target = match.group(1)
        target_file = _resolve_js_module(path, raw_target, known_paths)
        external = (
            None
            if target_file
            else _verified_js_external(raw_target, declared_external_modules)
        )
        if target_file or external:
            append(
                offset=match.start(),
                source_symbol="export *",
                target_file=target_file,
                target_symbol="*",
                external_target=external,
                relationship_type="re_exports",
                evidence_type="wildcard_reexport",
            )

    local_export_pattern = re.compile(
        r"(?m)^[ \t]*export\s*\{([^}]*)\}\s*;?"
    )
    for match in local_export_pattern.finditer(content):
        if not re.match(r"[ \t]*export\b", masked[match.start():match.start() + 32]):
            continue
        if any(start <= match.start() < end for start, end in direct_export_ranges):
            continue
        for local, exported in _parse_export_specifiers(match.group(1)):
            binding = bindings.get(local)
            if not binding:
                continue
            target_symbol = binding.imported_name or local
            append(
                offset=match.start(),
                source_symbol=f"export {exported}",
                target_file=binding.target_file,
                target_symbol=target_symbol,
                external_target=binding.external_target,
                relationship_type="re_exports",
                evidence_type="bound_named_reexport",
            )
            if basename.startswith("route.") and exported in HTTP_METHODS:
                line = _line_number(content, match.start())
                symbols.append(
                    make_symbol(
                        name=exported,
                        kind="route_handler",
                        file=path,
                        start_line=line,
                        end_line=line,
                        extraction_method="javascript_static",
                    )
                )
                append(
                    offset=match.start(),
                    source_symbol=f"export {exported}",
                    target_file=binding.target_file,
                    target_symbol=target_symbol,
                    external_target=binding.external_target,
                    relationship_type="route_registration",
                    evidence_type="next_reexported_route_handler",
                )

    instances: dict[str, tuple[JavaScriptBinding, str]] = {}
    instance_pattern = re.compile(
        r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*"
        r"new\s+([A-Za-z_$][\w$]*)\s*\("
    )
    for match in instance_pattern.finditer(masked):
        binding = bindings.get(match.group(2))
        if binding:
            instances[match.group(1)] = (binding, match.group(2))

    for match in re.finditer(r"\bnew\s+([A-Za-z_$][\w$]*)\s*\(", masked):
        class_name = match.group(1)
        binding = bindings.get(class_name)
        registration_type = (
            _loader_registration_type(binding, class_name) if binding else None
        )
        if not binding or not registration_type:
            continue
        opening = masked.find("(", match.start(), match.end() + 1)
        closing = _matching_delimiter(masked, opening, "(", ")")
        load_match = re.match(r"\s*\.\s*load\s*\(", masked[closing + 1:])
        if not load_match:
            continue
        load_offset = closing + 1 + load_match.start()
        imported = binding.imported_name or class_name
        external = (
            f"{binding.external_target}.{imported}.load"
            if binding.external_target
            else None
        )
        append(
            offset=load_offset,
            target_file=binding.target_file,
            target_symbol=f"{imported}.load",
            external_target=external,
            relationship_type=registration_type,
            evidence_type="loader_load_call",
        )

    for match in CALL_PATTERN.finditer(masked):
        callee = _clean_callee(match.group(1))
        root = callee.split(".", 1)[0]
        prefix = masked[max(0, match.start() - 24):match.start()]
        if re.search(r"\b(?:function|interface|type)\s+$", prefix):
            continue
        if root in {"catch", "for", "function", "if", "import", "return", "switch", "while"}:
            continue
        match_line = _line_number(content, match.start())
        if any(
            span.start_line == match_line
            and span.name.rsplit(".", 1)[-1] == callee.rsplit(".", 1)[-1]
            for span in spans
        ):
            continue
        opening = masked.find("(", match.start(), match.end() + 1)
        closing = _matching_delimiter(masked, opening, "(", ")") if opening >= 0 else opening
        source_symbol = _enclosing_symbol(spans, match.start())
        class_name = source_symbol.split(".", 1)[0] if source_symbol and "." in source_symbol else None

        method = callee.rsplit(".", 1)[-1].lower()
        arguments = _argument_ranges(masked, opening, closing) if closing > opening else []
        instance = instances.get(root)
        if instance and method == "load":
            binding, class_name = instance
            registration_type = _loader_registration_type(binding, class_name)
            if not registration_type:
                continue
            imported = binding.imported_name or class_name
            external = (
                f"{binding.external_target}.{imported}.load"
                if binding.external_target
                else None
            )
            append(
                offset=match.start(),
                target_file=binding.target_file,
                target_symbol=f"{imported}.load",
                external_target=external,
                relationship_type=registration_type,
                evidence_type="loader_load_call",
            )
            continue
        if method == "definemiddlewares" and arguments:
            definition_binding = bindings.get(root)
            definition_target = " ".join(
                value.lower()
                for value in (
                    (definition_binding.target_file if definition_binding else None) or "",
                    (definition_binding.external_target if definition_binding else None) or "",
                )
            )
            if not (
                definition_binding
                and (
                    "define-middlewares" in definition_target
                    or "@medusajs/framework" in definition_target
                )
            ):
                definition_binding = None
            if definition_binding is None:
                continue
            argument_start, argument_end = arguments[0]
            registration_source = source_symbol
            prefix = masked[max(0, match.start() - 48):match.start()]
            if registration_source is None and re.search(r"export\s+default\s+$", prefix):
                registration_source = "export default"
            argument_text = masked[argument_start:argument_end]
            registered_identifiers: list[tuple[str, int]] = [
                (item.group(1), item.start(1))
                for item in re.finditer(
                    r"\.\.\.\s*([A-Za-z_$][\w$]*)", argument_text
                )
            ]
            for middleware_list in re.finditer(
                r"\bmiddlewares\s*:\s*\[", argument_text
            ):
                list_opening = argument_text.find("[", middleware_list.start())
                list_closing = _matching_delimiter(
                    argument_text, list_opening, "[", "]"
                )
                for identifier in re.finditer(
                    r"\b([A-Za-z_$][\w$]*)\b",
                    argument_text[list_opening + 1:list_closing],
                ):
                    registered_identifiers.append(
                        (
                            identifier.group(1),
                            list_opening + 1 + identifier.start(1),
                        )
                    )
            for identifier_name, identifier_offset in registered_identifiers:
                binding = bindings.get(identifier_name)
                if not binding or not (binding.target_file or binding.external_target):
                    continue
                imported = binding.imported_name or identifier_name
                external = (
                    f"{binding.external_target}.{imported}"
                    if binding.external_target
                    else None
                )
                append(
                    offset=argument_start + identifier_offset,
                    source_symbol=registration_source,
                    target_file=binding.target_file,
                    target_symbol=imported,
                    external_target=external,
                    relationship_type="middleware_registration",
                    evidence_type="define_middlewares_entry",
                )
        receiver_identity = None
        receiver_kind = None
        if instance:
            instance_binding, instance_class = instance
            receiver_identity = (
                instance_binding.external_target
                or instance_binding.target_file
                or instance_class
            )
            receiver_kind = "instance"
        else:
            receiver_binding = bindings.get(root)
            if receiver_binding:
                receiver_identity = (
                    receiver_binding.external_target
                    or receiver_binding.target_file
                    or receiver_binding.imported_name
                )
                receiver_kind = "module"
        route_receiver_verified = bool(
            receiver_identity
            and any(
                token in receiver_identity.lower()
                for token in ("express", "fastify", "hapi", "koa", "router")
            )
        )
        if method == "use" and arguments:
            if route_receiver_verified:
                handler = _clean_callee(masked[slice(*arguments[0])].strip())
                if re.fullmatch(r"[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*", handler):
                    target_file, target_symbol, external = _resolve_callee(
                        handler,
                        path=path,
                        bindings=bindings,
                        symbol_names=symbol_names,
                        class_name=class_name,
                    )
                    append(
                        offset=match.start(),
                        source_symbol=source_symbol,
                        target_file=target_file,
                        target_symbol=target_symbol,
                        external_target=external,
                        relationship_type="middleware_registration",
                        evidence_type="middleware_use_call",
                        receiver_identity=receiver_identity,
                        receiver_kind=receiver_kind,
                        target_kind="method",
                    )
        if method in ROUTE_METHODS and len(arguments) >= 2 and route_receiver_verified:
            handler_text = _clean_callee(masked[slice(*arguments[-1])].strip())
            target_file, target_symbol, external = _resolve_callee(
                handler_text,
                path=path,
                bindings=bindings,
                symbol_names=symbol_names,
                class_name=class_name,
            )
            append(
                offset=match.start(),
                source_symbol=callee,
                target_file=target_file,
                target_symbol=target_symbol,
                external_target=external,
                relationship_type="route_registration",
                evidence_type="router_method_call",
                receiver_identity=receiver_identity,
                receiver_kind=receiver_kind,
                target_kind="method",
            )
            continue
        if method in {"addeventlistener", "consume", "on", "process", "subscribe"} and arguments:
            handler_text = _clean_callee(masked[slice(*arguments[-1])].strip())
            target_file, target_symbol, external = _resolve_callee(
                handler_text,
                path=path,
                bindings=bindings,
                symbol_names=symbol_names,
                class_name=class_name,
            )
            append(
                offset=match.start(),
                source_symbol=callee,
                target_file=target_file,
                target_symbol=target_symbol,
                external_target=external,
                relationship_type="event_registration",
                evidence_type="event_handler_call",
            )
            continue
        if callee == "fetch":
            external_target = "fetch"
            if opening >= 0:
                raw_after = content[opening + 1: min(len(content), opening + 260)]
                literal = re.match(r"\s*(['\"])([^'\"]+)\1", raw_after)
                if literal:
                    external_target = f"fetch:{literal.group(2)}"
            append(
                offset=match.start(),
                external_target=external_target,
                relationship_type="external_api_call",
                evidence_type="fetch_call",
            )
            continue

        if instance and "." in callee:
            instance_binding, instance_class = instance
            suffix = callee.split(".", 1)[1]
            imported = (
                instance_class
                if instance_binding.imported_name in {None, "default"}
                else instance_binding.imported_name
            )
            target_file = instance_binding.target_file
            target_symbol = ".".join(value for value in (imported, suffix) if value)
            external = (
                ".".join(
                    value
                    for value in (
                        instance_binding.external_target,
                        imported,
                        suffix,
                    )
                    if value
                )
                if instance_binding.external_target
                else None
            )
            target_kind = "method"
        else:
            target_file, target_symbol, external = _resolve_callee(
                callee,
                path=path,
                bindings=bindings,
                symbol_names=symbol_names,
                class_name=class_name,
            )
            constructor = bool(re.search(r"\bnew\s+$", prefix))
            target_kind = (
                "constructor"
                if constructor
                else "method" if "." in callee else "function"
            )
        relationship_type, evidence_type, confidence = _relationship_type(
            callee=callee,
            target_file=target_file,
            target_symbol=target_symbol,
            external=external,
        )
        if relationship_type:
            append(
                offset=match.start(),
                target_file=target_file,
                target_symbol=target_symbol,
                external_target=external,
                relationship_type=relationship_type,
                evidence_type=evidence_type,
                confidence=confidence,
                receiver_identity=receiver_identity,
                receiver_kind=receiver_kind,
                target_kind=target_kind,
            )

    environment_property_pattern = re.compile(
        r"\b(?:process\s*\.\s*env|import\s*\.\s*meta\s*\.\s*env)"
        r"\s*\.\s*([A-Za-z_$][\w$]*)"
    )
    environment_accesses = [
        (match, match.group(1))
        for match in environment_property_pattern.finditer(masked)
    ]
    environment_bracket_pattern = re.compile(
        r"\b(?:process\s*\.\s*env|import\s*\.\s*meta\s*\.\s*env)"
        r"\s*\[\s*['\"]([^'\"]+)['\"]\s*\]"
    )
    for match in environment_bracket_pattern.finditer(content):
        syntax_at_offset = masked[match.start():min(len(masked), match.start() + 40)]
        if not re.match(
            r"(?:process\s*\.\s*env|import\s*\.\s*meta\s*\.\s*env)\s*\[",
            syntax_at_offset,
        ):
            continue
        environment_accesses.append((match, match.group(1)))
    for match, key in sorted(environment_accesses, key=lambda item: item[0].start()):
        is_write = _environment_access_is_write(masked, match.start(), match.end())
        append(
            offset=match.start(),
            external_target=f"environment:{key}",
            relationship_type="config_write" if is_write else "config_read",
            evidence_type="environment_write" if is_write else "environment_read",
        )

    jsx_matches = (
        JSX_PATTERN.finditer(masked)
        if path.lower().endswith((".jsx", ".tsx"))
        else ()
    )
    for match in jsx_matches:
        component = match.group(1)
        root = component.split(".", 1)[0]
        binding = bindings.get(root)
        if not binding or not binding.target_file:
            continue
        target_symbol = component.split(".", 1)[-1]
        if binding.imported_name not in {None, "default", "*"}:
            target_symbol = binding.imported_name
        append(
            offset=match.start(),
            target_file=binding.target_file,
            target_symbol=target_symbol,
            relationship_type="renders",
            evidence_type="jsx_element",
        )

    return JavaScriptExtraction(symbols=symbols, relationships=relationships)

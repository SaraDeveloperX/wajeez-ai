"""Deterministic Ask Wajeez query-mode routing.

The mode controls which evidence classes may answer a question.  It does not
select repository surfaces, rank products, or grant semantic meaning to a
path.  Compound questions are routed to the strongest evidence contract
required by any clause.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
import re
from typing import Literal

from app.analyzers.retrieval_grounding import (
    classify_query_intent,
    requested_paths,
    requested_symbols,
)


QueryMode = Literal["factual_lookup", "code_behavior", "architecture"]
ContractIntent = Literal["factual", "code_behavior", "architecture"]
ResolutionTarget = Literal["definition", "concrete_implementation"]
ExportIntent = Literal["none", "export", "reexport_endpoint"]
AmbiguityState = Literal["not_applicable", "unresolved", "resolved", "ambiguous"]
BehaviorPointKind = Literal["branch", "condition", "argument", "consequence", "operation"]


@dataclass(frozen=True)
class BehaviorPoint:
    point_id: str
    kind: BehaviorPointKind
    text: str
    identifiers: tuple[str, ...] = ()
    minimum_proofs: int = 1
    complete_control_flow: bool = False


@dataclass(frozen=True)
class QueryContract:
    mode: QueryMode
    retrieval_intent: str
    compound: bool
    clause_modes: tuple[QueryMode, ...]
    requested_paths: tuple[str, ...]
    requested_symbols: tuple[str, ...]
    intent: ContractIntent = "factual"
    requested_symbol: str = ""
    explicit_owner_file: str = ""
    explicit_owner_module: str = ""
    explicit_owner_package: str = ""
    resolution_target: ResolutionTarget = "definition"
    export_intent: ExportIntent = "none"
    behavior_points: tuple[BehaviorPoint, ...] = ()
    excluded_symbols: tuple[str, ...] = ()
    excluded_paths: tuple[str, ...] = ()
    ambiguity_state: AmbiguityState = "not_applicable"

    def as_dict(self) -> dict:
        return asdict(self)


# Backward-compatible public name. The route is now the single typed contract
# consumed by question-time resolution and answer proof.
QueryRoute = QueryContract


ARCHITECTURE_MARKERS = (
    "architecture", "architectural", "end-to-end", "end to end",
    "repository-wide", "repository wide", "system-wide", "system wide",
    "main components", "component interactions", "application composition",
    "execution flow", "request flow", "data flow", "runtime flow",
    "trace ", "from the public entry", "from a verified public",
    "from the verified public",
    "from its entry", "across components", "across the repository",
    "before executing agent steps", "before the agent steps",
    "البنية", "المعمارية", "من البداية إلى النهاية", "تدفق التنفيذ",
    "مسار التنفيذ", "تدفق البيانات", "تتبّع", "تتبع",
    "قبل تنفيذ خطوات الوكيل",
)

CODE_BEHAVIOR_MARKERS = (
    "what does", "what responsibility", "responsibility", "responsibilities",
    "how is", "how does", "implemented", "implementation", "execution within",
    "caller", "callee", "called by", "calls ", "invokes ", "delegates ",
    "pass ", "passes ", "sequence", "before executing", "before entering",
    "choose a synchronous", "choose an asynchronous", "training loop",
    "ماذا يفعل", "ماذا تفعل", "ما الذي يفعله", "ما الذي تفعله",
    "ما مسؤولية", "مسؤولية", "مسؤول", "كيف ينف", "كيف تنف",
    "كيف يمر", "كيف تمر", "كيف يهي", "كيف تهي", "يستدعي", "تستدعي",
    "تسلسل", "يتحكم فيه", "تتحكم فيه", "تطبق", "يعالج", "تعالج",
    "يختار", "تختار", "ينشئ", "تنشئ", "يحسب", "تحسب",
)

FACTUAL_MARKERS = (
    "where is", "where's", "which file", "in which file", "defined", "locate",
    "definition", "located", "re-export", "reexport", "exported",
    "what is this repository", "what is this project", "repository purpose",
    "project purpose", "what product", "what tool", "what problem",
    "who is it meant", "who does it alert", "which public package",
    "which interfaces", "what interfaces", "public package surfaces",
    "الغرض", "ما هذا المستودع", "ما هو هذا المشروع", "في أي ملف",
    "أين", "وين", "يُعرّف", "يعرف", "إعادة تصدير", "يعاد تصدير",
    "الواجهتان", "الواجهات", "للمطورين", "نوع المهام",
)

_CLAUSE_BOUNDARIES = re.compile(
    r"(?:[?؟;]|\b(?:and|then|while|plus)\b|(?:،|؛)|(?:\sو(?=[اأإآمك])) )",
    flags=re.IGNORECASE,
)


def _normalize_text(value: str) -> str:
    normalized = re.sub(r"[\u064b-\u065f\u0670\u0640]", "", value.casefold())
    return normalized.translate(str.maketrans({
        "أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا", "ى": "ي", "ؤ": "و", "ئ": "ي",
    }))


def _contains_any(value: str, markers: tuple[str, ...]) -> bool:
    normalized = _normalize_text(value)
    return any(_normalize_text(marker) in normalized for marker in markers)


def _has_explicit_symbol(value: str) -> bool:
    return bool(re.search(
        r"`[A-Za-z_$][A-Za-z0-9_$]{1,80}"
        r"(?:\.[A-Za-z_$][A-Za-z0-9_$]{1,80})*`|"
        r"\b(?:symbol|function|class|enum)\s+"
        r"[A-Za-z_$][A-Za-z0-9_$]{1,80}"
        r"(?:\.[A-Za-z_$][A-Za-z0-9_$]{1,80})*\b",
        value,
        flags=re.IGNORECASE,
    ))


def is_repository_structure_question(value: str) -> bool:
    """Recognize layout wording without treating data structures as architecture."""
    if re.search(r"\b(?:data|memory|object|response) (?:structures?|layout)\b", value, re.I):
        return False
    layout = r"(?:structur(?:e|ed)|layout|laid\s+out|organi[sz](?:ed|ation)|arrang(?:ed|ement))"
    if not re.search(r"\b" + layout + r"\b", value, re.I):
        return False
    return bool(re.search(
        r"\b(?:repository|repo|project|codebase|code base|director(?:y|ies)|"
        r"files?|folders?|packages?|modules?)\b|"
        r"\bhow is (?:it|this) " + layout + r"\b|"
        r"\b(?:explain|describe|show|outline) (?:me )?(?:(?:the|its|this) )?" + layout + r"\b",
        value, re.I,
    ))


def _query_requested_symbols(question: str) -> list[str]:
    if is_repository_structure_question(question):
        # Sentence-opening instructions are not unquoted code identifiers.
        question = re.sub(r"^\s*(?:Describe|Give|Show|Outline|Tell|List|Summari[sz]e)\b",
                          lambda match: match.group().lower(), question)
    return requested_symbols(question)


def _behavior_intent(value: str) -> bool:
    """Recognize behavior wording after language normalization.

    Arabic agreement changes the leading verb, while the code intent does not.
    An exact identifier plus ``كيف`` is therefore a deterministic behavior
    signal; explicit repository architecture language is handled first.
    """
    normalized = _normalize_text(value)
    if _contains_any(normalized, CODE_BEHAVIOR_MARKERS):
        return True
    if _has_explicit_symbol(value) and re.search(
        r"(?:^|\s)(?:كيف|ماذا|ماذا|ما الذي)\s+", normalized
    ):
        return True
    return bool(re.search(
        r"\bhow\s+(?:does|do|is|are|can)\b|"
        r"\bwhat\s+does\b|\bwhen\s+does\b",
        normalized,
        flags=re.IGNORECASE,
    ))


def _clause_mode(
    clause: str,
    *,
    known_paths: set[str],
) -> QueryMode:
    lowered = _normalize_text(clause)
    paths = requested_paths(clause, known_paths)
    symbols = requested_symbols(clause)
    explicit_symbol = _has_explicit_symbol(clause)

    identity_lookup = _contains_any(lowered, (
        "what does this repository", "what does the repository",
        "what is this repository", "what is this project", "repository purpose",
        "project purpose", "what product", "what tool", "what problem",
        "ما الغرض", "ما هذا المستودع", "ما هو هذا المشروع", "مستودع",
    ))
    explicit_location = _contains_any(lowered, (
        "where is", "where's", "which file", "in which file", "defined", "locate",
        "from which file", "which implementation file", "re-export line", "reexport line",
        "definition location", "located", "أين", "وين", "في أي ملف",
        "يُعرّف", "يعرف",
    ))

    if is_repository_structure_question(clause):
        return "architecture"
    if identity_lookup or explicit_location:
        return "factual_lookup"

    # Explicit repository-scale language wins even if a symbol or file is also
    # named: identifiers identify the endpoints, not the evidence contract.
    if _contains_any(lowered, ARCHITECTURE_MARKERS):
        return "architecture"

    behavior = _behavior_intent(clause)
    factual = _contains_any(lowered, FACTUAL_MARKERS)
    relationship = _contains_any(lowered, (
        "relationship", "between", "imports", "re-exports", "reexports",
        "is connected to", "يرتبط", "يستورد", "يعيد تصدير",
    ))

    # A relationship lookup is factual only when it asks for one already
    # verified edge and does not ask how execution proceeds through it.
    if relationship and not behavior:
        return "factual_lookup"
    if behavior:
        return "code_behavior"
    if factual or paths or (symbols and explicit_symbol):
        return "factual_lookup"

    # Existence questions about a component or implementation are evaluated
    # under the code contract; repository/system capabilities require the
    # professional architecture contract.
    if _contains_any(lowered, (
        "pipeline", "durably", "across server restarts", "physical server",
        "persistence component", "repository include", "this repository directly",
        "هل يخز", "مكون التخزين", "مكوّن التخزين",
    )):
        return "architecture"
    if _contains_any(lowered, ("identify the implementation", "if present", "does this")):
        return "code_behavior"
    return "architecture"


def _question_clauses(question: str) -> tuple[str, ...]:
    pieces = tuple(
        piece.strip(" ,")
        for piece in _CLAUSE_BOUNDARIES.split(question)
        if piece and piece.strip(" ,")
    )
    return pieces or (question.strip(),)


_CODE_IDENTIFIER = re.compile(
    r"^[A-Za-z_$][A-Za-z0-9_$]{1,80}"
    r"(?:\.[A-Za-z_$][A-Za-z0-9_$]{1,80})*$"
)
_EXPLICIT_CODE = re.compile(r"`([^`]{1,240})`")
_PATH_SUFFIX = re.compile(
    r"\.(?:py|pyi|js|jsx|mjs|cjs|ts|tsx|mts|cts)$",
    flags=re.IGNORECASE,
)
_BEHAVIOR_STOPWORDS = frozenset({
    "after", "against", "along", "also", "answer", "based", "before",
    "between", "branch", "branches", "calculate", "class", "condition",
    "conditions", "concrete", "does", "error", "errors", "exact", "file",
    "final", "from", "function", "handle", "handles", "implementation",
    "into", "invoke", "invokes", "method", "module", "normalize", "only",
    "option", "options", "process", "requested", "return", "returns",
    "select", "selects", "then", "through", "using", "validate", "validates",
    "versus", "what", "when", "where", "which", "with", "without",
})


def _module_aliases(path: str) -> tuple[str, ...]:
    stem = re.sub(r"\.(?:py|pyi|js|jsx|mjs|cjs|ts|tsx|mts|cts)$", "", path)
    aliases = {stem, stem.replace("/", ".")}
    for suffix in ("/__init__", "/index"):
        if stem.endswith(suffix):
            parent = stem[: -len(suffix)]
            aliases.update((parent, parent.replace("/", ".")))
    return tuple(sorted(alias for alias in aliases if alias))


def _ordered_owner_paths(
    question: str,
    known_paths: set[str],
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Return positive and excluded code paths in textual order."""
    normalized_question = _normalize_text(question)
    negative_markers = (
        "excluding", "exclude", "not the", "rather than", "instead of",
        "do not select", "don't select", "away from", "except",
        "لا تختار", "لا تختر", "ولا تختر", "ليس في", "بدلا من",
        "باستثناء", "بعيدا عن", "غير",
    )
    positive: list[str] = []
    excluded: list[str] = []
    for match in _EXPLICIT_CODE.finditer(question):
        value = match.group(1).strip()
        if not ("/" in value or "\\" in value or _PATH_SUFFIX.search(value)):
            continue
        matches = requested_paths(f"`{value}`", known_paths)
        if not matches:
            normalized = value.replace("\\", "/").lstrip("./")
            if normalized in known_paths:
                matches = [normalized]
            elif "/" not in normalized:
                basename_matches = sorted(
                    path for path in known_paths
                    if path.rsplit("/", 1)[-1] == normalized
                )
                matches = basename_matches if len(basename_matches) == 1 else []
        if not matches:
            continue
        path = matches[0]
        context = normalized_question[max(0, match.start() - 112):match.start()]
        target = excluded if any(
            _normalize_text(marker) in context for marker in negative_markers
        ) else positive
        if path not in target:
            target.append(path)
    return tuple(positive), tuple(excluded)


def _explicit_contract_parts(
    question: str,
    known_paths: set[str],
) -> tuple[str, tuple[str, ...], str, str, str, tuple[str, ...]]:
    """Return the primary symbol, excluded hints, and explicit ownership.

    The first positive code identifier is the requested symbol. Later code
    identifiers describe behavior, exclusions, or ownership and cannot
    displace it. An exact file owner is stronger than module/package hints.
    """
    owner_paths, excluded_paths = _ordered_owner_paths(question, known_paths)
    export_intent = _export_intent(question)
    owner_file = (
        owner_paths[0]
        if len(owner_paths) == 1 or (owner_paths and export_intent != "none")
        else ""
    )
    module_to_path: dict[str, str] = {}
    for path in known_paths:
        for alias in _module_aliases(path):
            module_to_path.setdefault(alias, path)

    symbols: list[tuple[str, int]] = []
    owner_module = ""
    excluded: list[str] = []
    lowered = _normalize_text(question)
    negative_markers = (
        "excluding", "exclude", "not the", "rather than", "instead of",
        "do not select", "don't select", "لا تختار", "ليس", "بدلا من",
        "باستثناء", "غير",
    )
    for match in _EXPLICIT_CODE.finditer(question):
        value = match.group(1).strip()
        if value.endswith("()"):
            value = value[:-2]
        if (
            "/" in value
            or "\\" in value
            or _PATH_SUFFIX.search(value)
        ):
            continue
        if not _CODE_IDENTIFIER.fullmatch(value):
            continue
        module_path = module_to_path.get(value)
        if module_path is None and value == value.casefold():
            module_path = next(
                (path for alias, path in module_to_path.items() if alias.casefold() == value),
                None,
            )
        if module_path:
            owner_module = value
            continue
        context = lowered[max(0, match.start() - 96):match.start()]
        if any(_normalize_text(marker) in context for marker in negative_markers):
            excluded.append(value)
            continue
        symbols.append((value, match.start()))

    if not symbols:
        for value in _query_requested_symbols(question):
            if value in module_to_path:
                owner_module = owner_module or value
            elif value not in excluded:
                symbols.append((value, question.casefold().find(value.casefold())))
    symbols.sort(key=lambda item: item[1] if item[1] >= 0 else len(question))
    primary = symbols[0][0] if symbols else ""

    if owner_file:
        aliases = _module_aliases(owner_file)
        owner_module = next(
            (alias for alias in aliases if "." in alias),
            aliases[0] if aliases else "",
        )
    owner_package = ""
    if owner_file and "/" in owner_file:
        owner_package = owner_file.split("/", 1)[0]
    elif owner_module and "." in owner_module:
        owner_package = owner_module.split(".", 1)[0]
    return (
        primary,
        tuple(dict.fromkeys(excluded)),
        owner_file,
        owner_module,
        owner_package,
        excluded_paths,
    )


def _behavior_point_kind(text: str) -> BehaviorPointKind:
    normalized = _normalize_text(text)
    if any(marker in normalized for marker in (
        " if ", " when ", " under ", " versus ", " between ",
        "اذا", "عند", "عندما", "بين", "مقابل", "بناء على",
    )):
        return "condition"
    if any(marker in normalized for marker in (
        " argument", " option", " parameter", " header", " input",
        "الوسائط", "المعامل", "الخيارات", "المدخل", "الرؤوس",
    )):
        return "argument"
    if any(marker in normalized for marker in (
        " return", " raise", " throw", " reject", " fall through", " cleanup",
        "يرجع", "يعيد", "يرفض", "يرمي", "تنظيف", "يمرر",
    )):
        return "consequence"
    if any(marker in normalized for marker in (
        " choose", " select", " branch", "تختار", "يختار", "تقرر", "يقرر",
    )):
        return "branch"
    return "operation"


def _behavior_identifiers(text: str, requested_symbol: str) -> tuple[str, ...]:
    requested_parts = {part.casefold() for part in requested_symbol.split(".")}
    values: list[str] = []
    for explicit in _EXPLICIT_CODE.findall(text):
        if _CODE_IDENTIFIER.fullmatch(explicit.strip()):
            values.extend(explicit.strip().split("."))
    values.extend(
        token for token in re.findall(r"\b[A-Za-z_$][A-Za-z0-9_$]*\b", text)
        if (
            "_" in token
            or token[0].isupper()
            or any(character.isupper() for character in token[1:])
            or token.isupper() and len(token) > 1
        )
    )
    if re.search(r"[\u0600-\u06ff]", text):
        values.extend(
            token for token in re.findall(r"\b[A-Za-z_$][A-Za-z0-9_$]*\b", text)
            if len(token) >= 3
        )
    return tuple(dict.fromkeys(
        value for value in values
        if value.casefold() not in requested_parts
        and value.casefold() not in _BEHAVIOR_STOPWORDS
    ))[:8]


def _behavior_proof_requirements(text: str) -> tuple[int, bool]:
    """Encode explicit completeness language without interpreting source code."""
    normalized = f" {_normalize_text(text)} "
    alternative_markers = (
        " versus ", " between ", " either ", " or ",
        " مقابل ", " بين ", " إما ", " أو ",
    )
    has_alternatives = any(marker in normalized for marker in alternative_markers)
    minimum = 2 if has_alternatives else 1
    totalizing_markers = (
        " outcomes", " branches", " cases", " paths", " all ", " each ", " every ",
        " validat", " classif", " distinguish", " normaliz",
        " النتائج", " الفروع", " الحالات", " المسارات", " كل ", " جميع ",
        " يتحقق", " التحقق", " يصنف", " تصنيف", " يميز", " يطبّع", " تطبيع",
    )
    complete = has_alternatives or any(
        marker in normalized for marker in totalizing_markers
    )
    # Coordinated behavior phrases are one user obligation with several
    # required operations. Treat them as complete control-flow requests so a
    # single convenient branch cannot satisfy the contract.
    if re.search(r"\band\b", normalized, flags=re.IGNORECASE) or re.search(
        r"\sو(?=[\u0600-\u06ffA-Za-z_$`])", normalized
    ):
        complete = True
    return minimum, complete


def _behavior_points(question: str, requested_symbol: str) -> tuple[BehaviorPoint, ...]:
    if not requested_symbol:
        return ()
    body = question
    for explicit in _EXPLICIT_CODE.findall(question):
        replacement = (
            " "
            if explicit == requested_symbol
            or "/" in explicit
            or "\\" in explicit
            or _PATH_SUFFIX.search(explicit)
            else explicit
        )
        body = body.replace(f"`{explicit}`", replacement)
    body = re.sub(
        r"^\s*(?:how|what|when)\s+(?:does|do|is|are|can)\s+",
        "",
        body,
        flags=re.IGNORECASE,
    )
    body = re.sub(r"^\s*كيف\s+", "", body)
    body = re.sub(r"^\s*(?:in|في)\s+", "", body, flags=re.IGNORECASE)
    body = re.sub(r"[?؟]+$", "", body).strip(" ,،؛")
    # Negative consequences are independent proof obligations. Keeping the
    # connector makes the contract distinguish the requested outcome from the
    # preceding operation in both English and Arabic.
    body = re.sub(r"\b(without)\s+", r", \1 ", body, flags=re.IGNORECASE)
    body = re.sub(r"\b(بدون|دون)\s+", r"، \1 ", body)
    pieces = re.split(
        r"\s*(?:,|،|؛|;|\bthen\b|\band\s+(?=(?:how|when|what)\b)|\sثم\s+)\s*",
        body,
        flags=re.IGNORECASE,
    )
    cleaned: list[str] = []
    for piece in pieces:
        value = re.sub(r"^(?:and\s+|how\s+(?:does|do)\s+|و|ثم\s+)", "", piece.strip(), flags=re.IGNORECASE)
        value = re.sub(r"^(?:in|في)\s+", "", value, flags=re.IGNORECASE)
        value = re.sub(r"\s+", " ", value).strip(" ,،؛")
        if len(value) >= 4 and value not in cleaned:
            cleaned.append(value)
    coordinated_verbs = (
        "validate|serialize|normalize|rewrite|invoke|register|classify|select|"
        "resolve|preserve|forward|calculate|create|spawn|construct|apply|adopt|"
        "initialize|subscribe|resync|clean|expose|produce|derive|expand|handle|"
        "return|raise|reject|load|set|require|reuse|recover|react|avoid|distinguish"
    )
    atomized: list[str] = []
    for value in cleaned:
        match = re.fullmatch(
            rf"({coordinated_verbs})\s+and\s+({coordinated_verbs})\s+(.+)",
            value,
            flags=re.IGNORECASE,
        )
        if match:
            shared = match.group(3).strip()
            atomized.extend((f"{match.group(1)} {shared}", f"{match.group(2)} {shared}"))
            continue
        atomized.append(re.sub(r"\s+and\s*$", "", value, flags=re.IGNORECASE))
    enumerated: list[str] = []
    for value in atomized:
        normalized_value = _normalize_text(value)
        if not any(marker in f" {normalized_value} " for marker in (
            " if ", " when ", " between ", " versus ", " either ",
            " اذا ", " عندما ", " بين ", " مقابل ", " اما ", " او ",
        )):
            arabic_parts = [
                part.strip() for part in re.split(
                    r"\s+و(?=[\u0600-\u06ffA-Za-z_$])", value
                ) if part.strip()
            ]
            if len(arabic_parts) > 1:
                enumerated.extend(arabic_parts)
                continue
            english_parts = [
                part.strip() for part in re.split(
                    r"\s+and\s+", value, flags=re.IGNORECASE
                ) if part.strip()
            ]
            if len(english_parts) > 1:
                leading_verb = english_parts[0].split(" ", 1)[0]
                enumerated.append(english_parts[0])
                enumerated.extend(
                    part if re.match(rf"^(?:{coordinated_verbs})\b", part, re.IGNORECASE)
                    else f"{leading_verb} {part}"
                    for part in english_parts[1:]
                )
                continue
        enumerated.append(value)
    cleaned = list(dict.fromkeys(item for item in enumerated if len(item) >= 3))
    if not cleaned and body:
        cleaned = [body]
    points: list[BehaviorPoint] = []
    for position, text in enumerate(cleaned[:12], start=1):
        minimum_proofs, complete_control_flow = _behavior_proof_requirements(text)
        points.append(BehaviorPoint(
            point_id=f"P{position}",
            kind=_behavior_point_kind(text),
            text=text,
            identifiers=_behavior_identifiers(text, requested_symbol),
            minimum_proofs=minimum_proofs,
            complete_control_flow=complete_control_flow,
        ))
    return tuple(points)


def _resolution_target(question: str, mode: QueryMode) -> ResolutionTarget:
    if mode == "code_behavior":
        return "concrete_implementation"
    normalized = _normalize_text(question)
    if any(marker in normalized for marker in (
        "actual implementation", "implementation body", "التنفيذ الفعلي",
        "التنفيذ الحقيقي", "التطبيق الفعلي",
    )) or re.search(
        r"\bconcrete\b.{0,120}\bimplementation\b|"
        r"\bimplementation\b.{0,120}\b(?:overload|declaration|signature)",
        normalized,
        flags=re.IGNORECASE,
    ):
        return "concrete_implementation"
    return "definition"


def _export_intent(question: str) -> ExportIntent:
    normalized = _normalize_text(question)
    if any(marker in normalized for marker in (
        "re-export", "reexport", "re export", "اعادة تصدير", "يعاد تصدير",
        "يعيد تصدير", "تعيد تصدير", "نقطة النهاية", "export endpoint",
    )) or re.search(r"(?:يعيد|تعيد|اعاد).{0,120}تصدير", normalized):
        return "reexport_endpoint"
    if "export" in normalized or "تصدير" in normalized:
        return "export"
    return "none"


def build_query_contract(
    question: str,
    known_paths: set[str],
    *,
    mode: QueryMode,
    retrieval_intent: str,
    compound: bool,
    clause_modes: tuple[QueryMode, ...],
) -> QueryContract:
    raw_paths = tuple(requested_paths(question, known_paths))
    raw_symbols = tuple(_query_requested_symbols(question))
    (
        primary,
        excluded,
        owner_file,
        owner_module,
        owner_package,
        excluded_paths,
    ) = _explicit_contract_parts(question, known_paths)
    if _EXPLICIT_CODE.search(question):
        if primary and (not raw_symbols or raw_symbols[0] != primary):
            raw_symbols = (primary, *[value for value in raw_symbols if value != primary])[:3]
    else:
        dotted_calls = re.findall(
            r"\b([A-Za-z_$][A-Za-z0-9_$]{0,80}"
            r"(?:\.[A-Za-z_$][A-Za-z0-9_$]{0,80})+)\s*\(",
            question,
        )
        if dotted_calls and (not primary or dotted_calls[0].startswith(f"{primary}.")):
            primary = dotted_calls[0]
            raw_symbols = tuple(dict.fromkeys(dotted_calls))[:3]
    export_intent = _export_intent(question)
    if primary and mode != "architecture":
        retrieval_intent = "exact_symbol"
    contract_intent: ContractIntent = (
        "factual" if mode == "factual_lookup" else mode
    )
    return QueryContract(
        mode=mode,
        retrieval_intent=retrieval_intent,
        compound=compound,
        clause_modes=clause_modes,
        requested_paths=(
            raw_paths if mode == "architecture"
            else (owner_file,) if owner_file else ()
        ),
        requested_symbols=(
            raw_symbols if mode == "architecture"
            else (primary,) if primary else ()
        ),
        intent=contract_intent,
        requested_symbol=primary,
        explicit_owner_file=owner_file,
        explicit_owner_module=owner_module,
        explicit_owner_package=owner_package,
        resolution_target=_resolution_target(question, mode),
        export_intent=export_intent,
        behavior_points=(
            _behavior_points(question, primary) if mode == "code_behavior" else ()
        ),
        excluded_symbols=excluded,
        excluded_paths=excluded_paths,
        ambiguity_state="unresolved" if primary else "not_applicable",
    )


def route_query(question: str, known_paths: set[str] | None = None) -> QueryRoute:
    """Classify a question without model input or repository breadth changes."""
    paths = known_paths or set()
    clauses = _question_clauses(question)
    clause_modes = tuple(_clause_mode(clause, known_paths=paths) for clause in clauses)
    normalized = _normalize_text(question)
    identity_lookup = _contains_any(normalized, (
        "what does this repository", "what does the repository",
        "what does this repository implement", "what does the repository implement",
        "what is this repository", "what is this project", "repository purpose",
        "project purpose", "what product", "what tool", "what problem",
        "ما الغرض", "ما هذا المستودع", "ما هو هذا المشروع",
    ))
    structure_requested = is_repository_structure_question(question)
    architecture_requested = structure_requested or _contains_any(normalized, ARCHITECTURE_MARKERS) or _contains_any(
        normalized,
        (
            "pipeline", "durably", "across server restarts", "physical server",
            "persistence component", "repository include", "this repository directly",
            "this repository fine-tune", "training loop if present",
            "هل يخز", "مكون التخزين", "مكون التخزين",
        ),
    )
    behavior_requested = _behavior_intent(question)
    explanatory_behavior = _contains_any(normalized, (
        "what does", "what responsibility", "responsibility", "responsibilities",
        "how does", "how is", "how do", "caller", "callee", "called by",
        "ماذا يفعل", "ماذا تفعل", "ما الذي يفعله", "ما الذي تفعله",
        "مسؤولية", "كيف ينف", "كيف تنف", "كيف يمر", "كيف تمر",
    ))
    location_requested = _contains_any(normalized, (
        "where is", "where's", "which file", "in which file", "defined", "locate",
        "from which file", "which implementation file", "re-export line", "reexport line",
        "definition location", "definition range", "exact range", "located",
        "اين", "وين", "في اي ملف", "من اي ملف", "يعرف", "نطاق التعريف",
        "النطاق الدقيق", "حدد نطاق", "يعاد تصدير", "يعيد تصدير", "اعادة تصدير",
    ))
    export_requested = _export_intent(question) != "none"

    # A trailing compound clause such as "and when does it stop" inherits the
    # code-behavior contract. Architecture wins only when repository/system
    # scale is explicitly requested, never because a clause was unclassified.
    mode: QueryMode
    if location_requested and export_requested:
        mode = "factual_lookup"
    elif architecture_requested and (not identity_lookup or structure_requested):
        mode = "architecture"
    elif export_requested:
        mode = "factual_lookup"
    elif identity_lookup:
        mode = "factual_lookup"
    elif (
        location_requested
        and not explanatory_behavior
        and "code_behavior" not in clause_modes
    ):
        mode = "factual_lookup"
    elif behavior_requested or "code_behavior" in clause_modes:
        mode = "code_behavior"
    elif location_requested:
        mode = "factual_lookup"
    elif all(value == "factual_lookup" for value in clause_modes):
        mode = "factual_lookup"
    else:
        mode = "architecture"
    compound = len(clauses) > 1 or len(set(clause_modes)) > 1
    retrieval_intent = classify_query_intent(question, paths)
    if mode == "architecture" and retrieval_intent == "general_repository_purpose":
        retrieval_intent = "architecture"
    return build_query_contract(
        question,
        paths,
        mode=mode,
        retrieval_intent=retrieval_intent,
        compound=compound,
        clause_modes=clause_modes,
    )


ARCHITECTURE_SOURCE_TYPES = frozenset({
    "architecture_closure_step",
    "cross_cutting_concern",
    "runtime_unit",
    "semantic_component",
    "structural_anchor",
    "verified_capability",
    "verified_interface",
    "verified_relationship",
})


def mode_evidence_chunks(mode: QueryMode, chunks: list[dict]) -> list[dict]:
    """Apply the evidence boundary associated with a query mode."""
    if mode == "factual_lookup":
        return list(chunks)
    if mode == "code_behavior":
        allowed = {"licensed_source_slice", "verified_relationship", "verified_symbol"}
        return [
            item for item in chunks
            if str(item.get("source_type") or "") in allowed
            and item.get("evidence_direct") is True
            and int(item.get("line_start", 0) or 0) > 0
        ]
    return [
        item for item in chunks
        if str(item.get("source_type") or "") in ARCHITECTURE_SOURCE_TYPES
        and item.get("structured_evidence") is True
        and item.get("semantic_state") == "semantically_verified"
        and item.get("evidence_direct") is True
        and (
            item.get("on_demand_verified") is not True
            or (
                item.get("source_type") == "architecture_closure_step"
                and item.get("architecture_closure_verified") is True
                and item.get("architecture_chain_complete") is True
            )
        )
        and int(item.get("line_start", 0) or 0) > 0
    ]


def mode_evidence_sufficient(
    route: QueryRoute,
    question: str,
    chunks: list[dict],
) -> bool:
    evidence = mode_evidence_chunks(route.mode, chunks)
    if route.mode == "factual_lookup":
        return bool(evidence)
    if route.mode == "code_behavior":
        symbols = {value.casefold().replace("::", ".") for value in route.requested_symbols}
        slices = [
            item for item in evidence
            if item.get("source_type") == "licensed_source_slice"
        ]
        if symbols:
            for item in slices:
                aliases = {
                    str(item.get(key) or "").casefold().replace("/", ".").replace("::", ".")
                    for key in ("symbol", "matched_symbol", "qualified_symbol")
                    if item.get(key)
                }
                raw_aliases = item.get("symbols") or []
                if isinstance(raw_aliases, str):
                    raw_aliases = [raw_aliases]
                aliases.update(
                    str(value).casefold().replace("/", ".").replace("::", ".")
                    for value in raw_aliases if value
                )
                if any(
                    alias == symbol
                    or alias.endswith(f".{symbol}")
                    or symbol.endswith(f".{alias}")
                    for alias in aliases for symbol in symbols
                ):
                    return True
            return False
        return bool(slices or any(
            item.get("source_type") == "verified_relationship" for item in evidence
        ))

    lowered = _normalize_text(question)
    relationships = [
        item for item in evidence
        if item.get("source_type") in {
            "verified_relationship", "architecture_closure_step",
        }
        and str(item.get("relationship_type") or "") not in {"imports", "re_exports"}
    ]
    question_tokens = {
        token.casefold()
        for token in re.findall(r"[A-Za-z_$][A-Za-z0-9_$-]{2,}", question)
        if token.casefold() not in {
            "across", "application", "architecture", "component", "does",
            "end-to-end", "entry", "execute", "execution", "flow", "from",
            "how", "into", "next", "public", "relationship", "repository",
            "request", "runtime", "the", "this", "trace", "verified", "what",
        }
    }
    if question_tokens:
        relationships = [
            item for item in relationships
            if question_tokens.intersection({
                token.casefold()
                for token in re.findall(
                    r"[A-Za-z_$][A-Za-z0-9_$-]{2,}",
                    " ".join(str(item.get(key) or "") for key in (
                        "file_path", "text", "symbol", "relationship_target",
                        "relationship_target_path",
                    )),
                )
            })
        ]
    if _contains_any(lowered, (
        "trace ", "end-to-end", "end to end", "execution flow",
        "request flow", "data flow", "from a verified public",
        "from the verified public", "تتبع", "تتبّع", "تدفق التنفيذ",
    )):
        # A trace naming three or more files/components needs two directly
        # verified transitions. A shorter interaction needs one.
        expected_edges = 2 if len(route.requested_paths) >= 3 else 1
        return len(relationships) >= expected_edges
    if _contains_any(lowered, (
        "component interactions", "across components", "before executing agent steps",
        "قبل تنفيذ خطوات الوكيل",
    )):
        return bool(relationships)
    return bool(evidence)

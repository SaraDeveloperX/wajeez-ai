"""Deterministic retrieval, source, and answer grounding gates."""

from __future__ import annotations

import re
from collections.abc import Iterable

from app.analyzers.evidence import (
    explicit_path_mentions,
    invalid_path_mentions,
    normalize_repo_path,
    valid_paths,
)
from app.analyzers.evidence_aware_retrieval import professional_evidence_paths

IDENTIFIER = re.compile(r"`([^`]{1,180})`|\b([A-Za-z_$][A-Za-z0-9_$]{3,80})\b")
QUESTION_STOPWORDS = {
    "about", "answer", "component", "configuration", "does", "exact", "explain",
    "file", "from", "function", "implemented", "project", "repository", "route",
    "this", "what", "where", "which", "with",
}

QUERY_INTENTS = {
    'exact_file', 'exact_symbol', 'entry_point', 'routing', 'authentication',
    'data_layer', 'configuration', 'technology_usage', 'architecture',
    'execution_data_flow', 'cross_file_relationship', 'setup_documentation',
    'feature_existence', 'unsupported_hypothetical_feature',
    'general_repository_purpose',
}


ARABIC_INTENT_TERMS: dict[str, tuple[str, ...]] = {
    'entry_point': ('وين يبدأ', 'أين يبدأ', 'بداية تشغيل', 'تشغيل المشروع'),
    'routing': ('المسارات', 'التوجيه', 'المسار', 'الراوتر'),
    'authentication': ('تسجيل الدخول', 'المصادقة', 'التحقق من المستخدم'),
    'data_layer': ('قاعدة البيانات', 'تخزين البيانات', 'طبقة البيانات', 'تنتقل البيانات'),
    'configuration': ('إعدادات البيئة', 'تحميل الإعدادات', 'الإعدادات', 'التهيئة'),
    'technology_usage': ('التقنية', 'التكنولوجيا', 'يستخدم إطار', 'يستخدم مكتبة'),
    'architecture': ('المعمارية', 'بنية المشروع', 'هيكل المشروع'),
    'execution_data_flow': ('تدفق البيانات', 'مسار التنفيذ', 'كيف تنتقل'),
    'setup_documentation': ('طريقة التشغيل', 'طريقة الإعداد', 'التثبيت'),
    'general_repository_purpose': ('وش وظيفة المشروع', 'ما وظيفة المشروع', 'ماذا يفعل المشروع'),
}

# ASCII-safe literals prevent shell/editor encoding drift while expanding the
# lightweight Arabic intent vocabulary. They frame retrieval intent only and
# never replace exact paths or identifiers from the original question.
ARABIC_SEMANTIC_ALIASES: dict[str, tuple[str, ...]] = {
    'entry_point': (
        '\u064a\u0628\u062f\u0623', '\u0628\u062f\u0627\u064a\u0629 \u0627\u0644\u062a\u0634\u063a\u064a\u0644',
        '\u0646\u0642\u0637\u0629 \u0627\u0644\u0628\u062f\u0627\u064a\u0629',
        '\u0646\u0642\u0637\u0629 \u0627\u0644\u062f\u062e\u0648\u0644',
    ),
    'routing': (
        '\u0627\u0644\u0631\u0627\u0648\u062a', '\u0627\u0644\u0645\u0633\u0627\u0631\u0627\u062a',
        '\u0627\u0644\u062a\u0648\u062c\u064a\u0647',
    ),
    'authentication': (
        '\u062a\u0633\u062c\u064a\u0644 \u0627\u0644\u062f\u062e\u0648\u0644', '\u0627\u0644\u0645\u0635\u0627\u062f\u0642\u0629',
    ),
    'data_layer': (
        '\u0642\u0627\u0639\u062f\u0629 \u0627\u0644\u0628\u064a\u0627\u0646\u0627\u062a', '\u0627\u0644\u062a\u062e\u0632\u064a\u0646',
        '\u064a\u062d\u0641\u0638 \u0627\u0644\u0628\u064a\u0627\u0646\u0627\u062a',
    ),
    'configuration': (
        '\u0627\u0644\u0625\u0639\u062f\u0627\u062f\u0627\u062a', '\u0625\u0639\u062f\u0627\u062f\u0627\u062a \u0627\u0644\u0628\u064a\u0626\u0629',
    ),
    'technology_usage': (
        '\u0627\u0644\u062a\u0642\u0646\u064a\u0629', '\u0627\u0644\u0645\u0643\u062a\u0628\u0629', '\u0627\u0644\u0641\u0631\u064a\u0645\u0648\u0631\u0643',
        '\u0648\u064a\u0646 \u064a\u0633\u062a\u062e\u062f\u0645', '\u0643\u064a\u0641 \u064a\u0633\u062a\u062e\u062f\u0645',
    ),
    'execution_data_flow': (
        '\u0643\u064a\u0641 \u064a\u0634\u062a\u063a\u0644', '\u064a\u062c\u064a\u0628 \u0627\u0644\u0628\u064a\u0627\u0646\u0627\u062a',
        '\u062a\u062f\u0641\u0642 \u0627\u0644\u0628\u064a\u0627\u0646\u0627\u062a',
    ),
    'cross_file_relationship': (
        '\u064a\u0631\u0628\u0637', '\u0645\u0631\u062a\u0628\u0637', '\u064a\u0633\u062a\u062f\u0639\u064a',
    ),
    'general_repository_purpose': ('\u0648\u0634 \u0648\u0638\u064a\u0641\u0629',),
}


INTENT_TERMS: dict[str, tuple[str, ...]] = {
    'entry_point': (
        'entry point', 'execution begin', 'does execution begin',
        'execution start', 'starts execution', 'bootstrap',
    ),
    'routing': ('routing', 'router', 'route registration', 'routes', 'endpoint', 'command dispatch'),
    'authentication': ('authentication', 'authenticate', 'login', 'sign in', 'current user'),
    'data_layer': ('data layer', 'database', 'persistence', 'persist', 'stored', 'storage', 'model', 'schema', 'orm'),
    'configuration': ('configuration', 'config', 'environment', 'settings', 'runtime configuration'),
    'technology_usage': ('technology', 'framework', 'library', 'dependency', 'actively used', 'uses '),
    'architecture': ('architecture', 'main components', 'application composition', 'layers'),
    'execution_data_flow': (
        'data flow', 'execution flow', 'request flow', 'flows from', 'flow from',
        'public api flow', 'api flow', 'flow into', 'runtime flow',
        'execution path', 'execution work', 'move from', 'moves from',
        'reach the', 'reaches the', 'into the next internal component',
    ),
    'cross_file_relationship': ('across files', 'connected', 'connect', 'calls that', 'imports that', 'delegates'),
    'setup_documentation': (
        'setup', 'install', 'getting started', 'readme', 'documentation',
        'run locally', 'where should i start', 'read first', 'onboarding',
    ),
    'feature_existence': ('does this', 'is there', 'where is', 'support', 'implement', 'feature', 'exist'),
    'general_repository_purpose': (
        'what does this repository', 'repository purpose', 'project purpose',
        'what is this project', 'what is this repository', 'product runtime',
        'runtime surface', 'what kind of project',
    ),
}

COMPLEX_INTENTS = {
    'routing', 'authentication', 'data_layer', 'architecture',
    'execution_data_flow', 'cross_file_relationship',
}


def _cli_entry_path(path: str) -> bool:
    basename = path.lower().rsplit('/', 1)[-1]
    stem = basename.split('.', 1)[0]
    return stem in {'main', 'cli', 'manage', 'command', 'commands'}

INTENT_FOCUSES: dict[str, tuple[str, ...]] = {
    'routing': (
        'route router registration controller handler endpoint bootstrap',
        'application bootstrap register routes middleware service',
    ),
    'authentication': (
        'authentication route middleware provider service session token current user',
        'user lookup model repository database authentication flow',
    ),
    'data_layer': (
        'model schema repository database client ORM migration persistence adapter',
        'service query save create update persistence consumer',
    ),
    'configuration': (
        'runtime configuration environment loader settings config consumer dotenv',
    ),
    'technology_usage': (
        'implementation import usage framework integration configuration dependency',
    ),
    'architecture': (
        'entry point bootstrap application composition router controller',
        'core service data layer model UI application composition',
    ),
    'execution_data_flow': (
        'request handler controller service execution flow',
        'service repository model database data flow',
    ),
    'cross_file_relationship': (
        'import importer caller callee delegate service relationship',
        'README documentation implementation entry point comparison',
    ),
    'entry_point': ('entry point bootstrap main application startup',),
    'setup_documentation': ('README setup install run configuration',),
    'feature_existence': ('implementation import configuration runtime usage',),
    'unsupported_hypothetical_feature': ('implementation feature route class symbol',),
    'general_repository_purpose': ('README entry point repository purpose core implementation',),
}


def analysis_known_paths(ctx: dict) -> set[str]:
    values: list[object] = []
    file_tree = ctx.get("file_tree") or {}
    if isinstance(file_tree, dict):
        values.extend(file_tree.get("important_files") or [])
    values.extend(ctx.get("important_files") or [])
    for item in ctx.get("important_file_details") or []:
        if isinstance(item, dict):
            values.append(item.get("path"))
    for key in ("important_files_content", "selected_source_previews", "selected_file_previews"):
        for item in ctx.get(key) or []:
            if isinstance(item, dict):
                values.append(item.get("path"))
    appendix = ctx.get("appendix") or {}
    if isinstance(appendix, dict):
        values.extend(appendix.get("important_files") or [])
        for item in appendix.get("readable_file_previews") or []:
            if isinstance(item, dict):
                values.append(item.get("path"))
    for item in ctx.get("start_here") or []:
        if isinstance(item, dict):
            values.append(item.get("path"))
    for item in ctx.get("symbols") or []:
        if isinstance(item, dict):
            values.append(item.get("path"))
    execution_flow = ctx.get("execution_flow") or {}
    if isinstance(execution_flow, dict):
        for node in execution_flow.get("nodes") or []:
            if isinstance(node, dict):
                values.append(node.get("path"))
        for edge in execution_flow.get("edges") or []:
            if isinstance(edge, dict):
                values.extend((edge.get("source"), edge.get("target")))
        for chain in execution_flow.get("chains") or []:
            if isinstance(chain, dict):
                values.extend(chain.get("files") or [])
    # Phase 10A accepts both the full public response and the compact frontend
    # packet. Route strings and named external targets are not repository paths.
    values.extend(professional_evidence_paths(ctx))
    selection = ctx.get("surface_selection") or {}
    if isinstance(selection, dict):
        selected_id = str(selection.get("selected_surface_id") or "")
        for candidate in selection.get("candidate_surfaces") or []:
            if not isinstance(candidate, dict):
                continue
            if selected_id and str(candidate.get("surface_id") or "") != selected_id:
                continue
            for anchor in candidate.get("verified_anchors") or []:
                if isinstance(anchor, dict):
                    values.append(anchor.get("path"))
    return {path for value in values if (path := normalize_repo_path(value))}


def requested_paths(question: str, known_paths: set[str]) -> list[str]:
    lowered = question.lower()
    matches = [path for path in known_paths if path.lower() in lowered]
    negative_markers = (
        "excluding", "exclude", "do not select", "don't select", "not the",
        "rather than", "instead of", "away from", "بعيداً عن", "بعيدا عن",
        "لا تختار", "ليس في", "بدلاً من", "بدلا من",
    )

    def explicitly_excluded(path: str) -> bool:
        positions = [
            match.start()
            for match in re.finditer(re.escape(path.lower()), lowered)
        ]
        return bool(positions) and all(
            any(
                marker in lowered[max(0, position - 96):position]
                for marker in negative_markers
            )
            for position in positions
        )

    requested = [path for path in matches if not explicitly_excluded(path)]
    return sorted(requested, key=lambda path: (-len(path), path.lower()))[:3]


def requested_symbols(question: str) -> list[str]:
    identifier = (
        r"[A-Za-z_$][A-Za-z0-9_$]{1,80}"
        r"(?:\.[A-Za-z_$][A-Za-z0-9_$]{1,80})*"
    )
    backticked = re.findall(
        rf"`({identifier})`",
        question,
    )
    candidates = list(backticked)
    if backticked:
        return list(dict.fromkeys(backticked))[:3]
    candidates.extend(
        re.findall(
            rf"(?:symbol|function|class|component|module)\s+`?({identifier})`?",
            question,
            flags=re.IGNORECASE,
        )
    )
    candidates.extend(
        re.findall(
            r"(?:الرمز|الدالة|الصنف|المكون)\s+`?"
            rf"({identifier})`?",
            question,
        )
    )
    # Capitalized prose such as "Where" or framework names such as "Click"
    # are not symbols when the question already supplies an exact backticked
    # identifier. This keeps exact lookup deterministic and unambiguous.
    if not backticked and not candidates:
        candidates.extend(re.findall(r"\b[A-Z][A-Za-z0-9_$]{3,80}\b", question))
    output: list[str] = []
    for token in candidates:
        if token.lower() not in QUESTION_STOPWORDS and token not in output:
            output.append(token)
    return output[:3]


def _explicit_lookup_question(question: str) -> bool:
    lowered = question.casefold()
    return any(marker in lowered for marker in (
        "where is", "where's", "which file", "defined", "definition",
        "implemented", "implementation location", "located", "from which file",
        "re-export", "reexport",
        "\u0623\u064a\u0646", "\u0648\u064a\u0646", "\u0641\u064a \u0623\u064a \u0645\u0644\u0641",
    ))


def _relationship_question(question: str) -> bool:
    lowered = question.casefold()
    return any(marker in lowered for marker in (
        "how do", "relationship", "relate", "between", "connected",
        "connect", "calls", "imports", "delegates", "routes to",
        "\u064a\u0631\u0628\u0637", "\u0645\u0631\u062a\u0628\u0637", "\u064a\u0633\u062a\u062f\u0639\u064a",
    ))


def _explicit_symbol_syntax(question: str) -> bool:
    return bool(
        re.search(
            r"`[A-Za-z_$][A-Za-z0-9_$]{1,80}"
            r"(?:\.[A-Za-z_$][A-Za-z0-9_$]{1,80})*`",
            question,
        )
        or re.search(
            r"(?:symbol|function|class|component|module)\s+`?"
            r"[A-Za-z_$][A-Za-z0-9_$]{1,80}"
            r"(?:\.[A-Za-z_$][A-Za-z0-9_$]{1,80})*`?",
            question,
            flags=re.IGNORECASE,
        )
    )


def classify_query_intent(
    question: str,
    known_paths: set[str] | None = None,
) -> str:
    known_paths = known_paths or set()
    lowered = question.casefold()
    if 'readme' in lowered and any(
        term in lowered for term in ('conflict', 'stronger', 'implementation')
    ):
        return 'cross_file_relationship'
    if any(term in lowered for term in ('biometric', 'retina', 'quantum', 'nonexistent', 'invented')):
        return 'unsupported_hypothetical_feature'
    general_intent = _classify_general_intent(question, lowered)
    if any(term in lowered for term in (
        "what is this project", "what is this repository",
        "project purpose", "repository purpose",
        "what tool does this repository", "what product does this repository",
        "what problem does", "what does this repository",
    )):
        # Repository-identity questions may also ask who uses a public API.
        # The incidental verb "uses" must not turn them into dependency/stack
        # questions and displace canonical identity evidence.
        general_intent = "general_repository_purpose"
    paths = requested_paths(question, known_paths)
    symbols = requested_symbols(question)
    if len(paths) >= 2 and _relationship_question(question):
        return 'cross_file_relationship'
    if symbols and any(term in lowered for term in ('re-export', 'reexport', 'exported')):
        return 'exact_symbol'
    if (
        symbols
        and _explicit_lookup_question(question)
        and not _relationship_question(question)
        and general_intent != 'technology_usage'
    ):
        return 'exact_symbol'
    if paths and _explicit_lookup_question(question) and not _relationship_question(question):
        return 'exact_file'
    if paths and general_intent not in COMPLEX_INTENTS:
        return 'exact_file'
    if symbols and _explicit_symbol_syntax(question) and not _relationship_question(question):
        return 'exact_symbol'
    return general_intent


def exact_verified_lookup_chunks(
    question: str,
    chunks: list[dict],
    known_paths: set[str],
) -> list[dict]:
    """Return exact, already-verified records before semantic reranking.

    The lookup never manufactures a match from prose.  A symbol must equal a
    verified symbol/entity field, and a file must be an exact known path.
    """
    paths = set(requested_paths(question, known_paths))
    symbols = {
        value.casefold().replace("::", ".")
        for value in requested_symbols(question)
    }
    matches: list[dict] = []
    for raw in chunks:
        if not isinstance(raw, dict) or not raw.get("structured_evidence"):
            continue
        path = normalize_repo_path(raw.get("file_path"))
        if path not in known_paths:
            continue
        chunk = dict(raw)
        matched = False
        if path in paths:
            chunk["exact_path_match"] = True
            matched = True
        declared = chunk.get("symbols") or []
        if isinstance(declared, str):
            declared = [declared]
        name_map = {
            str(value).casefold().replace("::", "."): str(value)
            for value in (
                chunk.get("matched_symbol"),
                chunk.get("symbol"),
                chunk.get("entity_name"),
                *declared,
            )
            if value
        }
        exact_names = {
            name for name in name_map
            if any(
                name == symbol
                or name.endswith(f".{symbol}")
                or symbol.endswith(f".{name}")
                for symbol in symbols
            )
        }
        if exact_names:
            chunk["exact_symbol_match"] = True
            chunk["matched_symbol"] = name_map[sorted(exact_names)[0]]
            matched = True
        if matched:
            matches.append(chunk)
    return sorted(
        matches,
        key=lambda item: (
            0 if item.get("exact_path_match") else 1,
            0 if item.get("exact_symbol_match") else 1,
            normalize_repo_path(item.get("file_path")),
            int(item.get("chunk_index", 0) or 0),
        ),
    )


def _classify_general_intent(question: str, lowered: str) -> str:
    ordered = (
        'authentication', 'configuration', 'routing', 'data_layer',
        'execution_data_flow', 'architecture', 'technology_usage',
        'entry_point', 'cross_file_relationship', 'setup_documentation',
        'general_repository_purpose',
    )
    for intent in ordered:
        if any(term in lowered for term in INTENT_TERMS.get(intent, ())):
            return intent
        if any(term in question for term in ARABIC_INTENT_TERMS.get(intent, ())):
            return intent
        if any(term in question for term in ARABIC_SEMANTIC_ALIASES.get(intent, ())):
            return intent
    return 'feature_existence' if any(
        term in lowered for term in INTENT_TERMS['feature_existence']
    ) else 'general_repository_purpose'


MAX_RETRIEVAL_QUERIES = 3
MAX_STRUCTURAL_PATHS = 2
COMPLEX_QUESTION_TERMS = (
    "architecture", "data flow", "execution flow", "connected", "connect",
    "routing", "authentication", "request flow", "how does", "across files",
)


def _focused_queries(intent: str, identifiers: str) -> list[str]:
    if intent not in COMPLEX_INTENTS | {'configuration', 'technology_usage'}:
        return []
    return [
        f'{focus} {identifiers}'.strip()
        for focus in INTENT_FOCUSES.get(intent, ())
    ][:MAX_RETRIEVAL_QUERIES]


def build_retrieval_plan(
    question: str,
    known_paths: set[str],
    base_query: str,
) -> dict:
    """Create a deterministic, bounded plan; exact questions stay minimal."""
    paths = requested_paths(question, known_paths)
    symbols = requested_symbols(question)
    intent = classify_query_intent(question, known_paths)
    complex_question = intent in COMPLEX_INTENTS
    semantic_queries: list[str] = []
    if intent not in {'exact_file', 'exact_symbol'}:
        semantic_queries.append(base_query)
    identifiers = ' '.join(paths[:2] + symbols[:3])
    for focused in _focused_queries(intent, identifiers):
        if focused not in semantic_queries:
            semantic_queries.append(focused)
        if len(semantic_queries) >= MAX_RETRIEVAL_QUERIES:
            break
    return {
        "paths": paths[:3],
        "symbols": symbols[:3],
        "semantic_queries": semantic_queries[:MAX_RETRIEVAL_QUERIES],
        "complex": complex_question,
        "intent": intent,
    }


def structural_path_hints(
    question: str,
    known_paths: set[str],
    context: dict | None = None,
) -> list[str]:
    """Return bounded convention hints only when matching paths actually exist."""
    lowered = question.casefold()
    intent = classify_query_intent(question, known_paths)
    context = context or {}
    preferred: list[object] = []
    if intent == 'general_repository_purpose':
        preferred.extend(path for path in known_paths if path.lower().startswith("readme"))
    if "conflict" in lowered and "readme" in lowered:
        preferred.extend(path for path in known_paths if path.lower().startswith("readme"))
        structure = context.get("structure") or {}
        if isinstance(structure, dict):
            preferred.extend(structure.get("entry_points") or [])
    if intent == 'entry_point':
        structure = context.get("structure") or {}
        if isinstance(structure, dict):
            preferred.extend(structure.get("entry_points") or [])
    if any(term in lowered for term in ("read first", "start here", "new contributor")):
        for item in context.get("start_here") or []:
            preferred.append(item.get("path") if isinstance(item, dict) else item)
    if any(term in lowered for term in ("important file", "files matter")):
        preferred.extend(context.get("important_files") or [])
    if intent == 'routing':
        preferred.extend(
            path for path in sorted(known_paths)
            if (
                any(term in path.lower() for term in (
                    'route', 'router', 'controller', 'urls.py',
                ))
                or (
                    path.lower().startswith('app/')
                    and path.lower().endswith('/page.tsx')
                )
            )
        )
        flow = context.get("execution_flow") or {}
        if isinstance(flow, dict):
            preferred.extend(
                node.get("path") for node in flow.get("nodes") or []
                if isinstance(node, dict) and node.get("role") == "router"
            )
        if "command dispatch" in lowered:
            structure = context.get("structure") or {}
            if isinstance(structure, dict):
                preferred.extend(
                    path for path in structure.get('entry_points') or []
                    if _cli_entry_path(path)
                )
    if intent in {'architecture', 'execution_data_flow', 'cross_file_relationship'}:
        structure = context.get('structure') or {}
        if isinstance(structure, dict):
            preferred.extend(structure.get('entry_points') or [])
        flow = context.get("execution_flow") or {}
        if isinstance(flow, dict):
            for chain in flow.get("chains") or []:
                if isinstance(chain, dict):
                    preferred.extend(chain.get("files") or [])
                    if len(preferred) >= MAX_STRUCTURAL_PATHS:
                        break
    if intent == 'technology_usage':
        tech_stack = context.get('tech_stack') or {}
        evidence = tech_stack.get('evidence') or [] if isinstance(tech_stack, dict) else []
        evidence_order = {
            'confirmed_implementation': 0,
            'confirmed_manifest_config': 1,
            'dependency_only': 2,
            'unconfirmed': 3,
        }
        for item in sorted(
            (entry for entry in evidence if isinstance(entry, dict)),
            key=lambda entry: evidence_order.get(str(entry.get('evidence_state')), 4),
        ):
            preferred.extend(item.get('evidence_files') or [])
    preferred_paths = valid_paths(preferred, known_paths)
    if preferred_paths:
        return preferred_paths[:MAX_STRUCTURAL_PATHS]
    terms: tuple[str, ...] = ()
    if intent == 'configuration':
        terms = ("config", "settings", "runtime", "env")
    elif intent == 'routing':
        terms = ("route", "router", "controller", "urls.py")
    elif intent == 'authentication':
        terms = ("auth", "login", "token", "session")
    elif intent == 'data_layer':
        terms = ("database", "model", "schema", "repository", "migration", "db")
    if not terms:
        return []
    matches = [
        path for path in known_paths
        if any(term in path.lower() for term in terms)
    ]
    return sorted(matches, key=lambda path: (path.count("/"), len(path), path))[:MAX_STRUCTURAL_PATHS]


def structural_expansion_paths(
    initial_chunks: list[dict],
    known_paths: set[str],
    context: dict | None = None,
    *,
    intent: str = '',
) -> list[str]:
    """Expand one hop through verified internal relationships only."""
    context = context or {}
    seeds = {
        normalize_repo_path(chunk.get('file_path'))
        for chunk in initial_chunks[:5]
        if normalize_repo_path(chunk.get('file_path')) in known_paths
    }
    if not seeds:
        return []

    candidates: list[str] = []
    flow = context.get('execution_flow') or {}
    if isinstance(flow, dict):
        for edge in flow.get('edges') or []:
            if not isinstance(edge, dict):
                continue
            source = normalize_repo_path(edge.get('source'))
            target = normalize_repo_path(edge.get('target'))
            if source in seeds and target in known_paths:
                candidates.append(target)
            if target in seeds and source in known_paths:
                candidates.append(source)
        if intent in COMPLEX_INTENTS:
            for chain in flow.get('chains') or []:
                if not isinstance(chain, dict):
                    continue
                files = valid_paths(chain.get('files') or [], known_paths)
                if seeds.intersection(files):
                    candidates.extend(files)

    imports = context.get('import_relationships') or []
    if isinstance(imports, list):
        for edge in imports[:60]:
            if not isinstance(edge, dict) or edge.get('resolved') is False:
                continue
            source = normalize_repo_path(edge.get('source'))
            target = normalize_repo_path(edge.get('target'))
            if source in seeds and target in known_paths:
                candidates.append(target)
            if target in seeds and source in known_paths:
                candidates.append(source)
    return [
        path for path in valid_paths(candidates, known_paths) if path not in seeds
    ][:MAX_STRUCTURAL_PATHS]


def merge_chunks(*groups: Iterable[dict]) -> list[dict]:
    best: dict[tuple[str, int, str], dict] = {}
    for group in groups:
        for raw in group:
            if not isinstance(raw, dict):
                continue
            path = normalize_repo_path(raw.get("file_path"))
            try:
                index = int(raw.get("chunk_index", 0))
            except (TypeError, ValueError):
                index = 0
            digest = str(raw.get("content_sha256") or "")
            key = (path, index, digest)
            existing = best.get(key)
            if existing is None:
                best[key] = dict(raw)
                continue
            raw_score = float(raw.get("score", 0) or 0)
            existing_score = float(existing.get("score", 0) or 0)
            merged = dict(raw if raw_score > existing_score else existing)
            for flag in (
                'structural_match', 'structural_priority',
                'exact_path_match', 'exact_symbol_match',
            ):
                if raw.get(flag) or existing.get(flag):
                    merged[flag] = True
            if raw.get('matched_symbol') or existing.get('matched_symbol'):
                merged['matched_symbol'] = (
                    raw.get('matched_symbol') or existing.get('matched_symbol')
                )
            best[key] = merged
    return list(best.values())


def intent_evidence_strength(intent: str, chunks: list[dict]) -> str:
    """Classify whether selected chunks cover the requested repository intent."""
    if not chunks:
        return 'insufficient'
    records = [
        (
            normalize_repo_path(chunk.get('file_path')).lower(),
            str(chunk.get('text') or '').lower(),
            str(chunk.get('source_type') or 'implementation'),
        )
        for chunk in chunks
    ]
    structured = [chunk for chunk in chunks if chunk.get("structured_evidence")]
    verified_relationships = [
        chunk for chunk in structured
        if chunk.get("source_type") == "verified_relationship"
        and chunk.get("semantic_state") == "semantically_verified"
        and chunk.get("evidence_direct") is True
    ]
    if intent in {"architecture", "execution_data_flow", "cross_file_relationship"}:
        if verified_relationships:
            return "strong"
        if any(chunk.get("source_type") in {
            "runtime_unit", "semantic_component", "verified_interface",
            "structural_anchor",
        } for chunk in structured):
            return "partial"
    if intent == "exact_file":
        return "strong" if any(
            chunk.get("exact_path_match") for chunk in chunks
        ) else "partial"
    if intent == "exact_symbol":
        return "strong" if any(
            chunk.get("exact_symbol_match") for chunk in chunks
        ) else "partial"
    if intent in {"entry_point", "general_repository_purpose"}:
        if structured:
            return "strong"
    structured_types = {str(chunk.get("source_type") or "") for chunk in structured}
    if intent == "routing" and structured_types.intersection({
        "verified_interface", "verified_relationship", "semantic_component",
    }):
        return "strong"
    if intent in {"authentication", "data_layer", "configuration"} and structured_types.intersection({
        "cross_cutting_concern", "verified_relationship", "analysis_limitation",
    }):
        return "strong"
    if intent == "technology_usage" and structured_types.intersection({
        "technology_role", "verified_relationship",
    }):
        return "strong"
    if intent in {'exact_file', 'exact_symbol', 'entry_point', 'general_repository_purpose'}:
        return 'strong'
    if intent == 'configuration':
        runtime = [
            path for path, text, _ in records
            if 'tsconfig' not in path and (
                any(term in path for term in ('config.', 'settings', 'runtime', '.env', '/env.'))
                or any(term in text for term in (
                    'process.env', 'os.getenv', 'getenv(', 'load_dotenv',
                    'dotenv', 'settings.', 'config.', 'trust_env',
                    'environment_settings', 'get_environ_proxies',
                ))
            )
        ]
        return 'strong' if runtime else 'insufficient'
    if intent == 'technology_usage':
        implementation = [
            path for path, text, kind in records
            if kind == 'implementation' and any(
                term in text for term in ('import ', 'from ', 'require(', 'use ')
            )
        ]
        if implementation:
            return 'strong'
        return 'partial' if any(kind in {'configuration', 'manifest'} for _, _, kind in records) else 'insufficient'
    if intent == 'data_layer':
        definitions = {
            path for path, text, _ in records
            if any(term in f'/{path}' for term in (
                '/repository', '/database', '/migration', '/db/',
            )) or any(term in text for term in (
                'sqlalchemy', 'sqlmodel', 'prisma', 'declarative_base', 'models.model',
            ))
        }
        consumers = {
            path for path, text, _ in records
            if path not in definitions and any(term in text for term in (
                'select ', 'insert ', 'update ', 'delete ', 'session.',
                'repository', 'database', '.save(',
            ))
        }
        if definitions and consumers:
            return 'strong'
        return 'partial' if definitions or consumers else 'insufficient'
    if intent in {'routing', 'authentication'}:
        terms = (
            ('/routes', '/router', 'controller', 'urls.py', 'include_router',
             'urlpatterns', 'app.use(', '@controller', '@get(', '@post(',
             'createbrowserrouter', '@click.', 'click.group', 'argparse',
             'commander', 'yargs')
            if intent == 'routing'
            else ('auth', 'login', 'session', 'security', 'token', 'credential')
        )
        relevant = {
            path for path, text, _ in records
            if any(term in f'{path}\n{text}' for term in terms)
            or (path.startswith('app/') and path.endswith('/page.tsx'))
        }
        if len(relevant) >= 2:
            return 'strong'
        return 'partial' if relevant else 'insufficient'
    if intent in COMPLEX_INTENTS:
        paths = {path for path, _, _ in records if path}
        return 'strong' if len(paths) >= 2 else 'partial'
    return 'partial'


def intent_relevant_chunks(intent: str, chunks: list[dict]) -> list[dict]:
    """Remove generic semantic matches for evidence-sensitive intents."""
    relevant: list[dict] = []
    for chunk in chunks:
        path = normalize_repo_path(chunk.get('file_path')).lower()
        text = str(chunk.get('text') or '').lower()
        kind = str(chunk.get('source_type') or 'implementation')
        haystack = f'{path}\n{text}'
        keep = True
        structured_type = kind if chunk.get("structured_evidence") else ""
        if intent == 'configuration':
            keep = structured_type in {
                "cross_cutting_concern", "technology_role",
                "verified_relationship", "analysis_limitation",
            } and any(term in haystack for term in (
                "configuration", "config", "environment", "reads_env",
                "loads_config_from",
            )) or ('tsconfig' not in path and (
                any(term in path for term in (
                    'config.', 'settings', 'runtime', '.env', '/env.',
                ))
                or any(term in text for term in (
                    'process.env', 'os.getenv', 'getenv(', 'load_dotenv',
                    'dotenv', 'settings.', 'config.', 'trust_env',
                    'environment_settings',
                ))
            ))
        elif intent == 'technology_usage':
            keep = structured_type in {
                "technology_role", "verified_relationship",
                "semantic_component", "runtime_unit",
            } or kind in {'configuration', 'manifest'} or (
                kind == 'implementation' and any(
                    term in text for term in ('import ', 'from ', 'require(', 'use ')
                )
            )
        elif intent == 'data_layer':
            path_evidence = any(term in f'/{path}' for term in (
                '/repository', '/database', '/migration', '/db/',
            ))
            content_evidence = any(term in text for term in (
                'sqlalchemy', 'sqlmodel', 'prisma', 'declarative_base',
                'models.model', 'select ', 'insert ', 'session.execute',
                'db.query', '.save(',
            ))
            keep = structured_type in {
                "cross_cutting_concern", "verified_relationship",
                "semantic_component", "analysis_limitation",
            } and any(term in haystack for term in (
                "data", "database", "persistence", "queries", "reads_from",
                "writes_to",
            )) or kind not in {'documentation', 'manifest'} and (
                path_evidence or content_evidence
            )
        elif intent == 'routing':
            path_evidence = any(term in path for term in (
                '/routes', '/router', 'controller', 'urls.py',
            ))
            content_evidence = any(term in text for term in (
                'include_router', 'urlpatterns', 'app.use(', 'router.',
                '@controller', '@get(', '@post(', 'createbrowserrouter',
                '@click.', 'click.group', 'argparse', 'commander', 'yargs',
            ))
            keep = structured_type in {
                "verified_interface", "verified_relationship",
                "semantic_component", "principal_flow",
            } and any(term in haystack for term in (
                "route", "router", "endpoint", "handler", "routes_to",
            )) or path_evidence or content_evidence or (
                path.startswith('app/') and path.endswith('/page.tsx')
            )
        elif intent == 'authentication':
            keep = structured_type in {
                "cross_cutting_concern", "verified_relationship",
                "semantic_component", "verified_interface", "analysis_limitation",
            } and any(term in haystack for term in (
                "auth", "login", "session", "credential", "authoriz",
            )) or any(term in haystack for term in (
                'auth', 'login', 'session', 'security', 'token', 'credential',
            ))
        if keep:
            relevant.append(chunk)
    return relevant


def rerank_chunks(
    question: str,
    chunks: list[dict],
    known_paths: set[str],
    *,
    intent: str | None = None,
) -> list[dict]:
    q_lower = question.lower()
    intent = intent or classify_query_intent(question, known_paths)
    exact_paths = requested_paths(question, known_paths)
    symbols = requested_symbols(question)
    readme_question = any(term in q_lower for term in ("readme", "overview", "what does", "purpose"))
    config_question = intent == 'configuration'
    test_question = any(term in q_lower for term in ("test", "spec", "verify"))
    query_tokens = {
        token.lower()
        for token in re.findall(r"[A-Za-z_][A-Za-z0-9_-]{2,}", question)
        if token.lower() not in QUESTION_STOPWORDS
    }
    ranked: list[dict] = []
    for raw in chunks:
        if not isinstance(raw, dict):
            continue
        chunk = dict(raw)
        path = normalize_repo_path(chunk.get("file_path"))
        if not path or (known_paths and path not in known_paths):
            continue
        text = str(chunk.get("text") or "")
        original = float(chunk.get("score", 0) or 0)
        boost = 0.0
        if path in exact_paths:
            boost += 0.75
            chunk["exact_path_match"] = True
        if chunk.get("structural_match"):
            boost += 0.45
        if chunk.get('structural_priority'):
            boost += 0.20
        declared_symbols = chunk.get('symbols') or []
        if isinstance(declared_symbols, str):
            declared_symbols = [declared_symbols]
        declared_symbols = [
            str(chunk.get('matched_symbol') or ''),
            str(chunk.get('symbol') or ''),
            *(str(value) for value in declared_symbols),
        ]
        declared_symbol_keys = {
            value.casefold() for value in declared_symbols if value
        }
        if any(symbol.casefold() in declared_symbol_keys for symbol in symbols):
            boost += 0.65
            chunk["exact_symbol_match"] = True
        elif any(symbol.lower() in text[:1200].lower() for symbol in symbols):
            boost += 0.08
        overlap = sum(1 for token in query_tokens if token in f"{path}\n{text}".lower())
        boost += min(overlap * 0.035, 0.14)
        kind = str(chunk.get("source_type") or "implementation")
        if chunk.get("structured_evidence"):
            structured_boosts = {
                "verified_relationship": 0.18,
                "verified_interface": 0.30,
                "verified_symbol": 0.30,
                "structural_anchor": 0.28,
                "semantic_component": 0.24,
                "runtime_unit": 0.22,
                "important_file": 0.22,
                "reading_plan": 0.22,
                "cross_cutting_concern": 0.26,
                "technology_role": 0.24,
                "repository_identity": 0.20,
                "verified_capability": 0.20,
                "analysis_limitation": 0.18,
            }
            boost += structured_boosts.get(kind, 0.16)
            if chunk.get("evidence_direct") is True:
                boost += 0.08
            if chunk.get("evidence_confidence") == "high":
                boost += 0.04
            intent_types = {
                "architecture": {"verified_relationship", "semantic_component", "runtime_unit", "verified_interface"},
                "execution_data_flow": {"verified_relationship", "verified_interface"},
                "cross_file_relationship": {"verified_relationship"},
                "entry_point": {"structural_anchor", "verified_interface", "runtime_unit"},
                "exact_symbol": {"verified_symbol", "semantic_component", "important_file"},
                "routing": {"verified_interface", "verified_relationship", "semantic_component"},
                "authentication": {"cross_cutting_concern", "verified_relationship", "semantic_component"},
                "data_layer": {"cross_cutting_concern", "verified_relationship", "semantic_component"},
                "configuration": {"cross_cutting_concern", "verified_relationship", "technology_role"},
                "technology_usage": {"technology_role", "verified_relationship"},
                "general_repository_purpose": {"repository_identity", "runtime_unit", "verified_capability"},
            }
            if kind in intent_types.get(intent, set()):
                boost += (
                    0.38
                    if intent == "general_repository_purpose"
                    and kind == "repository_identity"
                    else 0.30
                )
            if intent == "setup_documentation":
                boost += {
                    "reading_plan": 0.50,
                    "structural_anchor": 0.20,
                    "important_file": 0.24,
                    "repository_identity": 0.16,
                }.get(kind, 0.0)
            if any(term in q_lower for term in ("start", "read first", "where should i")) and kind in {
                "reading_plan", "important_file", "structural_anchor",
            }:
                boost += 0.35
        if kind == "implementation":
            boost += 0.06
        elif kind == "licensed_source_slice":
            # Phase 10H code behavior must retain the exact raw window that
            # owns the final claim instead of a broader symbol summary from
            # the same file.
            boost += 1.10
        elif kind == "documentation" and not readme_question:
            boost -= 0.08
        elif kind == "test" and test_question:
            boost += 0.06
        elif kind == "configuration" and config_question:
            boost += 0.06
        path_lower = path.lower()
        evidence_lower = f'{path_lower}\n{text[:2400].lower()}'
        if not test_question and any(term in path_lower for term in (
            '.spec.', '.test.', '/tests/', '/test/', '/__tests__/',
        )):
            boost -= 0.45 if intent == 'exact_symbol' else 0.18
        if intent == 'configuration':
            if 'tsconfig' in path_lower:
                boost -= 0.70
            if any(term in path_lower for term in ('config', 'settings', 'runtime', 'env')):
                boost += 0.24
            if any(term in evidence_lower for term in (
                'process.env', 'os.getenv', 'getenv(', 'load_dotenv', 'dotenv',
                'settings.', 'config.',
            )):
                boost += 0.16
            if kind == 'documentation':
                boost -= 0.22
            elif kind == 'manifest':
                boost -= 0.10
        elif intent == 'technology_usage':
            if kind == 'implementation' and any(
                term in text.lower() for term in ('import ', 'from ', 'require(', 'use ')
            ):
                boost += 0.20
            elif kind == 'configuration':
                boost += 0.12
            elif kind == 'manifest':
                boost += 0.02
            elif kind == 'documentation':
                boost -= 0.18
        elif intent == 'data_layer':
            if any(term in path_lower for term in (
                'model', 'schema', 'repository', 'database', 'migration',
                'persistence', '/db',
            )):
                boost += 0.24
            if any(term in evidence_lower for term in (
                'select ', 'insert ', 'update ', 'delete ', 'session.',
                'repository', 'database', 'sqlalchemy', 'prisma', 'sqlmodel', 'orm',
            )):
                boost += 0.14
            if kind in {'documentation', 'manifest'}:
                boost -= 0.20
        elif intent == 'routing':
            if any(term in path_lower for term in (
                'route', 'router', 'controller', 'urls.py', 'api',
            )) or (path_lower.startswith('app/') and path_lower.endswith('/page.tsx')):
                boost += 0.22
            if any(term in evidence_lower for term in (
                'include_router', 'app.use(', 'router.', '@controller',
                '@get(', '@post(', 'urlpatterns',
            )):
                boost += 0.16
            if kind == 'documentation':
                boost -= 0.18
        elif intent == 'authentication':
            if any(term in path_lower for term in (
                'auth', 'login', 'session', 'security', 'token',
            )):
                boost += 0.22
            if kind == 'documentation':
                boost -= 0.16
        elif intent in {
            'architecture', 'execution_data_flow', 'cross_file_relationship'
        }:
            if chunk.get('structural_match'):
                boost += 0.12
            if kind == 'documentation' and 'readme' not in q_lower:
                boost -= 0.10
        chunk["original_score"] = original
        chunk["reranked_score"] = original + boost
        ranked.append(chunk)
    return sorted(ranked, key=lambda item: (-float(item["reranked_score"]), str(item.get("file_path", "")), int(item.get("chunk_index", 0))))


def select_chunks(
    chunks: list[dict],
    *,
    max_chunks: int,
    max_chars: int,
    minimum_score: float,
    intent: str = '',
) -> tuple[list[dict], bool]:
    selected: list[dict] = []
    file_counts: dict[str, int] = {}
    signatures: set[str] = set()
    total_chars = 0
    truncated = False
    diverse_intents = COMPLEX_INTENTS | {'configuration', 'technology_usage'}
    if intent in diverse_intents:
        per_file_limit = 1
    elif intent in {'exact_file', 'exact_symbol'}:
        per_file_limit = 3
    else:
        per_file_limit = 2
    for raw in chunks:
        path = normalize_repo_path(raw.get("file_path"))
        text = str(raw.get("text") or "").strip()
        exact = bool(
            raw.get("exact_path_match")
            or raw.get("exact_symbol_match")
            or raw.get("structural_match")
        )
        if not path or not text or (float(raw.get("original_score", 0) or 0) < minimum_score and not exact):
            continue
        signature = re.sub(r"\s+", " ", text[:500]).strip().lower()
        if signature in signatures or file_counts.get(path, 0) >= per_file_limit:
            continue
        if len(selected) >= max_chunks or total_chars >= max_chars:
            truncated = True
            break
        remaining = max_chars - total_chars
        chunk = dict(raw)
        if len(text) > remaining:
            text = text[:remaining].rstrip() + "\n... [truncated]"
            chunk["text"] = text
            truncated = True
        selected.append(chunk)
        signatures.add(signature)
        file_counts[path] = file_counts.get(path, 0) + 1
        total_chars += len(text)
    return selected, truncated


def sanitize_answer(
    answer: str,
    *,
    known_paths: set[str],
    source_paths: set[str],
    licensed_paths: set[str] | None = None,
) -> tuple[str, list[str]]:
    invalid = invalid_path_mentions(answer, known_paths)
    if not invalid:
        return answer.strip(), []
    clauses = re.split(r"(?<=[.!?;])\s+|\s*;\s*", answer)
    kept = [
        clause.strip()
        for clause in clauses
        if clause.strip() and not invalid_path_mentions(clause, known_paths)
    ]
    cleaned = " ".join(kept).strip()
    if cleaned and source_paths:
        mentioned = set(explicit_path_mentions(cleaned))
        permitted = source_paths | (licensed_paths or set())
        if mentioned and not mentioned.issubset(permitted):
            cleaned = ""
    return cleaned, invalid

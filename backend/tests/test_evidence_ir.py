import unittest

from app.analyzers.evidence_ir import build_evidence_ir, evidence_ir_summary
from app.analyzers.evidence_ir_models import make_relationship
from app.analyzers.evidence_semantics import (
    PROJECTABLE_EVIDENCE_TYPES,
    RELATIONSHIP_CONTRACTS,
    SEMANTIC_CONTRACTS,
    validate_relationship_contract,
)


class EvidenceIRTests(unittest.TestCase):
    def test_environment_assignments_are_writes_and_never_reads(self):
        files = [
            {
                "path": "src/runtime.ts",
                "content": (
                    "process.env.LOG_LEVEL = 'warn'\n"
                    "process.env.PORT ??= '3000'\n"
                    "process.env['TOKEN']++\n"
                    "export const host = process.env.HOST\n"
                ),
            },
            {
                "path": "src/runtime.py",
                "content": (
                    "import os\n"
                    "os.environ['LOG_LEVEL'] = 'warn'\n"
                    "host = os.environ['HOST']\n"
                ),
            },
        ]
        ir = build_evidence_ir(files, known_paths={item["path"] for item in files})

        reads = {
            item.external_target
            for item in ir.relationships
            if item.relationship_type == "config_read"
        }
        writes = {
            item.external_target
            for item in ir.relationships
            if item.relationship_type == "config_write"
        }

        self.assertEqual(reads, {"environment:HOST"})
        self.assertEqual(
            writes,
            {"environment:LOG_LEVEL", "environment:PORT", "environment:TOKEN"},
        )
        self.assertTrue(
            all(
                item.semantic_contract == "environment_write"
                for item in ir.relationships
                if item.relationship_type == "config_write"
            )
        )

    def test_internal_calls_require_a_verified_target_symbol(self):
        files = [
            {
                "path": "src/entry.py",
                "content": (
                    "from .helpers import known, missing, verify_token\n"
                    "def main():\n"
                    "    known()\n"
                    "    missing()\n"
                    "    verify_token()\n"
                ),
            },
            {
                "path": "src/helpers.py",
                "content": "def known():\n    return True\n",
            },
            {
                "path": "src/entry.ts",
                "content": (
                    "import { present, absent } from './helpers'\n"
                    "export function run() { present(); absent() }\n"
                ),
            },
            {
                "path": "src/helpers.ts",
                "content": "export function present() { return true }\n",
            },
        ]
        ir = build_evidence_ir(files, known_paths={item["path"] for item in files})

        invoked = {
            (item.source_file, item.target_file, item.target_symbol)
            for item in ir.relationships
            if item.relationship_type == "invokes"
        }
        self.assertEqual(
            invoked,
            {
                ("src/entry.py", "src/helpers.py", "known"),
                ("src/entry.ts", "src/helpers.ts", "present"),
            },
        )
        unresolved = {
            (
                item["candidate"]["source_file"],
                item["candidate"]["target_symbol"],
            )
            for item in ir.relationship_diagnostics
            if item["semantic_state"] == "unresolved"
            and item["candidate"]["evidence_type"] == "unresolved_call"
        }
        self.assertEqual(
            unresolved,
            {
                ("src/entry.py", "missing"),
                ("src/entry.py", "verify_token"),
                ("src/entry.ts", "absent"),
            },
        )
        self.assertTrue(
            all(
                item.confidence == "high"
                and item.semantic_state == "semantically_verified"
                and item.target_file
                and item.target_symbol
                for item in ir.relationships
                if item.relationship_type == "invokes"
            )
        )

    def test_architectural_relationship_categories_have_explicit_contracts(self):
        required = {
            "authentication",
            "authorization",
            "database_read",
            "database_write",
            "configuration_read",
            "environment_read",
            "http_network_request",
            "route_registration",
            "handler_invocation",
            "service_invocation",
            "external_service_call",
            "event_publication",
            "event_handling",
            "module_registration",
            "workflow_registration",
            "plugin_registration",
            "native_runtime_delegation",
        }

        self.assertEqual(required - set(SEMANTIC_CONTRACTS), set())
        for contract in SEMANTIC_CONTRACTS.values():
            self.assertTrue(contract.required_syntactic_forms)
            self.assertTrue(contract.required_resolution)
            self.assertTrue(contract.allowed_source_contexts)
            self.assertTrue(contract.allowed_target_contexts)
            self.assertIn("->", contract.direction)
            self.assertTrue(contract.disqualifying_conditions)
        self.assertEqual(
            set(PROJECTABLE_EVIDENCE_TYPES) - set(RELATIONSHIP_CONTRACTS),
            set(),
        )

    def test_event_publication_requires_a_qualified_publisher(self):
        base = {
            "source_file": "src/jobs.py",
            "source_symbol": "schedule",
            "source_line": 4,
            "external_target": "celery.Celery.send_task",
            "relationship_type": "event_publication",
            "evidence_type": "event_publish_call",
            "extraction_method": "python_ast",
            "evidence_text": "app.send_task('jobs.refresh')",
            "target_kind": "method",
        }
        qualified = make_relationship(
            **base,
            receiver_identity="celery.Celery",
            receiver_kind="instance",
        )
        generic = make_relationship(
            **base,
            receiver_identity="src.helpers.Dispatcher",
            receiver_kind="instance",
        )

        self.assertEqual(
            validate_relationship_contract(qualified).state,
            "semantically_verified",
        )
        self.assertEqual(validate_relationship_contract(generic).state, "rejected")

    def test_python_qualified_http_calls_distinguish_construction_and_transmission(self):
        files = [
            {
                "path": "pyproject.toml",
                "content": '[project]\nname="fixture"\ndependencies=["requests"]\n',
            },
            {
                "path": "src/client.py",
                "content": (
                    "import requests\n"
                    "import requests.adapters\n"
                    "import requests.auth\n"
                    "import requests.exceptions\n\n"
                    "def send(prepared):\n"
                    "    session = requests.Session()\n"
                    "    session.mount('https://', requests.adapters.HTTPAdapter())\n"
                    "    credentials = requests.auth.HTTPBasicAuth('u', 'p')\n"
                    "    response = session.get('https://example.test')\n"
                    "    return session.send(prepared), response, credentials\n"
                ),
            },
        ]
        ir = build_evidence_ir(files, known_paths={item["path"] for item in files})

        network_targets = {
            item.external_target
            for item in ir.relationships
            if item.relationship_type == "external_api_call"
        }
        self.assertEqual(
            network_targets,
            {"requests.Session.get", "requests.Session.send"},
        )
        self.assertFalse(
            any("requests.exceptions.Session" in (item or "") for item in network_targets)
        )
        rejected_targets = {
            item["candidate"]["external_target"]
            for item in ir.relationship_diagnostics
            if item["semantic_state"] == "rejected"
        }
        self.assertTrue(
            {
                "requests.Session",
                "requests.Session.mount",
                "requests.adapters.HTTPAdapter",
                "requests.auth.HTTPBasicAuth",
            }
            <= rejected_targets
        )
        self.assertTrue(
            all(
                item.semantic_state == "semantically_verified"
                and item.semantic_contract
                for item in ir.relationships
            )
        )

    def test_internal_constructor_is_not_a_service_invocation(self):
        files = [
            {
                "path": "src/service.py",
                "content": (
                    "from .repository import UserRepository\n"
                    "\n"
                    "def build_service():\n"
                    "    return UserRepository()\n"
                ),
            },
            {
                "path": "src/repository.py",
                "content": "class UserRepository:\n    pass\n",
            },
        ]
        ir = build_evidence_ir(files, known_paths={item["path"] for item in files})

        self.assertFalse(
            any(
                item.relationship_type == "invokes"
                and item.target_symbol == "UserRepository"
                for item in ir.relationships
            )
        )
        self.assertTrue(
            any(
                item["semantic_state"] == "rejected"
                and item["semantic_contract"] == "service_invocation"
                and item["candidate"]["target_symbol"] == "UserRepository"
                for item in ir.relationship_diagnostics
            )
        )

    def test_auth_contract_keeps_verified_guard_and_rejects_auth_shaped_helpers(self):
        files = [
            {
                "path": "src/entry.ts",
                "content": (
                    "import { getLocale, stripAuthFromUrlsInText, verifyToken } "
                    "from './auth/helpers'\n"
                    "export function run(value: string) {\n"
                    "  getLocale()\n"
                    "  stripAuthFromUrlsInText(value)\n"
                    "  return verifyToken(value)\n"
                    "}\n"
                ),
            },
            {
                "path": "src/auth/helpers.ts",
                "content": (
                    "export function getLocale() { return 'en' }\n"
                    "export function stripAuthFromUrlsInText(value: string) { return value }\n"
                    "export function verifyToken(value: string) { return value.length > 0 }\n"
                ),
            },
        ]
        ir = build_evidence_ir(files, known_paths={item["path"] for item in files})

        auth_targets = {
            item.target_symbol
            for item in ir.relationships
            if item.relationship_type in {"auth_dependency", "auth_usage", "authorization"}
        }
        self.assertEqual(auth_targets, {"verifyToken"})
        rejected_auth_targets = {
            item["candidate"]["target_symbol"]
            for item in ir.relationship_diagnostics
            if item["semantic_contract"] == "authentication"
        }
        self.assertTrue(
            {"getLocale", "stripAuthFromUrlsInText"} <= rejected_auth_targets
        )
        self.assertTrue(
            {
                item.target_symbol
                for item in ir.relationships
                if item.relationship_type == "invokes"
            }
            >= {"getLocale", "stripAuthFromUrlsInText"}
        )

    def test_broad_names_do_not_become_auth_data_or_config_evidence(self):
        files = [
            {
                "path": "src/search.py",
                "content": (
                    "from .text import tokenize\n"
                    "def search(query):\n"
                    "    return tokenize(query)\n"
                ),
            },
            {
                "path": "src/text.py",
                "content": "def tokenize(value):\n    return value.split()\n",
            },
            {
                "path": "src/cache.py",
                "content": "class CacheSession:\n    def get(self, key):\n        return key\nsession = CacheSession()\n",
            },
            {
                "path": "src/consumer.py",
                "content": "from .cache import session\ndef read():\n    return session.get('key')\n",
            },
            {
                "path": "src/views/settings.py",
                "content": "class GlobalSettingsView:\n    @classmethod\n    def as_view(cls):\n        return cls\n",
            },
            {
                "path": "src/urls.py",
                "content": "from .views.settings import GlobalSettingsView\nurlpatterns = [GlobalSettingsView.as_view()]\n",
            },
            {
                "path": "src/database-url.ts",
                "content": "export function dataBaseUrl() { return '/local' }\nexport function label() { return dataBaseUrl() }\n",
            },
            {
                "path": "ui/data-grid/models/commands.ts",
                "content": (
                    "export class DataGridBulkUpdateCommand {\n"
                    "  execute() { return true }\n"
                    "  undo() { return this.execute() }\n"
                    "  redo() { return this.execute() }\n"
                    "}\n"
                ),
            },
            {
                "path": "packages/api-reference/utils/security.ts",
                "content": "export function getSecuritySchemaTypeName() { return 'apiKey' }\n",
            },
            {
                "path": "packages/api-reference/render.ts",
                "content": "import { getSecuritySchemaTypeName } from './utils/security'\nexport function render() { return getSecuritySchemaTypeName() }\n",
            },
        ]
        ir = build_evidence_ir(
            files,
            known_paths={item["path"] for item in files},
        )

        forbidden = {"auth_usage", "auth_dependency", "database_read", "database_write", "database_query", "config_read"}
        false_positive_files = {
            "src/search.py",
            "src/consumer.py",
            "src/urls.py",
            "src/database-url.ts",
            "ui/data-grid/models/commands.ts",
            "packages/api-reference/render.ts",
        }
        self.assertFalse(
            any(
                item.source_file in false_positive_files
                and item.relationship_type in forbidden
                for item in ir.relationships
            )
        )
        self.assertEqual(ir.validation_errors, [])

    def test_language_capabilities_fail_closed_for_go_and_rust(self):
        files = [
            {"path": "cmd/gum/main.go", "content": "package main\nfunc main() {}\n"},
            {"path": "relay/src/main.rs", "content": "fn main() {}\n"},
            {"path": "README.md", "content": "Mixed unsupported-language fixture.\n"},
        ]
        ir = build_evidence_ir(files, known_paths={item["path"] for item in files})
        capabilities = {item.language: item for item in ir.language_capabilities}

        for language in ("go", "rust"):
            self.assertTrue(capabilities[language].file_selection_support)
            self.assertFalse(capabilities[language].symbol_extraction_support)
            self.assertFalse(capabilities[language].semantic_relationship_support)
            self.assertFalse(capabilities[language].professional_architecture_support)
        self.assertEqual(ir.symbols, [])
        self.assertEqual(ir.relationships, [])

    def test_python_ast_builds_directional_fastapi_and_database_evidence(self):
        files = [
            {
                "path": "pyproject.toml",
                "content": '[project]\ndependencies=["fastapi"]\n',
            },
            {
                "path": "app/main.py",
                "language_hint": "python",
                "content": (
                    "from fastapi import FastAPI\n"
                    "from .routes import router\n"
                    "app = FastAPI()\n"
                    "app.include_router(router)\n"
                ),
            },
            {
                "path": "app/routes.py",
                "language_hint": "python",
                "content": (
                    "from fastapi import APIRouter, Depends\n"
                    "from .deps import get_current_user\n"
                    "from .service import authenticate\n"
                    "router = APIRouter()\n\n"
                    "@router.post('/login')\n"
                    "def login_access_token(user=Depends(get_current_user)):\n"
                    "    return authenticate(user)\n"
                ),
            },
            {
                "path": "app/service.py",
                "language_hint": "python",
                "content": (
                    "from .db import session\n"
                    "def authenticate(user):\n"
                    "    return session.exec(user)\n"
                ),
            },
            {
                "path": "app/deps.py",
                "language_hint": "python",
                "content": "def get_current_user():\n    return 'user'\n",
            },
            {
                "path": "app/db.py",
                "language_hint": "python",
                "content": "session = object()\n",
            },
        ]
        known = {item["path"] for item in files}

        ir = build_evidence_ir(files, known_paths=known)
        relationships = {
            (
                item.relationship_type,
                item.source_file,
                item.source_symbol,
                item.target_file,
                item.target_symbol,
            )
            for item in ir.relationships
        }

        self.assertIn(
            ("route_registration", "app/main.py", "app.include_router", "app/routes.py", "router"),
            relationships,
        )
        self.assertIn(
            ("route_registration", "app/routes.py", "router.post", "app/routes.py", "login_access_token"),
            relationships,
        )
        self.assertIn(
            ("auth_dependency", "app/routes.py", "login_access_token", "app/deps.py", "get_current_user"),
            relationships,
        )
        self.assertIn(
            ("invokes", "app/routes.py", "login_access_token", "app/service.py", "authenticate"),
            relationships,
        )
        self.assertTrue(
            any(
                item.relationship_type == "database_read"
                and item.source_file == "app/service.py"
                and item.source_symbol == "authenticate"
                and item.target_file == "app/db.py"
                for item in ir.relationships
            )
        )
        self.assertEqual(ir.validation_errors, [])
        self.assertTrue(all(item.direct for item in ir.relationships))

    def test_typescript_extracts_handlers_calls_env_external_and_jsx(self):
        files = [
            {
                "path": "app/api/users/route.ts",
                "language_hint": "typescript",
                "content": (
                    "import { getUser } from '../../../lib/db/queries'\n"
                    "import { requireSession } from '../../../lib/auth/session'\n"
                    "export async function GET() {\n"
                    "  const session = await requireSession()\n"
                    "  const user = await getUser(session.id)\n"
                    "  await fetch('https://audit.example/users')\n"
                    "  return Response.json({ user, key: process.env.API_KEY })\n"
                    "}\n"
                ),
            },
            {
                "path": "lib/db/queries.ts",
                "content": "export async function getUser(id: string) { return id }\n",
            },
            {
                "path": "lib/auth/session.ts",
                "content": "export async function requireSession() { return { id: '1' } }\n",
            },
            {
                "path": "app/page.tsx",
                "content": (
                    "import { UserCard } from '../components/UserCard'\n"
                    "export default function Page() { return <UserCard /> }\n"
                ),
            },
            {
                "path": "components/UserCard.tsx",
                "content": "export function UserCard() { return <div>User</div> }\n",
            },
        ]
        known = {item["path"] for item in files}

        ir = build_evidence_ir(files, known_paths=known)

        self.assertTrue(
            any(
                item.relationship_type == "route_registration"
                and item.target_symbol == "GET"
                for item in ir.relationships
            )
        )
        self.assertTrue(
            any(
                item.relationship_type == "database_read"
                and item.source_symbol == "GET"
                and item.target_file == "lib/db/queries.ts"
                for item in ir.relationships
            )
        )
        self.assertTrue(
            any(
                item.relationship_type == "auth_usage"
                and item.target_file == "lib/auth/session.ts"
                for item in ir.relationships
            )
        )
        self.assertTrue(
            any(
                item.relationship_type == "external_api_call"
                and item.external_target == "fetch:https://audit.example/users"
                for item in ir.relationships
            )
        )
        self.assertTrue(
            any(
                item.relationship_type == "config_read"
                and item.external_target == "environment:API_KEY"
                for item in ir.relationships
            )
        )
        self.assertTrue(
            any(
                item.relationship_type == "renders"
                and item.source_symbol == "Page"
                and item.target_file == "components/UserCard.tsx"
                for item in ir.relationships
            )
        )
        self.assertEqual(ir.validation_errors, [])

    def test_fastapi_dependency_alias_connects_handler_to_auth_dependency(self):
        files = [
            {
                "path": "pyproject.toml",
                "content": '[project]\ndependencies=["fastapi"]\n',
            },
            {
                "path": "app/deps.py",
                "content": (
                    "from typing import Annotated\n"
                    "from fastapi import Depends\n"
                    "def get_current_user():\n"
                    "    return 'user'\n"
                    "CurrentUser = Annotated[str, Depends(get_current_user)]\n"
                ),
            },
            {
                "path": "app/routes.py",
                "content": (
                    "from fastapi import APIRouter\n"
                    "from .deps import CurrentUser\n"
                    "router = APIRouter()\n"
                    "@router.get('/me')\n"
                    "def read_me(current_user: CurrentUser):\n"
                    "    return current_user\n"
                ),
            },
        ]
        ir = build_evidence_ir(
            files,
            known_paths={item["path"] for item in files},
        )

        self.assertTrue(
            any(
                item.kind == "dependency_alias" and item.name == "CurrentUser"
                for item in ir.symbols
            )
        )
        self.assertTrue(
            any(
                item.relationship_type == "auth_dependency"
                and item.source_symbol == "read_me"
                and item.target_file == "app/deps.py"
                and item.target_symbol == "CurrentUser"
                for item in ir.relationships
            )
        )
        self.assertTrue(
            any(
                item.relationship_type == "auth_dependency"
                and item.source_symbol == "CurrentUser"
                and item.target_symbol == "get_current_user"
                for item in ir.relationships
            )
        )

    def test_file_cooccurrence_does_not_create_relationships(self):
        files = [
            {"path": "app/route.py", "content": "def endpoint():\n    return 1\n"},
            {"path": "app/service.py", "content": "def service():\n    return 2\n"},
            {"path": "app/db.py", "content": "def query():\n    return 3\n"},
        ]
        ir = build_evidence_ir(files, known_paths={item["path"] for item in files})

        self.assertEqual(ir.relationships, [])
        self.assertEqual(ir.validation_errors, [])

    def test_evidence_ids_are_stable_and_registry_backed(self):
        files = [
            {
                "path": "src/main.ts",
                "content": "import { run } from './service'\nexport function main() { run() }\n",
            },
            {"path": "src/service.ts", "content": "export function run() { return 1 }\n"},
        ]
        known = {item["path"] for item in files}

        first = build_evidence_ir(files, known_paths=known)
        second = build_evidence_ir(files, known_paths=known)

        self.assertEqual(
            [item.evidence_id for item in first.relationships],
            [item.evidence_id for item in second.relationships],
        )
        self.assertTrue(all(item.evidence_id.startswith("E") for item in first.relationships))
        self.assertTrue(
            all(item.evidence_id in first.evidence_registry for item in first.relationships)
        )
        summary = evidence_ir_summary(first)
        self.assertEqual(summary["unsupported_relationship_count"], 0)

    def test_unresolved_paths_and_receiver_properties_do_not_create_edges(self):
        files = [
            {
                "path": "src/writer.py",
                "content": (
                    "from .missing import helper\n"
                    "class Writer:\n"
                    "    def write(self):\n"
                    "        self.file.write('value')\n"
                ),
            },
            {
                "path": "src/types.ts",
                "content": (
                    "import { missing } from './missing'\n"
                    "export function identity<T>(value: T) { return value }\n"
                ),
            },
        ]
        known = {item["path"] for item in files}

        ir = build_evidence_ir(files, known_paths=known)

        self.assertEqual(ir.relationships, [])
        self.assertEqual(ir.validation_errors, [])

    def test_event_registration_targets_a_real_local_handler(self):
        files = [
            {
                "path": "src/jobs.ts",
                "content": (
                    "export function handleJob() { return true }\n"
                    "export function register(queue: Queue) {\n"
                    "  queue.on('job', handleJob)\n"
                    "}\n"
                ),
            }
        ]

        ir = build_evidence_ir(files, known_paths={"src/jobs.ts"})

        relationship = next(
            item
            for item in ir.relationships
            if item.relationship_type == "event_registration"
        )
        self.assertEqual(relationship.source_symbol, "queue.on")
        self.assertEqual(relationship.target_file, "src/jobs.ts")
        self.assertEqual(relationship.target_symbol, "handleJob")
        self.assertEqual(relationship.source_line, 3)

    def test_typescript_reexports_resolve_without_inventing_ambiguous_targets(self):
        files = [
            {
                "path": "apps/web/app/api/surveys/route.ts",
                "content": (
                    "import { GET } from '@/modules/api/surveys/route'\n"
                    "export { GET }\n"
                ),
            },
            {
                "path": "apps/web/app/api/billing/route.ts",
                "content": "export { handler as POST } from '@/modules/api/billing/handler'\n",
            },
            {
                "path": "packages/core/src/index.ts",
                "content": "export * from './runtime'\n",
            },
            {
                "path": "apps/web/app/api/ambiguous/route.ts",
                "content": "export { GET } from '@/shared/handler'\n",
            },
            {
                "path": "src/string-literal.ts",
                "content": (
                    "const example = `\n"
                    "export { handler as POST } from './real'\n"
                    "`\n"
                ),
            },
        ]
        known = {
            *(item["path"] for item in files),
            "apps/web/modules/api/surveys/route.ts",
            "apps/web/modules/api/billing/handler.ts",
            "packages/core/src/runtime.ts",
            "apps/one/shared/handler.ts",
            "apps/two/shared/handler.ts",
            "src/real.ts",
        }

        ir = build_evidence_ir(files, known_paths=known)

        self.assertTrue(
            any(
                item.relationship_type == "route_registration"
                and item.source_file == "apps/web/app/api/surveys/route.ts"
                and item.source_symbol == "export GET"
                and item.target_file == "apps/web/modules/api/surveys/route.ts"
                and item.target_symbol == "GET"
                and item.evidence_type == "next_reexported_route_handler"
                for item in ir.relationships
            )
        )
        self.assertTrue(
            any(
                item.relationship_type == "route_registration"
                and item.source_file == "apps/web/app/api/billing/route.ts"
                and item.source_symbol == "export POST"
                and item.target_file == "apps/web/modules/api/billing/handler.ts"
                and item.target_symbol == "handler"
                for item in ir.relationships
            )
        )
        self.assertTrue(
            any(
                item.relationship_type == "re_exports"
                and item.source_file == "packages/core/src/index.ts"
                and item.target_file == "packages/core/src/runtime.ts"
                and item.target_symbol == "*"
                for item in ir.relationships
            )
        )
        self.assertFalse(
            any(
                item.source_file == "apps/web/app/api/ambiguous/route.ts"
                and item.relationship_type in {"re_exports", "route_registration"}
                for item in ir.relationships
            )
        )
        self.assertFalse(
            any(
                item.source_file == "src/string-literal.ts"
                for item in ir.relationships
            )
        )
        self.assertEqual(ir.validation_errors, [])

    def test_framework_registration_keeps_registration_semantics(self):
        files = [
            {
                "path": "package.json",
                "content": (
                    '{"dependencies":{"@medusajs/framework":"1.0.0",'
                    '"data-loader":"1.0.0"}}'
                ),
            },
            {
                "path": "src/api/middlewares.ts",
                "content": (
                    "import { defineMiddlewares } from '../utils/define-middlewares'\n"
                    "import { authRoutesMiddlewares } from './auth/middlewares'\n"
                    "export default defineMiddlewares([...authRoutesMiddlewares])\n"
                ),
            },
            {
                "path": "src/loaders/index.ts",
                "content": (
                    "import { WorkflowLoader } from '@medusajs/framework/workflows'\n"
                    "export default async () => {\n"
                    "  const workflowLoader = new WorkflowLoader([])\n"
                    "  await workflowLoader.load()\n"
                    "}\n"
                ),
            },
            {
                "path": "src/generic-loader.ts",
                "content": (
                    "import { DataLoader } from 'data-loader'\n"
                    "export async function read() {\n"
                    "  const loader = new DataLoader()\n"
                    "  return loader.load()\n"
                    "}\n"
                ),
            },
            {
                "path": "src/command.ts",
                "content": (
                    "import { LinkLoader } from '@medusajs/framework/links'\n"
                    "const command = async function () {\n"
                    "  await new LinkLoader([]).load()\n"
                    "}\n"
                    "export default command\n"
                ),
            },
        ]
        known = {
            *(item["path"] for item in files),
            "src/utils/define-middlewares.ts",
            "src/api/auth/middlewares.ts",
        }

        ir = build_evidence_ir(files, known_paths=known)

        middleware = next(
            item
            for item in ir.relationships
            if item.relationship_type == "middleware_registration"
        )
        self.assertEqual(middleware.source_symbol, "export default")
        self.assertEqual(middleware.target_file, "src/api/auth/middlewares.ts")
        self.assertEqual(middleware.target_symbol, "authRoutesMiddlewares")
        workflow = next(
            item
            for item in ir.relationships
            if item.relationship_type == "workflow_registration"
        )
        self.assertEqual(workflow.source_symbol, "default")
        self.assertEqual(
            workflow.external_target,
            "@medusajs/framework/workflows.WorkflowLoader.load",
        )
        self.assertFalse(
            any(
                item.relationship_type == "invokes"
                and item.target_symbol == "WorkflowLoader.load"
                for item in ir.relationships
            )
        )
        module_registration = next(
            item
            for item in ir.relationships
            if item.relationship_type == "module_registration"
        )
        self.assertEqual(module_registration.source_symbol, "command")
        self.assertFalse(
            any(
                item.source_file == "src/generic-loader.ts"
                and item.relationship_type in {
                    "loader_composition",
                    "module_registration",
                    "plugin_registration",
                    "workflow_registration",
                }
                for item in ir.relationships
            )
        )
        self.assertEqual(ir.validation_errors, [])

    def test_python_cli_delegation_to_native_runtime_is_explicit_and_closed(self):
        files = [
            {
                "path": "crates/dbt-python/Cargo.toml",
                "content": (
                    "[package]\nname = 'dbt-python'\nversion = '1.0.0'\n"
                    "[lib]\nname = 'dbt_core_pyo3'\ncrate-type = ['cdylib']\n"
                    "[dependencies]\npyo3 = '0.29'\n"
                ),
            },
            {
                "path": "crates/dbt-python/python/dbt/cli/main.py",
                "content": (
                    "from dbt._core import run_cli as _run_cli\n"
                    "def cli():\n"
                    "    _run_cli([])\n"
                ),
            },
            {
                "path": "src/ordinary.py",
                "content": "from package._private import run\ndef main():\n    run()\n",
            },
            {
                "path": "crates/dbt-python/python/dbt/cli/other.py",
                "content": "from dbt._other import run\ndef main():\n    run()\n",
            },
        ]
        known = {item["path"] for item in files}

        ir = build_evidence_ir(files, known_paths=known)

        boundary = next(
            item
            for item in ir.relationships
            if item.relationship_type == "delegates_to_native_runtime"
        )
        self.assertEqual(
            boundary.source_file,
            "crates/dbt-python/python/dbt/cli/main.py",
        )
        self.assertEqual(boundary.source_symbol, "cli")
        self.assertEqual(boundary.source_line, 3)
        self.assertEqual(boundary.target_symbol, "run_cli")
        self.assertEqual(boundary.external_target, "native:dbt._core")
        self.assertEqual(boundary.evidence_type, "compiled_extension_call")
        self.assertTrue(boundary.direct)
        self.assertEqual(boundary.confidence, "high")
        self.assertFalse(
            any(
                item.source_file in {
                    "src/ordinary.py",
                    "crates/dbt-python/python/dbt/cli/other.py",
                }
                for item in ir.relationships
            )
        )
        self.assertEqual(ir.validation_errors, [])

    def test_file_records_retain_phase_one_selection_metadata(self):
        files = [{"path": "src/main.ts", "content": "export function main() {}"}]
        details = [
            {
                "path": "src/main.ts",
                "detected_role": "entry_point",
                "selection_reason": "Verified runtime entry point.",
                "selection_pass": 1,
                "dependency_expanded": False,
                "source_entry_point": None,
                "was_read": True,
            }
        ]

        ir = build_evidence_ir(
            files,
            selection_details=details,
            known_paths={"src/main.ts"},
        )

        record = ir.files[0]
        self.assertEqual(record.detected_role, "entry_point")
        self.assertEqual(record.selection_reason, "Verified runtime entry point.")
        self.assertEqual(record.selection_pass, 1)
        self.assertEqual(record.read_status, "read")


if __name__ == "__main__":
    unittest.main()

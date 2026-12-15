import unittest

from app.analyzers.evidence_closure import (
    CLOSURE_RELATIONSHIP_TYPES,
    discover_evidence_closure_targets,
    evidence_supported_target_role,
    protected_selection_paths,
    rank_evidence_closure_evictions,
)
from app.analyzers.evidence_ir_models import EvidenceIR, make_relationship
from app.analyzers.javascript_evidence_extractor import (
    extract_javascript_evidence,
)
from app.analyzers.semantic_architecture_models import (
    FlowStep,
    FlowTransition,
    PrincipalFlow,
    SemanticArchitecture,
)


def _flow(*, evidence_id: str) -> PrincipalFlow:
    return PrincipalFlow(
        flow_id="flow-route",
        name="Verified route execution",
        type="http_request",
        steps=(
            FlowStep(
                step_id="step-route",
                label="GET route",
                file="apps/web/app/api/example/route.ts",
                symbol="export GET",
                component_id="routes",
                external=False,
            ),
            FlowStep(
                step_id="step-handler",
                label="GET handler",
                file="apps/web/modules/api/example/route.ts",
                symbol="GET",
                component_id="handlers",
                external=False,
            ),
        ),
        transitions=(
            FlowTransition(
                source_step_id="step-route",
                target_step_id="step-handler",
                relationship_type="route_registration",
                evidence_ids=(evidence_id,),
                direct=True,
                confidence="high",
            ),
        ),
        completeness=0.333,
        missing_evidence=("Target handler was not read.",),
        evidence_ids=(evidence_id,),
        confidence="high",
    )


def _detail(
    path: str,
    role: str,
    *,
    selection_pass: int = 2,
    runtime_priority: str = "primary",
) -> dict:
    return {
        "path": path,
        "detected_role": role,
        "selection_pass": selection_pass,
        "runtime_id": "runtime:apps/web",
        "runtime_priority": runtime_priority,
        "was_read": True,
    }


class EvidenceClosureTests(unittest.TestCase):
    def test_refines_target_role_only_from_explicit_relationship_semantics(self):
        self.assertEqual(
            evidence_supported_target_role("routes", {"auth_usage"}),
            "authentication",
        )
        self.assertEqual(
            evidence_supported_target_role("core_runtime", {"database_read"}),
            "data",
        )
        self.assertEqual(
            evidence_supported_target_role("core_runtime", {"invokes"}),
            "core_runtime",
        )

    def test_multiline_expression_route_keeps_calls_inside_exported_handler(self):
        path = "apps/web/modules/api/surveys/route.ts"
        auth_path = "apps/web/modules/api/authenticated-api-client.ts"
        service_path = "apps/web/modules/surveys/service.ts"
        extraction = extract_javascript_evidence(
            path=path,
            content=(
                'import { authenticatedApiClient } from "../authenticated-api-client";\n'
                'import { getSurvey } from "../../surveys/service";\n'
                "export const GET = async (request: Request) =>\n"
                "  authenticatedApiClient({\n"
                "    request,\n"
                "    handler: async () => getSurvey(),\n"
                "  });\n"
            ),
            known_paths={path, auth_path, service_path},
        )
        relevant = [
            item
            for item in extraction.relationships
            if item.relationship_type in {"auth_usage", "invokes"}
            and item.target_file in {auth_path, service_path}
        ]
        self.assertTrue(relevant)
        self.assertTrue(all(item.source_symbol == "GET" for item in relevant))
        symbol = next(item for item in extraction.symbols if item.name == "GET")
        self.assertEqual(symbol.start_line, 3)
        self.assertEqual(symbol.end_line, 7)

    def test_discovers_direct_unread_route_target_in_selected_flow(self):
        relationship = make_relationship(
            source_file="apps/web/app/api/example/route.ts",
            source_symbol="export GET",
            source_line=3,
            target_file="apps/web/modules/api/example/route.ts",
            target_symbol="GET",
            relationship_type="route_registration",
            evidence_type="next_reexported_route_handler",
            extraction_method="typescript_static_reexport",
            evidence_text="export { GET };",
        )
        ir = EvidenceIR(relationships=[relationship])
        architecture = SemanticArchitecture(
            profile="nextjs_application",
            principal_flows=[_flow(evidence_id=relationship.evidence_id)],
        )

        targets = discover_evidence_closure_targets(
            ir=ir,
            architecture=architecture,
            selection_details=[
                _detail("apps/web/app/api/example/route.ts", "routes")
            ],
            eligible_internal_paths={
                "apps/web/app/api/example/route.ts",
                "apps/web/modules/api/example/route.ts",
            },
            target_roles={"apps/web/modules/api/example/route.ts": "routes"},
            primary_runtime_roots=("apps/web",),
            depth=1,
        )

        self.assertEqual(
            [item["path"] for item in targets],
            ["apps/web/modules/api/example/route.ts"],
        )
        self.assertEqual(targets[0]["flow_ids"], ["flow-route"])
        self.assertEqual(
            targets[0]["relationship_types"], ["route_registration"]
        )

    def test_second_depth_requires_source_endpoint_in_the_verified_flow(self):
        route = make_relationship(
            source_file="apps/web/app/api/example/route.ts",
            source_symbol="export GET",
            source_line=3,
            target_file="apps/web/modules/api/example/route.ts",
            target_symbol="GET",
            relationship_type="route_registration",
            evidence_type="next_reexported_route_handler",
            extraction_method="typescript_static_reexport",
            evidence_text="export { GET };",
        )
        downstream = make_relationship(
            source_file="apps/web/modules/api/example/route.ts",
            source_symbol="GET",
            source_line=12,
            target_file="apps/web/modules/surveys/service.ts",
            target_symbol="getSurvey",
            relationship_type="invokes",
            evidence_type="resolved_internal_call",
            extraction_method="typescript_static_call",
            evidence_text="getSurvey(id)",
        )
        unrelated = make_relationship(
            source_file="apps/web/modules/internal/helper.ts",
            source_symbol="helper",
            source_line=5,
            target_file="apps/web/modules/internal/other.ts",
            target_symbol="other",
            relationship_type="invokes",
            evidence_type="resolved_internal_call",
            extraction_method="typescript_static_call",
            evidence_text="other()",
        )
        architecture = SemanticArchitecture(
            profile="nextjs_application",
            principal_flows=[_flow(evidence_id=route.evidence_id)],
        )

        targets = discover_evidence_closure_targets(
            ir=EvidenceIR(relationships=[route, downstream, unrelated]),
            architecture=architecture,
            selection_details=[
                _detail("apps/web/app/api/example/route.ts", "routes"),
                _detail("apps/web/modules/api/example/route.ts", "routes"),
            ],
            eligible_internal_paths={
                "apps/web/modules/surveys/service.ts",
                "apps/web/modules/internal/other.ts",
            },
            target_roles={
                "apps/web/modules/surveys/service.ts": "services",
                "apps/web/modules/internal/other.ts": "core_runtime",
            },
            primary_runtime_roots=("apps/web",),
            depth=2,
        )

        self.assertEqual(
            [item["path"] for item in targets],
            ["apps/web/modules/surveys/service.ts"],
        )

    def test_does_not_branch_from_a_nonterminal_flow_step(self):
        route = make_relationship(
            source_file="src/app/tasks.py",
            source_symbol="app.task",
            source_line=2,
            target_file="src/app/tasks.py",
            target_symbol="cancel_event",
            relationship_type="event_registration",
            evidence_type="decorated_event_handler",
            extraction_method="python_ast",
            evidence_text="@app.task",
        )
        branch = make_relationship(
            source_file="src/app/tasks.py",
            source_symbol="cancel_event",
            source_line=12,
            target_file="src/app/mail.py",
            target_symbol="send_mail",
            relationship_type="invokes",
            evidence_type="resolved_internal_call",
            extraction_method="python_ast",
            evidence_text="send_mail(event)",
        )
        terminal = make_relationship(
            source_file="src/app/tasks.py",
            source_symbol="cancel_event",
            source_line=14,
            target_file="src/app/models.py",
            target_symbol="User.objects.get",
            relationship_type="database_read",
            evidence_type="recognized_database_api",
            extraction_method="python_ast",
            evidence_text="User.objects.get(pk=user_id)",
        )
        flow = PrincipalFlow(
            flow_id="flow-task",
            name="Cancel event",
            type="event_or_job_execution",
            steps=(
                FlowStep("registration", "Task", "src/app/tasks.py", "app.task", "tasks", False),
                FlowStep("handler", "Cancel", "src/app/tasks.py", "cancel_event", "tasks", False),
                FlowStep("database", "User lookup", "src/app/models.py", "User.objects.get", "data", False),
            ),
            transitions=(
                FlowTransition("registration", "handler", "event_registration", (route.evidence_id,), True, "high"),
                FlowTransition("handler", "database", "database_read", (terminal.evidence_id,), True, "high"),
            ),
            completeness=0.667,
            missing_evidence=(),
            evidence_ids=(route.evidence_id, terminal.evidence_id),
            confidence="high",
        )
        targets = discover_evidence_closure_targets(
            ir=EvidenceIR(relationships=[route, branch, terminal]),
            architecture=SemanticArchitecture(
                profile="python_web_application", principal_flows=[flow]
            ),
            selection_details=[_detail("src/app/tasks.py", "services")],
            eligible_internal_paths={"src/app/mail.py"},
            target_roles={"src/app/mail.py": "services"},
            primary_runtime_roots=("src/app",),
            depth=1,
        )
        self.assertEqual(targets, [])

    def test_fails_closed_for_imports_external_targets_and_other_runtimes(self):
        self.assertNotIn("imports", CLOSURE_RELATIONSHIP_TYPES)
        route = make_relationship(
            source_file="apps/web/app/api/example/route.ts",
            source_symbol="export GET",
            source_line=3,
            target_file="packages/auxiliary/handler.ts",
            target_symbol="GET",
            relationship_type="route_registration",
            evidence_type="next_reexported_route_handler",
            extraction_method="typescript_static_reexport",
            evidence_text="export { GET };",
        )
        architecture = SemanticArchitecture(
            profile="nextjs_application",
            principal_flows=[_flow(evidence_id=route.evidence_id)],
        )
        targets = discover_evidence_closure_targets(
            ir=EvidenceIR(relationships=[route]),
            architecture=architecture,
            selection_details=[
                _detail("apps/web/app/api/example/route.ts", "routes")
            ],
            eligible_internal_paths={"packages/auxiliary/handler.ts"},
            target_roles={"packages/auxiliary/handler.ts": "routes"},
            primary_runtime_roots=("apps/web",),
            depth=1,
        )
        self.assertEqual(targets, [])

    def test_does_not_expand_a_generic_core_invoke_only_because_it_is_connected(self):
        relationship = make_relationship(
            source_file="httpx/_client.py",
            source_symbol="send",
            source_line=900,
            target_file="httpx/_exceptions.py",
            target_symbol="request_context",
            relationship_type="invokes",
            evidence_type="resolved_internal_call",
            extraction_method="python_ast",
            evidence_text="request_context(request=request)",
        )
        architecture = SemanticArchitecture(
            profile="python_library",
            principal_flows=[
                PrincipalFlow(
                    flow_id="flow-client",
                    name="Client send",
                    type="library_or_runtime",
                    steps=(
                        FlowStep(
                            step_id="client",
                            label="Client.send",
                            file="httpx/_client.py",
                            symbol="send",
                            component_id="client",
                            external=False,
                        ),
                    ),
                    transitions=(),
                    completeness=1.0,
                    missing_evidence=(),
                    evidence_ids=(),
                    confidence="high",
                )
            ],
        )
        targets = discover_evidence_closure_targets(
            ir=EvidenceIR(relationships=[relationship]),
            architecture=architecture,
            selection_details=[_detail("httpx/_client.py", "services")],
            eligible_internal_paths={"httpx/_exceptions.py"},
            target_roles={"httpx/_exceptions.py": "core_runtime"},
            primary_runtime_roots=(".",),
            depth=1,
        )
        self.assertEqual(targets, [])

    def test_repository_root_runtime_is_supported(self):
        relationship = make_relationship(
            source_file="api.py",
            source_symbol="public_api",
            source_line=3,
            target_file="service.py",
            target_symbol="service",
            relationship_type="invokes",
            evidence_type="resolved_internal_call",
            extraction_method="python_ast",
            evidence_text="service()",
        )
        architecture = SemanticArchitecture(
            profile="python_library",
            principal_flows=[
                PrincipalFlow(
                    flow_id="flow-root",
                    name="Public API",
                    type="library_or_runtime",
                    steps=(
                        FlowStep(
                            step_id="api",
                            label="API",
                            file="api.py",
                            symbol="public_api",
                            component_id="api",
                            external=False,
                        ),
                    ),
                    transitions=(),
                    completeness=0.5,
                    missing_evidence=(),
                    evidence_ids=(),
                    confidence="high",
                )
            ],
        )
        targets = discover_evidence_closure_targets(
            ir=EvidenceIR(relationships=[relationship]),
            architecture=architecture,
            selection_details=[_detail("api.py", "entry_point")],
            eligible_internal_paths={"service.py"},
            target_roles={"service.py": "services"},
            primary_runtime_roots=(".",),
            depth=1,
        )
        self.assertEqual([item["path"] for item in targets], ["service.py"])

    def test_eviction_ranking_preserves_orientation_flows_and_boundaries(self):
        database = make_relationship(
            source_file="apps/web/modules/data/repository.ts",
            source_symbol="findSurvey",
            source_line=8,
            external_target="database",
            relationship_type="database_read",
            evidence_type="recognized_database_api",
            extraction_method="typescript_static_call",
            evidence_text="db.survey.findUnique()",
        )
        route = make_relationship(
            source_file="apps/web/app/api/example/route.ts",
            source_symbol="export GET",
            source_line=3,
            target_file="apps/web/modules/api/example/route.ts",
            target_symbol="GET",
            relationship_type="route_registration",
            evidence_type="next_reexported_route_handler",
            extraction_method="typescript_static_reexport",
            evidence_text="export { GET };",
        )
        architecture = SemanticArchitecture(
            profile="nextjs_application",
            principal_flows=[_flow(evidence_id=route.evidence_id)],
        )
        selection = [
            _detail("README.md", "documentation", selection_pass=1),
            _detail("package.json", "manifest", selection_pass=1),
            _detail("apps/web/app/api/example/route.ts", "routes"),
            _detail("apps/web/modules/api/example/route.ts", "routes"),
            _detail("apps/web/modules/data/repository.ts", "data"),
            _detail("apps/web/modules/ui/components/editor/index.ts", "core_runtime"),
            _detail("apps/web/modules/shared/useful.ts", "core_runtime"),
        ]
        ir = EvidenceIR(relationships=[route, database])

        protected = protected_selection_paths(
            ir=ir,
            architecture=architecture,
            selection_details=selection,
        )
        self.assertTrue(
            {
                "README.md",
                "package.json",
                "apps/web/app/api/example/route.ts",
                "apps/web/modules/api/example/route.ts",
                "apps/web/modules/data/repository.ts",
            }.issubset(protected)
        )
        evictions = rank_evidence_closure_evictions(
            ir=ir,
            architecture=architecture,
            selection_details=selection,
        )
        self.assertEqual(
            evictions[0]["path"],
            "apps/web/modules/ui/components/editor/index.ts",
        )


if __name__ == "__main__":
    unittest.main()

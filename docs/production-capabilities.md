# Production capability contract — Phase 16A

Supported capabilities retain the existing repository understanding, product
surfaces, verified anchors, Important Files and Start Here. Parser-backed Code
Index ownership, deterministic factual lookup, exact file/symbol/re-export
resolution and genuine ambiguity clarification remain the source of truth.

Local code questions return the verified definition and a bounded, numbered
implementation excerpt (up to 24 lines and 6,000 characters). This is local
implementation context, not an explanation proving every execution outcome.
The response explicitly states that complete execution and callee effects are
not established. Its grounding is partial. Missing or unlicensed implementation
evidence returns a concise limitation with no sources. No model or semantic
planner completes a behavior answer. Arabic questions receive Arabic framing;
source code and identifiers remain unchanged.

Architecture answers require sufficient existing verified architecture evidence
under the existing mode and claim/citation validators. Missing coverage returns
a limitation; question-time speculative architecture closure is disconnected.
Surface selection, exclusions and exact citation ownership still apply.

## Isolated experiments

- The Phase 14 candidate remains disabled and has no production chat or Code
  Index import/call path. Its direct model tests remain historical experiments.
- Phase 15 CodeQL remains entirely in `.artifacts/phase15a-codeql-shadow`.
- The retired lexical/cardinality behavior-proof implementation lives in
  `backend/evaluation/legacy_behavior_proof.py`, imported only by regression tests.
- Behavior proof prompts, model proof completion, semantic slice construction
  and question-time behavior/architecture planner fallbacks were removed from
  production routing. Query-contract proof fields remain compatibility metadata;
  they no longer license execution claims.

Historical artifacts are preserved. No UI, Pinecone, deployment or schema change
is needed. There is no claim of complete static analysis, dynamic call resolution,
runtime exception propagation, scheduling, or cross-file execution proof.

## Validation

Run `backend/venv/Scripts/python.exe -m pytest tests -q -p no:cacheprovider`
from `backend`, and `npm.cmd test` from `frontend`. Run the offline historical
replay with `venv/Scripts/python.exe -m evaluation.production_capabilities_eval`
from `backend`. This replay uses existing frozen public snapshots and forbids
model, planner and external retrieval calls. It is a consolidation regression,
not a new blind behavior benchmark.

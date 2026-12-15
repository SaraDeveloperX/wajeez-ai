# Phase 14 semantic program model: design and implementation status

Goal: replace generated behavior inference with verified semantic program slices
for Python and JavaScript/TypeScript while preserving other query modes.

## Implemented candidate

`backend/app/analyzers/semantic_program_model.py` provides a language-neutral,
JSON-serializable model bound to a file path and SHA-256 source snapshot. Python
uses `ast`; JavaScript/TypeScript use the already installed Tree-sitter parsers.
Ranges include line numbers and UTF-8 byte columns. Named concrete definitions
have normal-flow graphs, branch predicates, guarded returns, assignments,
syntactic state writes, raise/throw statements, calls and module declarations.
Python overload exclusion recognizes imports from typing/typing_extensions;
TypeScript signatures without bodies do not become implementations.

Local references carry reaching-definition alternatives at joins, including an
explicit possibly-unbound alternative. This is lexical dataflow, not heap or
runtime type analysis. Calls record argument expressions. Unique same-module
top-level lexical targets can expand one level, with a four-function limit.
Shadowed, assigned, decorated and unsupported-expression calls do not expand.
Source and per-function node budgets fail closed.

The slicer supports typed node criteria and closes over controlling predicates
and reaching definitions. Production candidate acquisition currently requests
the full local operation slice; natural-language question-to-criterion binding
is not implemented. Slices therefore are conservative, not proven minimal.

`semantic_behavior_answers.py` renders source-owned operations and branch
predicates in English or Arabic. It never asks an LLM to interpret source.
Every operation and guard carries a source citation. The candidate chat branch
accepts only slices from the current acquisition, after scope filtering, with
matching symbol/path ownership and source/inventory definition ranges. Missing
semantic evidence cannot fall through to the old generated proof path.

## Validation and promotion gate

- Baseline focused regression suites: 76 passed before integration.
- Final expanded preserved-path suite plus candidate tests: 160 passed, two
  dependency deprecation warnings, 14.78 seconds. Candidate syntax/whitespace
  checks and `git diff --check` also passed.
- Candidate tests explicitly enable the model in-process and prohibit LLM use.
- `python -m evaluation.semantic_program_regressions` replays all 12 historical
  Phase 12F behavior questions through the production chat entrypoint using the
  frozen source transport and cached full repository indexes. Original source
  hashes and refs are checked. Historical artifacts remain untouched.
- Historical replay output: `.artifacts/phase14-semantic-program-model/historical-regressions.json`.
- All 12 responses remain partial. They cannot pass the complete behavior gate.
  Citation range/owner errors and execution errors were zero in this replay.
- Claim precision and usefulness are not scored by token matching or self-rated
  cardinality. Zero unsupported semantic claims has not been independently
  established.
- Fresh blind evaluation is withheld because behavior regressions have not
  passed. Historical replay is not described as fresh or blind.

`semantic_program_model.ENABLED` defaults to false. The candidate is not promoted
and does not replace the existing production behavior path. Consequently the
legacy proof helpers remain available until a semantic replacement passes the
required gates. Other modes incur no semantic parsing cost.

## Remaining implementation work

1. Model loops, break/continue, exception handlers, context managers and finally
   ordering as verified CFG operations rather than opaque unresolved barriers.
2. Lower short-circuit and conditional expressions, async/generator execution,
   anonymous functions and conditional definitions into explicit semantics.
3. Resolve lexical environments completely, including imports/exports across
   permitted files, receiver types, aliases and callable identity; represent
   dynamic dispatch and possible exceptions without guessing.
4. Add heap/state effects and precise expression read/write sets. Current JS
   identifier sets are conservative and are not compiler type-checker bindings.
5. Bind questions to typed semantic outcomes and produce useful, minimal slices
   whose requested obligations can actually be proved. Current output is an
   operation listing and does not meet the requested explanation quality.
6. Pass the historical behavior regressions, freeze a genuinely fresh behavior
   set and production hashes, then run the single blind evaluation and audit
   claims, usefulness, exact citations, symbols and scope independently.
7. Only after acceptance, enable the semantic path and remove the retired
   lexical/cardinality proof implementation and its obsolete compatibility tests.

Verdict: SEMANTIC PROGRAM MODEL BLOCKED. This is a disabled implementation
candidate, not completion of Phase 14.

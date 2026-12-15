# Phase 16B implementation plan

**Goal:** Reduce deterministic repeated work while preserving `docs/production-capabilities.md` exactly.

**Architecture:** Pin acquisition to a resolved immutable commit. Use a bounded process-local cache for orientation maps, source acquisition and syntax extraction, keyed by repository, commit, scope, pipeline fingerprint and complete function inputs. Keep all downstream selection, evidence validation, grounding and response projection live. Harden the existing persistent Code Index cache with integrity checking, complete-only reuse, atomic writes and byte/count bounds.

**Constraints:** Preserve the existing dirty workspace. No intelligence features, agents, semantic analyzer changes, UI changes, Pinecone changes, commits, pushes or deployment. Execute inline, as explicitly requested.

- [x] Add focused failure-first tests for cache identity, mutation/corruption isolation, limits and failed acquisition.
- [x] Implement cache primitives in `backend/app/services/analysis_cache.py`, then integrate only deterministic pre-validation operations.
- [x] Resolve a commit in GitHub tree acquisition and pass it through analysis source reads and index handles; do not cache mutable refs.
- [x] Bound and integrity-protect persistent indexes; reject incomplete and incompatible build reuse.
- [x] Add offline production-workflow cold/warm and preliminary/selected-surface parity measurements, including Code Index build/load and storage.
- [x] Run focused regressions, inspect the final changes, and run one full backend/frontend validation plus the Phase 16A historical replay at the end.

Memory-only source storage avoids new on-disk source retention and infrastructure. A distributed cache and cached final answers are intentionally outside this phase. Cache lookup failures always recompute; quotas and authorization stay ahead of cache use. Exact-input memoization applies before existing validators, so cached syntax records never constitute permission to issue claims.

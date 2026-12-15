# Phase 16B: performance and caching

The Phase 16A contract in `production-capabilities.md` is unchanged. Cache hits
do not skip surface selection, acquisition budgets, evidence/semantic-contract
validation, result projection, query scope, or claim/citation grounding.

## Architecture and identity

GitHub metadata and public visibility are checked on each analysis. The default
branch is resolved to a full immutable commit before acquiring its recursive
tree. Every source read and Code Index handle uses that commit. Chat reopens a
descriptor using its repository-matching immutable ref, rather than the current
branch. Missing or mutable refs cannot select the most recent cache entry.

Process-local memoization keys contain operation, canonical repository, full
commit, scope, pipeline fingerprint and a digest of every function input.
Repository-wide maps and source reads use shared scope `*`; Python/JavaScript
extraction uses the selected surface. The repository-wide Code Index uses its
repository, commit, pipeline fingerprint and complete inventory fingerprint;
the existing permitted-path filter still isolates each selected surface.

The pipeline fingerprint combines Phase 16B's explicit version, backend Python
sources, requirements, Python/parser package versions and relevant Wajeez
configuration. Code fingerprinting occurs once per worker; deploy/reload must
restart workers. No branch alias or previous pipeline cache is migrated.

## What is reused

- Full-tree orientation maps, including manifest-derived product-surface
  discovery. The preliminary and selected-surface requests share these maps.
- Successful, bounded, UTF-8 analysis source reads, in memory only, identified
  by path and exact acquisition limit. Download failures are never cached.
- Exact-input Python and JavaScript extraction records. Evidence IR and its
  existing semantic/evidence validators run again on every request.
- The parser-backed repository-wide Code Index, stored as compressed JSON
  structural metadata. Whole-index source bodies and individual parser results
  are not additionally cached: this avoids duplicating cold work and storage.

Final responses, chat answers, grounding decisions, selected-surface decisions,
and complete analysis workflows are not memoized. Caller-supplied inline index
objects remain request-local and cannot populate the shared index registry.

## Limits and failure behavior

| Store | Limit | Retention / eviction |
| --- | --- | --- |
| Orientation, source and extraction memory | 64 MiB accounted retained objects, 1,024 entries per worker | 30-minute TTL and LRU |
| Index handle memory | 64 MiB accounted retained objects, 12 entries per worker | 30-minute TTL and LRU |
| Persistent compressed indexes | 256 MiB payload, 64 entries per directory | 24-hour TTL and oldest-write eviction |
| Individual persistent index | 64 MiB compressed and expanded envelope | Oversized entries bypass persistence |

Memory size includes recursively measured objects, keys and a per-entry
overhead allowance; it is not a limit on total Python RSS or transient analysis
allocations. Disk storage also uses a one-byte advisory lock file. Atomic
temporary writes are reserved within the payload budget; orphan temporary files
are removed under the same process/thread-safe lock on the next cache access.

Memory returns independent copies with checksum verification. Persistent loads
check bounded decompression, JSON integrity, pipeline, index format, repository,
ref and expected container types. Analysis reuse additionally requires a complete
index, matching inventory and a non-truncated tree. Partial builds recompute.
Corruption, incompatible versions, eviction, contention and storage errors are
cache misses; they do not fail the underlying analysis. In-process partial
handles retain the existing partial-evidence behavior without becoming build
cache hits.

`WAJEEZ_ANALYSIS_CACHE_ENABLED=false` disables analysis reuse and persistence.
The in-process index handle registry still supports the newly returned handles.
`WAJEEZ_CODE_INDEX_DIR` selects the dedicated index cache directory; the default
is the system temporary directory's `wajeez-code-index-v16b`. This phase adds no
external service, package dependency, model call, or Pinecone operation.

## Observability and measurement

Every analysis logs `analysis_cache` with aggregate operation hits/misses,
evictions, corruption/errors, entry counts, accounted memory and disk bytes.
Index handles retain build/load timing and cache-hit diagnostics. The log uses
the existing production analysis logger; it contains no source or credential.

Run from `backend`:

```text
venv/Scripts/python.exe -m evaluation.performance_caching_eval
```

The offline replay reads Git objects at the existing immutable anyio, ajv and
date-fns public snapshot commits. A synthetic two-service fixture exercises both
surface choices and verifies that no other surface's deep TypeScript files are
returned. All HTTP requests use an in-process transport, which rejects any
unrecognized host/path or unpinned source acquisition. Initial Pinecone indexing
is disabled in the evaluation process only. These are local performance and
contract-regression measurements, not production network latency estimates.

Raw uncached/cold/warm responses, selected-surface responses and measurements
are saved under `.artifacts/phase16b-performance-caching`. Correctness comparison
excludes only index operational metrics and ingestion stage timings; all
capability, selection, evidence, coverage, warning and presentation fields must
match exactly. Timings include cache work, validation and response construction;
snapshot loading is excluded. Network latency, live GitHub rate limits, process
restart, and multi-worker throughput are not measured.

The remaining repeated costs are fresh GitHub metadata/commit/tree requests,
validation, anchor/architecture derivation and result projection. Memory caches
are worker-local; workers may duplicate cold computations. Successful complete
indexes can be shared through the bounded cache directory.

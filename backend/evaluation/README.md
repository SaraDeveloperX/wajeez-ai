# Wajeez accuracy evaluation

This harness compares identical immutable public repository snapshots before and
after pipeline changes. It measures path validity, evidence-based file
selection, entry-point and stack detection, reading-path usefulness,
architecture evidence, unsupported claims, grounded chat sources, context and
payload sizes, and latency.

The resolved-repository manifest pins Git commit SHAs. Resolve it once, review
the expected paths, snapshot the trees, and use explicit content modes so cached
latency is never mixed with live-network latency:

```powershell
cd backend
& .\venv\Scripts\python.exe evaluation\accuracy_eval.py resolve
& .\venv\Scripts\python.exe evaluation\accuracy_eval.py snapshot
& .\venv\Scripts\python.exe evaluation\accuracy_eval.py run --label baseline --content-mode live
& .\venv\Scripts\python.exe evaluation\accuracy_eval.py run --label after_live --content-mode live
& .\venv\Scripts\python.exe evaluation\accuracy_eval.py run --label after_cache_fill --content-mode cache-fill
& .\venv\Scripts\python.exe evaluation\accuracy_eval.py run --label after_cached --content-mode cache-only
& .\venv\Scripts\python.exe evaluation\compare_results.py --baseline baseline --after after_live --output comparison
```

`live` bypasses the content cache. `cache-fill` fetches missing immutable
content, and `cache-only` never falls back to repository content network calls.
Artifacts record mode, hits, misses, and live requests. Cache timings are
reported separately and are not evidence of production latency improvement.

`run` disables initial Pinecone indexing only inside the evaluation process.
Chat uses the production chat orchestration with a deterministic local search
adapter over the selected file chunks, so evaluation cannot delete or replace
the configured external index. Live LLM calls still use the configured model.

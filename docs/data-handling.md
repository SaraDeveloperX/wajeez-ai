# Data handling and deployment safeguards

This document describes the source code and configuration in the open-source
edition. It is not a privacy policy for a particular hosted service or a
statement that any live deployment has been audited.

## Data flow and retention

| Component | Data handled | Retention and limitations |
| --- | --- | --- |
| GitHub | Public repository identity, file tree and selected source files | Requests use the configured GitHub credential if applicable. The credential must not have access to private repositories. |
| OpenAI API | Selected repository evidence, prompt context and questions; source text sent for embeddings when enabled | Requests go to chat completions and embeddings. Provider-side retention is subject to the operator's account settings and applicable terms; this source does not establish a deletion guarantee. |
| Pinecone | Embeddings and metadata, including chunk text, repository and file identifiers | Optional initial indexing is disabled by default. Existing vector retrieval is repository-scoped, not guaranteed commit-isolated. The operator must manage deletion and retention. Do not reuse a production index for testing. |
| Supabase | Authentication, user-linked history, evidence bundles and quota records | Pending Ask evidence has a 24-hour expiry; retained History evidence has no fixed expiry and is linked to the saved history. SQL triggers and cleanup are intended to remove unlinked or expired evidence. Verify migrations and deletion behavior against an isolated database. |
| Local cache | Cached repository analysis/index artifacts and, in non-production fallback, Ask evidence | Index cache TTL is 24 hours; expiration does not prove immediate physical deletion. Protect cache directories and backups. |
| Guest session | Opaque Ask session cookie; server-side hashed session identity | Cookie is HttpOnly; Secure is required outside local HTTP. |
| Quotas and logs | Request metadata, IP-derived quota identifiers and operational events | Shared analysis quotas use a configured IP hash secret. Chat limits are process-local. Logs and quota retention are deployment-specific. Do not treat a hash as anonymous data. |

Public GitHub repositories can still contain sensitive or copyrighted material.
Do not submit private repositories, secrets, personal data or code without the
necessary rights. Public visibility does not establish a right to redistribute
or send source to external services.

## Safe evaluation configuration

- Use a dedicated development Supabase project, a separate empty Pinecone index,
  and development-only API credentials. Never copy production user data.
- Keep `ENABLE_INITIAL_INDEXING=false` and omit Pinecone credentials if evaluating
  without vector retrieval. Do not share an index with a production installation.
- Keep GitHub credentials limited to public repositories. Never grant access
  to private source for this application's public-repository workflow.
- Configure HTTPS, exact CORS origins, trusted proxy settings, authentication
  and quota secrets. Keep secrets out of frontend public variables and logs.
- Apply database migrations in order. Test two isolated accounts for cross-user
  reads/writes and evidence-handle reuse. Verify guest isolation, History deletion,
  account deletion, expiry cleanup, and behavior when the quota store is down.
- Verify end-to-end sign-in, Analyze, Ask and History with synthetic/public data.
- Before a hosted multi-worker deployment, implement shared chat rate limiting,
  per-revision vector isolation and a documented deletion/retention procedure.
- Publish operator-specific privacy disclosures before accepting real users.

## Known limits

Automated CI covers regression tests, build, dependency audits and source
secret scanning. It does not establish correctness of live RLS configuration,
provider retention, production infrastructure or all access-control paths.
The source release is intended for evaluation and contribution, not a
certification of production security. Report suspected security issues privately
as described in [SECURITY.md](../SECURITY.md).

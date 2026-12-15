# Isolated staging release handoff

Prepared locally from HEAD `150618f40e5fbcf781732545058d945e209d5bc3` on
`wajeez-staging`. All pre-existing working files are preserved. The branch is
uncommitted and unpublished; its current commit alone does not contain the
pending release. No hosted setting, environment value or database was changed.

The exact payload and changed-file allowlist are recorded in the local
`.artifacts/staging-release/manifest.json`, `payload.txt` and `include.txt`.
An environment-free candidate is assembled under
`.artifacts/staging-release/candidate`; verification logs stay outside the
payload. Approved analysis, Results projection, Ask retrieval/persistence,
session security, API proxy, tests and migrations are included. Independent
landing edits, README rewrite, planning notes, old deployment drafts and all
environment files are excluded from this payload and remain untouched locally.
Brand icons/fonts are product assets, not screenshots.

## Production isolation gates

Read-only Render inventory on 2026-10-09 shows the existing `wajeez` service
on `staging-polish`, auto-deploy disabled, and no `wajeez-staging` service.
The new [Render staging draft](render.staging.yaml.draft) names only a new
staging service, the `wajeez-staging` branch, and disabled automatic deploys.
It does not update the existing service, attach production environment groups,
run migrations or create a database. Applying it starts an initial deployment;
do not apply it without separate approval. Review shared free-instance/billing
limits before creating a service.

The connected Vercel inventory exposes one Wajeez project named
`wajeez-staging`; it already has a READY production-target deployment and the
`wajeez-staging-two.vercel.app` alias. A staging name does not establish
isolation. The available project read omits Git branch deployment controls and
Fluid compute settings. Before publishing, verify the existing project's
production branch and exclude `wajeez-staging` from its automatic Git builds.
Choose/approve a distinct staging project, or explicitly establish that this
existing project is safe to use and cannot affect the live frontend. Ensure no
deploy hook, CI workflow or automatic promotion targets production. No local
Vercel project link is copied into the release.

Confirm the intended isolated Supabase staging project
`fvkxxglqhpawsqaucaie`, identified by the prior hosting inventory; never use
production's `sdeoskubpnejmqoajabj`. The release does not inspect a live ledger
or assume migrations have been applied.

## Runtime and configuration gates

Vercel requires Next.js Node runtime (the connected project reports Node 24.x),
platform system variables available at runtime, and permission for a
120-second Analyze function. The route explicitly exports `maxDuration=120`;
Ask exports 60. Proxy deadlines are 110/55 seconds. Fluid compute supports this
duration, but the actual project setting remains unverified. A runtime capped
at 60 seconds is incompatible; do not shorten the route as a workaround.
Verify deployed function metadata after the separately authorized staging
deployment. Payload bounds are 1 MiB requests and 4,000,000-byte responses,
below Vercel's 4.5 MB limit; inspect a saved Results response before rollout.

Staging configuration names (values must be entered only in provider settings):

- Vercel: `NEXT_PUBLIC_USE_API_PROXY`, `WAJEEZ_API_UPSTREAM_URL`,
  `WAJEEZ_API_PROXY_SECRET`, `NEXT_PUBLIC_SUPABASE_URL`,
  `NEXT_PUBLIC_SUPABASE_ANON_KEY`, `NEXT_PUBLIC_SITE_URL`,
  `NEXT_PUBLIC_ALLOW_INDEXING`. Preserve any necessary existing configuration.
- Render: matching `WAJEEZ_API_PROXY_SECRET`, exact `CORS_ORIGINS`,
  `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY`, `SUPABASE_JWT_SECRET`,
  `RATE_LIMIT_IP_HASH_SECRET`, `OPENAI_API_KEY`, and the non-secret runtime/quota
  names in the draft. Initial vector indexing stays disabled; vector provider
  settings are optional and must be isolated if later enabled.
- `VERCEL` must come from Vercel, never a manually supplied trust flag.
  Configure staging OAuth redirect/callback allowlists for the approved origin.

## Later execution, requiring separate authorization

1. Verify the manifest hashes and green validation report. Review only the
   allowlisted delta for a later commit/push; never use blanket `git add .`.
   Keep excluded work and diagnostics outside that commit.
2. Establish the hosting branch/build isolation above before publishing. Use
   separate staging credentials and a staging-only proxy key. Record staging
   configuration and previous versions privately for rollback.
3. Back up staging History/evidence and inspect its migration ledger/catalog.
   Follow [the ledger-aware migration rehearsal](../phase42a-staging-migrations.md).
   Apply only missing dependencies/versions after a successful rehearsal;
   preserve the immutable original Ask migration and use the forward retention
   version. No production SQL belongs in this procedure.
4. Deploy compatible code to the isolated hosts with proxy activation
   coordinated as described in [the proxy runbook](same-origin-api-proxy.md).
   Rebuild the frontend when enabling its public proxy flag; backend key
   activation rejects unsigned API writes. No automatic Analyze retries.
5. Test real OAuth and guest browser sessions, Analyze -> Results -> Ask ->
   History -> reopen -> Ask, worker restart and two-worker persistence,
   quota/CSRF/IP isolation, retention/deletion, recoverable storage failures,
   and timeouts using the controlled staging test plan. Local fixtures are not
   evidence of deployed Supabase or Vercel behavior.
6. Roll back application versions and proxy activation together on staging.
   Keep secured database tables, retained evidence and History data; do not
   drop tables or rewrite the migration ledger. A transport rollback may need
   a fresh guest session and must never automatically re-run Analyze.

References: [Vercel duration](https://vercel.com/docs/functions/configuring-functions/duration),
[Vercel function limits](https://vercel.com/docs/functions/limitations).

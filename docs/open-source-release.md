# Public release checklist

Scope: release preparation from the newer `wajeez-staging` branch. This is a
working checklist, not a claim that the application is secure or production-ready.

## Required before public visibility

- [x] The independent source-only repository passed the configured history and
      source Gitleaks checks. This is not a guarantee that all possible secrets
      or binary data have been detected.
- [x] Independent CI passed dependency installation, regression suites, build
      and dependency audits (run 49485617922). Recheck after code changes.
- [ ] Verify private-repository denial across Analyze, legacy Ask, persistent Ask,
      raw content, and cached/indexed data. Use mock or synthetic private data.
      Configure a GitHub token with no private repository access. The raw-download
      and authenticated-tree protections are defense in depth, not proof of
      complete access isolation.
- [ ] Verify request size, ingress timeouts, shared chat rate limits, global cost
      controls, and behavior when quota or authentication services are unavailable.
- [ ] Bind Pinecone vector IDs, query filters and deletion to an immutable commit
      and pipeline version. Plan cache invalidation and stale-public-content
      retention before changing the vector schema.
- [ ] Verify Supabase RLS and cross-user access using two isolated test identities.
- [x] Maintainer confirmed ownership and permission to license the original code.
      MIT license added to the release candidate.
- [x] Remove original font binaries and original graphic assets from the candidate
      tree; use system fonts and replacement SVG wordmarks/icon.
- [x] Imported the verified source snapshot into a separate private repository
      (`wajeez-ai`) without importing the original Git history. Do not make the
      original repository public: removed assets remain in its Git history.
- [x] Document source-level data flows, retention and safe evaluation settings
      in [data-handling.md](data-handling.md).
- [ ] Verify deployment-specific privacy disclosures, retention and deletion
      for real users and provider accounts.
- [x] Add a contributor code of conduct.
- [ ] Enable a private vulnerability reporting channel in repository settings.
- [ ] Verify a clean end-to-end sign-in → Analyze → Ask → History flow on an
      isolated test deployment, not production.
- [ ] Obtain the maintainer's explicit approval before making the repository
      public, merging into existing branches, or publishing a release.

## Verification commands

Run from a disposable clone with no production credentials:

```sh
gitleaks git --redact --log-opts="--all" .
cd backend
python -m pip install -r requirements.txt pytest pip-audit
python -m pytest tests -q
python -m pip_audit -r requirements.txt --strict
cd ../frontend
npm ci
npm test
npm run lint
npm run build
npm audit --audit-level=high
```

## Codex for OSS application

A public, properly licensed repository and accurate description of the
maintainer's role and real project adoption are prerequisites for a credible
application. Do not fabricate usage, stars, contributors, or development dates.
Check current official program requirements before applying:
https://openai.com/form/codex-for-oss/

No application is submitted by this checklist.

## Snapshot handoff

The release workflow exports a source-only ZIP from the verified candidate commit using `git archive`. It excludes Git history by construction, checks for font binaries and non-approved graphic assets, scans the extracted source, and stores the ZIP as a private Actions artifact. This is not a public release. Import into a separate empty private repository, make a fresh initial commit, rerun checks, review unresolved gates, and obtain approval before public visibility.

The separate repository now owns its independent CI configuration. Its source snapshot passed the original candidate checks; repeat all checks on the new repository's own main branch before public visibility.

## Source publication versus hosted deployment

A source-only publication does not deploy the application or authorize changes to
its production services. Unchecked runtime, privacy and isolation items remain
open; they must be resolved before describing a hosted deployment as verified
or production-ready. Keep the original repository private. Public visibility
of the separate source edition requires the maintainer's explicit approval.

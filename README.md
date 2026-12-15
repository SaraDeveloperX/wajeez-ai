# Wajeez

Understand a public GitHub repository and ask questions grounded in its source code.

Wajeez explains projects, surfaces important architecture and files, and helps you find where to start reading.

## What Wajeez does

- **Understand** — get a repository overview and its main parts.
- **Ask** — ask about the code, with source references when evidence is available.
- **Explore** — inspect the Project Map, important files, technology roles, and reading path.

## How it works

GitHub repository → repository mapping and scope → parser-backed Code Index → verified evidence and relationships → repository understanding → Understand / Ask / Explore.

The backend fetches metadata, the default-branch tree, and a bounded selection of readable files. It indexes supported code and builds evidence-backed results. Ambiguous repositories can prompt a scope choice.

Wajeez does not run the repository or prove complete runtime behavior. Answers distinguish available evidence from what could not be verified.

<!-- Future Figma visual: How Wajeez works. Brief: docs/visual-briefs.md#how-wajeez-works -->

## Product walkthrough

Paste a repository URL → analyze → review Results → explore → ask a question. Sign in with GitHub to save analyses and reopen them from History.

**Product preview — coming later:** a real Results screen showing Understand, Ask, and Explore. [Visual brief](docs/visual-briefs.md#product-preview).

## Architecture

The **Next.js frontend** presents results, manages authentication, and saves/restores snapshots. It calls **FastAPI** for analysis and Ask requests.

Repository analysis and the **Code Index** supply scoped evidence to **Ask**, which combines deterministic lookups, retrieval, and grounding checks. **OpenAI** supports summaries, embeddings, and generated answers; **Pinecone** stores/retrieves indexed chunks when configured. **Supabase** provides authentication, Postgres persistence, row-level access control, and shared quotas.

**Architecture visual — coming later.** [Visual brief](docs/visual-briefs.md#technical-architecture).

```text
frontend/            Next.js app, UI, assets, and tests
backend/app/         API, analyzers, schemas, and services
backend/tests/       Backend regression tests
backend/evaluation/  Offline evaluation tools
supabase/migrations/ Database schema and access policies
docs/               Capability notes and visual briefs
```

## Core capabilities

- Parser-backed file and symbol lookup, including source locations.
- Scope-aware architecture relationships and evidence references.
- Clarification when a code question has multiple possible targets.
- Saved analysis snapshots that retain repository context for Ask.

See the [supported capability boundaries](docs/production-capabilities.md).

## Tech stack

- **Interface:** Next.js, React, TypeScript, Tailwind CSS, React Flow, GSAP.
- **API and analysis:** Python, FastAPI, Pydantic, Tree-sitter.
- **Identity and data:** Supabase Auth/Postgres, Pinecone.
- **Models:** OpenAI for language generation and embeddings.

## Run locally

Prerequisites: Node.js 22.18+ and npm, Python 3.10+, and configured Supabase, OpenAI, and Pinecone services for the full workflow.

Copy `backend/.env.example` to `backend/.env` and `frontend/.env.example` to `frontend/.env.local`. Apply [migrations](supabase/migrations) in order; enable GitHub OAuth and allow the frontend's `/auth/callback` URL. Configure a Pinecone dense index for `text-embedding-3-small` (1536 dimensions).

**Backend** — from `backend/`:

```sh
python -m venv .venv
# Activate .venv for your shell, then:
python -m pip install -r requirements.txt
python -m uvicorn app.main:app --reload --port 8000
```

**Frontend** — in another terminal, from `frontend/`:

```sh
npm ci
npm run dev
```

Open `http://localhost:3000`. Point the frontend API origin at the backend and allow the frontend origin in backend CORS.

Environment names for the full workflow:

- **Frontend:** `NEXT_PUBLIC_API_URL`, `NEXT_PUBLIC_SUPABASE_URL`, `NEXT_PUBLIC_SUPABASE_ANON_KEY`, `NEXT_PUBLIC_SITE_URL`, `NEXT_PUBLIC_ALLOW_INDEXING`.
- **Backend:** `OPENAI_API_KEY`, `PINECONE_API_KEY`, `PINECONE_HOST`, `SUPABASE_URL`, `SUPABASE_JWT_SECRET`, `SUPABASE_SERVICE_ROLE_KEY`, `CORS_ORIGINS`, `RATE_LIMIT_IP_HASH_SECRET`.
- **Runtime controls:** `ENVIRONMENT`, `REQUIRE_AUTH`, `RATE_LIMIT_ENABLED`, `ENABLE_INITIAL_INDEXING`; optional `GITHUB_TOKEN`. See the templates for quota and timeout controls. Keep backend secrets out of public frontend variables.

## Security and release preparation

Wajeez is intended for public GitHub repositories only. If you configure `GITHUB_TOKEN`, use a dedicated, least-privilege token with no access to private repositories. Do not put server secrets in `NEXT_PUBLIC_*` settings. API write requests are capped at 8 MiB before JSON parsing; configure equivalent limits and timeouts at the ingress as well.

See [security reporting](SECURITY.md), [contribution guidance](CONTRIBUTING.md), and the [public release checklist](docs/open-source-release.md). This release candidate uses system fonts and replacement wordmarks; original font and branding assets are not included in the public-source snapshot. Publication is subject to maintainer approval.

## Data handling and deployment

Read the [data handling and deployment safeguards](docs/data-handling.md) before connecting external services. Use isolated development credentials and review the known limitations before hosting the application for real users. Automated CI is not a production security certification.

## Status

Actively developed. Production release requires configured services and a verified authentication → analysis → Ask → History flow.

## License

Wajeez's original source code is available under the [MIT License](LICENSE). Third-party dependencies retain their own licenses. The MIT license does not grant rights in third-party repositories analyzed by Wajeez or third-party trademarks. See [third-party notices](THIRD_PARTY_NOTICES.md).

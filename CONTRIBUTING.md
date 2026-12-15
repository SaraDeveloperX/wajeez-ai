# Contributing to Wajeez

Wajeez combines repository parsing, scoped evidence, retrieval, and grounded
answers. The project's original source code is licensed under MIT. Publication
is still awaiting maintainer approval. Do not submit third-party or proprietary
code without authorization.

## Local development

Follow the setup in [README.md](README.md). Use your own development credentials
and a non-production Supabase project. Do not commit environment files or tokens.

For the backend, from `backend/`, install the requirements and pytest in a
virtual environment and run `python -m pytest tests -q`. From `frontend/`,
run `npm ci`, `npm test`, `npm run lint`, and `npm run build`.
Use synthetic fixtures or public repositories for evaluation.

## Change guidelines

- Keep pull requests focused. Explain the problem, approach, tests, and limitations.
- Preserve evidence provenance and repository/commit boundaries.
- Add regression tests for analysis, retrieval, authentication, and UI changes.
- Do not claim complete runtime analysis from static source evidence.
- Do not change public deployment settings or include production data in tests.
- Report security issues privately as described in [SECURITY.md](SECURITY.md).

By submitting a contribution, you agree to license your contribution under the
project's MIT license and confirm you have the rights to do so.

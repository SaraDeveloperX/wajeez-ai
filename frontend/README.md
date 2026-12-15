# Wajeez Frontend

Next.js frontend for Wajeez, the public GitHub repository analyzer.

## Commands

```bash
npm run dev
npm run lint
npm run test:auth
npm run build
npm run start
```

## Required Environment Variables

Create `frontend/.env.local` from `frontend/.env.example` for local development. Production deployments must define the same variables in the hosting platform.

| Variable | Required | Purpose |
| --- | --- | --- |
| `NEXT_PUBLIC_SUPABASE_URL` | Yes | Supabase project URL used by the browser client. |
| `NEXT_PUBLIC_SUPABASE_ANON_KEY` | Yes | Public Supabase anon key used by the browser client. |
| `NEXT_PUBLIC_API_URL` | Yes | Public backend API origin. Do not leave this unset in production. |
| `NEXT_PUBLIC_SITE_URL` | Yes for production metadata | Public frontend origin used for canonical, Open Graph, Twitter, robots, and sitemap URLs. |
| `NEXT_PUBLIC_ALLOW_INDEXING` | Yes for production indexing | Set to `true` only on the final public production domain. Keep `false` for staging. |

Do not put backend-only secrets in `NEXT_PUBLIC_*` variables. Public variables are included in the browser bundle.

## Notes

- The app interface is English-only and uses system fonts in the public-source candidate. No separately licensed font binaries are required.
- `NEXT_PUBLIC_API_URL` must point to a reachable FastAPI backend with matching `CORS_ORIGINS`.
- If `NEXT_PUBLIC_SITE_URL` is missing, Next.js falls back to localhost for metadata resolution and the deployment is not production-ready.

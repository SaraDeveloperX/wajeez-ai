# Approved same-origin API transport

The selected topology is browser → the existing Vercel Next.js `/api/analyze`
and `/api/chat` routes → the approved Render backend. No custom domains are
required. This change is prepared locally; nothing has been deployed or
configured. Repository analysis, Results, Ask retrieval, Supabase OAuth and
History SDK access remain unchanged.

## Required staging configuration

Set these names only in the explicitly confirmed staging project/service:

| Target | Name | Contract |
| --- | --- | --- |
| Vercel staging build/server | `NEXT_PUBLIC_USE_API_PROXY` | `true` enables relative browser API paths and the proxy routes. Rebuild after changing this public build-time flag. |
| Vercel staging server only | `WAJEEZ_API_UPSTREAM_URL` | Exact approved HTTPS Render origin ending in `.onrender.com`; no port, path, query, fragment or credentials. |
| Vercel staging server only | `WAJEEZ_API_PROXY_SECRET` | Fresh random 32-byte key represented as 64 lowercase hexadecimal characters. Never prefix it with `NEXT_PUBLIC_` or put it in frontend code. |
| Render staging server only | `WAJEEZ_API_PROXY_SECRET` | The matching key. Once configured, unsafe API requests must have a valid proxy signature; direct API clients use the Vercel API routes. |
| Render staging | `CORS_ORIGINS` | Exact approved Vercel frontend origins, including the origin used by OAuth/browser tests; retain existing Origin protection. |

`VERCEL` is platform-provided. Confirm the staging project's access to Vercel
system environment variables is enabled, so it is available at runtime. Never
set it manually to make another host trust forwarding headers. Production IP comes only from Vercel's managed
`x-vercel-forwarded-for`; absent, malformed or multiple addresses fail closed.
Local nonproduction loopback tests use a fixed loopback identity, never a
client-selected forwarding header. Existing auth, persistent quota and evidence
storage configuration must remain intact. Do not reuse JWT, provider or quota
hash keys as the new proxy secret.

The old `NEXT_PUBLIC_API_URL` transport remains unchanged when the proxy flag is
unset or false. It is not used by browser Analyze/Ask when proxy mode is enabled.
OAuth continues to use the initiating frontend origin and existing Supabase
configuration; no OAuth token exchange is proxied through Render.

Confirm the staging Vercel function settings support the Analyze route's
120-second maximum duration (for example, Fluid compute). Ask uses 60 seconds.
The transport deadlines are 110 and 55 seconds; browser deadlines stay at 120
and 60 seconds. Request/response bounds are 1 MiB/4,000,000 bytes. Reuse a saved
analysis to check its response size; no new analysis is necessary for preflight.

## Security contract

- Proxy Origin/Referer/fetch metadata is checked before body reads or forwarding.
  Browser cookies require same-origin provenance; cookie-free nonbrowser Bearer
  clients retain backend authentication.
- HMAC binds method, exact path, IP, body digest, Content-Type, browser provenance
  and credential hashes. Render verifies it before guest session creation,
  quotas or API side effects, and verifies the bounded body before trusting IP.
  Arbitrary client forwarding and proxy-envelope headers are discarded.
- Guest cookies are relayed only as host-only `Secure`, `HttpOnly`,
  `SameSite=Lax`, `Path=/api`, with at most 24 hours' cookie lifetime. Other
  frontend cookies are never forwarded to Render. Saved History evidence
  retention is unchanged.
- Authorization remains the existing user's Bearer JWT. No service-role key or
  provider credential crosses into browser responses. API responses are uncached;
  redirects are not followed, transport failures are generic, and safe JSON
  backend statuses and `Retry-After` are preserved. There are no automatic retries.
- TLS protects server-to-server headers. Fresh timestamps bound signatures to
  60 seconds; nonce uniqueness is not a distributed replay-cache guarantee. Do
  not log envelopes, cookies, authorization or keys. Coordinate key rotation.

## Controlled staging activation and verification

1. Confirm the intended staging Vercel project, Render service and existing
   persistence target. The earlier hosting inventory alone does not establish
   isolation from production. Record current staging versions/configuration
   names without printing credentials.
2. Review/deploy the prepared backend and frontend code to staging with proxy
   mode still disabled. Confirm duration support and existing auth/quota/storage
   readiness. This is a manual future step, not authorization to deploy now.
3. During a controlled staging activation window, configure matching server-only
   keys and fixed upstream, exact backend origins, then rebuild/enable the
   staging frontend proxy flag. Backend key activation deliberately rejects
   unsigned writes; coordinate the transition so stale clients fail safely.
4. Verify on Vercel ingress that forged `X-Forwarded-For`, `Forwarded`, `X-Real-IP`
   and proxy-envelope headers cannot select the forwarded identity. Test two
   independent backend workers. Confirm unsigned direct Render requests and
   tampered signatures fail before quotas; valid JWTs and existing 429 limits
   still work.
5. In Chrome Incognito, Safari and Firefox, test guest Analyze → Ask → reload →
   Ask, separate profiles on the same IP, an IP change within one session, and
   cross-origin rejection. Check host-only/Secure/HttpOnly/Lax cookies without
   exposing their values. Normal UI Analyze is single-flight; simultaneous
   first-ever cold-session requests across tabs retain the existing session
   minting race and are not claimed as solved by this transport change.
6. Test real OAuth → Analyze → Ask → History → reopen → Ask → sign out. Check
   auth failures, quota 429s, persistence 503s, slow/disconnected requests and
   response size bounds. A timeout after quota acquisition can still consume
   that attempt; retries must be explicit user actions.

Rollback is a coordinated staging transport/configuration rollback: restore
the prior frontend flag/build and backend proxy-key state together during a
controlled window. Preserve database/evidence/History data. A cookie issued on
the frontend host cannot become a direct Render cookie; a rollback may require
an explicit new guest session, with no automatic Analyze retry. Do not change
production deployments or configuration as part of this task.

References: [Vercel managed request headers](https://vercel.com/docs/headers/request-headers),
[Vercel system variables](https://vercel.com/docs/environment-variables/system-environment-variables),
[Vercel function duration](https://vercel.com/docs/functions/configuring-functions/duration),
[Vercel payload limits](https://vercel.com/docs/functions/limitations).

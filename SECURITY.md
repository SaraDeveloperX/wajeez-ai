# Security policy

Wajeez is designed to analyze public GitHub repositories. Never submit private
source code, credentials, or personal information to an analysis or Ask request.

## Reporting a vulnerability

Please contact the repository maintainer privately. Once private vulnerability
reporting is enabled on GitHub, use the repository's Security tab to submit a
report. If it is not available, request a private reporting channel from the
maintainer without including vulnerability details in a public issue.

Include the affected revision, a concise description, impact, reproduction
steps using synthetic/public data, and any proposed mitigation. Do not include
real API keys, user records, or private repository contents. Do not test on
systems or accounts without permission.

There is no published support or remediation SLA yet.

## Self-hosting

- Use least-privilege GitHub credentials that cannot access private repositories.
- Keep Supabase service-role keys, model keys, and signing secrets server-side.
- Use exact HTTPS origins and correctly configured trusted proxy settings.
- Keep authentication, quotas, and storage policies enabled in production.
- Enforce body limits and timeouts at ingress in addition to application limits.
- Rotate exposed credentials; deleting a secret from the current tree is insufficient.

See [public release checklist](docs/open-source-release.md) for unresolved checks.

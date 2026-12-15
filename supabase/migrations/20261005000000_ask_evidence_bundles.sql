-- Ask snapshots share the existing Supabase service-role persistence boundary.
-- The browser sees only a random handle; even stored keys are handle hashes.
create table if not exists public.ask_evidence_bundles (
    context_id_hash text primary key check (length(context_id_hash) = 64),
    principal_hash text not null check (length(principal_hash) = 64),
    repository text not null,
    ref text not null,
    created_at timestamptz not null default now(),
    expires_at timestamptz not null,
    payload_gzip text not null check (length(payload_gzip) <= 5592408),
    payload_sha256 text not null check (length(payload_sha256) = 64),
    payload_size_bytes integer not null check (payload_size_bytes between 1 and 16781311)
);
create index if not exists ask_evidence_bundles_expiry on public.ask_evidence_bundles(expires_at);
alter table public.ask_evidence_bundles enable row level security;
revoke all on public.ask_evidence_bundles from public, anon, authenticated;
grant select, insert, delete on public.ask_evidence_bundles to service_role;

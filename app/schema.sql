-- Applied at every start. Every statement is safe to run again.

CREATE TABLE IF NOT EXISTS tenants (
    id            text PRIMARY KEY,            -- first 16 hex characters of sha256(TMS key)
    api_key_enc   text NOT NULL,               -- the TMS key, encrypted with APP_SECRET
    poll          boolean NOT NULL DEFAULT false,
    sweep_page    int NOT NULL DEFAULT 1,      -- where the next full read continues
    last_sweep_at timestamptz,
    created_at    timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS ndrs (
    tenant_id   text NOT NULL REFERENCES tenants (id),
    ndr_id      text NOT NULL,
    awb         text NOT NULL,
    reason_code text,
    state       text NOT NULL DEFAULT 'new',
    data        jsonb NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, ndr_id)
);
CREATE INDEX IF NOT EXISTS ndrs_awb ON ndrs (tenant_id, awb);

CREATE TABLE IF NOT EXISTS timeline_events (
    id        bigserial PRIMARY KEY,
    tenant_id text NOT NULL,
    ndr_id    text NOT NULL,
    at        timestamptz NOT NULL DEFAULT now(),
    kind      text NOT NULL,
    detail    jsonb NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS timeline_ndr ON timeline_events (tenant_id, ndr_id, id);

-- One row for each write to the TMS. The unique key makes a repeat of the same write a no-op.
CREATE TABLE IF NOT EXISTS outbox (
    id          bigserial PRIMARY KEY,
    tenant_id   text NOT NULL,
    ndr_id      text NOT NULL,
    awb         text NOT NULL,
    action      text NOT NULL,
    body        jsonb NOT NULL,
    idem_key    text NOT NULL UNIQUE,
    status      text NOT NULL DEFAULT 'pending',   -- pending, done, failed
    attempts    int NOT NULL DEFAULT 0,
    next_try    timestamptz NOT NULL DEFAULT now(),
    lease_until timestamptz,                       -- one worker owns the row until then
    reply       jsonb,
    error       text,
    created_at  timestamptz NOT NULL DEFAULT now(),
    updated_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS outbox_due ON outbox (next_try) WHERE status = 'pending';

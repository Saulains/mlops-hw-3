CREATE SCHEMA IF NOT EXISTS domain;

CREATE TABLE IF NOT EXISTS domain.identities (
    user_id TEXT PRIMARY KEY,
    tenant_id TEXT NOT NULL,
    role TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS domain.accounts (
    tenant_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    plan TEXT NOT NULL,
    region TEXT NOT NULL,
    storage_used_gib DOUBLE PRECISION NOT NULL,
    storage_limit_gib DOUBLE PRECISION NOT NULL
);

CREATE TABLE IF NOT EXISTS domain.service_statuses (
    service_id TEXT NOT NULL,
    region TEXT NOT NULL,
    status TEXT NOT NULL,
    incident_id TEXT,
    description TEXT NOT NULL,
    PRIMARY KEY (service_id, region)
);

CREATE TABLE IF NOT EXISTS domain.tickets (
    ticket_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    tenant_id TEXT NOT NULL,
    service_id TEXT NOT NULL,
    subject TEXT NOT NULL,
    description TEXT NOT NULL,
    priority TEXT NOT NULL,
    status TEXT NOT NULL,
    from_seed BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS domain.ticket_writes (
    idempotency_key TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    ticket_id TEXT NOT NULL REFERENCES domain.tickets (ticket_id),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS domain.proposals (
    proposal_id TEXT PRIMARY KEY,
    user_id TEXT NOT NULL,
    tenant_id TEXT NOT NULL,
    service_id TEXT NOT NULL,
    subject TEXT NOT NULL,
    description TEXT NOT NULL,
    priority TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    ticket_id TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

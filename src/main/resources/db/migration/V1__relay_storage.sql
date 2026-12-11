CREATE TABLE relay_workflow (
    workflow_key text PRIMARY KEY,
    definition jsonb NOT NULL,
    registered_at timestamptz NOT NULL DEFAULT clock_timestamp()
);

CREATE TABLE relay_run (
    id text PRIMARY KEY,
    workflow_key text NOT NULL REFERENCES relay_workflow (workflow_key),
    mode text NOT NULL CHECK (mode IN ('test', 'production')),
    input jsonb NOT NULL,
    step_index integer NOT NULL CHECK (step_index >= 0),
    attempt integer NOT NULL CHECK (attempt >= 0),
    status text NOT NULL CHECK (status IN ('queued', 'running', 'completed', 'failed')),
    capability text,
    owner text,
    runner text,
    lease_token text,
    lease_expires_ms bigint,
    outputs jsonb NOT NULL,
    created_ms bigint NOT NULL,
    CHECK ((status = 'running' AND runner IS NOT NULL AND lease_token IS NOT NULL AND lease_expires_ms IS NOT NULL)
        OR (status <> 'running' AND runner IS NULL AND lease_token IS NULL AND lease_expires_ms IS NULL)),
    CHECK ((capability IS NULL) = (owner IS NULL))
);

CREATE INDEX relay_run_ready_idx ON relay_run (capability, owner, created_ms, id) WHERE status = 'queued';
CREATE INDEX relay_run_expiring_idx ON relay_run (lease_expires_ms, id) WHERE status = 'running';

CREATE TABLE relay_trace (
    run_id text NOT NULL REFERENCES relay_run (id),
    sequence bigint NOT NULL CHECK (sequence > 0),
    time_ms bigint NOT NULL,
    step text,
    attempt integer NOT NULL CHECK (attempt >= 0),
    kind text NOT NULL,
    details jsonb NOT NULL,
    PRIMARY KEY (run_id, sequence)
);

-- 0003: the billing ledger. Adds the charges table (patch 0054).
--
-- Before this, charges lived in sample_data*/charges.json and billing read that file at runtime.
-- The rows are the same; the home is the database. Safe to run on an existing database: the
-- table starts empty and the API fills it from the demo data on its next start (the demo seed
-- tops up a ledger that has no rows, without touching tickets or customers).
--
-- Nothing here changes the money path: the duplicate rule (agents/money.py) and the human
-- approval gate (tools/write.py, agents/nodes/resolution.py) read the same fields they always did.
CREATE TABLE IF NOT EXISTS charges (
    id VARCHAR(36) NOT NULL DEFAULT gen_random_uuid()::text,
    charge_id VARCHAR(64) NOT NULL,
    account VARCHAR(255) NOT NULL,
    amount FLOAT NOT NULL,
    currency VARCHAR(3) NOT NULL,
    period VARCHAR(7) NOT NULL,
    charged_at DATE NOT NULL,
    status VARCHAR(20) NOT NULL,
    description VARCHAR(255) NOT NULL,
    provider_ref VARCHAR(64) NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT pk_charges PRIMARY KEY (id),
    CONSTRAINT uq_charges_charge_id UNIQUE (charge_id),
    CONSTRAINT ck_charges_status CHECK (status IN ('pending', 'succeeded', 'failed', 'refunded'))
);

CREATE INDEX IF NOT EXISTS ix_charges_account_charged_at ON charges (account, charged_at);

create or replace trigger trg_charges_updated_at before update on charges
    for each row execute function set_updated_at();

alter table charges enable row level security;
create policy "charges_service_role_all" on charges
    for all to service_role using (true) with check (true);

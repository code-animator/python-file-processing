-- PostgreSQL Schema for Multi-Merchant Inventory Ingestion
-- Prerequisite: Run against your target database, e.g.:
--   psql -U postgres -d inventory_db -f sql/schema.sql

CREATE TABLE IF NOT EXISTS inventory (
    merchant_id VARCHAR(64) NOT NULL,
    sku         VARCHAR(64) NOT NULL,
    balance_qty BIGINT      NOT NULL DEFAULT 0 CHECK (balance_qty >= 0),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (merchant_id, sku)
);

CREATE INDEX IF NOT EXISTS idx_inventory_merchant_updated
    ON inventory (merchant_id, updated_at DESC);

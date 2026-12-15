-- Version 001: Unity Catalog Delta Tables (Append-Only Usage, Validation Evidence, Audit)

CREATE SCHEMA IF NOT EXISTS ${factory_catalog}.${factory_schema};

CREATE VOLUME IF NOT EXISTS ${factory_catalog}.${factory_schema}.staging;

CREATE TABLE IF NOT EXISTS ${factory_catalog}.${factory_schema}.activity_event (
  event_id     STRING NOT NULL,
  event_day    DATE NOT NULL,
  activity     STRING NOT NULL,
  report_id    STRING,
  workspace_id STRING,
  actor_hash   STRING NOT NULL,
  occurred_at  TIMESTAMP NOT NULL,
  ingested_at  TIMESTAMP NOT NULL
) USING DELTA PARTITIONED BY (event_day);

CREATE TABLE IF NOT EXISTS ${factory_catalog}.${factory_schema}.validation_evidence (
  evidence_id       STRING NOT NULL,
  run_id            STRING NOT NULL,
  item_id           STRING NOT NULL,
  check_code        STRING NOT NULL,
  status            STRING NOT NULL,
  pbi_refresh_ts    TIMESTAMP,
  delta_snapshot_ts TIMESTAMP,
  pbi_query         STRING,
  dbx_query         STRING,
  diff_summary_json STRING,
  executed_at       TIMESTAMP NOT NULL
) USING DELTA PARTITIONED BY (check_code);

CREATE TABLE IF NOT EXISTS ${factory_catalog}.${factory_schema}.audit_event (
  event_id       STRING NOT NULL,
  occurred_at    TIMESTAMP NOT NULL,
  actor          STRING NOT NULL,
  action         STRING NOT NULL,
  resource_type  STRING NOT NULL,
  resource_id    STRING NOT NULL,
  correlation_id STRING NOT NULL,
  payload_json   STRING
) USING DELTA;


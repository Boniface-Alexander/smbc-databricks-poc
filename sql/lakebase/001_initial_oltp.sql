-- Version 001: Lakebase (Managed Postgres) Transactional State & Outbox Schema

CREATE TABLE IF NOT EXISTS migration_project (
  project_id       TEXT PRIMARY KEY,
  name             TEXT NOT NULL,
  source_mode      TEXT NOT NULL CHECK (source_mode IN ('fabric_git','xmla_liveconnect','fabric_api','demo')),
  selection_mode   TEXT NOT NULL CHECK (selection_mode IN ('single','multiple','workspace','usage','hybrid')),
  target_catalog   TEXT NOT NULL,
  target_schema    TEXT NOT NULL,
  dim_date_table   TEXT NOT NULL DEFAULT 'prod_gold.common.dim_date',
  created_by       TEXT NOT NULL,
  version          INT NOT NULL DEFAULT 1,
  created_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS manifest (
  manifest_id      TEXT PRIMARY KEY,
  project_id       TEXT NOT NULL REFERENCES migration_project(project_id),
  selection_mode   TEXT NOT NULL,
  canonical_json   TEXT NOT NULL,
  sha256           CHAR(64) NOT NULL,
  state            TEXT NOT NULL CHECK (state IN ('draft','frozen','approved','consumed','rejected','expired','revoked')),
  version          INT NOT NULL DEFAULT 1,
  created_by       TEXT NOT NULL,
  created_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS approval (
  approval_id      TEXT PRIMARY KEY,
  manifest_id      TEXT NOT NULL REFERENCES manifest(manifest_id),
  manifest_sha256  CHAR(64) NOT NULL,
  target_catalog   TEXT NOT NULL,
  target_schema    TEXT NOT NULL,
  decision         TEXT NOT NULL CHECK (decision IN ('approved','rejected','revoked')),
  approver         TEXT NOT NULL,
  reason           TEXT,
  decided_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
  expires_at       TIMESTAMPTZ NOT NULL
);

CREATE TABLE IF NOT EXISTS migration_run (
  run_id           TEXT PRIMARY KEY,
  project_id       TEXT NOT NULL REFERENCES migration_project(project_id),
  manifest_id      TEXT NOT NULL UNIQUE REFERENCES manifest(manifest_id),
  state            TEXT NOT NULL,
  current_wave     SMALLINT NOT NULL DEFAULT 1 CHECK (current_wave IN (1, 2)),
  version          INT NOT NULL DEFAULT 1,
  created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
  updated_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS migration_batch (
  batch_id         TEXT PRIMARY KEY,
  run_id           TEXT NOT NULL REFERENCES migration_run(run_id),
  wave             SMALLINT NOT NULL CHECK (wave IN (1, 2)),
  batch_no         INT NOT NULL,
  volume_path      TEXT NOT NULL,
  generated_prompt TEXT NOT NULL,
  state            TEXT NOT NULL,
  version          INT NOT NULL DEFAULT 1,
  UNIQUE (run_id, wave, batch_no)
);

CREATE TABLE IF NOT EXISTS migration_item (
  item_id          TEXT PRIMARY KEY,
  run_id           TEXT NOT NULL REFERENCES migration_run(run_id),
  batch_id         TEXT REFERENCES migration_batch(batch_id),
  asset_type       TEXT NOT NULL CHECK (asset_type IN ('semantic_model','report')),
  source_id        TEXT NOT NULL,
  display_name     TEXT NOT NULL,
  readiness_state  TEXT NOT NULL,
  artifact_sha256  CHAR(64),
  artifact_path    TEXT,
  target_object_id TEXT,
  state            TEXT NOT NULL,
  reason_code      TEXT,
  attempt          INT NOT NULL DEFAULT 1,
  version          INT NOT NULL DEFAULT 1,
  updated_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS outbox_event (
  event_id         TEXT PRIMARY KEY,
  topic            TEXT NOT NULL,
  idempotency_key  TEXT NOT NULL UNIQUE,
  payload          TEXT NOT NULL,
  status           TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','dispatched','failed')),
  created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
  dispatched_at    TIMESTAMPTZ
);


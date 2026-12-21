# SemaBridge — BI Migration Factory (Power BI / Fabric → Databricks)

Two-Wave Genie Code `/importBI` control plane with clean-data pre-flight sanitization, headless Linux `.pbit` assembly, SHA-256 governance manifests, DAX vs. `MEASURE()` parity validation, and a SemaBridge-styled React UI.

## Quickstart (Local)

```bash
# 1. Build the React UI
npm --prefix frontend install
npm --prefix frontend run build

# 2. Run the Databricks App (serves API + UI on http://127.0.0.1:8004)
python3 -m uvicorn app.main:app --host 127.0.0.1 --port 8004

# 3. Run automated tests
python3 -m unittest discover -s tests -v
```

## Databricks Asset Bundle Deployment

```bash
databricks bundle deploy --target dev -f resources/databricks.yml
```

## Databricks App resources

`app/app.yaml` reads these app resources, so add them to the app (Compute → Apps → Edit → App resources) before deploying:

| Resource key | Type | Purpose |
|---|---|---|
| `sql-warehouse` | SQL warehouse (Can use) | Catalog scans, row and freshness checks, grants, Delta history |
| `vault-key` | Secret (`bi-migration-factory` / `vault-key`) | `MIGRATION_FACTORY_ENCRYPTION_KEY` for saved-account secrets; without it, accounts cannot be decrypted after a redeploy |
| `fabric-tenant-id`, `fabric-client-id`, `fabric-client-secret`, `fabric-workspace-id` | Secrets | Fabric service principal for "Import from environment" |

Optional, to keep runs across redeploys: attach a Lakebase database resource, then set `MIGRATION_FACTORY_STORAGE_BACKEND=lakebase` and `MIGRATION_FACTORY_LAKEBASE_INSTANCE_NAME` (or `MIGRATION_FACTORY_LAKEBASE_ENDPOINT` for an autoscaling project) in `app.yaml`.

Scan, readiness and validation history is also written to Delta tables in `<target catalog>.bi_migration_factory_history` (override with `MIGRATION_FACTORY_HISTORY_TARGET`, turn off with `MIGRATION_FACTORY_HISTORY_ENABLED=false`). The app's identity needs `CREATE SCHEMA` on the catalog, or the schema must already exist with `CREATE TABLE` and `MODIFY` granted.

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

# BI Migration Factory — Executive Overview & End-to-End Approach

> **Executive Purpose:** An authoritative, plain-English blueprint explaining how the **BI Migration Factory** governs and automates migrating **Power BI and Microsoft Fabric** estates into **Databricks AI/BI Dashboards** and **Unity Catalog Metric Views** — starting with an **Automated Data Readiness Validator** that checks Databricks upfront, routes medallion data gaps to **Agent Migrator IQ** for automated **Gold Layer** optimization, flags prerequisite **ETL** gaps early, and converts validated reports cleanly via **Databricks Genie Code (`/importBI`)**.

---

## 1. Executive Summary: What Are We Solving?

Enterprise BI migrations rarely fail at the chart layer — they fail because teams attempt to migrate reports **before verifying whether the required tables, columns, and business transformations actually exist in Databricks**. Migrating reports blindly creates broken visuals, duplicated SQL logic, and weeks of manual rework.

The **BI Migration Factory** eliminates that risk by combining an **Automated Data Readiness & Triage Engine** with an end-to-end **Genie Code (`/importBI`) Migration Pipeline**:

1. **Validate Data Readiness First (Zero Blind Migrations):** The moment reports are selected for migration, our **Data Readiness Validator** inspects every required table and column against **Databricks Unity Catalog** and classifies each report with exact diagnostic clarity (*all tables & columns available*, *tables present but columns missing*, *Gold tables missing while raw/base tables exist*, or *no source data available*).
2. **Automate the Right Remediation Path:**
   - **All tables & columns present** → Proceed straight into automated report migration.
   - **Tables or columns missing, but base/raw tables exist in Bronze/Silver medallion layers** → Invoke **Agent Migrator IQ** to transform and optimize the data into a BI-ready **Gold Layer** first, then seamlessly resume migration.
   - **No base tables or source data in Databricks** → Pause those reports cleanly without blocking the rest of the portfolio and output a clear **Full ETL Prerequisite Recommendation** for Data Engineering.
3. **Clean, Govern & Migrate at Scale:** For all ready reports (single report or 70+ report bulk workspaces), the factory strips hidden Power BI clutter, captures visible charts, exact brand colors, and visual PDF snapshots, locks scope under a tamper-evident **SHA-256 approval gate**, stages clean batches in parallel into Unity Catalog Volumes, executes via **Databricks Genie Code (`/importBI`)**, verifies live numeric parity, and protects every change with one-click rollback.

---

## 2. Automated Data Readiness Validator & 3-Path Decision Gate

Before any report enters the migration pipeline, every selected Power BI / Microsoft Fabric report passes through the **Automated Data Readiness Validator**. The validator reads the report's semantic model lineage (tables, joins, referenced columns, and measures — strictly read-only) and cross-checks it live against **Databricks Unity Catalog** across your **Gold**, **Silver**, and **Bronze** medallion schemas.

### Decision Flow Diagram

```mermaid
flowchart TB
    START(["1. Select Power BI / Fabric Reports\n(Single Report or 70+ Bulk Portfolio)"])

    EXTRACT["2. Extract Data Requirements (Read-Only)\nIdentify every required table, column,\nrelationship & transformation"]

    VALIDATOR["3. Databricks Data Readiness Validator\nScan Unity Catalog Gold, Silver & Bronze layers\nfor exact table & column coverage"]

    GATE1{"All required tables &\ncolumns available in\nDatabricks Gold Layer?"}

    PATH1["PATH 1: PROCEED TO REPORT MIGRATION\nStatus: All Tables & Columns Available\n• Clean .pbit, shared .tmdl.zip, Visual Spec & PDF\n• Lock SHA-256 Plan & Stage to UC Volume\n• Build UC Metric Views & AI/BI Dashboards\n  via Databricks Genie Code (/importBI)"]

    GATE2{"Are base / raw tables\navailable in Medallion\nArchitecture (Bronze / Silver)?"}

    PATH2["PATH 2: OPTIMIZE GOLD LAYER VIA AGENT MIGRATOR IQ\nStatus: Tables or Columns Missing (Base Data Present)\n• Trigger Agent Migrator IQ on Bronze / Silver tables\n• Automate joins, missing derived columns & cleansing\n• Materialize performance-optimized Gold Layer in UC"]

    RECHECK["Re-Validate Gold Layer\nin Unity Catalog"]

    PATH3["PATH 3: FULL ETL PREREQUISITE REQUIRED FIRST\nStatus: No Base Tables or Source Data in Databricks\n• Hold report cleanly (never blocks ready reports)\n• Recommend full ETL ingestion first (Bronze -> Silver)\n• Generate exact Source Table & Column Blueprint\n  for Data Engineering onboarding"]

    DONE(["Live, Verified Databricks AI/BI Dashboards\n& Governed Unity Catalog Metric Views"])

    START --> EXTRACT --> VALIDATOR --> GATE1
    GATE1 -->|"YES — 100% Match"| PATH1 --> DONE
    GATE1 -->|"NO — Tables Missing or\nSome / All Columns Missing"| GATE2
    GATE2 -->|"YES — Raw / Base Tables\nFound in Bronze / Silver"| PATH2 --> RECHECK
    RECHECK -->|"Gold Layer Ready"| PATH1
    GATE2 -->|"NO — No Base Tables\nor Raw Data Found"| PATH3
```

### Diagnostic Classification Matrix

Upon report selection, the validator evaluates every report and presents an unmistakable readiness verdict to BI leads, Data Engineers, and Approvers:

| Validator Status | What the Validator Detected in Databricks | Automated Decision & Next Action |
|---|---|---|
| **All Tables & Columns Available** | Every required table/view and every referenced column exists in the target Databricks Gold schema with compatible data types. | **Proceed Immediately (Path 1):** Report is cleared for clean packaging, SHA-256 approval, and automated migration via **Databricks Genie Code (`/importBI`)**. |
| **All Tables Available — Some or All Columns Missing** | Target tables exist in Databricks, but specific required columns (e.g., renamed fields, calculated columns, or Power Query transforms) are missing — while source columns exist in Bronze/Silver base tables. | **Invoke Agent Migrator IQ (Path 2):** **Agent Migrator IQ** inspects the Bronze/Silver medallion layers, builds the missing column logic and transformations, and publishes an optimized **Gold Layer** before report migration runs. |
| **Required Tables Missing — Base / Raw Tables Available** | Consumption-ready Gold tables do not yet exist in Databricks, but the underlying **raw/base tables** are already landed in the **Bronze or Silver** medallion layers. | **Invoke Agent Migrator IQ (Path 2):** **Agent Migrator IQ** orchestrates Bronze/Silver-to-Gold modeling (joins, aggregations, Liquid Clustering / Z-Order optimization) to materialize clean Gold tables in Unity Catalog, then hands off to report migration. |
| **No Base Tables or Source Data Available** | Neither the target Gold tables nor any underlying Bronze/Silver base tables exist in Databricks Unity Catalog. | **Recommend Full ETL First (Path 3):** Report migration is paused cleanly (without blocking other ready reports). The platform flags **Full ETL Required First** and produces an exact table-and-column ingestion checklist for Data Engineering to build the Bronze/Silver pipelines before retrying. |

### Why This 3-Path Architecture Works in Enterprise Environments

- **Path 1 — Zero-Friction Fast Track (Data Ready):** Reports whose curated Gold tables and columns are already in Databricks move straight into migration with zero engineering bottleneck — delivering quick wins in days.
- **Path 2 — Medallion Acceleration with Agent Migrator IQ (Raw Data Present, Gold Incomplete):** In most organizations, raw ERP/CRM/lakehouse tables are already ingested into Databricks **Bronze/Silver**, while legacy reporting logic (joins, cleansing, derived columns) remained trapped inside Power BI. Instead of stalling the migration for manual SQL rewriting, **Agent Migrator IQ** automates transforming those raw/base medallion tables into a governed, query-optimized **Gold Layer** in Unity Catalog — ensuring the resulting AI/BI Dashboards run fast and follow Databricks medallion best practices.
- **Path 3 — Disciplined ETL First Gate (Data Not Yet Landed):** If underlying source data has never been onboarded to Databricks, migrating the BI layer first creates guaranteed failure. Flagging **Full ETL Required First** immediately during report selection prevents wasted migration cycles, sets transparent executive timelines, and gives Data Engineering a precise manifest of missing source tables and columns to prioritize in ETL sprints — while allowing ready reports in the same workspace to migrate immediately in parallel.

---

## 3. High-Level End-to-End Architecture

```mermaid
flowchart TB
    subgraph Source["1. Existing BI Environment (100% Read-Only)"]
        PBI_M["Semantic Models\n(Tables, Relationships, DAX KPIs)"]
        PBI_R["Report Layouts\n(Visible Pages, Charts, Filters, Themes)"]
        PBI_PDF["Rendered PDF Snapshots\n(Auto-Export on Fabric Capacity\nor 1-Click Manual Attach on Pro)"]
    end

    subgraph Gate["2. Automated Data Readiness Validator & 3-Path Triage"]
        direction TB
        VAL["Databricks Unity Catalog Validator\nChecks Gold, Silver & Bronze Layers\nfor Required Tables & Columns"]
        MIQ["Agent Migrator IQ\n(Path 2: Bronze / Silver -> Optimized Gold Layer)\nCreates Missing Gold Tables & Derived Columns"]
        ETL["ETL Onboarding Blueprint\n(Path 3: No Base Data Found)\nRecommends Full ETL Ingestion First"]
        VAL -->|"Missing Tables/Cols +\nBase Data in Medallion"| MIQ
        MIQ -->|"Gold Layer Materialized"| VAL
        VAL -->|"No Base Tables Found"| ETL
    end

    subgraph Factory["3. BI Migration Factory (Clean, Govern & Package Ready Reports)"]
        direction TB
        CLEAN["Clean-Up & Visual Extraction\n• Strips hidden auto-date tables, bookmarks & tooltip tabs\n• Captures visible charts & exact Power BI hex palette\n• Verifies UC Volume write & Fabric capacity"]
        LOCK["Lock Migration Plan & Approval\n• Canonical JSON snapshot + SHA-256 fingerprint\n• Approver sign-off bound strictly to SHA-256\n• Bulk batch-size control (5-20 reports/batch)"]
        PKG["Single-Wait Parallel Packager\n• Background parallel extraction + 429 rate-limit backoff\n• Per-report fault isolation (1 bad report never stops 69 others)\n• Clean .pbit + shared .tmdl.zip + *_visual_spec.json + .pdf"]
        CLEAN --> LOCK --> PKG
    end

    subgraph Staging["4. Databricks Unity Catalog Volume (Streaming Batch Staging)"]
        VOL["/Volumes/catalog/schema/staging/runs/run_id/\n• Standalone: 1 clean package folder\n• Shared / Bulk (70 reports): Step A shared models +\n  Step B parallel batches (batch_001 ... batch_007)"]
    end

    subgraph Genie["5. Dashboard & Metric View Creation (Databricks)"]
        direction TB
        SINGLE["Genie Code (/importBI) — Primary Quality Path\n• Hosted Databricks App: 1-click Copy + Open in Databricks\n• Workstation / Migration VM: Optional Genie CLI (genie exec)"]
        LAKEVIEW["Direct Lakeview API — Zero-Click App Fallback\n• Deploys UC Metric Views (YAML v1.1) via SQL Warehouse\n• Publishes .lvdash.json dashboards bound to MEASURE(...)\n  via Databricks REST API (native in Databricks Apps)"]
    end

    subgraph Outcome["6. Live Databricks Workspace & Step 6 Verification"]
        DASH["Live AI/BI Dashboards & UC Metric Views\n(Exact numbers, familiar charts & Power BI colors)"]
        VERIFY["Verify, Live Numeric Parity & Safe Rollback\n• Reconciles live Databricks objects in 1 click\n• Live KPI parity (Databricks SQL vs. Power BI)\n• Pre-change snapshots for 1-click undo & release export"]
        DASH --- VERIFY
    end

    PBI_M & PBI_R & PBI_PDF -->|"Read-only API extraction"| VAL
    VAL -->|"Path 1: All Tables &\nColumns Available"| CLEAN
    PKG -->|"Streaming parallel upload\n(Live progress bar)"| VOL
    VOL -->|"Guided /importBI Trigger\n(or Direct Lakeview API / Local CLI)"| Genie
    Genie --> Outcome
```

---

## 4. End-to-End Migration Journey (Step by Step)

```mermaid
flowchart LR
    S1["1. Connect &\nSelect Reports"] --> S2["2. Validate Data &\n3-Path Triage"]
    S2 --> S3["3. Clean-Up &\nVisual Extraction"]
    S3 --> S4["4. Lock Plan &\nApprove (SHA-256)"]
    S4 --> S5["5. Single-Wait Stage &\nRun /importBI"]
    S5 --> S6["6. Verify, Numeric\nParity & Rollback"]
```

### Step 1 — Connect & Early Platform Readiness Check
Connect Microsoft Fabric / Power BI and your Databricks workspace via encrypted credentials. Before starting any migration, inline readiness badges verify platform prerequisites upfront:
- **Databricks Schema & Medallion Access:** Confirms `USE SCHEMA` / `SELECT` visibility across Gold, Silver, and Bronze catalogs.
- **UC Volume Write Scope:** Confirms your Databricks token can upload packages directly to the Unity Catalog Volume.
- **Fabric Workspace Capacity:** Detects whether the source workspace supports automated PDF export (Fabric / Premium capacity) or uses 1-click manual PDF attach (Pro / Personal workspace).

### Step 2 — Report Selection, Data Readiness Validator & 3-Path Triage
Upon selecting reports to migrate, the **Data Readiness Validator** runs automatically across every selected report:
- **Green — All Tables & Columns Available:** Immediately cleared to proceed to Step 3.
- **Amber — Tables or Columns Missing (Base/Raw Medallion Tables Present):** Routed to **Agent Migrator IQ**, which transforms Bronze/Silver tables into an optimized **Gold Layer** in Unity Catalog and re-validates automatically.
- **Red — No Base Tables or Data Available:** Flagged as **Full ETL Required First** with an actionable missing-data blueprint for Data Engineering — cleanly excluded from the current wave so ready reports move forward without delay.

### Step 3 — Read-Only Clean-Up & Intermediate Artifacts ("Clean Input = Accurate Output")
For all validated reports, the factory extracts metadata read-only (never altering live Power BI reports or copying raw business rows) and assembles clean inputs for Databricks Genie Code:
- **Removes hidden Power BI clutter:** Strips hidden auto-date tables (`LocalDateTable_*`), hidden bookmark visuals, hidden `Tooltip` pages, and scratchpad tabs — rewiring dates to your shared Databricks calendar table.
- **Extracts true brand colors & visible charts:** Reads active visible charts and true theme hex colors while ignoring orphaned color selectors from past edits.

| Intermediate File | How We Create It | Why It Is Needed |
|---|---|---|
| **`.pbit` (Clean Power BI Template)** | Fabric has no "download `.pbit`" API, so our headless packager assembles a real, spec-compliant `.pbit` by combining the cleaned semantic model (`TMSL`), cleaned `Report/Layout`, and embedded `StaticResources` — with **zero raw data rows**. | Lightweight (~80 KB), pure-metadata format that Databricks Genie Code `/importBI` natively expects (unlike `.pbix`, which bundles gigabytes of cached data). |
| **`.tmdl.zip` *(shared models only)*** | Pulled read-only from Fabric's `TMDL` definition API (or Fabric Git mirror), cleaned of auto-date bloat, and bundled into a compact archive. | Created automatically when 2+ reports share a semantic model so Genie Code builds **one shared Unity Catalog Metric View** instead of duplicating KPI formulas across every dashboard. |
| **`*_visual_spec.json`** | Extracted directly from the `.pbit`'s visible pages and theme settings (filtering out hidden bookmark layers, hidden tooltip pages, and orphaned color selectors). | Gives Genie Code a structured blueprint of every visible page, chart type, position, and the exact Power BI hex color palette (e.g., `#01B8AA`, `#374649`, `#FD625E`, `#F2C80F`). |
| **`.pdf` (Visual Snapshot)** | Auto-exported via Power BI's `ExportTo PDF` API on Fabric/Premium capacities (with bounded concurrency & rate-limit retry), or uploaded via **Attach PDF** on Pro workspaces. | Provides a visual reference alongside `.pbit` so Genie Code matches spacing, chart styles, and brand colors closely. |

### Step 4 — Lock Migration Plan & Governance Approval
Think of **Lock Migration Plan** like sealing an envelope before a manager signs off on it:
1. **Enforces Data & Readiness Gates:** Confirms all included reports passed the Data Readiness Validator (either directly or after **Agent Migrator IQ** materialized the Gold Layer) and no unresolved ETL prerequisites remain in the active wave.
2. **Freezes an exact canonical snapshot:** Captures the exact source workspace, selected reports, models, excluded/ETL-deferred reports, target Databricks catalog/schema, and staging volume into a fixed JSON plan (hidden behind a clean *"View Technical Snapshot (SHA-256)"* toggle).
3. **Binds approval to that exact snapshot:** An approver reviews and signs off (with an expiry window). Execution is automatically blocked if anything changes after locking.

### Step 5 — Single-Wait Parallel Staging, Bulk Batching & Genie Code Execution
Clicking **Stage Clean Package for Genie Code** runs extraction, cleaning, PDF export, and UC Volume upload asynchronously in the background with a **live progress bar** — eliminating multiple loading waits and browser timeouts:
- **Standalone report(s):** Displays **1 single `/importBI` command** — paste once into Databricks Genie Code (via **Copy Command** + **Open in Databricks ↗**).
- **Shared-model & Bulk workspaces (e.g., 70 reports):** Automatically chunks reports into clean Genie Code batches (configurable `5 / 10 / 15 / 20` reports per batch) and displays everything on **one screen**:
  - **Step A — Publish Shared Metrics:** Creates deduplicated shared Unity Catalog Metric Views once.
  - **Step B — Build Dashboards (`Batch 1` … `Batch 7`):** As soon as `Batch 1` finishes uploading, teams can begin running batches **concurrently** across multiple Databricks Genie Code sessions while remaining batches finish staging.
- **Fault isolation & rate-limit safety:** Built-in `429 Retry-After` backoff respects Microsoft Fabric and Databricks limits, and if 1 report out of 70 fails, the other 69 still succeed cleanly.

### Step 6 — Verify Live Dashboard, Numeric Parity & Safe Rollback
Clicking **Verify Live Dashboards in Databricks →** reconciles all staged Metric Views and AI/BI Dashboards in one click and opens Step 6:
- **Live Reconciliation & Direct Links:** Matches every created Databricks AI/BI Dashboard and provides 1-click links to open it live.
- **Live Numeric Parity Check:** Compares top KPI totals live between your Databricks SQL Warehouse and Power BI DAX so teams can verify numbers match before go-live.
- **Release Export & One-Click Rollback:** Exports versioned Databricks Asset Bundle (`databricks.yml`) releases for promotion and preserves automatic pre-change snapshots so any dashboard can be undone in one click.

---

## 5. How Hashing (`SHA-256`) Protects Integrity & Privacy

Cryptographic hashing is used in **three specific places** across the platform:

1. **Migration Plan Integrity (`manifest.sha256`):** Step 4 computes a SHA-256 fingerprint of the locked plan, and approval is bound strictly to that hash. Any post-approval change to reports, data-readiness overrides, or target schemas causes a mismatch and blocks execution until re-approved.
2. **Staged File Integrity (`artifact_sha256`):** Every packaged `.pbit` and `.tmdl.zip` records a SHA-256 checksum in the run ledger and `handoff.json`, verifying that the exact clean file packaged by the factory arrived intact in Databricks Unity Catalog.
3. **Privacy-Safe Usage Analytics (`HMAC-SHA-256`):** When evaluating Power BI viewer activity to identify unused reports, individual viewer identities are one-way hashed with a secret salt so unique viewer counts stay accurate without storing employee emails.

---

## 6. Production Deployment & Execution Modes (Transparent Platform Boundaries)

Because **Databricks Genie Code (`/importBI`)** does not yet expose a public REST API for headless execution inside **Databricks Apps**, and the official **`genie` CLI (`genie exec`) requires an interactive user OAuth (U2M) login (`databricks auth login`)** — meaning **the CLI approach will NOT run inside a hosted Databricks App** (which runs headless under a Service Principal / M2M identity) — the **BI Migration Factory** is architected with clear, honest execution modes tailored to each deployment environment:

| Deployment Environment | Supported Execution Mode | How It Works & Honest Platform Boundary |
|---|---|---|
| **Hosted Databricks App *(Recommended Enterprise Prod)*** | **Primary: Guided Manual Trigger in Genie Code** (`Copy /importBI Command` + `Open in Databricks ↗`) | The app automates 100% of data validation, clean-up, `.pbit`/`.tmdl.zip`/visual spec/PDF packaging, SHA-256 governance, and parallel UC Volume staging. Users click **Copy + Open in Databricks ↗** to trigger `/importBI` directly in Databricks Genie Code under their own native SSO / Unity Catalog identity. *(Note: `genie` CLI is intentionally disabled in Databricks Apps because U2M browser OAuth is unsupported there.)* |
| **Hosted Databricks App *(Zero-Click API Fallback)*** | **Fallback: Direct Metric View SQL + Lakeview REST API Publisher** | When 100% automated, zero-click deployment from inside a Databricks App is required without manual Genie Code handoff, the factory compiles and deploys governed **Unity Catalog Metric Views** (`CREATE OR REPLACE VIEW ... WITH METRICS LANGUAGE YAML`) via your Databricks SQL Warehouse, then compiles `.lvdash.json` dashboards bound directly to `MEASURE(...)` on those Metric Views (preserving multi-hop joins, filters, layout & Power BI brand colors) and publishes via Databricks's official Lakeview REST API — fully supported under Databricks Apps permissions with full rollback snapshots. |
| **Engineer Workstation / Dedicated Migration VM *(Optional Accelerator)*** | **Automated Local Genie Code CLI (`genie exec`)** | Only when deployed on a developer workstation or dedicated migration VM where an engineer has completed interactive `databricks auth login`, Step 5 automatically detects the local `genie` CLI and unlocks **"Run via Genie CLI"** and parallel batch execution with live log streaming. *(Not applicable to hosted Databricks Apps.)* |

> **Executive Takeaway:** Deploying as a **Databricks App** gives the highest enterprise security and zero-maintenance SSO governance. In that hosted mode, teams never rely on the CLI — they use **Guided Genie Code Trigger** for highest-fidelity AI/BI + Metric View generation, or the **Direct Lakeview API Fallback** whenever fully automated zero-click publishing is required. Once Databricks introduces an official programmatic API for Genie Code, the factory can switch the hosted Databricks App path to zero-click Genie execution with zero architectural rework.

---

## 7. Enterprise Safeguards & Business Outcomes

- **No Broken Migrations by Design:** The Data Readiness Validator prevents any report from migrating onto missing tables or columns, cleanly separating ready waves, **Agent Migrator IQ** Gold-layer optimization, and prerequisite **ETL** onboarding.
- **100% Read-Only on Power BI / Fabric:** Existing reports, datasets, refresh schedules, and end-user access are never modified or interrupted.
- **Governed Zero-Retention AI:** Databricks Genie Code runs inside your workspace under Unity Catalog permissions with zero data retention (prompts and data are not used to train third-party models).
- **Encrypted Credentials & One-Click Rollback:** Platform accounts and tokens are encrypted at rest, and automatic pre-change snapshots let teams undo any dashboard change cleanly at any time.

| Stakeholder Team | Role in the Process | Measurable Business Value |
|---|---|---|
| **BI & Analytics Teams** | Select reports, review instant validator verdicts, and run single-screen Genie Code batches | Migrates ready reports in days instead of months while preserving charts, filters, and brand colors — never hitting broken-table surprises mid-migration |
| **Data & Platform Engineers** | Leverage **Agent Migrator IQ** for Bronze/Silver → Gold optimization and prioritize flagged **Full ETL First** blueprints | Eliminates ad-hoc SQL rewrites, enforces clean medallion Gold-layer architecture and shared UC Metric Views, and receives exact missing table/column specs for ETL |
| **Business Owners & Approvers** | Approve locked SHA-256 migration plans and review live numeric parity checks | Guarantees trusted, consistent KPIs across Databricks dashboards with full portfolio visibility (Ready vs. Gold Optimization vs. ETL Prerequisite) and zero disruption to live Power BI |

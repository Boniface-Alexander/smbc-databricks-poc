# BI Migration Factory — Executive Overview & End-to-End Approach

> **Purpose:** A clear, plain-English guide to what the **BI Migration Factory** builds, how it extracts and cleans Power BI / Microsoft Fabric reports (from a single report up to 70+ report bulk workspaces), why each intermediate file and security check exists, and how **Databricks Genie Code (`/importBI`)** converts them into live Databricks AI/BI Dashboards and shared Metric Views.

---

## 1. What Are We Building?

We are building the **BI Migration Factory** — a guided web platform that automates migrating **Power BI and Microsoft Fabric reports** (whose underlying data already sits in Databricks) into native **Databricks AI/BI Dashboards** and **Unity Catalog Metric Views** using **Databricks Genie Code (`/importBI`)**.

Rather than rebuilding reports manually — or feeding raw, cluttered Power BI files straight into an AI assistant — the **BI Migration Factory** acts as an automated **readiness, extraction, clean-up, visual-packaging, and governance layer**:

1. Connects **read-only** to your Microsoft Fabric / Power BI workspaces (never altering live reports) and runs early permission & capacity readiness checks before you start.
2. Cleans hidden Power BI clutter, validates data readiness, and captures exact visible charts, brand colors, and rendered PDF snapshots.
3. Locks the exact scope with a tamper-evident **SHA-256 approval gate**.
4. Stages clean migration packages in **one parallel background pass** — automatically chunking large bulk migrations (e.g., 70+ reports) into clean batches with live progress streaming into your **Databricks Unity Catalog Volume**.
5. Generates ready-to-run **Genie Code (`/importBI`)** commands (with direct **Open in Databricks ↗** links and optional headless **Genie Code CLI** execution for migration workstations/VMs).
6. Verifies live Databricks dashboards, runs **live numeric parity checks**, records a complete audit trail, and provides **one-click rollback**.

---

## 2. High-Level Architecture

```mermaid
flowchart TB
    subgraph Source["1. Existing BI Environment (100% Read-Only)"]
        PBI_M["Semantic Models\n(Tables, Relationships, DAX KPIs)"]
        PBI_R["Report Layouts\n(Visible Pages, Charts, Filters, Themes)"]
        PBI_PDF["Rendered PDF Snapshots\n(Auto-Export on Fabric Capacity\nor 1-Click Manual Attach on Pro)"]
    end

    subgraph Factory["2. BI Migration Factory (Ready, Clean, Package & Govern)"]
        direction TB
        PRE["Step 2 & 3: Pre-Flight Readiness & Clean-Up\n• Verifies Databricks schema access, UC Volume write & Fabric capacity\n• Strips hidden auto-date tables, hidden bookmarks & hidden Tooltip pages\n• Flags Power Query (M) transforms + drafts Gold View SQL\n• Extracts visible chart layout & true Power BI hex palette"]
        LOCK["Step 4: Lock Migration Plan & Approval\n• Canonical JSON snapshot + SHA-256 fingerprint\n• Approver sign-off bound strictly to SHA-256\n• Bulk batch-size control (5–20 reports/batch)"]
        PKG["Step 5 Engine: Single-Wait Parallel Packager\n• Background parallel extraction + 429 rate-limit backoff\n• Per-report fault isolation (1 bad report never stops 69 others)\n• Clean .pbit + shared .tmdl.zip + *_visual_spec.json + .pdf"]
        PRE --> LOCK --> PKG
    end

    subgraph Staging["3. Databricks Unity Catalog Volume (Streaming Batch Staging)"]
        VOL["/Volumes/&lt;catalog&gt;/&lt;schema&gt;/staging/runs/&lt;run_id&gt;/\n• Standalone: 1 clean package folder\n• Shared / Bulk (70 reports): Step A shared models +\n  Step B parallel batches (batch_001 … batch_007)"]
    end

    subgraph Genie["4. Databricks Genie Code (/importBI)"]
        direction TB
        SINGLE["Standalone Report(s)\n1 single /importBI command builds\nMetric View + AI/BI Dashboard together"]
        SHARED["Shared-Model & Bulk Workspaces\nStep A: Publish Shared Metric Views once\nStep B: Run Batches 1–7 concurrently across\nGenie Code sessions (or local Genie CLI)"]
    end

    subgraph Outcome["5. Live Databricks Workspace & Step 6 Verification"]
        DASH["Live AI/BI Dashboards & UC Metric Views\n(Exact numbers, familiar charts & Power BI colors)"]
        VERIFY["Verify, Live Numeric Parity & Safe Rollback\n• Reconciles live Databricks objects in 1 click\n• Live KPI parity (Databricks SQL vs. Power BI)\n• Pre-change snapshots for 1-click undo & release export"]
        DASH --- VERIFY
    end

    PBI_M & PBI_R & PBI_PDF -->|"Read-only API extraction"| PRE
    PKG -->|"Streaming parallel upload\n(Live progress bar)"| VOL
    VOL -->|"Copy + Open in Databricks ↗\n(or optional local Genie CLI)"| Genie
    Genie --> Outcome
```

---

## 3. End-to-End Flow: From Fabric to Databricks Dashboard (Step by Step)

```mermaid
flowchart LR
    S1["1. Connect &\nReadiness Check"] --> S2["2. Health Check\n& Clean-Up"]
    S2 --> S3["3. Lock Plan &\nApprove (SHA-256)"]
    S3 --> S4["4. Single-Wait Parallel\nStage & Batching"]
    S4 --> S5["5. Run /importBI\nin Genie Code"]
    S5 --> S6["6. Verify, Numeric\nParity & Rollback"]
```

### Step 1 — Connect & Early Pre-Flight Readiness Check
Connect Microsoft Fabric / Power BI and your Databricks workspace via encrypted credentials. Before starting any migration, inline readiness badges verify three critical prerequisites upfront:
- **Databricks Schema Access:** Confirms `USE SCHEMA` / `SELECT` access on your target tables.
- **UC Volume Write Scope:** Confirms your Databricks token can upload packages directly to the Unity Catalog Volume.
- **Fabric Workspace Capacity:** Detects whether the source workspace supports automated PDF export (Fabric / Premium capacity) or uses 1-click manual PDF attach (Pro / Personal workspace).

### Step 2 — Read-Only Extraction & Clean-Up ("Clean Input = Accurate Output")
Using official read-only APIs (never modifying live Power BI reports or copying raw business rows), the factory inspects and cleans every report:
- **Removes hidden Power BI clutter:** Strips auto-generated hidden date tables (`LocalDateTable_*`), hidden bookmark visuals, hidden `Tooltip` pages, and scratchpad tabs — rewiring dates to your shared Databricks calendar table.
- **Flags data-prep logic trapped in Power BI:** Detects Power Query (`M`) transformations and generates ready-to-run Databricks SQL (`Gold Views`) so row-level data prep lives cleanly in Databricks first.
- **Extracts true brand colors & visible charts:** Reads real visible charts and theme colors while ignoring stale/orphaned color selectors left over from old edits.
- **Confirms exact report-to-model & schema matching:** Ensures every report binds to its true semantic model (including on Personal workspaces) and target Databricks Unity Catalog schema.

### Step 3 — How Each Intermediate File Is Created (and Why It Exists)

| Intermediate File | How We Create It | Why It Is Needed |
|---|---|---|
| **`.pbit` (Clean Power BI Template)** | Fabric has no "download `.pbit`" API, so our headless packager assembles a real, spec-compliant `.pbit` by combining the cleaned semantic model (`TMSL`), cleaned `Report/Layout`, and embedded `StaticResources` — with **zero raw data rows**. | Lightweight (~80 KB), pure-metadata format that Databricks Genie Code `/importBI` natively expects (unlike `.pbix`, which bundles gigabytes of cached data). |
| **`.tmdl.zip` *(shared models only)*** | Pulled read-only from Fabric's `TMDL` definition API (or Fabric Git mirror), cleaned of auto-date bloat, and bundled into a compact archive. | Created automatically when 2+ reports share a semantic model so Genie Code builds **one shared Unity Catalog Metric View** instead of duplicating KPI formulas across every dashboard. |
| **`*_visual_spec.json`** | Extracted directly from the `.pbit`'s visible pages and theme settings (filtering out hidden bookmark layers, hidden tooltip pages, and orphaned color selectors). | Gives Genie Code a structured blueprint of every visible page, chart type, position, and the exact Power BI hex color palette (e.g., `#01B8AA`, `#374649`, `#FD625E`, `#F2C80F`). |
| **`.pdf` (Visual Snapshot)** | Auto-exported via Power BI's `ExportTo PDF` API on Fabric/Premium capacities (with bounded concurrency & rate-limit retry), or uploaded via **Attach PDF** on Pro workspaces. | Provides a visual reference alongside `.pbit` so Genie Code matches spacing, chart styles, and brand colors closely. |

### Step 4 — Lock Migration Plan & Governance Approval
Think of **Lock Migration Plan** like sealing an envelope before a manager signs off on it:
1. **Checks blockers:** Verifies active reports are selected and no blocking Power Query (`M`) Gold Views remain unresolved.
2. **Freezes an exact canonical snapshot:** Captures the exact source workspace, selected reports, models, excluded/retired reports, target Databricks catalog/schema, and staging volume into a fixed JSON plan (hidden behind a clean *"View Technical Snapshot (SHA-256)"* toggle).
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
- **Release Export & One-Click Rollback:** Exports versioned release bundles for promotion and preserves automatic pre-change snapshots so any dashboard can be undone in one click.

---

## 4. How Hashing (`SHA-256`) Protects Integrity & Privacy

Cryptographic hashing is used in **three specific places** across the platform:

1. **Migration Plan Integrity (`manifest.sha256`):** Step 4 computes a SHA-256 fingerprint of the locked plan, and approval is bound strictly to that hash. Any post-approval change to reports or target schemas causes a mismatch and blocks execution until re-approved.
2. **Staged File Integrity (`artifact_sha256`):** Every packaged `.pbit` and `.tmdl.zip` records a SHA-256 checksum in the run ledger and `handoff.json`, verifying that the exact clean file packaged by the factory arrived intact in Databricks Unity Catalog.
3. **Privacy-Safe Usage Analytics (`HMAC-SHA-256`):** When evaluating Power BI viewer activity to identify unused reports, individual viewer identities are one-way hashed with a secret salt so unique viewer counts stay accurate without storing employee emails.

---

## 5. Production Deployment & Optional Genie Code CLI Execution

The BI Migration Factory adapts cleanly to your target production environment:

| Deployment Environment | How Genie Code Runs | Production Notes |
|---|---|---|
| **Hosted Databricks App *(Recommended Prod)*** | **Copy `/importBI` Command + Open in Databricks ↗** | Works cleanly across all users under each person's native Databricks SSO / Unity Catalog identity, with zero token maintenance or CLI dependencies. |
| **Engineer Workstation / Dedicated Migration VM** | **Optional 1-Click Genie Code CLI (`genie exec`)** | When Databricks's official `genie` CLI is installed and signed in (`databricks auth login`), Step 5 automatically unlocks **"Run via Genie CLI"** and **"Run Batches in Parallel"** with live log streaming directly inside the app. *(Requires interactive user OAuth U2M login; not supported with static PATs or Service Principals.)* |

---

## 6. Enterprise Safeguards & Business Outcomes

- **100% Read-Only on Power BI / Fabric:** Existing reports, datasets, refresh schedules, and end-user access are never modified or interrupted.
- **Governed Zero-Retention AI:** Databricks Genie Code runs inside your workspace under Unity Catalog permissions with zero data retention (prompts and data are not used to train third-party models).
- **Encrypted Credentials:** Platform accounts and tokens are encrypted at rest and never exposed in plain text.
- **One-Click Rollback:** Automatic pre-change snapshots let teams undo any dashboard change cleanly at any time.

| Team | Role in the Process | Value Delivered |
|---|---|---|
| **BI & Analytics Teams** | Select reports, review readiness, and run the single-screen Genie Code batches | Migrates single reports or 70+ report workspaces in days instead of months while preserving charts and brand colors |
| **Data & Platform Engineers** | Review flagged Gold View SQL, verify shared Metric Views, and promote releases | Enforces a single governed semantic layer in Unity Catalog with zero duplicate KPI logic |
| **Business Owners & Approvers** | Approve locked SHA-256 migration plans and review live numeric parity checks | Guarantees consistent numbers across dashboards with zero disruption to live Power BI reporting |

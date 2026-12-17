# BI Migration Factory — Cost & Latency Brief

**Scope:** Power BI / Microsoft Fabric → Databricks Unity Catalog Metric Views & AI/BI Dashboards  
**Scale Modeled:** **10 Reports** (Pilot / Department Wave) & **100 Reports** (Business-Unit Wave)

---

## Executive Summary

**BI Migration Factory** automates end-to-end Power BI migration to Databricks across two governed execution modes — **Direct Automated (Lakeview API)** for ultra-fast, zero-LLM deterministic publishing, and **Genie Code (`/importBI`)** for complex DAX logic and rich visual fidelity.

> **Bottom Line for Leadership (100-Report Enterprise Wave)**
> - **Platform Cost:** **$5 – $9** (Lakeview API) or **$27 – $64** (Genie Code) — compared to **$60,000 – $100,000+** in manual BI developer effort.
> - **Delivery Latency:** **50 – 85 minutes** (Lakeview API) or **2.5 – 4.5 hours** (Genie Code parallel batches) — compared to **4 – 6 months** manually.
> - **100% Inside Databricks:** Compute, Genie Code, and optional Vision AI QA run natively inside your Databricks workspace with zero third-party API egress.

---

## At-a-Glance Comparison: 10 Reports vs. 100 Reports

### 10 Reports — Pilot / Department Cohort

| Metric | Direct Automated (Lakeview API) | Genie Code (`/importBI`) | Manual Migration Benchmark |
| :--- | :--- | :--- | :--- |
| **End-to-End Elapsed Time** | **10 – 16 minutes** | **25 – 45 minutes** | **60 – 100 engineer hours** *(2–3 weeks)* |
| **Effective Time / Report** | 1.0 – 1.6 min | 2.5 – 4.5 min *(3 parallel batches)* | 6 – 10 hours |
| **Databricks Genie AI Cost** | $0.00 *(deterministic Python)* | $0.00 *(within 150-DBU free tier)*<br>or $2.80 – $4.90 *(paid list rate)* | N/A |
| **SQL Warehouse Compute** | $0.30 – $0.50 | $0.70 – $1.20 | N/A |
| **Optional Vision AI QA** *(Databricks Model Serving)* | $0.30 – $0.50 | $0.30 – $0.50 | N/A |
| **Total Platform Cost** | **$0.50 – $1.00** | **$1 – $2** *(free tier)* / **$4 – $7** *(list)* | **$6,000 – $10,000** *(labor)* |

---

### 100 Reports — Enterprise Business-Unit Wave

| Metric | Direct Automated (Lakeview API) | Genie Code (`/importBI`) | Manual Migration Benchmark |
| :--- | :--- | :--- | :--- |
| **End-to-End Elapsed Time** | **50 – 85 minutes** | **2.5 – 4.5 hours** | **600 – 1,000 engineer hours** *(4–6 months)* |
| **Effective Time / Report** | 0.5 – 0.85 min | 1.5 – 2.7 min *(3–5 parallel batches)* | 6 – 10 hours |
| **Databricks Genie AI Cost** | $0.00 *(deterministic Python)* | $18 – $49 *(400–700 DBUs)* | N/A |
| **SQL Warehouse Compute** | $2.10 – $3.50 | $5.60 – $9.80 | N/A |
| **Optional Vision AI QA** *(Databricks Model Serving)* | $3.00 – $5.00 | $3.00 – $5.00 | N/A |
| **Total Platform Cost** | **$5 – $9** | **$27 – $64** | **$60,000 – $100,000+** *(labor)* |

---

## Stage-by-Stage Latency Breakdown

```mermaid
flowchart LR
    S1["Steps 1-4: Pre-Flight & Governance\n(10 rpts: 3-5m | 100 rpts: 10-15m)"] --> S2["Step 5: Build Metric Views & Dashboards\nLakeview API: 3-6m / 25-45m\nGenie Code: 12-22m / 1.5-3.0h"]
    S2 --> S3["Step 6: Live DAX vs SQL Parity & Validation\nLakeview API: 3-5m / 15-25m\nGenie Code: 8-15m / 45-75m"]
    S3 --> S4["Release: DABs Git Bundle\n(< 1 min)"]
```

| Workflow Stage | 10 Reports (Lakeview API) | 10 Reports (Genie Code) | 100 Reports (Lakeview API) | 100 Reports (Genie Code) |
| :--- | :--- | :--- | :--- | :--- |
| **Steps 1–4: Pre-Flight & Governance**<br>Connect Fabric/UC, Data Availability Advisor scan, Medallion wave triage, Manifest hash lock & approval | 3 – 5 min | 3 – 5 min | 10 – 15 min | 10 – 15 min |
| **Step 5a: Extraction & Sanitization**<br>Extract `.pbit`/TMDL, strip Auto-Date bloat, extract Power BI theme/colors & PDFs, stage to UC Volume | 1 – 2 min | 1 – 2 min | 5 – 10 min | 5 – 10 min |
| **Step 5b: Metric View & Dashboard Build**<br>Create UC Metric Views (`mv_*`) + publish AI/BI Dashboards *(Genie runs 3–5 concurrent batch workers)* | 2 – 4 min | 11 – 20 min | 20 – 35 min | 85 – 170 min |
| **Step 6: Validation & Release**<br>Reconcile dashboards, run live Fabric DAX vs. Databricks SQL parity (KPIs, charts, slicers), Structural + Visual QA, DABs export *(includes optional polish on ~25% of Genie reports)* | 3 – 5 min | 8 – 15 min | 15 – 25 min | 45 – 75 min |
| **Total End-to-End Elapsed Time** | **10 – 16 min** | **25 – 45 min** | **50 – 85 min** | **2.5 – 4.5 hours** |

> **Why Bulk Scale Accelerates Throughput:** Steps 1–4 execute once per wave rather than per report, Serverless SQL Warehouse cold-start (~30–60 sec) occurs only once, shared semantic models compile once as governed UC Metric Views, and Step 5 executes across concurrent parallel batches.

---

## Cost Model & Pricing Assumptions

All estimates are anchored to published **Databricks Pay-As-You-Go list rates** (enterprise contract discounts will reduce these numbers further):

| Resource | List Rate Assumption | Usage Driver in BI Migration Factory |
| :--- | :--- | :--- |
| **Serverless SQL Warehouse (2X-Small)** | **$0.70 / DBU** × 4 DBUs/hr = **$2.80 / hr** *(billed per second; auto-stops when idle)* | Metric View DDL (`CREATE OR REPLACE VIEW ... WITH METRICS`), Genie validation queries, and Step 6 live SQL numeric parity checks |
| **Databricks Genie Code (AI/LLM)** | **150 free DBUs/month per user**, then **$0.07 / DBU** | `/importBI` execution (~3–6 DBUs/report) + optional Step 6 visual polish pass (~2–4 DBUs on ~25% of complex reports) |
| **Optional Vision AI QA (Layer 2)** | **~$0.03 – $0.05 / report** *(Databricks Mosaic AI Model Serving)* | Optional side-by-side source vs. target screenshot comparison hosted inside Databricks (deterministic Layer 1 JSON + SQL parity has $0 LLM cost) |
| **Unity Catalog Volume & APIs** | **< $0.001 / report** | Staging sanitized `.pbit`, `.tmdl`, and reference PDFs (1–5 MB/report) + Fabric/Lakeview REST API calls |
| **Typical Report Complexity** | **2–4 visible pages · 8–15 visuals · 5–10 UC tables** | Standard enterprise BI report with shared or dedicated semantic model |

---

## When to Use Each Mode (Executive Guidance)

| Execution Mode | Best Fit | Tradeoff |
| :--- | :--- | :--- |
| **Direct Automated (Lakeview API)** | High-volume standard KPI & operational reports; required for zero-click execution inside **hosted Databricks Apps**. | Ultra-fast (< 1 min/report) and lowest cost ($5–$9 per 100 reports); complex DAX time-intelligence (`SAMEPERIODLASTYEAR`, intricate custom themes) may require light post-migration review. |
| **Genie Code (`/importBI`)** | Complex executive dashboards with intricate DAX `CALCULATE`/YoY logic, multi-series custom themes, and rich layouts. | Highest first-pass DAX & visual fidelity with built-in 1-click visual polish; takes ~2–3× longer and uses Genie DBUs (still < $0.65/report). |

---

## Key Cost & Schedule Factors to Plan For

1. **Upstream Data Readiness (Primary Schedule Factor):** Platform migration takes hours, while reports missing Gold-layer tables or columns are automatically flagged and gated in Step 3 (**Data Availability Advisor & Medallion Triage**). Data engineering lead time for missing tables is separate from BI migration compute cost.
2. **Unity Catalog Permissions:** Deploying Metric Views directly into each report's target schema requires `USE SCHEMA` and `CREATE TABLE` privileges on that schema; granting these upfront avoids fallback cycles.
3. **Human UAT & Business Sign-Off:** Technical migration and automated DAX-vs-SQL numeric parity complete in minutes/hours; plan 1–2 business days per wave for business stakeholder sign-off using the exported **Validation Reports**.

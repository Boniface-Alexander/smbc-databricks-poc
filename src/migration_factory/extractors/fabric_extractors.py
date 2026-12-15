from __future__ import annotations

import base64
import json
import zipfile
from datetime import datetime, timedelta, timezone
from io import BytesIO
from pathlib import Path
from typing import Any

import httpx

from migration_factory.models import (
    LayoutFormat,
    ReportInfo,
    SemanticModelInfo,
    TableMappingRule,
    UsageMetrics,
    WorkspaceInfo,
)
from migration_factory.packager.pbir_adapter import pbir_to_legacy_report_json
from migration_factory.ports import LayoutBundle, ModelBundle


class FabricGitExtractor:
    """Priority 1 Read-Only Extractor: reads native PBIP (TMDL/TMSL + report.json) from a synced Git mirror."""

    def __init__(self, repo_root: str | Path) -> None:
        self.repo_root = Path(repo_root)

    def fetch_model(self, workspace_id: str, model_id: str) -> ModelBundle:
        model_dir = self.repo_root / workspace_id / f"{model_id}.SemanticModel"
        bim_path = model_dir / "model.bim"
        tmsl_bim: dict[str, Any] = {}
        tmdl_files: dict[str, str] = {}
        m_expressions: dict[str, str] = {}

        if bim_path.exists():
            tmsl_bim = json.loads(bim_path.read_text(encoding="utf-8"))
        tmdl_dir = model_dir / "definition"
        if tmdl_dir.exists():
            for p in sorted(tmdl_dir.rglob("*.tmdl")):
                rel = str(p.relative_to(tmdl_dir))
                content = p.read_text(encoding="utf-8")
                tmdl_files[rel] = content
                if "Databricks" in content or "Table." in content:
                    m_expressions[rel] = content

        for tbl in tmsl_bim.get("model", {}).get("tables", []):
            for part in tbl.get("partitions", []):
                expr = part.get("source", {}).get("expression")
                if expr:
                    m_expressions[tbl["name"]] = "\n".join(expr) if isinstance(expr, list) else str(expr)

        return ModelBundle(
            model_id=model_id,
            name=tmsl_bim.get("name", model_id),
            tmsl_bim=tmsl_bim,
            tmdl_files=tmdl_files,
            m_expressions=m_expressions,
            last_refresh_utc=datetime.now(timezone.utc).isoformat(),
        )

    def fetch_report_layout(self, workspace_id: str, report_id: str) -> LayoutBundle:
        report_dir = self.repo_root / workspace_id / f"{report_id}.Report"
        pbir_meta_path = report_dir / "definition.pbir"
        report_json_path = report_dir / "report.json"
        static_resources: dict[str, bytes] = {}

        res_dir = report_dir / "StaticResources"
        if res_dir.exists():
            for f in res_dir.rglob("*"):
                if f.is_file():
                    static_resources[f"Report/StaticResources/{f.relative_to(res_dir)}"] = f.read_bytes()

        if report_json_path.exists():
            return LayoutBundle(
                report_id=report_id,
                name=report_id,
                model_id=self._extract_model_ref(pbir_meta_path),
                layout_format=LayoutFormat.PBIR_LEGACY.value,
                report_json=json.loads(report_json_path.read_text(encoding="utf-8")),
                static_resources=static_resources,
            )

        def_dir = report_dir / "definition"
        if def_dir.exists():
            parts = {
                str(p.relative_to(def_dir)): json.loads(p.read_text(encoding="utf-8"))
                for p in sorted(def_dir.rglob("*.json"))
            }
            return LayoutBundle(
                report_id=report_id,
                name=report_id,
                model_id=self._extract_model_ref(pbir_meta_path),
                layout_format=LayoutFormat.PBIR_ENHANCED.value,
                report_json=pbir_to_legacy_report_json(parts),
                pbir_parts=parts,
                static_resources=static_resources,
            )

        return LayoutBundle(
            report_id=report_id,
            name=report_id,
            model_id="",
            layout_format=LayoutFormat.UNSUPPORTED.value,
        )

    @staticmethod
    def _extract_model_ref(pbir_meta_path: Path) -> str:
        if not pbir_meta_path.exists():
            return ""
        meta = json.loads(pbir_meta_path.read_text(encoding="utf-8"))
        ref = meta.get("datasetReference", {})
        return str(ref.get("byPath", {}).get("path") or ref.get("byConnection", {}).get("pbiModelDatabaseName") or "")


class XmlaLiveConnectExtractor:
    """Priority 2 Read-Only Extractor: ExportReport?downloadType=LiveConnect (layout) + XMLA Read-Only (TMSL)."""

    def __init__(self, access_token: str) -> None:
        self.access_token = access_token

    def extract_layout_from_pbix_bytes(self, report_id: str, name: str, model_id: str, pbix_bytes: bytes) -> LayoutBundle:
        static_resources: dict[str, bytes] = {}
        report_json: dict[str, Any] | None = None
        with zipfile.ZipFile(BytesIO(pbix_bytes), "r") as zf:
            for member in zf.namelist():
                if member == "Report/Layout":
                    raw = zf.read(member)
                    try:
                        decoded = raw.decode("utf-16-le")
                    except UnicodeDecodeError:
                        decoded = raw.decode("utf-8", errors="ignore")
                    report_json = json.loads(decoded.lstrip("\ufeff").replace("\x00", ""))
                elif member.startswith("Report/StaticResources/"):
                    static_resources[member] = zf.read(member)
        return LayoutBundle(
            report_id=report_id,
            name=name,
            model_id=model_id,
            layout_format=LayoutFormat.PBIR_LEGACY.value if report_json else LayoutFormat.UNSUPPORTED.value,
            report_json=report_json,
            static_resources=static_resources,
        )

    def fetch_liveconnect_pbix(self, workspace_id: str, report_id: str) -> bytes:
        url = f"https://api.powerbi.com/v1.0/myorg/groups/{workspace_id}/reports/{report_id}/Export?downloadType=LiveConnect"
        resp = httpx.get(url, headers={"Authorization": f"Bearer {self.access_token}"}, timeout=60.0)
        resp.raise_for_status()
        return resp.content


class FabricApiExtractor:
    """Priority 3 Extractor (requires ReadWrite security waiver): calls Fabric REST getDefinition APIs."""

    def __init__(self, access_token: str) -> None:
        self.access_token = access_token

    def parse_definition_parts(self, parts: list[dict[str, Any]]) -> dict[str, str]:
        decoded: dict[str, str] = {}
        for part in parts:
            if part.get("payloadType") == "InlineBase64":
                decoded[part["path"]] = base64.b64decode(part["payload"]).decode("utf-8")
        return decoded


class DemoFabricExtractor:
    """Realistic seeded Fabric/Power BI banking tenant for local end-to-end execution and POC validation."""

    def __init__(self) -> None:
        now = datetime.now(timezone.utc)
        self.workspaces: list[WorkspaceInfo] = [
            WorkspaceInfo(
                workspace_id="ws_treasury_prod",
                name="SMBC Treasury & Liquidity",
                capacity_type="Fabric F64",
                git_connected=True,
                xmla_read_only=True,
                report_count=5,
                model_count=2,
            ),
            WorkspaceInfo(
                workspace_id="ws_retail_banking",
                name="SMBC Commercial Lending",
                capacity_type="Fabric F64",
                git_connected=True,
                xmla_read_only=True,
                report_count=3,
                model_count=1,
            ),
        ]

        self.models: dict[str, SemanticModelInfo] = {
            "mdl_treasury_core": SemanticModelInfo(
                model_id="mdl_treasury_core",
                workspace_id="ws_treasury_prod",
                name="Treasury_Core_Model",
                storage_mode="Import",
                last_refresh_utc=now - timedelta(hours=2),
                tables=["Fact_Liquidity_Positions", "Dim_Desk", "Dim_Currency", "LocalDateTable_9f3a12"],
                measure_count=18,
                rls_roles=["EMEA_Desk", "APAC_Desk", "Global_Exec"],
                has_m_transforms=False,
                local_date_table_count=1,
            ),
            "mdl_fx_risk": SemanticModelInfo(
                model_id="mdl_fx_risk",
                workspace_id="ws_treasury_prod",
                name="FX_Exposure_Model",
                storage_mode="Import",
                last_refresh_utc=now - timedelta(hours=3),
                tables=["Fact_FX_Trades", "Dim_Counterparty", "Calc_Risk_Buckets"],
                measure_count=12,
                rls_roles=["Risk_Analyst", "CRO_Office"],
                has_m_transforms=True,
                local_date_table_count=2,
            ),
            "mdl_commercial_loans": SemanticModelInfo(
                model_id="mdl_commercial_loans",
                workspace_id="ws_retail_banking",
                name="Commercial_Lending_Model",
                storage_mode="DirectQuery",
                last_refresh_utc=now - timedelta(minutes=15),
                tables=["Fact_Loan_Portfolio", "Dim_Borrower", "Dim_Branch"],
                measure_count=14,
                rls_roles=["Regional_Manager"],
                has_m_transforms=False,
                local_date_table_count=0,
            ),
        }

        self.raw_reports: list[dict[str, Any]] = [
            {
                "report_id": "rpt_daily_liquidity",
                "workspace_id": "ws_treasury_prod",
                "workspace_name": "SMBC Treasury & Liquidity",
                "name": "Executive Daily Liquidity Overview",
                "model_id": "mdl_treasury_core",
                "model_name": "Treasury_Core_Model",
                "owner": "a.tanaka@smbc.example",
                "layout_format": LayoutFormat.PBIR_LEGACY,
                "visual_count": 9,
                "page_count": 3,
                "custom_visuals": [],
                "views_28d": 1420,
                "unique_viewers_28d": 84,
                "days_since_last_view": 0,
                "trend_ratio": 0.72,
                "criticality": 1.0,
            },
            {
                "report_id": "rpt_desk_funding",
                "workspace_id": "ws_treasury_prod",
                "workspace_name": "SMBC Treasury & Liquidity",
                "name": "Regional Desk Funding & Cash Ladder",
                "model_id": "mdl_treasury_core",
                "model_name": "Treasury_Core_Model",
                "owner": "a.tanaka@smbc.example",
                "layout_format": LayoutFormat.PBIR_LEGACY,
                "visual_count": 7,
                "page_count": 2,
                "custom_visuals": [],
                "views_28d": 890,
                "unique_viewers_28d": 49,
                "days_since_last_view": 1,
                "trend_ratio": 0.61,
                "criticality": 0.9,
            },
            {
                "report_id": "rpt_lcr_regulatory",
                "workspace_id": "ws_treasury_prod",
                "workspace_name": "SMBC Treasury & Liquidity",
                "name": "LCR Regulatory Ratio Monitor",
                "model_id": "mdl_treasury_core",
                "model_name": "Treasury_Core_Model",
                "owner": "m.patel@smbc.example",
                "layout_format": LayoutFormat.PBIR_LEGACY,
                "visual_count": 6,
                "page_count": 2,
                "custom_visuals": [],
                "views_28d": 610,
                "unique_viewers_28d": 32,
                "days_since_last_view": 0,
                "trend_ratio": 0.55,
                "criticality": 1.0,
            },
            {
                "report_id": "rpt_fx_var_exposure",
                "workspace_id": "ws_treasury_prod",
                "workspace_name": "SMBC Treasury & Liquidity",
                "name": "FX Exposure & VaR Attribution",
                "model_id": "mdl_fx_risk",
                "model_name": "FX_Exposure_Model",
                "owner": "k.sato@smbc.example",
                "layout_format": LayoutFormat.PBIR_LEGACY,
                "visual_count": 11,
                "page_count": 3,
                "custom_visuals": [],
                "views_28d": 540,
                "unique_viewers_28d": 28,
                "days_since_last_view": 2,
                "trend_ratio": 0.58,
                "criticality": 0.85,
            },
            {
                "report_id": "rpt_treasury_legacy_q3",
                "workspace_id": "ws_treasury_prod",
                "workspace_name": "SMBC Treasury & Liquidity",
                "name": "Treasury Ad-Hoc Q3 2024 Snapshot (Unused)",
                "model_id": "mdl_treasury_core",
                "model_name": "Treasury_Core_Model",
                "owner": "legacy.team@smbc.example",
                "layout_format": LayoutFormat.PBIR_LEGACY,
                "visual_count": 4,
                "page_count": 1,
                "custom_visuals": [],
                "views_28d": 0,
                "unique_viewers_28d": 0,
                "days_since_last_view": None,
                "trend_ratio": 0.0,
                "criticality": 0.1,
            },
            {
                "report_id": "rpt_loan_origination",
                "workspace_id": "ws_retail_banking",
                "workspace_name": "SMBC Commercial Lending",
                "name": "Commercial Loan Origination Scorecard",
                "model_id": "mdl_commercial_loans",
                "model_name": "Commercial_Lending_Model",
                "owner": "r.chen@smbc.example",
                "layout_format": LayoutFormat.PBIR_LEGACY,
                "visual_count": 8,
                "page_count": 2,
                "custom_visuals": [],
                "views_28d": 760,
                "unique_viewers_28d": 41,
                "days_since_last_view": 1,
                "trend_ratio": 0.66,
                "criticality": 0.8,
            },
            {
                "report_id": "rpt_credit_pbir_v2",
                "workspace_id": "ws_retail_banking",
                "workspace_name": "SMBC Commercial Lending",
                "name": "Credit Portfolio Stress Explorer (Enhanced PBIR)",
                "model_id": "mdl_commercial_loans",
                "model_name": "Commercial_Lending_Model",
                "owner": "r.chen@smbc.example",
                "layout_format": LayoutFormat.PBIR_ENHANCED,
                "visual_count": 10,
                "page_count": 2,
                "custom_visuals": ["DenebCustomVisual"],
                "views_28d": 320,
                "unique_viewers_28d": 19,
                "days_since_last_view": 3,
                "trend_ratio": 0.50,
                "criticality": 0.6,
            },
            {
                "report_id": "rpt_branch_archive_old",
                "workspace_id": "ws_retail_banking",
                "workspace_name": "SMBC Commercial Lending",
                "name": "Branch Print Pack Archive (Unused)",
                "model_id": "mdl_commercial_loans",
                "model_name": "Commercial_Lending_Model",
                "owner": "r.chen@smbc.example",
                "layout_format": LayoutFormat.PBIR_LEGACY,
                "visual_count": 3,
                "page_count": 1,
                "custom_visuals": [],
                "views_28d": 0,
                "unique_viewers_28d": 0,
                "days_since_last_view": None,
                "trend_ratio": 0.0,
                "criticality": 0.0,
            },
        ]

    def default_mappings(self, target_catalog: str = "prod_gold") -> list[TableMappingRule]:
        return [
            TableMappingRule(
                source_model_id="mdl_treasury_core",
                pbi_table="Fact_Liquidity_Positions",
                uc_catalog=target_catalog,
                uc_schema="treasury",
                uc_table="fct_liquidity_positions",
                column_renames={"Pos_Amt_USD": "position_amount_usd", "AsOfDt": "as_of_date"},
                uc_verified=True,
                has_uc_comments=True,
                has_pk_fk=True,
            ),
            TableMappingRule(
                source_model_id="mdl_treasury_core",
                pbi_table="Dim_Desk",
                uc_catalog=target_catalog,
                uc_schema="treasury",
                uc_table="dim_desk",
                uc_verified=True,
                has_uc_comments=True,
                has_pk_fk=True,
            ),
            TableMappingRule(
                source_model_id="mdl_treasury_core",
                pbi_table="Dim_Currency",
                uc_catalog=target_catalog,
                uc_schema="common",
                uc_table="dim_currency",
                uc_verified=True,
                has_uc_comments=True,
                has_pk_fk=True,
            ),
            TableMappingRule(
                source_model_id="mdl_fx_risk",
                pbi_table="Fact_FX_Trades",
                uc_catalog=target_catalog,
                uc_schema="risk",
                uc_table="fct_fx_trades",
                column_renames={"NotionalAmt": "notional_amount_usd"},
                uc_verified=True,
                has_uc_comments=True,
                has_pk_fk=False,
            ),
            TableMappingRule(
                source_model_id="mdl_fx_risk",
                pbi_table="Dim_Counterparty",
                uc_catalog=target_catalog,
                uc_schema="risk",
                uc_table="dim_counterparty",
                uc_verified=True,
                has_uc_comments=False,
                has_pk_fk=True,
            ),
            TableMappingRule(
                source_model_id="mdl_commercial_loans",
                pbi_table="Fact_Loan_Portfolio",
                uc_catalog=target_catalog,
                uc_schema="lending",
                uc_table="fct_loan_portfolio",
                uc_verified=True,
                has_uc_comments=True,
                has_pk_fk=True,
            ),
            TableMappingRule(
                source_model_id="mdl_commercial_loans",
                pbi_table="Dim_Borrower",
                uc_catalog=target_catalog,
                uc_schema="lending",
                uc_table="dim_borrower",
                uc_verified=True,
                has_uc_comments=True,
                has_pk_fk=True,
            ),
            TableMappingRule(
                source_model_id="mdl_commercial_loans",
                pbi_table="Dim_Branch",
                uc_catalog=target_catalog,
                uc_schema="common",
                uc_table="dim_branch",
                uc_verified=True,
                has_uc_comments=True,
                has_pk_fk=True,
            ),
        ]

    def fetch_model(self, workspace_id: str, model_id: str) -> ModelBundle:
        info = self.models[model_id]
        tables: list[dict[str, Any]] = []
        m_expressions: dict[str, str] = {}

        for tbl_name in info.tables:
            is_local_date = tbl_name.startswith("LocalDateTable_")
            is_calc = tbl_name.startswith("Calc_")
            if is_local_date:
                tables.append(
                    {
                        "name": tbl_name,
                        "isHidden": True,
                        "showAsVariationsOnly": True,
                        "columns": [{"name": "Date", "dataType": "dateTime"}],
                        "partitions": [
                            {"name": tbl_name, "mode": "import", "source": {"type": "calculated", "expression": "Calendar(Date(2020,1,1), Date(2028,12,31))"}}
                        ],
                    }
                )
            elif is_calc:
                m_expr = (
                    'let Source = Databricks.Catalogs("adb-smbc.azuredatabricks.net", "/sql/1.0/warehouses/wh1"), '
                    'Filtered = Table.SelectRows(Source, each [RiskFlag] = "ACTIVE"), '
                    'Pivoted = Table.Pivot(Filtered, {"0-30D","31-90D"}, "Bucket", "NotionalAmt", List.Sum) in Pivoted'
                )
                m_expressions[tbl_name] = m_expr
                tables.append(
                    {
                        "name": tbl_name,
                        "columns": [{"name": "CounterpartyId", "dataType": "string"}, {"name": "Bucket0_30", "dataType": "double"}],
                        "partitions": [{"name": tbl_name, "mode": "import", "source": {"type": "m", "expression": [m_expr]}}],
                    }
                )
            else:
                simple_m = f'let Source = Databricks.Catalogs("adb-smbc.azuredatabricks.net", "/sql/1.0/warehouses/wh1"), T = Source{{[Name="{tbl_name}"]}}[Data] in T'
                m_expressions[tbl_name] = simple_m
                measures = []
                if tbl_name.startswith("Fact_"):
                    measures = [
                        {"name": "Total Exposure USD", "expression": f"SUM('{tbl_name}'[AmountUSD])", "formatString": "$#,0.00"},
                        {"name": "LCR Coverage Ratio", "expression": f"DIVIDE(SUM('{tbl_name}'[HQLA]), SUM('{tbl_name}'[NetOutflow]), 0)", "formatString": "0.00%"},
                        {"name": "Active Counterparties", "expression": f"DISTINCTCOUNT('{tbl_name}'[CounterpartyKey])", "formatString": "#,0"},
                    ]
                tables.append(
                    {
                        "name": tbl_name,
                        "columns": [
                            {"name": "AsOfDate", "dataType": "dateTime"},
                            {"name": "AmountUSD", "dataType": "double"},
                            {"name": "HQLA", "dataType": "double"},
                            {"name": "NetOutflow", "dataType": "double"},
                            {"name": "CounterpartyKey", "dataType": "string"},
                            {"name": "DeskName", "dataType": "string"},
                        ],
                        "measures": measures,
                        "partitions": [{"name": tbl_name, "mode": "import", "source": {"type": "m", "expression": [simple_m]}}],
                    }
                )

        relationships = [
            {
                "name": f"rel_{info.tables[0]}_dim0",
                "fromTable": info.tables[0],
                "fromColumn": "DeskName",
                "toTable": info.tables[1],
                "toColumn": "DeskName",
            }
        ]
        if info.local_date_table_count > 0:
            relationships.append(
                {
                    "name": "rel_auto_localdate",
                    "fromTable": info.tables[0],
                    "fromColumn": "AsOfDate",
                    "toTable": "LocalDateTable_9f3a12",
                    "toColumn": "Date",
                }
            )

        tmsl_bim = {
            "name": info.name,
            "compatibilityLevel": 1567,
            "model": {
                "culture": "en-US",
                "defaultPowerBIDataSourceVersion": "powerBI_V3",
                "tables": tables,
                "relationships": relationships,
                "roles": [
                    {
                        "name": role_name,
                        "modelPermission": "read",
                        "tablePermissions": [{"name": info.tables[1], "filterExpression": f"[DeskName] = \"{role_name}\""}],
                    }
                    for role_name in info.rls_roles
                ],
            },
        }

        tmdl_files = {
            "model.tmdl": f"model {info.name}\n\tculture: en-US\n\tdefaultPowerBIDataSourceVersion: powerBI_V3\n",
            "tables/measures.tmdl": "\n".join(
                f"measure '{m['name']}' = {m['expression']}\n\tformatString: {m['formatString']}"
                for t in tables
                for m in t.get("measures", [])
            ),
        }

        return ModelBundle(
            model_id=model_id,
            name=info.name,
            tmsl_bim=tmsl_bim,
            tmdl_files=tmdl_files,
            m_expressions=m_expressions,
            last_refresh_utc=info.last_refresh_utc.isoformat() if info.last_refresh_utc else None,
        )

    def fetch_report_layout(self, workspace_id: str, report_id: str) -> LayoutBundle:
        meta = next(r for r in self.raw_reports if r["report_id"] == report_id)
        if meta["layout_format"] == LayoutFormat.PBIR_ENHANCED:
            return LayoutBundle(
                report_id=report_id,
                name=meta["name"],
                model_id=meta["model_id"],
                layout_format=LayoutFormat.PBIR_ENHANCED.value,
                pbir_parts={"definition/pages/page1.json": {"name": "Overview", "visuals": meta["visual_count"]}},
            )

        report_json = {
            "id": 0,
            "resourcePackages": [],
            "sections": [
                {
                    "id": idx,
                    "name": f"ReportSection{idx}",
                    "displayName": f"Page {idx + 1} - {meta['name'][:24]}",
                    "ordinal": idx,
                    "width": 1280,
                    "height": 720,
                    "visualContainers": [
                        {
                            "x": (v % 3) * 410 + 20,
                            "y": (v // 3) * 230 + 20,
                            "width": 390,
                            "height": 210,
                            "config": json.dumps(
                                {
                                    "name": f"visual_{idx}_{v}",
                                    "singleVisual": {
                                        "visualType": ["card", "clusteredBarChart", "lineChart", "pivotTable", "slicer"][v % 5],
                                        "projections": {
                                            "Y": [{"queryRef": f"{meta['model_name']}.Total Exposure USD"}],
                                            "Category": [{"queryRef": "Dim_Desk.DeskName"}],
                                        },
                                    },
                                }
                            ),
                        }
                        for v in range(max(2, meta["visual_count"] // max(1, meta["page_count"])))
                    ],
                }
                for idx in range(meta["page_count"])
            ],
        }

        return LayoutBundle(
            report_id=report_id,
            name=meta["name"],
            model_id=meta["model_id"],
            layout_format=LayoutFormat.PBIR_LEGACY.value,
            report_json=report_json,
        )


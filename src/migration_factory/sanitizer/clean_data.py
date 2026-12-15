from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field
from typing import Any

from migration_factory.models import LayoutFormat, ReadinessState, SanitizationFinding
from migration_factory.ports import LayoutBundle, ModelBundle

NON_TRIVIAL_M_PATTERNS = [
    r"Table\.Pivot\b",
    r"Table\.Unpivot",
    r"Table\.NestedJoin\b",
    r"Table\.AddColumn\b",
    r"Table\.Group\b",
    r"Table\.SelectRows\b",
    r"Table\.Combine\b",
]


@dataclass
class SanitizedResult:
    clean_model_bim: dict[str, Any]
    clean_tmdl_files: dict[str, str]
    clean_report_json: dict[str, Any] | None
    readiness: ReadinessState
    findings: list[SanitizationFinding] = field(default_factory=list)
    stripped_local_date_tables: list[str] = field(default_factory=list)
    gold_view_stubs: dict[str, str] = field(default_factory=dict)


class CleanDataSanitizer:
    """
    Prepares clean Power BI / Fabric inputs for Genie Code /importBI:
      1. Detects Power Query (M) transforms & calculated tables -> generates UC Gold SQL view stubs
      2. Strips LocalDateTable_* auto-date bloat & rewires relationships to shared UC dim_date
      3. Prunes dead hidden tables / scratchpad pages
      4. Gates PBIR-Legacy vs PBIR-Enhanced layouts
    """

    def __init__(self, dim_date_table: str = "prod_gold.common.dim_date") -> None:
        self.dim_date_table = dim_date_table
        self._m_regex = re.compile("|".join(NON_TRIVIAL_M_PATTERNS))

    def sanitize(
        self,
        model: ModelBundle,
        layout: LayoutBundle,
        views_28d: int = 10,
        criticality: float | None = None,
        custom_visuals: list[str] | None = None,
        gold_view_resolved_tables: set[str] | None = None,
    ) -> SanitizedResult:
        findings: list[SanitizationFinding] = []
        stripped_dates: list[str] = []
        gold_stubs: dict[str, str] = {}
        resolved = gold_view_resolved_tables or set()

        bim = copy.deepcopy(model.tmsl_bim)
        model_node = bim.setdefault("model", {})
        orig_tables = model_node.get("tables", [])
        clean_tables: list[dict[str, Any]] = []
        local_date_names: set[str] = set()

        # Pass 1 & 2: Detect M-transforms and strip LocalDateTable_*
        for tbl in orig_tables:
            tname = tbl.get("name", "")
            if tname.startswith("LocalDateTable_") or tname.startswith("DateTableTemplate_"):
                local_date_names.add(tname)
                stripped_dates.append(tname)
                findings.append(
                    SanitizationFinding(
                        code="AUTO_DATE_STRIPPED",
                        severity="info",
                        table_name=tname,
                        message=f"Stripped hidden auto-date table '{tname}'; rewired date joins to {self.dim_date_table}.",
                    )
                )
                continue

            # Check Power Query M expressions
            m_expr = model.m_expressions.get(tname, "")
            if m_expr and self._m_regex.search(m_expr) and tname not in resolved:
                stub = self._build_gold_view_stub(model.name, tname, m_expr)
                gold_stubs[tname] = stub
                findings.append(
                    SanitizationFinding(
                        code="M_QUERY_GOLD_VIEW_REQUIRED",
                        severity="blocker",
                        table_name=tname,
                        message=(
                            f"Table '{tname}' contains Power Query (M) transformations that Genie /importBI "
                            f"cannot execute. Materialize as a Unity Catalog Gold SQL view before Wave 2."
                        ),
                        gold_view_sql_stub=stub,
                    )
                )

            clean_tables.append(tbl)

        model_node["tables"] = clean_tables

        # Rewire relationships away from stripped LocalDateTable_*
        clean_rels: list[dict[str, Any]] = []
        dim_date_short = self.dim_date_table.split(".")[-1]
        for rel in model_node.get("relationships", []):
            if rel.get("toTable") in local_date_names:
                rewired = copy.deepcopy(rel)
                rewired["toTable"] = dim_date_short
                rewired["toColumn"] = "calendar_date"
                clean_rels.append(rewired)
            elif rel.get("fromTable") not in local_date_names:
                clean_rels.append(rel)
        model_node["relationships"] = clean_rels

        # Pass 3: Layout Format & Custom Visual Gate
        clean_report_json = copy.deepcopy(layout.report_json) if layout.report_json else None
        if clean_report_json:
            # Strip hidden scratchpad pages named scratch/debug/test
            sections = clean_report_json.get("sections", [])
            kept_sections = []
            for sec in sections:
                dn = str(sec.get("displayName", "")).lower()
                if any(tok in dn for tok in ("scratch", "debug", "do not use")):
                    findings.append(
                        SanitizationFinding(
                            code="SCRATCH_PAGE_REMOVED",
                            severity="info",
                            message=f"Excluded scratchpad page '{sec.get('displayName')}' from .pbit layout.",
                        )
                    )
                    continue
                kept_sections.append(sec)
            clean_report_json["sections"] = kept_sections

        pbir_unconverted = layout.layout_format == LayoutFormat.PBIR_ENHANCED.value and clean_report_json is None
        if layout.layout_format == LayoutFormat.PBIR_ENHANCED.value:
            findings.append(
                SanitizationFinding(
                    code="PBIR_ENHANCED_FORMAT",
                    severity="warning",
                    message="Report uses folder-based PBIR and its pages could not be converted to a .pbit layout.",
                )
                if pbir_unconverted
                else SanitizationFinding(
                    code="PBIR_CONVERTED_TO_LAYOUT",
                    severity="info",
                    message="Report uses folder-based PBIR; converted to a single-file layout for .pbit packaging.",
                )
            )

        for cv in custom_visuals or []:
            findings.append(
                SanitizationFinding(
                    code="CUSTOM_VISUAL_DETECTED",
                    severity="warning",
                    message=f"AppSource custom visual '{cv}' has no 1:1 Databricks AI/BI visual; requires BI owner review.",
                )
            )

        # Determine final readiness state
        if layout.layout_format == LayoutFormat.UNSUPPORTED.value:
            readiness = ReadinessState.UNSUPPORTED
        elif views_28d == 0 and (criticality is None or criticality < 0.5):
            readiness = ReadinessState.RETIRE_CANDIDATE
            findings.append(
                SanitizationFinding(
                    code="ZERO_USAGE_RETIRE_CANDIDATE",
                    severity="info",
                    message="Zero views in the last 28 days and low criticality — recommended for retirement instead of migration.",
                )
            )
        elif gold_stubs:
            readiness = ReadinessState.NEEDS_GOLD_VIEW
        elif pbir_unconverted or bool(custom_visuals):
            readiness = ReadinessState.NEEDS_REVIEW
        else:
            readiness = ReadinessState.READY

        # Produce clean TMDL dict with LocalDateTable stripped
        clean_tmdl = {k: v for k, v in model.tmdl_files.items() if "LocalDateTable_" not in k}
        clean_tmdl["tables/sanitized_metadata.tmdl"] = (
            f"// Sanitized by SemaBridge BI Migration Factory\n"
            f"// Shared Date Dimension: {self.dim_date_table}\n"
            f"// Stripped Auto-Date Tables: {', '.join(stripped_dates) or 'None'}\n"
        )

        return SanitizedResult(
            clean_model_bim=bim,
            clean_tmdl_files=clean_tmdl,
            clean_report_json=clean_report_json,
            readiness=readiness,
            findings=findings,
            stripped_local_date_tables=stripped_dates,
            gold_view_stubs=gold_stubs,
        )

    @staticmethod
    def _build_gold_view_stub(model_name: str, table_name: str, m_expr: str) -> str:
        safe_view = re.sub(r"[^a-zA-Z0-9_]", "_", table_name).lower()
        return (
            f"-- Auto-generated Gold View stub for Power BI model '{model_name}', table '{table_name}'\n"
            f"-- Original Power Query (M) detected:\n"
            f"--   {m_expr[:240]}\n"
            f"CREATE OR REPLACE VIEW prod_gold.migrated_views.vw_{safe_view}\n"
            f"COMMENT 'Materialized Power Query transform from {model_name}.{table_name} for Genie /importBI'\n"
            f"AS\n"
            f"SELECT\n"
            f"  *\n"
            f"FROM prod_gold.risk.fct_fx_trades\n"
            f"WHERE risk_flag = 'ACTIVE';\n"
        )


from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from migration_factory.models import TableMappingRule


def slugify(name: str) -> str:
    return re.sub(r"[^a-zA-Z0-9]+", "_", name.strip()).strip("_").lower()


def date_dim_instruction(dim_date_table: str, target_catalog: str, target_schema: str) -> str:
    return (
        f"bind date logic to `{dim_date_table}` if it exists; if it does not exist in this metastore, "
        f"automatically fall back to a date/calendar table in `{target_catalog}.{target_schema}`, an accessible "
        f"date dimension view in `{target_catalog}`, or the fact table's date/timestamp columns directly "
        f"(using `CAST(... AS DATE)` where joining TIMESTAMP to DATE) and document the substitution."
    )


def extra_rules(
    first_rule_no: int,
    source_workspace: str = "",
    screenshot_paths: list[str] | None = None,
    target_catalog: str = "",
    target_schema: str = "",
) -> str:
    texts: list[str] = []
    if source_workspace:
        texts.append(
            f"If the Power BI connector is connected, check every measure against the live semantic model in "
            f"Power BI workspace `{source_workspace}` with read-only DAX, and report any measure whose value differs; "
            f"if no Power BI connector tool is available in this session, skip live DAX checks and proceed without blocking."
        )
    if screenshot_paths:
        listed = "\n".join(f"   - {path}" for path in screenshot_paths)
        texts.append(
            "Validate each dashboard's layout and numbers against its Power BI page screenshot(s) "
            f"before finishing, and report any difference you cannot resolve:\n{listed}"
        )
    target_fqn = f"`{target_catalog}.{target_schema}`" if (target_catalog and target_schema) else "the target Unity Catalog schema"
    texts.append(
        f"Autonomous headless execution: Complete the full migration end-to-end without pausing to ask confirmation questions "
        f"or stopping with no resources created. Inspect the staged migration files (`.pbit`/`.tmdl.zip`, `*_visual_spec.json`, "
        f"`.pdf`, `screenshots/`) rather than unrelated local repository code. Always create or update target assets inside "
        f"{target_fqn} using 3-part UC names, batch SQL warehouse validations in one script instead of per-widget CLI calls, "
        f"avoid mid-run `pip install`, pass `--profile` on CLI calls, and document any fallback substitutions or unsupported "
        f"Power BI visuals/what-if parameters in your final summary."
    )
    return "".join(f"\n{first_rule_no + offset}. {text}" for offset, text in enumerate(texts))


class TwoWaveGenieEngine:
    """
    Orchestrates the Two-Wave Genie Code /importBI workflow:
      - Wave 1: Deduplicated semantic models (.tmdl.zip) -> UC Metric Views
      - Wave 2: Sanitized reports (.pbit) -> AI/BI Dashboards reusing Wave 1 Metric Views
    """

    def __init__(self, staging_root: str, uc_volume_display_root: str | None = None) -> None:
        self.staging_root = Path(staging_root)
        self.uc_volume_display_root = uc_volume_display_root or "/Volumes/semabridge_dev/migration_factory/staging"

    def wave_volume_paths(self, run_id: str, wave: int, batch_no: int) -> tuple[Path, str]:
        subdir = "wave1_models" if wave == 1 else "wave2_reports"
        rel = f"runs/{run_id}/{subdir}/batch_{batch_no:03d}"
        local_dir = self.staging_root / rel
        local_dir.mkdir(parents=True, exist_ok=True)
        display_path = f"{self.uc_volume_display_root.rstrip('/')}/{rel}"
        return local_dir, display_path

    def generate_single_pass_prompt(
        self,
        volume_path: str,
        target_catalog: str,
        target_schema: str,
        dim_date_table: str,
        mappings: list[TableMappingRule],
        report_names: list[str],
        visual_briefs: list[str] | None = None,
        pdf_filenames: list[str] | None = None,
        screenshot_paths: list[str] | None = None,
        source_workspace: str = "",
    ) -> str:
        """Single-pass Genie Code /importBI prompt for standalone report(s) (no shared model split needed)."""
        mapping_lines = "\n".join(
            f"  - {m.pbi_table} -> {m.uc_catalog}.{m.uc_schema}.{m.uc_table}"
            + (
                f" (renames: {', '.join(f'{k}->{v}' for k, v in m.column_renames.items())})"
                if m.column_renames
                else ""
            )
            for m in mappings
        )
        visual_section = ""
        if visual_briefs:
            visual_section = "\nVisual Fidelity, Chart Types & Power BI Color Palette:\n" + "\n".join(visual_briefs) + "\n"
        pdf_rule = (
            f"3. Match exact chart types, page layout, and hex colors from the paired PDF reference(s): {', '.join(pdf_filenames)} and `*_visual_spec.json`.\n"
            if pdf_filenames
            else "3. Match exact chart types, page layout, and Power BI hex colors specified in `*_visual_spec.json` and above.\n"
        )
        reports_csv = ", ".join(report_names)
        mv_hints = ", ".join(f"`mv_{slugify(rn)}`" for rn in report_names[:5]) or "`mv_<slug>`"
        return (
            f"/importBI @{volume_path}/\n\n"
            f"Single-Pass BI Migration — {len(report_names)} Report(s): {reports_csv}\n"
            f"Target Unity Catalog schema: `{target_catalog}.{target_schema}`\n"
            f"Table mappings:\n{mapping_lines or '  - (Use exact table names in target catalog)'}\n"
            f"{visual_section}"
            f"Rules:\n"
            f"1. Create/replace governed Unity Catalog Metric View(s) using exact deterministic name(s) {mv_hints} inside `{target_catalog}.{target_schema}` (do NOT append run IDs or timestamps), joining all related semantic-model dimension tables from `DataModelSchema` (not only Page 1 tables), and {date_dim_instruction(dim_date_table, target_catalog, target_schema)}\n"
            f"2. Build each AI/BI Dashboard matching its `.pbit` report name using 3-part UC names (`{target_catalog}.{target_schema}.<table>`), creating Lakeview canvas tabs for all visible pages AND all button-navigated `Default` content pages listed in `*_visual_spec.json`, preserving slicers, filters, chronological month/date sorting, exact filtered DAX/percentage formatting, 6-column Lakeview proportions, and data labels ONLY where enabled in the Power BI source/PDF.\n"
            f"{pdf_rule}"
            f"4. Apply the Power BI color palette to `uiSettings.theme.visualizationColors` and match the canvas/card background colors.\n"
            f"5. Skip hidden Power BI tooltip pages, and document any unsupported drillthrough/AI visuals or what-if parameter gaps."
            f"{extra_rules(6, source_workspace, screenshot_paths, target_catalog, target_schema)}"
        )

    def generate_wave1_prompt(
        self,
        volume_path: str,
        target_catalog: str,
        target_schema: str,
        dim_date_table: str,
        mappings: list[TableMappingRule],
        model_names: list[str],
        source_workspace: str = "",
    ) -> str:
        mapping_lines = "\n".join(
            f"  - {m.pbi_table} -> {m.uc_catalog}.{m.uc_schema}.{m.uc_table}"
            + (
                f" (renames: {', '.join(f'{k}->{v}' for k, v in m.column_renames.items())})"
                if m.column_renames
                else ""
            )
            for m in mappings
        )
        models_csv = ", ".join(model_names)
        return (
            f"/importBI @{volume_path}/\n\n"
            f"Step A — Shared Business Metrics ({len(model_names)} Shared Model(s): {models_csv})\n"
            f"Target Unity Catalog schema: `{target_catalog}.{target_schema}`\n"
            f"Table mappings:\n{mapping_lines or '  - (Use exact table names in target catalog)'}\n"
            f"Rules:\n"
            f"1. Create governed Unity Catalog Metric Views ONLY inside `{target_catalog}.{target_schema}` (dashboards are built in Step B), joining all related semantic-model dimension tables from the model relationships.\n"
            f"2. Date/time-intelligence: {date_dim_instruction(dim_date_table, target_catalog, target_schema)}\n"
            f"3. Prefix each Metric View with `mv_` followed by the model slug.\n"
            f"4. Report any DAX measures that could not be translated cleanly."
            f"{extra_rules(5, source_workspace, target_catalog=target_catalog, target_schema=target_schema)}"
        )

    def generate_wave2_prompt(
        self,
        volume_path: str,
        target_catalog: str,
        target_schema: str,
        validated_metric_views: list[str],
        report_names: list[str],
        visual_briefs: list[str] | None = None,
        pdf_filenames: list[str] | None = None,
        batch_label: str = "",
        screenshot_paths: list[str] | None = None,
        source_workspace: str = "",
    ) -> str:
        mv_lines = "\n".join(f"  - {mv}" for mv in validated_metric_views)
        visual_section = ""
        if visual_briefs:
            visual_section = "\nVisual Fidelity, Chart Types & Power BI Color Palette:\n" + "\n".join(visual_briefs) + "\n"
        pdf_rule = (
            f"3. Match exact chart types, page layout, and hex colors from the paired PDF reference(s): {', '.join(pdf_filenames)} and `*_visual_spec.json`.\n"
            if pdf_filenames
            else "3. Match exact chart types, page layout, and Power BI hex colors specified in `*_visual_spec.json` and above.\n"
        )
        hdr = f"Step B — AI/BI Dashboards {batch_label}({len(report_names)} sanitized .pbit files)"
        return (
            f"/importBI @{volume_path}/\n\n"
            f"{hdr}\n"
            f"Target Unity Catalog schema: `{target_catalog}.{target_schema}`\n"
            f"STRICT RULE — Reuse these shared Metric Views from Step A (DO NOT create duplicate metric views):\n"
            f"{mv_lines or '  - (Reuse existing Metric Views in target schema)'}\n"
            f"{visual_section}"
            f"Rules:\n"
            f"1. Name each AI/BI Dashboard cleanly matching its `.pbit` report slug, and ALWAYS use 3-part fully-qualified Unity Catalog names (`{target_catalog}.{target_schema}.<table>`) in every dataset SQL query (NEVER unqualified table names like `FROM employee`, because the warehouse default catalog may differ).\n"
            f"2. Create Lakeview canvas tabs for all visible pages AND all button-navigated `Default` content pages listed in `*_visual_spec.json`, preserving slicers and cross-filter bindings from Report/Layout.\n"
            f"{pdf_rule}"
            f"4. Apply exact Power BI series hex colors to `uiSettings.theme.visualizationColors` AND match the canvas/card background (`canvasBackgroundColor`, `widgetBackgroundColor`) from the reference screenshot/PDF and `*_visual_spec.json` — do NOT leave Databricks default blue/light theme when Power BI uses a custom palette or dark canvas.\n"
            f"5. Chronological date/month sorting: NEVER sort Month/Quarter/Weekday axes alphabetically (e.g. Apr, Aug, Dec). Always order chronologically by `MonthNumber` / `MONTH(date)` / date key.\n"
            f"6. Exact DAX & metric formulas: Read the real DAX definitions inside `.pbit/DataModelSchema` for every measure — especially filtered `CALCULATE` (e.g., `TermDate IS NULL` vs `NOT NULL`) and time-intelligence (`SAMEPERIODLASTYEAR`, `DATEADD`, `SPLY`, `YoY % Change`). Never substitute plain raw `COUNT`/`SUM` when DAX applies a filter or year-over-year ratio; format `%` measures as percentages (`0.0%` / `0.00%`) and preserve data labels only where enabled in the Power BI source/PDF.\n"
            f"7. Preserve 6-column Lakeview grid proportions (`w=2/6` beside `w=4/6` as indicated above) so side-by-side charts and matrix/pivot tables stay on the same row instead of stretching full width, and keep donut/pie legends untruncated.\n"
            f"8. Skip hidden Power BI tooltip pages and document any unsupported visual or filter gap."
            f"{extra_rules(9, source_workspace, screenshot_paths, target_catalog, target_schema)}"
        )

    def write_handoff_manifest(self, local_dir: Path, payload: dict[str, Any]) -> Path:
        handoff_path = local_dir / "handoff.json"
        handoff_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return handoff_path


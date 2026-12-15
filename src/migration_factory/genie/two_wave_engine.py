from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from migration_factory.models import TableMappingRule


def slugify(name: str) -> str:
    return re.sub(r"[^a-zA-Z0-9]+", "_", name.strip()).strip("_").lower()


def extra_rules(first_rule_no: int, source_workspace: str = "", screenshot_paths: list[str] | None = None) -> str:
    texts: list[str] = []
    if source_workspace:
        texts.append(
            f"If the Power BI connector is connected, check every measure against the live semantic model in "
            f"Power BI workspace `{source_workspace}` with read-only DAX, and report any measure whose value differs."
        )
    if screenshot_paths:
        listed = "\n".join(f"   - {path}" for path in screenshot_paths)
        texts.append(
            "Validate each dashboard's layout and numbers against its Power BI page screenshot(s) "
            f"before finishing, and report any difference you cannot resolve:\n{listed}"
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
        return (
            f"/importBI @{volume_path}/\n\n"
            f"Single-Pass BI Migration — {len(report_names)} Report(s): {reports_csv}\n"
            f"Target Unity Catalog schema: `{target_catalog}.{target_schema}`\n"
            f"Table mappings:\n{mapping_lines or '  - (Use exact table names in target catalog)'}\n"
            f"{visual_section}"
            f"Rules:\n"
            f"1. Create governed Unity Catalog Metric View(s) (`mv_<slug>`) and bind date logic to `{dim_date_table}`.\n"
            f"2. Build each AI/BI Dashboard matching its `.pbit` report name and preserving all visible page tabs, slicers, and filters.\n"
            f"{pdf_rule}"
            f"4. Apply the Power BI color palette to `uiSettings.theme.visualizationColors`.\n"
            f"5. Skip hidden Power BI tooltip pages and document any unsupported visual gaps."
            f"{extra_rules(6, source_workspace, screenshot_paths)}"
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
            f"1. Create governed Unity Catalog Metric Views ONLY (dashboards are built in Step B).\n"
            f"2. Bind all date/time-intelligence relationships to `{dim_date_table}`.\n"
            f"3. Prefix each Metric View with `mv_` followed by the model slug.\n"
            f"4. Report any DAX measures that could not be translated cleanly."
            f"{extra_rules(5, source_workspace)}"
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
            f"1. Name each AI/BI Dashboard cleanly matching its `.pbit` report slug.\n"
            f"2. Preserve all visible page tabs, slicers, and cross-filter bindings from Report/Layout.\n"
            f"{pdf_rule}"
            f"4. Apply the Power BI color palette to `uiSettings.theme.visualizationColors`.\n"
            f"5. Skip hidden Power BI tooltip pages and document any unsupported visual or filter gap."
            f"{extra_rules(6, source_workspace, screenshot_paths)}"
        )

    def write_handoff_manifest(self, local_dir: Path, payload: dict[str, Any]) -> Path:
        handoff_path = local_dir / "handoff.json"
        handoff_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return handoff_path


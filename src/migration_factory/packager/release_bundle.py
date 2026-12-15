from __future__ import annotations

import json


def build_release_bundle_yaml(run_id: str, dashboards: list[tuple[str, str]], metric_views: list[str]) -> str:
    """databricks.yml for one migration release: dashboards as bundle resources, metric view DDL as a SQL job."""
    lines = [
        "bundle:",
        f"  name: bi-migration-release-{run_id}",
        "",
        "variables:",
        "  warehouse_id:",
        "    description: SQL warehouse that serves the dashboards and runs the metric view DDL",
        "",
        "resources:",
    ]
    if dashboards:
        lines.append("  dashboards:")
        for slug, display_name in dashboards:
            lines += [
                f"    {slug}:",
                f"      display_name: {json.dumps(display_name)}",
                f"      file_path: ./dashboards/{slug}.lvdash.json",
                "      warehouse_id: ${var.warehouse_id}",
            ]
    if metric_views:
        lines += [
            "  jobs:",
            "    apply_metric_views:",
            f"      name: {json.dumps(f'Apply migrated metric views ({run_id})')}",
            "      tasks:",
        ]
        for view in metric_views:
            lines += [
                f"        - task_key: {view}",
                "          sql_task:",
                "            warehouse_id: ${var.warehouse_id}",
                "            file:",
                f"              path: ./metric_views/{view}.sql",
            ]
    lines += ["", "targets:", "  prod:", "    mode: production", ""]
    return "\n".join(lines)

from __future__ import annotations

import uuid
from dataclasses import asdict
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from migration_factory.agent.gold_builder import ChatModel, GoldBuild, plan_gold_build
from migration_factory.manifest.governance import GovernanceError
from migration_factory.models import MigrationProject, TableMappingRule

if TYPE_CHECKING:
    from migration_factory.live.databricks_client import LiveDatabricksClient
    from migration_factory.service import MigrationFactoryService

PROPOSED, NEEDS_ATTENTION, APPROVED, APPLIED, FAILED, ROLLED_BACK = (
    "proposed",
    "needs_attention",
    "approved",
    "applied",
    "failed",
    "rolled_back",
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class AgentMigratorIQ:
    """Builds the Gold views Amber reports are waiting for: propose, approve, apply, then re-validate."""

    def __init__(self, service: MigrationFactoryService) -> None:
        self.svc = service

    def _project(self, project_id: str) -> MigrationProject:
        proj = self.svc.repo.get_project(project_id)
        if not proj:
            raise GovernanceError("PROJECT_NOT_FOUND", f"Project '{project_id}' not found.", 404)
        return proj

    def _plan(self, plan_id: str) -> dict[str, Any]:
        plan = self.svc.repo.get_gold_build(plan_id)
        if not plan:
            raise GovernanceError("GOLD_BUILD_NOT_FOUND", f"Gold build '{plan_id}' not found.", 404)
        return plan

    @staticmethod
    def _chat_model(dbx: LiveDatabricksClient | None, proj: MigrationProject) -> ChatModel | None:
        endpoint = proj.agent_model_endpoint.strip()
        if dbx is None or not endpoint:
            return None
        return lambda system_prompt, user_prompt: dbx.invoke_chat_model(endpoint, system_prompt, user_prompt)

    @staticmethod
    def _compile(dbx: LiveDatabricksClient | None, build: GoldBuild) -> tuple[bool | None, str]:
        if dbx is None:
            return None, "Not compiled: no target Databricks account is configured."
        if not build.columns:
            return False, "No column could be derived, so there is nothing to build."
        try:
            returned = {c.lower() for c in dbx.describe_query(build.select_sql)}
        except Exception as exc:
            return False, f"Databricks rejected the query: {str(exc)[:300]}"
        absent = [c.alias for c in build.columns if c.alias.lower() not in returned]
        if absent:
            return False, f"Query compiled but does not return: {', '.join(absent)}."
        return True, f"Compiled in Databricks; returns {len(build.columns)} column(s)."

    def propose(self, project_id: str, actor: str, correlation_id: str, report_ids: list[str] | None = None) -> list[dict[str, Any]]:
        proj = self._project(project_id)
        saved = self.svc.repo.get_availability(project_id)
        if not saved:
            raise GovernanceError("READINESS_SCAN_REQUIRED", "Run the data readiness scan before asking Agent Migrator IQ to build Gold.", 400)

        wanted = set(report_ids) if report_ids else None
        amber = [r for r in saved.get("reports") or [] if r.get("verdict") == "amber" and (wanted is None or r["report_id"] in wanted)]
        if not amber:
            raise GovernanceError("NO_AMBER_REPORTS", "No Amber report is waiting for a Gold build.", 400)

        dbx = self.svc._databricks_client(proj)
        kind, client, cfg = self.svc._source_client(proj)
        base_tables, _ = self.svc._load_base_tables(dbx, proj)
        chat_model = self._chat_model(dbx, proj)

        grouped: dict[tuple[str, str], dict[str, Any]] = {}
        for report in amber:
            for table in report.get("tables") or []:
                if table.get("status") == "available" or not table.get("base_table"):
                    continue
                key = (str(report.get("model_id") or ""), str(table["pbi_table"]))
                entry = grouped.setdefault(key, {"table": table, "model_name": report.get("model_name") or "", "reports": [], "report_ids": []})
                entry["reports"].append(report["report_name"])
                entry["report_ids"].append(report["report_id"])

        plans: list[dict[str, Any]] = []
        for (model_id, pbi_table), entry in grouped.items():
            table = entry["table"]
            model = self.svc._fetch_model_cached(proj, kind, client, cfg, model_id, entry["model_name"])
            model_table = next(
                (t for t in (model.tmsl_bim.get("model") or {}).get("tables") or [] if str(t.get("name") or "") == pbi_table), {}
            )
            base_columns = base_tables.get(table["base_layer"], {}).get(table["base_table"], [])
            arguments = {
                "pbi_table": pbi_table,
                "model_table": model_table,
                "required_columns": [str(c["pbi_column"]) for c in table.get("columns") or []],
                "base_table": table["base_table"],
                "base_layer": table["base_layer"],
                "base_columns": base_columns,
                "gold_catalog": proj.target_catalog,
                "gold_schema": table.get("dbx_schema") or proj.target_schema,
                "existing_gold_table": table.get("dbx_table"),
                "chat_model": chat_model,
            }
            build = plan_gold_build(**arguments)
            compiles, message = self._compile(dbx, build)
            if compiles is False and chat_model is not None and any(c.origin == "model" for c in build.columns):
                build = plan_gold_build(**arguments, feedback=message)
                compiles, message = self._compile(dbx, build)

            plans.append(
                self.svc.repo.save_gold_build(
                    {
                        "plan_id": f"gld_{uuid.uuid4().hex[:8]}",
                        "project_id": project_id,
                        "model_id": model_id,
                        "pbi_table": pbi_table,
                        "target_fqn": build.target_fqn,
                        "base_table": build.base_table,
                        "base_layer": build.base_layer,
                        "select_sql": build.select_sql if build.columns else "",
                        "ddl_sql": build.ddl_sql if build.columns else "",
                        "columns": [asdict(c) for c in build.columns],
                        "unresolved": build.unresolved,
                        "needs_mapping": build.needs_mapping,
                        "reports": list(dict.fromkeys(entry["reports"])),
                        "report_ids": list(dict.fromkeys(entry["report_ids"])),
                        "compiles": compiles,
                        "validation_message": message,
                        "state": PROPOSED if not build.unresolved and compiles is not False else NEEDS_ATTENTION,
                        "created_by": actor,
                        "created_at": _now(),
                        "approved_by": None,
                        "approved_at": None,
                        "applied_at": None,
                        "previous_ddl": None,
                        "error": None,
                    }
                )
            )
        self.svc.repo.append_audit(actor, "GOLD_BUILDS_PROPOSED", "project", project_id, correlation_id, {"plans": len(plans)})
        return plans

    def list(self, project_id: str) -> list[dict[str, Any]]:
        self._project(project_id)
        return self.svc.repo.list_gold_builds(project_id)

    def approve(self, plan_id: str, approver: str, correlation_id: str) -> dict[str, Any]:
        plan = self._plan(plan_id)
        if plan["state"] != PROPOSED:
            raise GovernanceError(
                "GOLD_BUILD_NOT_APPROVABLE",
                f"Gold build is '{plan['state']}'. Only a proposed build with every column resolved and compiled can be approved.",
                409,
            )
        if not self.svc.settings.allow_self_approval and approver.strip().lower() == str(plan["created_by"]).strip().lower():
            raise GovernanceError("SELF_APPROVAL_FORBIDDEN", "The person who requested a Gold build cannot approve it.", 403)
        approved = self.svc.repo.save_gold_build({**plan, "state": APPROVED, "approved_by": approver, "approved_at": _now()})
        self.svc.repo.append_audit(approver, "GOLD_BUILD_APPROVED", "gold_build", plan_id, correlation_id, {"target": plan["target_fqn"]})
        return approved

    def _mapping(self, plan: dict[str, Any]) -> TableMappingRule:
        catalog, schema, view = plan["target_fqn"].split(".")
        return TableMappingRule(
            source_model_id=plan["model_id"],
            pbi_table=plan["pbi_table"],
            uc_catalog=catalog,
            uc_schema=schema,
            uc_table=view,
            model_scoped=True,
            match_method="gold_build",
            approval_status="approved",
            decided_by=str(plan.get("approved_by") or ""),
        )

    def _rescan(self, plan: dict[str, Any]) -> dict[str, Any]:
        scope = (self.svc.repo.get_availability(plan["project_id"]) or {}).get("scope") or "schema"
        availability = self.svc.check_data_availability(plan["project_id"], report_ids=plan["report_ids"], scope=scope)
        return {r["report_name"]: r.get("verdict") for r in availability["reports"] if r["report_id"] in plan["report_ids"]}

    def apply(self, plan_id: str, actor: str, correlation_id: str) -> dict[str, Any]:
        plan = self._plan(plan_id)
        if plan["state"] != APPROVED:
            raise GovernanceError("GOLD_BUILD_NOT_APPROVED", "A Gold build must be approved before it is created in Databricks.", 403)
        proj = self._project(plan["project_id"])
        dbx = self.svc._databricks_client(proj)
        if dbx is None:
            raise GovernanceError("TARGET_ACCOUNT_REQUIRED", "No target Databricks account is configured for this project.", 400)

        previous_ddl = dbx.show_create_object(plan["target_fqn"])
        created, detail = dbx.deploy_metric_view(plan["ddl_sql"], proj.target_warehouse_path)
        if not created:
            failed = self.svc.repo.save_gold_build({**plan, "state": FAILED, "error": detail[:500]})
            self.svc.repo.append_audit(actor, "GOLD_BUILD_FAILED", "gold_build", plan_id, correlation_id, {"error": detail[:300]})
            return {"plan": failed, "verdicts": {}}

        if plan["needs_mapping"]:
            self.svc.repo.save_mappings(plan["project_id"], [self._mapping(plan)])
        applied = self.svc.repo.save_gold_build({**plan, "state": APPLIED, "applied_at": _now(), "previous_ddl": previous_ddl, "error": None})
        self.svc.repo.append_audit(actor, "GOLD_BUILD_APPLIED", "gold_build", plan_id, correlation_id, {"target": plan["target_fqn"]})
        return {"plan": applied, "verdicts": self._rescan(applied)}

    def rollback(self, plan_id: str, actor: str, correlation_id: str) -> dict[str, Any]:
        plan = self._plan(plan_id)
        if plan["state"] != APPLIED:
            raise GovernanceError("GOLD_BUILD_NOT_APPLIED", "Only a Gold build that was created in Databricks can be rolled back.", 409)
        proj = self._project(plan["project_id"])
        dbx = self.svc._databricks_client(proj)
        if dbx is None:
            raise GovernanceError("TARGET_ACCOUNT_REQUIRED", "No target Databricks account is configured for this project.", 400)

        undone, detail = dbx.restore_view_ddl(plan["previous_ddl"]) if plan.get("previous_ddl") else dbx.drop_view(plan["target_fqn"])
        if not undone:
            raise GovernanceError("GOLD_BUILD_ROLLBACK_FAILED", f"Databricks could not undo the Gold build: {detail[:300]}", 502)
        if plan["needs_mapping"]:
            self.svc.repo.delete_mapping(plan["project_id"], plan["model_id"], plan["pbi_table"])
        rolled_back = self.svc.repo.save_gold_build({**plan, "state": ROLLED_BACK})
        self.svc.repo.append_audit(actor, "GOLD_BUILD_ROLLED_BACK", "gold_build", plan_id, correlation_id, {"target": plan["target_fqn"]})
        return {"plan": rolled_back, "verdicts": self._rescan(rolled_back)}

from __future__ import annotations

import json
import os
import sys
import uuid
from pathlib import Path
from typing import Any

from starlette.applications import Starlette
from starlette.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

# Ensure src/ is importable when running `uvicorn app.main:app` directly
ROOT_DIR = Path(__file__).resolve().parent.parent
SRC_DIR = ROOT_DIR / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from migration_factory.config import load_settings
from migration_factory.genie.cli_runner import detect_genie_cli
from migration_factory.manifest.governance import GovernanceError
from migration_factory.models import ExecutionMode, SelectionMode, SourceMode, TableMappingRule
from migration_factory.platform.repository import ConflictError
from migration_factory.service import MigrationFactoryService

settings = load_settings()
service = MigrationFactoryService(settings)

PREFIX = "/api/v1/migration-factory"


def _req_id(request: Request) -> str:
    return request.headers.get("X-Request-ID") or f"req_{uuid.uuid4().hex[:10]}"


def _signed_in_user(request: Request) -> str:
    return request.headers.get("X-Forwarded-Email") or request.headers.get("X-Forwarded-Preferred-Username") or ""


def _hosted_app() -> bool:
    return bool(os.environ.get("DATABRICKS_APP_NAME"))


def _actor(request: Request, fallback: str = "operator@useready.com") -> str:
    if _hosted_app():
        return _signed_in_user(request) or "unidentified-user"
    return request.headers.get("X-Actor-Email") or fallback


def _approver(request: Request, declared: str | None, fallback: str) -> str:
    """Who is signing off. In the hosted app only the signed-in Databricks user counts; a typed name is ignored."""
    if not _hosted_app():
        return declared or _actor(request, fallback=fallback)
    signed_in = _signed_in_user(request)
    if not signed_in:
        raise GovernanceError("IDENTITY_REQUIRED", "Approval needs a signed-in Databricks user; none was forwarded with this request.", 401)
    return signed_in


def _json(data: Any, req_id: str, status_code: int = 200) -> JSONResponse:
    return JSONResponse(data, status_code=status_code, headers={"X-Request-ID": req_id})


def _error(code: str, message: str, req_id: str, status_code: int = 400, retryable: bool = False) -> JSONResponse:
    return JSONResponse(
        {"error": {"code": code, "message": message, "retryable": retryable, "request_id": req_id}},
        status_code=status_code,
        headers={"X-Request-ID": req_id},
    )


async def health(request: Request) -> Response:
    rid = _req_id(request)
    return _json(
        {
            "status": "ok",
            "version": "2.0.0",
            "env": settings.env,
            "storage_backend": settings.storage_backend,
            "allow_self_approval": settings.allow_self_approval,
            "genie_cli": detect_genie_cli(),
            "quotas": {
                "activity_events_rph": {"used": 14, "limit": 200},
                "scanner_rph": {"used": 28, "limit": 500},
                "execute_queries_rpm": {"used": 12, "limit": 120},
            },
        },
        rid,
    )


async def list_projects(request: Request) -> Response:
    rid = _req_id(request)
    return _json({"projects": [p.model_dump(mode="json") for p in service.list_projects()]}, rid)


async def create_project(request: Request) -> Response:
    rid = _req_id(request)
    body = await request.json()
    try:
        proj = service.create_project(
            name=body["name"],
            execution_mode=ExecutionMode(body.get("execution_mode", "genie_two_wave")),
            source_mode=SourceMode(body.get("source_mode", "fabric_git")),
            selection_mode=SelectionMode(body.get("selection_mode", "usage")),
            target_catalog=body.get("target_catalog", "semabridge_dev"),
            target_schema=body.get("target_schema", "finance_migrated"),
            dim_date_table=body.get("dim_date_table", settings.default_dim_date_table),
            actor=_actor(request),
            correlation_id=rid,
            source_account_id=body.get("source_account_id", ""),
            source_workspace_id=body.get("source_workspace_id", "__all__"),
            source_workspace_name=body.get("source_workspace_name", "All Discovered Workspaces"),
            target_account_id=body.get("target_account_id", ""),
            target_warehouse_path=body.get("target_warehouse_path", "/sql/1.0/warehouses/smbc_serverless_s"),
            staging_volume_path=body.get("staging_volume_path", "/Volumes/semabridge_dev/migration_factory/staging"),
        )
        return _json(proj.model_dump(mode="json"), rid, status_code=201)
    except (KeyError, ValueError) as exc:
        return _error("INVALID_REQUEST", str(exc), rid, 400)


async def update_project(request: Request) -> Response:
    rid = _req_id(request)
    project_id = request.path_params["project_id"]
    body = await request.json()
    try:
        proj = service.update_project_configuration(project_id, body, _actor(request), rid)
        return _json(proj.model_dump(mode="json"), rid)
    except (GovernanceError, ValueError) as exc:
        status = exc.status_code if isinstance(exc, GovernanceError) else 400
        code = exc.code if isinstance(exc, GovernanceError) else "INVALID_CONFIG"
        return _error(code, str(exc), rid, status)


async def delete_project(request: Request) -> Response:
    rid = _req_id(request)
    project_id = request.path_params["project_id"]
    return _json(service.delete_project(project_id, _actor(request), rid), rid)


async def list_accounts(request: Request) -> Response:
    rid = _req_id(request)
    plugin_id = request.query_params.get("plugin_id")
    return _json({"accounts": [a.model_dump(mode="json") for a in service.list_accounts(plugin_id)]}, rid)


async def save_account(request: Request) -> Response:
    rid = _req_id(request)
    body = await request.json()
    try:
        acc = service.save_account(
            account_id=body.get("account_id", ""),
            name=body["name"],
            plugin_id=body["plugin_id"],
            auth_mode=body.get("auth_mode", "pat"),
            config=body.get("config", {}),
            secrets=body.get("secrets", {}),
            actor=_actor(request),
            correlation_id=rid,
        )
        return _json(acc.model_dump(mode="json"), rid, status_code=201)
    except (KeyError, ValueError) as exc:
        return _error("INVALID_ACCOUNT", str(exc), rid, 400)


async def test_account(request: Request) -> Response:
    rid = _req_id(request)
    account_id = request.path_params["account_id"]
    try:
        return _json(service.test_account(account_id, _actor(request), rid), rid)
    except GovernanceError as exc:
        return _error(exc.code, exc.message, rid, exc.status_code)


async def delete_account(request: Request) -> Response:
    rid = _req_id(request)
    account_id = request.path_params["account_id"]
    service.delete_account(account_id, _actor(request), rid)
    return _json({"status": "deleted", "account_id": account_id}, rid)


async def import_env_accounts(request: Request) -> Response:
    rid = _req_id(request)
    return _json(service.import_env_accounts(_actor(request), rid), rid)


async def start_fabric_device_oauth(request: Request) -> Response:
    rid = _req_id(request)
    body = await request.json() if (await request.body()) else {}
    try:
        return _json(service.start_fabric_oauth(body.get("tenant_id", "organizations")), rid)
    except Exception as exc:
        return _error("OAUTH_START_FAILED", str(exc), rid, 400)


async def poll_fabric_device_oauth(request: Request) -> Response:
    rid = _req_id(request)
    flow_id = request.path_params["flow_id"]
    try:
        return _json(service.poll_fabric_oauth(flow_id, _actor(request), rid), rid)
    except KeyError:
        return _error("FLOW_NOT_FOUND", f"Device login flow '{flow_id}' not found.", rid, 404)
    except Exception as exc:
        return _error("OAUTH_POLL_FAILED", str(exc), rid, 400)


async def discover_endpoint(request: Request) -> Response:
    rid = _req_id(request)
    plugin_id = request.path_params["plugin_id"]
    body = await request.json()
    res = service.discover_endpoint_resources(
        plugin_id=plugin_id,
        resource_kind=body.get("resource_kind", ""),
        account_id=body.get("account_id", ""),
        parent_config=body.get("config", {}),
    )
    return _json(res, rid)


async def list_workspaces(request: Request) -> Response:
    rid = _req_id(request)
    account_id = request.query_params.get("account_id", "")
    plugin_id = request.query_params.get("plugin_id", "fabric")
    return _json(service.discover_endpoint_resources(plugin_id, "workspaces", account_id, {}), rid)


async def get_preflight(request: Request) -> Response:
    rid = _req_id(request)
    project_id = request.path_params["project_id"]
    try:
        return _json(service.evaluate_preflight(project_id), rid)
    except GovernanceError as exc:
        return _error(exc.code, exc.message, rid, exc.status_code)


async def get_project_readiness(request: Request) -> Response:
    rid = _req_id(request)
    project_id = request.path_params["project_id"]
    try:
        return _json(service.check_project_readiness(project_id), rid)
    except GovernanceError as exc:
        return _error(exc.code, exc.message, rid, exc.status_code)


async def sync_usage(request: Request) -> Response:
    rid = _req_id(request)
    try:
        return _json(service.sync_usage(request.path_params["project_id"], _actor(request), rid), rid)
    except GovernanceError as exc:
        return _error(exc.code, exc.message, rid, exc.status_code)


async def get_portfolio(request: Request) -> Response:
    rid = _req_id(request)
    try:
        return _json(service.get_portfolio(request.path_params["project_id"]), rid)
    except GovernanceError as exc:
        return _error(exc.code, exc.message, rid, exc.status_code)


async def list_model_endpoints(request: Request) -> Response:
    rid = _req_id(request)
    try:
        return _json({"endpoints": service.list_model_endpoints(request.path_params["project_id"])}, rid)
    except GovernanceError as exc:
        return _error(exc.code, exc.message, rid, exc.status_code)


async def list_gold_builds(request: Request) -> Response:
    rid = _req_id(request)
    try:
        return _json({"plans": service.agent.list(request.path_params["project_id"])}, rid)
    except GovernanceError as exc:
        return _error(exc.code, exc.message, rid, exc.status_code)


async def propose_gold_builds(request: Request) -> Response:
    rid = _req_id(request)
    body = await request.json() if await request.body() else {}
    try:
        plans = service.agent.propose(request.path_params["project_id"], _actor(request), rid, body.get("report_ids"))
        return _json({"plans": plans}, rid, status_code=201)
    except GovernanceError as exc:
        return _error(exc.code, exc.message, rid, exc.status_code)


async def approve_gold_build(request: Request) -> Response:
    rid = _req_id(request)
    try:
        return _json(service.agent.approve(request.path_params["plan_id"], _approver(request, None, "approver@smbc.example"), rid), rid)
    except GovernanceError as exc:
        return _error(exc.code, exc.message, rid, exc.status_code)


async def apply_gold_build(request: Request) -> Response:
    rid = _req_id(request)
    try:
        return _json(service.agent.apply(request.path_params["plan_id"], _actor(request), rid), rid)
    except GovernanceError as exc:
        return _error(exc.code, exc.message, rid, exc.status_code)


async def rollback_gold_build(request: Request) -> Response:
    rid = _req_id(request)
    try:
        return _json(service.agent.rollback(request.path_params["plan_id"], _actor(request), rid), rid)
    except GovernanceError as exc:
        return _error(exc.code, exc.message, rid, exc.status_code)


async def get_project_availability(request: Request) -> Response:
    rid = _req_id(request)
    project_id = request.path_params["project_id"]
    saved = service.get_saved_availability(project_id)
    return _json({"availability": saved}, rid)


async def get_project_availability_progress(request: Request) -> Response:
    rid = _req_id(request)
    project_id = request.path_params["project_id"]
    return _json(service.get_availability_progress(project_id), rid)


async def check_project_availability(request: Request) -> Response:
    rid = _req_id(request)
    project_id = request.path_params["project_id"]
    try:
        body = await request.json() if (await request.body()) else {}
    except Exception:
        body = {}
    try:
        if body.get("async"):
            prog = service.start_availability_scan_async(
                project_id=project_id,
                report_ids=body.get("report_ids"),
                scope=str(body.get("scope") or "schema"),
            )
            return _json(prog, rid, status_code=202)
        res = service.check_data_availability(
            project_id=project_id,
            report_ids=body.get("report_ids"),
            scope=str(body.get("scope") or "schema"),
        )
        return _json(res, rid)
    except GovernanceError as exc:
        return _error(exc.code, exc.message, rid, exc.status_code)
    except Exception as exc:
        return _error("AVAILABILITY_CHECK_FAILED", str(exc), rid, 502)


async def update_report_override(request: Request) -> Response:
    rid = _req_id(request)
    project_id = request.path_params["project_id"]
    report_id = request.path_params["report_id"]
    body = await request.json()
    try:
        res = service.toggle_report_override(
            project_id=project_id,
            report_id=report_id,
            retired=body.get("retired"),
            gold_view_resolved=body.get("gold_view_resolved"),
            actor=_actor(request),
            correlation_id=rid,
        )
        return _json(res, rid)
    except GovernanceError as exc:
        return _error(exc.code, exc.message, rid, exc.status_code)


async def get_mappings(request: Request) -> Response:
    rid = _req_id(request)
    project_id = request.path_params["project_id"]
    return _json(
        {"mappings": [m.model_dump(mode="json") for m in service.get_mappings(project_id)], "type_checks": service.mapping_type_checks(project_id)},
        rid,
    )


async def decide_mapping(request: Request) -> Response:
    rid = _req_id(request)
    project_id = request.path_params["project_id"]
    body = await request.json()
    try:
        saved = service.decide_mapping(
            project_id, str(body.get("source_model_id") or ""), str(body.get("pbi_table") or ""), str(body.get("decision") or ""), _actor(request), rid
        )
    except GovernanceError as exc:
        return _error(exc.code, exc.message, rid, exc.status_code)
    return _json({"mappings": [m.model_dump(mode="json") for m in saved], "type_checks": service.mapping_type_checks(project_id)}, rid)


async def put_mappings(request: Request) -> Response:
    rid = _req_id(request)
    project_id = request.path_params["project_id"]
    body = await request.json()
    try:
        rules = [TableMappingRule.model_validate(item) for item in body.get("mappings", [])]
        saved = service.update_mappings(project_id, rules, _actor(request), rid)
        return _json({"mappings": [m.model_dump(mode="json") for m in saved]}, rid)
    except Exception as exc:
        return _error("INVALID_MAPPING", str(exc), rid, 400)


async def list_manifests(request: Request) -> Response:
    rid = _req_id(request)
    project_id = request.query_params.get("project_id")
    manifests = service.repo.list_manifests(project_id)
    payload = []
    for m in manifests:
        apr = service.repo.get_latest_approval(m.manifest_id)
        item = m.model_dump(mode="json")
        item["approval"] = apr.model_dump(mode="json") if apr else None
        payload.append(item)
    return _json({"manifests": payload}, rid)


async def freeze_manifest(request: Request) -> Response:
    rid = _req_id(request)
    body = await request.json()
    try:
        m = service.freeze_manifest(
            project_id=body["project_id"],
            report_ids=body.get("report_ids", []),
            actor=_actor(request),
            correlation_id=rid,
        )
        return _json(m.model_dump(mode="json"), rid, status_code=201)
    except GovernanceError as exc:
        return _error(exc.code, exc.message, rid, exc.status_code)


async def approve_manifest(request: Request) -> Response:
    rid = _req_id(request)
    manifest_id = request.path_params["manifest_id"]
    body = await request.json()
    try:
        m, apr = service.approve_manifest(
            manifest_id=manifest_id,
            manifest_sha256=body["manifest_sha256"],
            target_catalog=body["target_catalog"],
            target_schema=body["target_schema"],
            approver=_approver(request, body.get("approver"), "approver@smbc.example"),
            reason=body.get("reason"),
            correlation_id=rid,
        )
        return _json({"manifest": m.model_dump(mode="json"), "approval": apr.model_dump(mode="json")}, rid)
    except (GovernanceError, ConflictError) as exc:
        return _error(exc.code, str(exc), rid, exc.status_code)
    except KeyError as exc:
        return _error("MISSING_FIELD", f"Missing required field: {exc}", rid, 400)


async def list_runs(request: Request) -> Response:
    rid = _req_id(request)
    project_id = request.query_params.get("project_id")
    runs = service.repo.list_runs(project_id)
    projects = {p.project_id: p for p in service.list_projects()}
    modes = service.run_modes([(r.run_id, projects.get(r.project_id)) for r in runs])
    return _json({"runs": [{**r.model_dump(mode="json"), "execution_mode": modes[r.run_id]} for r in runs]}, rid)


async def start_run(request: Request) -> Response:
    rid = _req_id(request)
    body = await request.json()
    idem_key = request.headers.get("Idempotency-Key") or f"idem_{uuid.uuid4().hex[:12]}"
    try:
        run = service.start_run(
            manifest_id=body["manifest_id"],
            actor=_actor(request),
            idempotency_key=idem_key,
            correlation_id=rid,
            async_mode=bool(body.get("async", False)),
            batch_size=body.get("batch_size"),
        )
        return _json(run.model_dump(mode="json"), rid, status_code=202)
    except (GovernanceError, ConflictError) as exc:
        return _error(exc.code, str(exc), rid, exc.status_code)


async def get_run(request: Request) -> Response:
    rid = _req_id(request)
    run = service.repo.get_run(request.path_params["run_id"])
    if not run:
        return _error("RUN_NOT_FOUND", "Run not found.", rid, 404)
    return _json(run.model_dump(mode="json"), rid)


async def get_run_progress(request: Request) -> Response:
    rid = _req_id(request)
    try:
        return _json(service.get_run_progress(request.path_params["run_id"]), rid)
    except GovernanceError as exc:
        return _error(exc.code, exc.message, rid, exc.status_code)


async def get_item_security_checks(request: Request) -> Response:
    rid = _req_id(request)
    try:
        return _json(service.get_item_security_checks(request.path_params["run_id"], request.path_params["item_id"]), rid)
    except GovernanceError as exc:
        return _error(exc.code, exc.message, rid, exc.status_code)


async def signoff_item_security(request: Request) -> Response:
    rid = _req_id(request)
    body = await request.json() if (await request.body()) else {}
    try:
        return _json(
            service.signoff_item_security(request.path_params["run_id"], request.path_params["item_id"], _actor(request), str(body.get("note") or ""), rid),
            rid,
        )
    except GovernanceError as exc:
        return _error(exc.code, exc.message, rid, exc.status_code)


async def download_evidence_pack(request: Request) -> Response:
    rid = _req_id(request)
    try:
        filename, data = service.build_evidence_pack(request.path_params["run_id"], request.path_params["item_id"])
    except GovernanceError as exc:
        return _error(exc.code, exc.message, rid, exc.status_code)
    return Response(data, media_type="application/zip", headers={"Content-Disposition": f'attachment; filename="{filename}"'})


async def get_tenant_overview(request: Request) -> Response:
    rid = _req_id(request)
    try:
        return _json(
            service.tenant_overview(request.query_params.get("account_id", ""), request.query_params.get("refresh") == "1"),
            rid,
        )
    except GovernanceError as exc:
        return _error(exc.code, exc.message, rid, exc.status_code)


async def get_source_drift(request: Request) -> Response:
    rid = _req_id(request)
    try:
        return _json(service.run_source_drift(request.path_params["run_id"]), rid)
    except GovernanceError as exc:
        return _error(exc.code, exc.message, rid, exc.status_code)


async def get_project_history(request: Request) -> Response:
    rid = _req_id(request)
    try:
        return _json(service.project_history(request.path_params["project_id"], request.query_params.get("run_id", "")), rid)
    except GovernanceError as exc:
        return _error(exc.code, exc.message, rid, exc.status_code)


async def get_live_sync_status(request: Request) -> Response:
    rid = _req_id(request)
    try:
        return _json(service.live_sync_status(request.path_params["run_id"], request.query_params.get("since", "")), rid)
    except GovernanceError as exc:
        return _error(exc.code, exc.message, rid, exc.status_code)


async def reconcile_all_batches(request: Request) -> Response:
    rid = _req_id(request)
    run_id = request.path_params["run_id"]
    body = await request.json() if (await request.body()) else {}
    try:
        run = service.reconcile_all_batches(run_id, _actor(request), body.get("notes"), rid)
        return _json(run.model_dump(mode="json"), rid)
    except GovernanceError as exc:
        return _error(exc.code, exc.message, rid, exc.status_code)


async def run_batch_genie_cli(request: Request) -> Response:
    rid = _req_id(request)
    run_id = request.path_params["run_id"]
    batch_id = request.path_params["batch_id"]
    try:
        job = service.run_batch_via_genie_cli(run_id, batch_id, _actor(request), rid)
        return _json(job, rid, status_code=202)
    except GovernanceError as exc:
        return _error(exc.code, exc.message, rid, exc.status_code)


async def run_all_genie_cli(request: Request) -> Response:
    rid = _req_id(request)
    run_id = request.path_params["run_id"]
    try:
        jobs = service.run_all_batches_via_genie_cli(run_id, _actor(request), rid)
        return _json({"jobs": jobs}, rid, status_code=202)
    except GovernanceError as exc:
        return _error(exc.code, exc.message, rid, exc.status_code)


async def run_live_parity(request: Request) -> Response:
    rid = _req_id(request)
    run_id = request.path_params["run_id"]
    try:
        results = service.run_live_parity_check(run_id, _actor(request), rid)
        return _json({"results": [v.model_dump(mode="json") for v in results]}, rid)
    except GovernanceError as exc:
        return _error(exc.code, exc.message, rid, exc.status_code)


async def complete_batch(request: Request) -> Response:
    rid = _req_id(request)
    run_id = request.path_params["run_id"]
    batch_id = request.path_params["batch_id"]
    body = await request.json() if (await request.body()) else {}
    try:
        run = service.complete_batch_and_advance(
            run_id=run_id,
            batch_id=batch_id,
            actor=_actor(request),
            notes=body.get("notes"),
            correlation_id=rid,
        )
        return _json(run.model_dump(mode="json"), rid, status_code=202)
    except GovernanceError as exc:
        return _error(exc.code, exc.message, rid, exc.status_code)


async def get_validation(request: Request) -> Response:
    rid = _req_id(request)
    run_id = request.path_params["run_id"]
    results = service.repo.list_validation_results(run_id)
    return _json({"results": [v.model_dump(mode="json") for v in results]}, rid)


async def get_item_validation_report(request: Request) -> Response:
    rid = _req_id(request)
    run_id = request.path_params["run_id"]
    item_id = request.path_params["item_id"]
    try:
        return _json(service.get_item_validation_report(run_id, item_id), rid)
    except GovernanceError as exc:
        return _error(exc.code, exc.message, rid, exc.status_code)


async def submit_item_visual_qa(request: Request) -> Response:
    import base64

    rid = _req_id(request)
    run_id = request.path_params["run_id"]
    item_id = request.path_params["item_id"]
    ct = request.headers.get("content-type", "")
    img_bytes = b""
    endpoint = ""
    if "multipart/form-data" in ct:
        form = await request.form()
        up = form.get("file")
        endpoint = str(form.get("endpoint") or "")
        if up is not None and hasattr(up, "read"):
            img_bytes = await up.read()
    else:
        body = await request.json()
        raw_b64 = str(body.get("image_base64") or "")
        if "," in raw_b64:
            raw_b64 = raw_b64.split(",", 1)[1]
        if raw_b64:
            img_bytes = base64.b64decode(raw_b64)
        endpoint = str(body.get("endpoint") or "")
    if not img_bytes:
        return _error("EMPTY_IMAGE", "Upload or paste a PNG/JPEG target dashboard screenshot.", rid, 400)
    try:
        res = service.submit_item_visual_qa(
            run_id=run_id,
            item_id=item_id,
            target_image_bytes=img_bytes,
            endpoint=endpoint,
            actor=_actor(request),
            correlation_id=rid,
        )
        return _json(res, rid)
    except GovernanceError as exc:
        return _error(exc.code, exc.message, rid, exc.status_code)


async def download_target_screenshot(request: Request) -> Response:
    rid = _req_id(request)
    run_id = request.path_params["run_id"]
    item_id = request.path_params["item_id"]
    try:
        p = service.get_target_screenshot_path(run_id, item_id)
        return FileResponse(str(p), media_type="image/png", filename=p.name)
    except GovernanceError as exc:
        return _error(exc.code, exc.message, rid, exc.status_code)


async def polish_item_genie_cli(request: Request) -> Response:
    rid = _req_id(request)
    run_id = request.path_params["run_id"]
    item_id = request.path_params["item_id"]
    raw = await request.body()
    body = json.loads(raw.decode("utf-8")) if raw else {}
    custom = str(body.get("custom_instructions") or "")
    try:
        job = service.polish_item_via_genie_cli(
            run_id=run_id,
            item_id=item_id,
            custom_instructions=custom,
            actor=_actor(request),
            correlation_id=rid,
        )
        return _json({"job": job}, rid, status_code=202)
    except GovernanceError as exc:
        return _error(exc.code, exc.message, rid, exc.status_code)


async def get_item_polish_status(request: Request) -> Response:
    rid = _req_id(request)
    run_id = request.path_params["run_id"]
    item_id = request.path_params["item_id"]
    return _json(service.get_item_polish_status(run_id, item_id), rid)


async def accept_exception(request: Request) -> Response:
    rid = _req_id(request)
    evidence_id = request.path_params["evidence_id"]
    body = await request.json()
    try:
        actor = _approver(request, body.get("actor"), "bi.owner@smbc.example")
    except GovernanceError as exc:
        return _error(exc.code, exc.message, rid, exc.status_code)
    reason = body.get("reason", "Reviewed visually side-by-side and accepted.")
    service.repo.accept_validation_exception(evidence_id, actor, reason)
    service.repo.append_audit(actor, "VALIDATION_EXCEPTION_ACCEPTED", "validation_evidence", evidence_id, rid, {"reason": reason})
    return _json({"evidence_id": evidence_id, "status": "pass"}, rid)


async def promote_run(request: Request) -> Response:
    rid = _req_id(request)
    run_id = request.path_params["run_id"]
    try:
        res = service.promote_run(run_id, _actor(request), rid)
        return _json(res, rid)
    except GovernanceError as exc:
        return _error(exc.code, exc.message, rid, exc.status_code)


async def deploy_item_to_databricks(request: Request) -> Response:
    rid = _req_id(request)
    run_id = request.path_params["run_id"]
    item_id = request.path_params["item_id"]
    try:
        res = service.deploy_item_to_databricks(run_id, item_id, _actor(request), rid)
        return _json(res, rid)
    except GovernanceError as exc:
        return _error(exc.code, exc.message, rid, exc.status_code)


async def apply_item_fidelity_fixes(request: Request) -> Response:
    rid = _req_id(request)
    run_id = request.path_params["run_id"]
    item_id = request.path_params["item_id"]
    try:
        return _json(service.apply_item_fidelity_fixes(run_id, item_id, _actor(request), rid), rid)
    except GovernanceError as exc:
        return _error(exc.code, exc.message, rid, exc.status_code)


async def rollback_item(request: Request) -> Response:
    rid = _req_id(request)
    run_id = request.path_params["run_id"]
    item_id = request.path_params["item_id"]
    try:
        res = service.rollback_item(run_id, item_id, _actor(request), rid)
        return _json(res, rid)
    except GovernanceError as exc:
        return _error(exc.code, exc.message, rid, exc.status_code)


async def rollback_run(request: Request) -> Response:
    rid = _req_id(request)
    run_id = request.path_params["run_id"]
    body = await request.json() if (await request.body()) else {}
    target_stage = str(body.get("target_stage") or "full_rollback")
    try:
        res = service.rollback_run(run_id, target_stage, _actor(request), rid)
        return _json(res, rid)
    except GovernanceError as exc:
        return _error(exc.code, exc.message, rid, exc.status_code)


async def list_snapshots(request: Request) -> Response:
    rid = _req_id(request)
    run_id = request.path_params["run_id"]
    return _json({"snapshots": service.list_rollback_snapshots(run_id)}, rid)


async def download_batch_zip(request: Request) -> Response:
    rid = _req_id(request)
    run_id = request.path_params["run_id"]
    batch_id = request.path_params["batch_id"]
    try:
        zp = service.build_batch_zip(run_id, batch_id)
        return FileResponse(str(zp), filename=zp.name)
    except GovernanceError as exc:
        return _error(exc.code, exc.message, rid, exc.status_code)


async def download_artifact(request: Request) -> Response:
    rid = _req_id(request)
    run_id = request.path_params["run_id"]
    item_id = request.path_params["item_id"]
    run = service.repo.get_run(run_id)
    if not run:
        return _error("RUN_NOT_FOUND", "Run not found.", rid, 404)
    item = next((i for i in run.items if i.item_id == item_id), None)
    if not item or not item.artifact_path or not Path(item.artifact_path).exists():
        return _error("ARTIFACT_NOT_FOUND", "Staged artifact file not found.", rid, 404)
    return FileResponse(item.artifact_path, filename=Path(item.artifact_path).name)


async def download_item_pdf(request: Request) -> Response:
    rid = _req_id(request)
    run_id = request.path_params["run_id"]
    item_id = request.path_params["item_id"]
    run = service.repo.get_run(run_id)
    if not run:
        return _error("RUN_NOT_FOUND", "Run not found.", rid, 404)
    item = next((i for i in run.items if i.item_id == item_id), None)
    if not item or not item.artifact_path:
        return _error("PDF_NOT_FOUND", "Staged item not found.", rid, 404)
    pdf_path = Path(item.artifact_path).with_suffix(".pdf")
    if not pdf_path.exists():
        return _error("PDF_NOT_FOUND", "No PDF visual reference attached for this report yet.", rid, 404)
    return FileResponse(str(pdf_path), filename=pdf_path.name, media_type="application/pdf")


async def attach_item_pdf(request: Request) -> Response:
    rid = _req_id(request)
    run_id = request.path_params["run_id"]
    item_id = request.path_params["item_id"]
    ctype = (request.headers.get("content-type") or "").lower()
    pdf_bytes = b""
    if "multipart/form-data" in ctype:
        form = await request.form()
        uploaded = form.get("file")
        if uploaded is not None and hasattr(uploaded, "read"):
            pdf_bytes = await uploaded.read()
    else:
        pdf_bytes = await request.body()
    try:
        updated = service.attach_pdf_to_item(run_id, item_id, pdf_bytes, _actor(request), rid)
        return _json(updated.model_dump(mode="json"), rid)
    except GovernanceError as exc:
        return _error(exc.code, exc.message, rid, exc.status_code)


async def list_audit(request: Request) -> Response:
    rid = _req_id(request)
    limit = int(request.query_params.get("limit", "100"))
    return _json({"events": [e.model_dump(mode="json") for e in service.repo.list_audit(limit)]}, rid)


routes: list[Any] = [
    Route(f"{PREFIX}/health", health, methods=["GET"]),
    Route(f"{PREFIX}/settings/accounts", list_accounts, methods=["GET"]),
    Route(f"{PREFIX}/settings/accounts", save_account, methods=["POST"]),
    Route(f"{PREFIX}/settings/accounts/import-env", import_env_accounts, methods=["POST"]),
    Route(f"{PREFIX}/settings/oauth/fabric/device-start", start_fabric_device_oauth, methods=["POST"]),
    Route(f"{PREFIX}/settings/oauth/fabric/device-poll/{{flow_id}}", poll_fabric_device_oauth, methods=["GET"]),
    Route(f"{PREFIX}/settings/accounts/{{account_id}}/test", test_account, methods=["POST"]),
    Route(f"{PREFIX}/settings/accounts/{{account_id}}", delete_account, methods=["DELETE"]),
    Route(f"{PREFIX}/endpoints/{{plugin_id}}/discover", discover_endpoint, methods=["POST"]),
    Route(f"{PREFIX}/projects", list_projects, methods=["GET"]),
    Route(f"{PREFIX}/projects", create_project, methods=["POST"]),
    Route(f"{PREFIX}/projects/{{project_id}}", update_project, methods=["PATCH"]),
    Route(f"{PREFIX}/projects/{{project_id}}", delete_project, methods=["DELETE"]),
    Route(f"{PREFIX}/workspaces", list_workspaces, methods=["GET"]),
    Route(f"{PREFIX}/projects/{{project_id}}/preflight", get_preflight, methods=["GET"]),
    Route(f"{PREFIX}/projects/{{project_id}}/readiness", get_project_readiness, methods=["GET"]),
    Route(f"{PREFIX}/projects/{{project_id}}/availability", get_project_availability, methods=["GET"]),
    Route(f"{PREFIX}/projects/{{project_id}}/availability", check_project_availability, methods=["POST"]),
    Route(f"{PREFIX}/projects/{{project_id}}/availability/progress", get_project_availability_progress, methods=["GET"]),
    Route(f"{PREFIX}/projects/{{project_id}}/portfolio", get_portfolio, methods=["GET"]),
    Route(f"{PREFIX}/projects/{{project_id}}/usage/sync", sync_usage, methods=["POST"]),
    Route(f"{PREFIX}/projects/{{project_id}}/model-endpoints", list_model_endpoints, methods=["GET"]),
    Route(f"{PREFIX}/projects/{{project_id}}/gold-builds", list_gold_builds, methods=["GET"]),
    Route(f"{PREFIX}/projects/{{project_id}}/gold-builds", propose_gold_builds, methods=["POST"]),
    Route(f"{PREFIX}/gold-builds/{{plan_id}}/approve", approve_gold_build, methods=["POST"]),
    Route(f"{PREFIX}/gold-builds/{{plan_id}}/apply", apply_gold_build, methods=["POST"]),
    Route(f"{PREFIX}/gold-builds/{{plan_id}}/rollback", rollback_gold_build, methods=["POST"]),
    Route(f"{PREFIX}/projects/{{project_id}}/reports/{{report_id}}/override", update_report_override, methods=["POST"]),
    Route(f"{PREFIX}/projects/{{project_id}}/mappings", get_mappings, methods=["GET"]),
    Route(f"{PREFIX}/projects/{{project_id}}/mappings/decision", decide_mapping, methods=["POST"]),
    Route(f"{PREFIX}/projects/{{project_id}}/mappings", put_mappings, methods=["PUT"]),
    Route(f"{PREFIX}/manifests", list_manifests, methods=["GET"]),
    Route(f"{PREFIX}/manifests", freeze_manifest, methods=["POST"]),
    Route(f"{PREFIX}/manifests/{{manifest_id}}/approve", approve_manifest, methods=["POST"]),
    Route(f"{PREFIX}/enterprise/overview", get_tenant_overview, methods=["GET"]),
    Route(f"{PREFIX}/runs", list_runs, methods=["GET"]),
    Route(f"{PREFIX}/runs", start_run, methods=["POST"]),
    Route(f"{PREFIX}/runs/{{run_id}}", get_run, methods=["GET"]),
    Route(f"{PREFIX}/runs/{{run_id}}/progress", get_run_progress, methods=["GET"]),
    Route(f"{PREFIX}/runs/{{run_id}}/live-sync-status", get_live_sync_status, methods=["GET"]),
    Route(f"{PREFIX}/runs/{{run_id}}/source-drift", get_source_drift, methods=["GET"]),
    Route(f"{PREFIX}/projects/{{project_id}}/history", get_project_history, methods=["GET"]),
    Route(f"{PREFIX}/runs/{{run_id}}/reconcile-all", reconcile_all_batches, methods=["POST"]),
    Route(f"{PREFIX}/runs/{{run_id}}/run-all-genie-cli", run_all_genie_cli, methods=["POST"]),
    Route(f"{PREFIX}/runs/{{run_id}}/parity-check", run_live_parity, methods=["POST"]),
    Route(f"{PREFIX}/runs/{{run_id}}/batches/{{batch_id}}/complete", complete_batch, methods=["POST"]),
    Route(f"{PREFIX}/runs/{{run_id}}/batches/{{batch_id}}/run-genie-cli", run_batch_genie_cli, methods=["POST"]),
    Route(f"{PREFIX}/runs/{{run_id}}/batches/{{batch_id}}/download-zip", download_batch_zip, methods=["GET"]),
    Route(f"{PREFIX}/runs/{{run_id}}/items/{{item_id}}/artifact", download_artifact, methods=["GET"]),
    Route(f"{PREFIX}/runs/{{run_id}}/items/{{item_id}}/pdf", download_item_pdf, methods=["GET"]),
    Route(f"{PREFIX}/runs/{{run_id}}/items/{{item_id}}/security-checks", get_item_security_checks, methods=["GET"]),
    Route(f"{PREFIX}/runs/{{run_id}}/items/{{item_id}}/security-signoff", signoff_item_security, methods=["POST"]),
    Route(f"{PREFIX}/runs/{{run_id}}/items/{{item_id}}/evidence-pack", download_evidence_pack, methods=["GET"]),
    Route(f"{PREFIX}/runs/{{run_id}}/items/{{item_id}}/attach-pdf", attach_item_pdf, methods=["POST"]),
    Route(f"{PREFIX}/runs/{{run_id}}/items/{{item_id}}/validation-report", get_item_validation_report, methods=["GET"]),
    Route(f"{PREFIX}/runs/{{run_id}}/items/{{item_id}}/visual-qa", submit_item_visual_qa, methods=["POST"]),
    Route(f"{PREFIX}/runs/{{run_id}}/items/{{item_id}}/target-screenshot", download_target_screenshot, methods=["GET"]),
    Route(f"{PREFIX}/runs/{{run_id}}/items/{{item_id}}/polish-genie-cli", polish_item_genie_cli, methods=["POST"]),
    Route(f"{PREFIX}/runs/{{run_id}}/items/{{item_id}}/polish-status", get_item_polish_status, methods=["GET"]),
    Route(f"{PREFIX}/runs/{{run_id}}/items/{{item_id}}/deploy-databricks", deploy_item_to_databricks, methods=["POST"]),
    Route(f"{PREFIX}/runs/{{run_id}}/items/{{item_id}}/apply-fidelity-fixes", apply_item_fidelity_fixes, methods=["POST"]),
    Route(f"{PREFIX}/runs/{{run_id}}/items/{{item_id}}/rollback", rollback_item, methods=["POST"]),
    Route(f"{PREFIX}/runs/{{run_id}}/rollback", rollback_run, methods=["POST"]),
    Route(f"{PREFIX}/runs/{{run_id}}/snapshots", list_snapshots, methods=["GET"]),
    Route(f"{PREFIX}/runs/{{run_id}}/validation", get_validation, methods=["GET"]),
    Route(f"{PREFIX}/validation/{{evidence_id}}/exception", accept_exception, methods=["POST"]),
    Route(f"{PREFIX}/runs/{{run_id}}/promote", promote_run, methods=["POST"]),
    Route(f"{PREFIX}/audit", list_audit, methods=["GET"]),
]

# Mount built React SPA if frontend/dist exists
DIST_DIR = ROOT_DIR / "frontend" / "dist"
if DIST_DIR.exists():
    async def spa_fallback(request: Request) -> Response:
        return FileResponse(DIST_DIR / "index.html")

    routes.append(Mount("/assets", app=StaticFiles(directory=str(DIST_DIR / "assets")), name="assets"))
    routes.append(Route("/", spa_fallback, methods=["GET"]))
    routes.append(Route("/{path:path}", spa_fallback, methods=["GET"]))

app = Starlette(debug=(settings.env == "dev"), routes=routes)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


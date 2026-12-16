"""Entry points for the Databricks Asset Bundle jobs in resources/databricks.yml."""

from __future__ import annotations

import argparse
import json
import uuid
from typing import Any

from migration_factory.config import load_settings
from migration_factory.service import MigrationFactoryService

JOB_ACTOR = "lakeflow-job"


def _arguments(*required: str) -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    for name in required:
        parser.add_argument(f"--{name}", required=True)
    parsed, _ = parser.parse_known_args()
    return parsed


def _emit(payload: Any) -> None:
    print(json.dumps(payload, indent=2, default=str))


def job_discovery() -> None:
    args = _arguments("project-id")
    service = MigrationFactoryService(load_settings())
    availability = service.check_data_availability(args.project_id, scope="schema")
    _emit({"preflight": service.evaluate_preflight(args.project_id)["summary"], "readiness": availability["summary"]})


def job_packager() -> None:
    args = _arguments("manifest-id")
    service = MigrationFactoryService(load_settings())
    run = service.start_run(args.manifest_id, JOB_ACTOR, f"job_{args.manifest_id}", f"job_{uuid.uuid4().hex[:8]}")
    _emit({"run_id": run.run_id, "state": run.state.value, "batches": len(run.batches)})


def job_validate() -> None:
    args = _arguments("run-id")
    service = MigrationFactoryService(load_settings())
    results = service.run_live_parity_check(args.run_id, JOB_ACTOR, f"job_{uuid.uuid4().hex[:8]}")
    _emit([r.model_dump(mode="json") for r in results])


def job_promote() -> None:
    args = _arguments("run-id")
    service = MigrationFactoryService(load_settings())
    _emit(service.promote_run(args.run_id, JOB_ACTOR, f"job_{uuid.uuid4().hex[:8]}"))

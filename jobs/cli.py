"""Serverless Lakeflow Job entry points for Databricks Asset Bundles."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
SRC_DIR = ROOT_DIR / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from migration_factory.config import load_settings
from migration_factory.service import MigrationFactoryService


def main() -> None:
    parser = argparse.ArgumentParser(description="SemaBridge BI Migration Factory Lakeflow Job CLI")
    parser.add_argument("job", choices=["discovery", "preflight", "validate", "promote"])
    parser.add_argument("--project-id", default="prj_smbc_treasury_w1")
    parser.add_argument("--run-id", default="")
    args = parser.parse_args()

    svc = MigrationFactoryService(load_settings())
    if args.job == "discovery":
        print(json.dumps({"workspaces": [w.model_dump(mode="json") for w in svc.list_workspaces()]}, indent=2))
    elif args.job == "preflight":
        print(json.dumps(svc.evaluate_preflight(args.project_id)["summary"], indent=2))
    elif args.job == "validate":
        if not args.run_id:
            raise SystemExit("--run-id is required for validate job")
        print(json.dumps([v.model_dump(mode="json") for v in svc.repo.list_validation_results(args.run_id)], indent=2))
    elif args.job == "promote":
        if not args.run_id:
            raise SystemExit("--run-id is required for promote job")
        print(json.dumps(svc.promote_run(args.run_id, "lakeflow-job", "job_cli"), indent=2))


if __name__ == "__main__":
    main()


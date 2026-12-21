from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

_SOURCE_ROOT = Path(__file__).resolve().parents[2]
REPO_ROOT = _SOURCE_ROOT if (_SOURCE_ROOT / "pyproject.toml").is_file() else Path.cwd()
DATA_ROOT = REPO_ROOT / ".factory_data"

# Genie Code /importBI accepts between 2 and 100 files in one bulk run.
GENIE_BULK_MAX_FILES = 100


class FactorySettings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="MIGRATION_FACTORY_", extra="ignore")

    env: str = Field(default="dev", description="dev | test | prod")
    storage_backend: Literal["sqlite", "lakebase"] = Field(default="sqlite", description="sqlite | lakebase")
    database_url: str = Field(
        default="",
        description="Postgres/Lakebase DSN when storage_backend=lakebase; empty uses the PG* variables of the app's Lakebase resource",
    )
    lakebase_endpoint: str = Field(
        default="",
        description="Lakebase Autoscaling endpoint (projects/<p>/branches/<b>/endpoints/<e>) used to mint the OAuth password",
    )
    lakebase_instance_name: str = Field(
        default="",
        description="Lakebase Provisioned instance name used to mint the OAuth password",
    )
    lakebase_schema: str = Field(
        default="migration_factory",
        description="Postgres schema that holds the factory tables",
    )
    sqlite_path: str = Field(
        default=str(DATA_ROOT / "migration_factory.db"),
        description="Local SQLite database for standalone dev/POC",
    )
    staging_root: str = Field(
        default=str(DATA_ROOT / "staging"),
        description="UC Volume path (/Volumes/...) in Databricks or local dir in dev",
    )
    release_git_dir: str = Field(
        default=str(DATA_ROOT / "release_repo"),
        description="Local export path for promoted Metric View YAML and .lvdash.json",
    )
    actor_hash_salt: str = Field(
        default="dev-only-hmac-salt-rotate-via-secret-scope",
        description="Secret salt for HMAC-SHA-256 hashing of Power BI actor IDs",
    )
    allow_self_approval: bool = Field(
        default=True,
        description="Allowed only in dev; must be False in test and prod",
    )
    default_approval_expiry_days: int = Field(default=7)
    default_dim_date_table: str = Field(default="prod_gold.common.dim_date")
    vision_endpoint: str = Field(
        default="databricks-claude-opus-5",
        description="Model serving endpoint that describes each Power BI page image in text, because Genie Code cannot open images from a volume; empty turns it off",
    )
    dashboard_folder: str = Field(
        default="/Workspace/Shared/bi-migration-factory",
        description="Workspace folder Genie Code saves migrated dashboards in; the app's identity needs edit access to it",
    )
    history_target: str = Field(
        default="",
        description="catalog.schema that receives scan, readiness and validation history as Delta tables; empty uses each project's target schema",
    )
    history_enabled: bool = Field(default=True)
    freshness_max_age_days: int = Field(default=7, ge=1, description="A matched Unity Catalog table not modified for longer than this is flagged stale")
    default_batch_size: int = Field(default=50, ge=2, le=GENIE_BULK_MAX_FILES)
    publish_embed_credentials: bool = Field(
        default=False,
        description="False: viewers query with their own Unity Catalog permissions. True: every viewer reads as the publisher",
    )

    # Optional live Fabric / Databricks credentials (loaded from Secret Scope in prod)
    fabric_git_repo_path: str = Field(default="")
    fabric_tenant_id: str = Field(default="")
    fabric_client_id: str = Field(default="")
    fabric_client_secret: str = Field(default="")
    databricks_host: str = Field(default="")
    databricks_token: str = Field(default="")
    databricks_warehouse_id: str = Field(default="")

    def enforce_security_invariants(self) -> None:
        if self.env in ("test", "prod") and self.allow_self_approval:
            raise ValueError("Self-approval MUST be disabled in test and prod environments.")
        Path(self.staging_root).mkdir(parents=True, exist_ok=True)
        Path(self.release_git_dir).mkdir(parents=True, exist_ok=True)
        if self.storage_backend == "sqlite":
            Path(self.sqlite_path).parent.mkdir(parents=True, exist_ok=True)


def load_settings() -> FactorySettings:
    s = FactorySettings()
    if os.getenv("MIGRATION_FACTORY_ENV") in ("test", "prod"):
        s.allow_self_approval = False
    s.enforce_security_invariants()
    return s


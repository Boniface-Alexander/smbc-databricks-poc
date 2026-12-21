from __future__ import annotations

import os
import re
import threading
import uuid
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any

import psycopg
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from migration_factory.config import FactorySettings

TOKEN_LIFETIME = timedelta(hours=1)
TOKEN_REFRESH_MARGIN = timedelta(minutes=5)
CONNECTION_MAX_LIFETIME_SECONDS = 45 * 60
POOL_MAX_SIZE = 10
SCHEMA_NAME_PATTERN = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")


def to_pyformat(sql: str) -> str:
    out: list[str] = []
    quote: str | None = None
    for ch in sql:
        if ch == "%":
            out.append("%%")
            continue
        if quote:
            if ch == quote:
                quote = None
            out.append(ch)
            continue
        if ch in ("'", '"'):
            quote = ch
            out.append(ch)
        elif ch == "?":
            out.append("%s")
        else:
            out.append(ch)
    return "".join(out)


def upsert_sql(table: str, columns: Sequence[str], keys: Sequence[str]) -> str:
    updates = ", ".join(f"{c} = excluded.{c}" for c in columns if c not in keys)
    return (
        f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({', '.join('?' for _ in columns)}) "
        f"ON CONFLICT ({', '.join(keys)}) DO UPDATE SET {updates}"
    )


class LakebaseCredentialProvider:
    def __init__(
        self,
        *,
        endpoint: str = "",
        instance_name: str = "",
        workspace_client: Any = None,
        now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ) -> None:
        if bool(endpoint) == bool(instance_name):
            raise ValueError("Set exactly one of the Lakebase Autoscaling endpoint or the Lakebase Provisioned instance name.")
        self.endpoint = endpoint
        self.instance_name = instance_name
        self._client = workspace_client
        self._now = now
        self._lock = threading.Lock()
        self._token = ""
        self._expires_at = datetime.min.replace(tzinfo=timezone.utc)

    def _workspace(self) -> Any:
        if self._client is None:
            from databricks.sdk import WorkspaceClient

            self._client = WorkspaceClient()
        return self._client

    def _generate(self) -> tuple[str, datetime]:
        issued_at = self._now()
        if self.endpoint:
            cred = self._workspace().postgres.generate_database_credential(endpoint=self.endpoint)
            expire = cred.expire_time
            expires_at = expire.ToDatetime(tzinfo=timezone.utc) if expire is not None and expire.seconds else issued_at + TOKEN_LIFETIME
        else:
            cred = self._workspace().database.generate_database_credential(
                request_id=str(uuid.uuid4()), instance_names=[self.instance_name]
            )
            raw = cred.expiration_time
            expires_at = datetime.fromisoformat(raw.replace("Z", "+00:00")) if raw else issued_at + TOKEN_LIFETIME
        if not cred.token:
            raise RuntimeError("Lakebase credential API returned no token.")
        return cred.token, expires_at

    def token(self) -> str:
        with self._lock:
            if not self._token or self._now() >= self._expires_at - TOKEN_REFRESH_MARGIN:
                self._token, self._expires_at = self._generate()
            return self._token


def connection_target(
    settings: FactorySettings,
    environ: Mapping[str, str] | None = None,
    workspace_client: Any = None,
) -> tuple[str, LakebaseCredentialProvider | None]:
    env = os.environ if environ is None else environ
    provider = (
        LakebaseCredentialProvider(
            endpoint=settings.lakebase_endpoint,
            instance_name=settings.lakebase_instance_name,
            workspace_client=workspace_client,
        )
        if settings.lakebase_endpoint or settings.lakebase_instance_name
        else None
    )
    if settings.database_url:
        return settings.database_url, provider
    missing = [k for k in ("PGHOST", "PGDATABASE", "PGUSER") if not env.get(k)]
    if missing:
        raise ValueError(
            "storage_backend=lakebase needs MIGRATION_FACTORY_DATABASE_URL or a Lakebase database resource on the app "
            f"(missing {', '.join(missing)})."
        )
    if provider is None:
        raise ValueError(
            "Lakebase via PG* variables needs MIGRATION_FACTORY_LAKEBASE_ENDPOINT (Autoscaling) "
            "or MIGRATION_FACTORY_LAKEBASE_INSTANCE_NAME (Provisioned) to mint the OAuth password."
        )
    conninfo = make_conninfo(
        host=env["PGHOST"],
        port=env.get("PGPORT") or "5432",
        dbname=env["PGDATABASE"],
        user=env["PGUSER"],
        sslmode=env.get("PGSSLMODE") or "require",
        application_name=env.get("PGAPPNAME") or "migration-factory",
    )
    return conninfo, provider


def connection_class(provider: LakebaseCredentialProvider | None) -> type[psycopg.Connection[Any]]:
    if provider is None:
        return psycopg.Connection

    class OAuthConnection(psycopg.Connection[Any]):
        @classmethod
        def connect(cls, conninfo: str = "", **kwargs: Any) -> Any:
            kwargs["password"] = provider.token()
            return super().connect(conninfo, **kwargs)

    return OAuthConnection


class PostgresSession:
    def __init__(self, conn: psycopg.Connection[Any]) -> None:
        self._conn = conn

    def execute(self, sql: str, params: Sequence[Any] = ()) -> psycopg.Cursor[Any]:
        return self._conn.execute(to_pyformat(sql), tuple(params))

    def executescript(self, sql: str) -> None:
        self._conn.execute(sql)


class LakebaseStore:
    def __init__(self, settings: FactorySettings, environ: Mapping[str, str] | None = None, workspace_client: Any = None) -> None:
        if not SCHEMA_NAME_PATTERN.match(settings.lakebase_schema):
            raise ValueError(f"Invalid Lakebase schema name '{settings.lakebase_schema}'.")
        self.schema = settings.lakebase_schema
        conninfo, provider = connection_target(settings, environ, workspace_client)
        cls = connection_class(provider)
        kwargs = {"row_factory": dict_row}
        cls.connect(conninfo, **kwargs).close()
        self._pool = ConnectionPool(
            conninfo,
            connection_class=cls,
            kwargs=kwargs,
            min_size=1,
            max_size=POOL_MAX_SIZE,
            max_lifetime=CONNECTION_MAX_LIFETIME_SECONDS,
            check=ConnectionPool.check_connection,
            open=True,
        )

    @contextmanager
    def session(self) -> Iterator[PostgresSession]:
        with self._pool.connection() as conn:
            conn.execute(f"SET LOCAL search_path TO {self.schema}")
            yield PostgresSession(conn)

    def close(self) -> None:
        self._pool.close()

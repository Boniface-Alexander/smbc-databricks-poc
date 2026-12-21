from __future__ import annotations

import functools
import json
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Protocol, TypeVar, cast

from migration_factory.models import ValidationResultRecord

SCAN_TABLE = "migration_scan_history"
READINESS_TABLE = "migration_readiness_history"
VALIDATION_TABLE = "migration_validation_history"
ROWS_PER_STATEMENT = 500

_TABLE_COLUMNS: dict[str, tuple[tuple[str, str], ...]] = {
    SCAN_TABLE: (
        ("project_id", "STRING"),
        ("run_kind", "STRING"),
        ("scanned_at", "TIMESTAMP"),
        ("scope", "STRING"),
        ("payload_json", "STRING"),
    ),
    READINESS_TABLE: (
        ("project_id", "STRING"),
        ("report_id", "STRING"),
        ("report_name", "STRING"),
        ("readiness_state", "STRING"),
        ("missing_tables", "INT"),
        ("missing_columns", "INT"),
        ("scanned_at", "TIMESTAMP"),
    ),
    VALIDATION_TABLE: (
        ("evidence_id", "STRING"),
        ("run_id", "STRING"),
        ("item_id", "STRING"),
        ("asset_name", "STRING"),
        ("check_code", "STRING"),
        ("status", "STRING"),
        ("summary", "STRING"),
        ("executed_at", "TIMESTAMP"),
    ),
}


class SqlExecutor(Protocol):
    def execute_sql(self, warehouse_http_path: str, statement: str, catalog: str = "", schema: str = "") -> Any: ...


@dataclass(frozen=True)
class Timestamp:
    value: datetime


def quote_identifier(name: str) -> str:
    return "`" + name.replace("`", "``") + "`"


def sql_string(value: str) -> str:
    escaped = (
        value.replace("\\", "\\\\")
        .replace("'", "\\'")
        .replace("\n", "\\n")
        .replace("\r", "\\r")
        .replace("\t", "\\t")
        .replace("\x00", "\\0")
    )
    return f"'{escaped}'"


def sql_literal(value: Any) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, Timestamp):
        ts = value.value if value.value.tzinfo else value.value.replace(tzinfo=timezone.utc)
        return f"TIMESTAMP '{ts.astimezone(timezone.utc).strftime('%Y-%m-%d %H:%M:%S.%f')}Z'"
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, int):
        return str(value)
    return sql_string(str(value))


F = TypeVar("F", bound=Callable[..., "str | None"])


def _never_raises(fn: F) -> F:
    @functools.wraps(fn)
    def wrapper(self: DeltaHistorySink, *args: Any, **kwargs: Any) -> str | None:
        try:
            return fn(self, *args, **kwargs)
        except Exception as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"[:500]
            return self.last_error

    return cast(F, wrapper)


def _count(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


class DeltaHistorySink:
    def __init__(self, client: SqlExecutor, warehouse_http_path: str, target: str) -> None:
        parts = [p.strip() for p in target.split(".")]
        if len(parts) != 2 or not all(parts):
            raise ValueError(f"Delta history target must be 'catalog.schema', got '{target}'.")
        self.client = client
        self.warehouse_http_path = warehouse_http_path
        self.catalog, self.schema = parts
        self.last_error: str | None = None
        self._tables_ready = False

    def table_name(self, table: str) -> str:
        return ".".join(quote_identifier(p) for p in (self.catalog, self.schema, table))

    @_never_raises
    def ensure_tables(self) -> str | None:
        if self._tables_ready:
            return None
        self._run(f"CREATE SCHEMA IF NOT EXISTS {quote_identifier(self.catalog)}.{quote_identifier(self.schema)}")
        for table, columns in _TABLE_COLUMNS.items():
            cols = ", ".join(f"{quote_identifier(name)} {kind}" for name, kind in columns)
            error = self._run(f"CREATE TABLE IF NOT EXISTS {self.table_name(table)} ({cols}) USING DELTA")
            if error:
                return error
        self._tables_ready = True
        return None

    @_never_raises
    def record_scan(
        self,
        project_id: str,
        run_kind: str,
        scope: str,
        payload: Mapping[str, Any],
        scanned_at: datetime | None = None,
    ) -> str | None:
        row = (project_id, run_kind, Timestamp(scanned_at or datetime.now(timezone.utc)), scope, json.dumps(payload, default=str))
        return self._append(SCAN_TABLE, [row])

    @_never_raises
    def record_readiness(
        self,
        project_id: str,
        reports: Iterable[Mapping[str, Any]],
        scanned_at: datetime | None = None,
    ) -> str | None:
        at = Timestamp(scanned_at or datetime.now(timezone.utc))
        rows = [
            (
                project_id,
                str(r.get("report_id") or ""),
                str(r.get("report_name") or ""),
                str(r.get("status") or ""),
                _count(r.get("missing_tables")),
                _count(r.get("missing_columns")),
                at,
            )
            for r in reports
        ]
        return self._append(READINESS_TABLE, rows)

    @_never_raises
    def record_validation(self, records: Iterable[ValidationResultRecord]) -> str | None:
        rows = [
            (v.evidence_id, v.run_id, v.item_id, v.asset_name, v.check_code, v.status.value, v.summary, Timestamp(v.executed_at))
            for v in records
        ]
        return self._append(VALIDATION_TABLE, rows)

    def read_scans(self, project_id: str, limit: int = 20) -> tuple[list[dict[str, Any]], str | None]:
        return self._select(
            f"SELECT run_kind, scope, scanned_at, payload_json FROM {self.table_name(SCAN_TABLE)} "
            f"WHERE project_id = {sql_literal(project_id)} ORDER BY scanned_at DESC LIMIT {int(limit)}"
        )

    def read_readiness(self, project_id: str, limit: int = 500) -> tuple[list[dict[str, Any]], str | None]:
        return self._select(
            f"SELECT report_id, report_name, readiness_state, missing_tables, missing_columns, scanned_at FROM {self.table_name(READINESS_TABLE)} "
            f"WHERE project_id = {sql_literal(project_id)} ORDER BY scanned_at DESC LIMIT {int(limit)}"
        )

    def read_validation(self, run_id: str, limit: int = 1000) -> tuple[list[dict[str, Any]], str | None]:
        return self._select(
            f"SELECT evidence_id, item_id, asset_name, check_code, status, summary, executed_at FROM {self.table_name(VALIDATION_TABLE)} "
            f"WHERE run_id = {sql_literal(run_id)} ORDER BY executed_at DESC LIMIT {int(limit)}"
        )

    def _select(self, statement: str) -> tuple[list[dict[str, Any]], str | None]:
        try:
            rows = self.client.execute_sql(self.warehouse_http_path, statement)
        except Exception as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"[:500]
            return [], self.last_error
        return [dict(r) for r in rows or []], None

    def _append(self, table: str, rows: Sequence[Sequence[Any]]) -> str | None:
        if not rows:
            return None
        error = self.ensure_tables()
        if error:
            return error
        cols = ", ".join(quote_identifier(name) for name, _ in _TABLE_COLUMNS[table])
        for start in range(0, len(rows), ROWS_PER_STATEMENT):
            chunk = rows[start : start + ROWS_PER_STATEMENT]
            values = ", ".join("(" + ", ".join(sql_literal(v) for v in row) + ")" for row in chunk)
            error = self._run(f"INSERT INTO {self.table_name(table)} ({cols}) VALUES {values}")
            if error:
                return error
        return None

    def _run(self, statement: str) -> str | None:
        try:
            self.client.execute_sql(self.warehouse_http_path, statement)
        except Exception as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"[:500]
            return self.last_error
        self.last_error = None
        return None

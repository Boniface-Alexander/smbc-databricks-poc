from __future__ import annotations

import sys
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from migration_factory.live.databricks_client import (
    ROWS_EMPTY,
    ROWS_PRESENT,
    ROWS_UNKNOWN,
    TYPE_COMPATIBLE,
    TYPE_INCOMPATIBLE,
    TYPE_UNKNOWN,
    LiveDatabricksClient,
    compare_powerbi_type,
)

HP = "/sql/1.0/warehouses/abc"

INFO_ROWS: list[dict[str, Any]] = [
    {
        "table_schema": "sales",
        "table_name": "orders",
        "table_type": "MANAGED",
        "table_comment": "Order facts",
        "last_altered": "2026-12-01T10:00:00.000Z",
        "column_name": "order_id",
        "ordinal_position": "0",
        "data_type": "LONG",
        "full_data_type": "bigint",
        "is_nullable": "NO",
        "column_comment": "Primary key",
    },
    {
        "table_schema": "sales",
        "table_name": "orders",
        "table_type": "MANAGED",
        "table_comment": "Order facts",
        "last_altered": "2026-12-01T10:00:00.000Z",
        "column_name": "amount",
        "ordinal_position": "1",
        "data_type": "DECIMAL",
        "full_data_type": "decimal(18,2)",
        "is_nullable": "YES",
        "column_comment": None,
    },
    {
        "table_schema": "sales",
        "table_name": "v_orders",
        "table_type": "VIEW",
        "table_comment": None,
        "last_altered": None,
        "column_name": "order_id",
        "ordinal_position": "0",
        "data_type": "LONG",
        "full_data_type": "bigint",
        "is_nullable": "YES",
        "column_comment": None,
    },
    {"table_schema": "empty_schema", "table_name": None, "column_name": None},
]


def _client() -> LiveDatabricksClient:
    return LiveDatabricksClient({"host": "dbc-test.cloud.databricks.com", "http_path": HP}, {"access_token": "tok"})


def _info_schema_sql(_hp: str, sql: str, *_a: Any, **_k: Any) -> list[dict[str, Any]]:
    if "information_schema.table_tags" in sql:
        return [{"schema_name": "sales", "table_name": "orders", "tag_name": "domain", "tag_value": "finance"}]
    if "information_schema.column_tags" in sql:
        return [{"schema_name": "sales", "table_name": "orders", "column_name": "amount", "tag_name": "pii", "tag_value": "false"}]
    if "information_schema.schemata" in sql:
        rows = INFO_ROWS
        if "s.schema_name = 'sales'" in sql:
            rows = [r for r in rows if r["table_schema"] == "sales"]
        return rows
    raise AssertionError(f"unexpected SQL: {sql}")


REST_TABLES: dict[str, list[dict[str, Any]]] = {
    "sales": [
        {
            "name": "orders",
            "table_type": "MANAGED",
            "comment": "Order facts",
            "updated_at": 1764583200000,
            "columns": [
                {"name": "order_id", "type_name": "LONG", "type_text": "bigint", "nullable": False, "position": 0},
                {"name": "amount", "type_name": "DECIMAL", "type_text": "decimal(18,2)", "nullable": True, "position": 1},
            ],
        },
        {"name": "v_orders", "columns": [{"name": "order_id", "type_name": "LONG", "position": 0}]},
    ],
    "empty_schema": [],
}

EXPECTED_LEGACY = {
    "sales": {
        "orders": [("order_id", "LONG"), ("amount", "DECIMAL")],
        "v_orders": [("order_id", "LONG")],
    },
    "empty_schema": {},
}


class FastDiscoveryTests(unittest.TestCase):
    def test_describe_catalog_metadata_uses_information_schema_with_tags(self) -> None:
        client = _client()
        with patch.object(client, "execute_sql", side_effect=_info_schema_sql), patch.object(
            client, "list_tables", side_effect=AssertionError("REST must not be called")
        ):
            meta = client.describe_catalog_metadata("Prod_Gold")

        self.assertEqual(meta["source"], "information_schema")
        self.assertTrue(meta["tags_available"])
        self.assertEqual(meta["errors"], [])
        self.assertEqual(set(meta["schemas"]), {"sales", "empty_schema"})
        self.assertEqual(meta["schemas"]["empty_schema"], {})
        orders = meta["schemas"]["sales"]["orders"]
        self.assertEqual(
            {k: orders[k] for k in ("table_type", "comment", "last_altered", "tags")},
            {"table_type": "MANAGED", "comment": "Order facts", "last_altered": "2026-12-01T10:00:00.000Z", "tags": {"domain": "finance"}},
        )
        self.assertEqual(
            orders["columns"],
            [
                {
                    "name": "order_id",
                    "data_type": "LONG",
                    "full_data_type": "bigint",
                    "nullable": False,
                    "comment": "Primary key",
                    "ordinal_position": 0,
                    "tags": {},
                },
                {
                    "name": "amount",
                    "data_type": "DECIMAL",
                    "full_data_type": "decimal(18,2)",
                    "nullable": True,
                    "comment": None,
                    "ordinal_position": 1,
                    "tags": {"pii": "false"},
                },
            ],
        )

    def test_catalog_and_schema_literals_are_escaped_and_lowercased(self) -> None:
        client = _client()
        seen: list[str] = []
        with patch.object(client, "execute_sql", side_effect=lambda _hp, sql, *_a, **_k: seen.append(sql) or []), patch.object(
            client, "list_tables", return_value=[]
        ):
            client.describe_catalog_metadata("O'Brien\\Cat", "Sch")
        self.assertIn("s.catalog_name = 'o\\'brien\\\\cat'", seen[0])
        self.assertIn("s.schema_name = 'sch'", seen[0])

    def test_unreadable_tag_views_keep_metadata_and_report_error(self) -> None:
        client = _client()

        def _sql(hp: str, sql: str, *a: Any, **k: Any) -> list[dict[str, Any]]:
            if "_tags" in sql:
                raise RuntimeError("PERMISSION_DENIED: system catalog")
            return _info_schema_sql(hp, sql)

        with patch.object(client, "execute_sql", side_effect=_sql):
            meta = client.describe_catalog_metadata("prod_gold", "sales")

        self.assertEqual(meta["source"], "information_schema")
        self.assertFalse(meta["tags_available"])
        self.assertEqual(len(meta["errors"]), 2)
        self.assertEqual(set(meta["schemas"]), {"sales"})

    def test_describe_catalog_metadata_falls_back_to_rest_when_warehouse_fails(self) -> None:
        client = _client()
        with patch.object(client, "execute_sql", side_effect=RuntimeError("warehouse stopped")), patch.object(
            client, "list_schemas", return_value=[{"value": "sales", "label": "sales"}, {"value": "empty_schema", "label": "empty_schema"}]
        ), patch.object(client, "list_tables", side_effect=lambda _c, s: REST_TABLES[s]):
            meta = client.describe_catalog_metadata("prod_gold")

        self.assertEqual(meta["source"], "unity_catalog_rest")
        self.assertFalse(meta["tags_available"])
        self.assertEqual(meta["errors"], ["warehouse stopped"])
        orders = meta["schemas"]["sales"]["orders"]
        self.assertEqual(orders["last_altered"], "2025-12-01T10:00:00+00:00")
        self.assertEqual([(c["name"], c["data_type"], c["nullable"]) for c in orders["columns"]], [("order_id", "LONG", False), ("amount", "DECIMAL", True)])
        self.assertEqual(meta["schemas"]["empty_schema"], {})


class LegacyShapeTests(unittest.TestCase):
    def test_fast_and_rest_paths_return_identical_legacy_shapes(self) -> None:
        fast_client = _client()
        with patch.object(fast_client, "execute_sql", side_effect=_info_schema_sql), patch.object(
            fast_client, "list_tables", side_effect=AssertionError("REST must not be called")
        ):
            fast_catalog = fast_client.list_catalog_table_columns("prod_gold")
            fast_schema = fast_client.list_schema_table_columns("prod_gold", "sales")

        rest_client = _client()
        with patch.object(rest_client, "execute_sql", side_effect=RuntimeError("no warehouse")), patch.object(
            rest_client, "list_schemas", return_value=[{"value": "sales", "label": "sales"}, {"value": "empty_schema", "label": "empty_schema"}]
        ), patch.object(rest_client, "list_tables", side_effect=lambda _c, s: REST_TABLES[s]):
            rest_catalog = rest_client.list_catalog_table_columns("prod_gold")
            rest_schema = rest_client.list_schema_table_columns("prod_gold", "sales")

        self.assertEqual(fast_catalog, EXPECTED_LEGACY)
        self.assertEqual(rest_catalog, EXPECTED_LEGACY)
        self.assertEqual(fast_schema, EXPECTED_LEGACY["sales"])
        self.assertEqual(rest_schema, EXPECTED_LEGACY["sales"])

    def test_empty_information_schema_result_falls_back_to_rest(self) -> None:
        client = _client()
        with patch.object(client, "execute_sql", return_value=[]) as sql, patch.object(
            client, "list_tables", side_effect=lambda _c, s: REST_TABLES[s]
        ):
            self.assertEqual(client.list_schema_table_columns("prod_gold", "sales"), EXPECTED_LEGACY["sales"])
        self.assertEqual(sql.call_count, 1)


class TableDataCheckTests(unittest.TestCase):
    def test_batches_rows_and_freshness_and_isolates_permission_error(self) -> None:
        client = _client()
        tables = ["cat.s.t1", "cat.s.t2", "cat.s.secret", "cat.s.empty", "cat.s.t5", "not_a_table"]
        calls: list[str] = []

        def _sql(_hp: str, sql: str, *_a: Any, **_k: Any) -> list[dict[str, Any]]:
            calls.append(sql)
            if "information_schema.tables" in sql:
                return [
                    {"table_catalog": "cat", "table_schema": "s", "table_name": "t1", "last_altered": "2026-12-20T00:00:00.000Z"},
                    {"table_catalog": "cat", "table_schema": "s", "table_name": "empty", "last_altered": "2026-01-01T00:00:00.000Z"},
                ]
            if "`secret`" in sql:
                raise RuntimeError("PERMISSION_DENIED: User does not have SELECT on cat.s.secret")
            fqns = [part.split("'")[1] for part in sql.split(" UNION ALL ")]
            return [{"fqn": f, "has_rows": "false" if f.endswith("empty") else "true"} for f in fqns]

        with patch.object(client, "execute_sql", side_effect=_sql):
            report = client.check_table_data(tables, batch_size=4)

        self.assertEqual(report["cat.s.t1"], {"row_status": ROWS_PRESENT, "has_rows": True, "last_altered": "2026-12-20T00:00:00.000Z", "error": None})
        self.assertEqual(report["cat.s.empty"]["row_status"], ROWS_EMPTY)
        self.assertEqual(report["cat.s.empty"]["last_altered"], "2026-01-01T00:00:00.000Z")
        self.assertEqual(report["cat.s.t2"]["row_status"], ROWS_PRESENT)
        self.assertIsNone(report["cat.s.t2"]["last_altered"])
        self.assertEqual(report["cat.s.t5"]["row_status"], ROWS_PRESENT)
        self.assertEqual(report["cat.s.secret"]["row_status"], ROWS_UNKNOWN)
        self.assertIsNone(report["cat.s.secret"]["has_rows"])
        self.assertIn("PERMISSION_DENIED", report["cat.s.secret"]["error"])
        self.assertEqual(report["not_a_table"]["row_status"], ROWS_UNKNOWN)
        self.assertIn("catalog.schema.table", report["not_a_table"]["error"])

        freshness_calls = [c for c in calls if "information_schema.tables" in c]
        self.assertEqual(len(freshness_calls), 2)
        self.assertEqual(len(calls) - len(freshness_calls), 6)
        self.assertIn("EXISTS(SELECT 1 FROM `cat`.`s`.`t1`)", calls[1])

    def test_quoted_names_are_escaped_in_row_probe(self) -> None:
        client = _client()
        seen: list[str] = []
        with patch.object(client, "execute_sql", side_effect=lambda _hp, sql, *_a, **_k: seen.append(sql) or []):
            report = client.check_table_data(["`my.cat`.`s`.`it's`"])
        self.assertIn("FROM `my.cat`.`s`.`it's`", seen[1])
        self.assertIn("SELECT '`my.cat`.`s`.`it\\'s`' AS fqn", seen[1])
        self.assertEqual(report["`my.cat`.`s`.`it's`"]["row_status"], ROWS_UNKNOWN)


class TypeCompatibilityTests(unittest.TestCase):
    def test_compare_powerbi_type(self) -> None:
        cases = [
            ("int64", "STRING", TYPE_INCOMPATIBLE),
            ("int64", "BIGINT", TYPE_COMPATIBLE),
            ("int64", "int", TYPE_COMPATIBLE),
            ("int64", "LONG", TYPE_COMPATIBLE),
            ("int64", "DECIMAL(18,0)", TYPE_COMPATIBLE),
            ("int64", "DECIMAL(18,2)", TYPE_INCOMPATIBLE),
            ("int64", "DOUBLE", TYPE_INCOMPATIBLE),
            ("double", "DECIMAL(18,2)", TYPE_COMPATIBLE),
            ("double", "FLOAT", TYPE_COMPATIBLE),
            ("decimal", "DECIMAL(38,10)", TYPE_COMPATIBLE),
            ("decimal", "BIGINT", TYPE_COMPATIBLE),
            ("string", "VARCHAR(20)", TYPE_COMPATIBLE),
            ("string", "INT", TYPE_INCOMPATIBLE),
            ("dateTime", "TIMESTAMP", TYPE_COMPATIBLE),
            ("dateTime", "DATE", TYPE_COMPATIBLE),
            ("dateTime", "TIMESTAMP_NTZ", TYPE_COMPATIBLE),
            ("dateTime", "STRING", TYPE_INCOMPATIBLE),
            ("boolean", "BOOLEAN", TYPE_COMPATIBLE),
            ("boolean", "INT", TYPE_INCOMPATIBLE),
            ("string", "ARRAY<STRING>", TYPE_INCOMPATIBLE),
            ("automatic", "STRING", TYPE_UNKNOWN),
            ("int64", "GEOGRAPHY", TYPE_UNKNOWN),
            ("int64", "", TYPE_UNKNOWN),
        ]
        for pbi, dbx, expected in cases:
            with self.subTest(pbi=pbi, dbx=dbx):
                status, reason = compare_powerbi_type(pbi, dbx)
                self.assertEqual(status, expected)
                self.assertTrue(reason)
        self.assertIn("rounded", compare_powerbi_type("decimal", "DECIMAL(38,10)")[1])
        self.assertIn("2 fractional", compare_powerbi_type("int64", "DECIMAL(18,2)")[1])


if __name__ == "__main__":
    unittest.main()

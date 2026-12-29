from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from migration_factory.platform.report_usage import report_field_usage

MODEL = {
    "tables": [
        {
            "name": "Sales",
            "columns": [{"name": "Amount"}, {"name": "ProductKey"}, {"name": "DateKey"}, {"name": "Unused"}],
            "measures": [
                {"name": "Total Sales", "expression": "SUM(Sales[Amount])"},
                {"name": "Sales LY", "expression": ["CALCULATE([Total Sales],", " SAMEPERIODLASTYEAR('Date'[Date]))"]},
                {"name": "Store Note", "expression": "VAR Store = 1 // not the Store table\nRETURN [Total Sales] & \"Store\""},
            ],
        },
        {"name": "Product", "columns": [{"name": "ProductKey"}, {"name": "SubcategoryKey"}, {"name": "Name"}]},
        {"name": "Subcategory", "columns": [{"name": "SubcategoryKey"}, {"name": "Category"}]},
        {
            "name": "Date",
            "columns": [{"name": "DateKey"}, {"name": "Date"}, {"name": "Year"}, {"name": "Month"}],
            "hierarchies": [{"name": "Calendar", "levels": [{"name": "Year", "column": "Year"}, {"name": "Month", "column": "Month"}]}],
        },
        {"name": "Store", "columns": [{"name": "StoreKey"}, {"name": "City"}]},
        {"name": "LocalDateTable_abc", "columns": [{"name": "Date"}]},
    ],
    "relationships": [
        {"fromTable": "Sales", "fromColumn": "ProductKey", "toTable": "Product", "toColumn": "ProductKey"},
        {"fromTable": "Product", "fromColumn": "SubcategoryKey", "toTable": "Subcategory", "toColumn": "SubcategoryKey"},
        {"fromTable": "Sales", "fromColumn": "DateKey", "toTable": "Date", "toColumn": "DateKey"},
        {"fromTable": "Sales", "fromColumn": "StoreKey", "toTable": "Store", "toColumn": "StoreKey", "isActive": False},
    ],
}


def _visual(select: list[dict], sources: dict[str, str]) -> dict:
    query = {"From": [{"Name": alias, "Entity": entity, "Type": 0} for alias, entity in sources.items()], "Select": select}
    return {"config": json.dumps({"singleVisual": {"prototypeQuery": query}})}


def _column(alias: str, prop: str) -> dict:
    return {"Column": {"Expression": {"SourceRef": {"Source": alias}}, "Property": prop}}


def _measure(alias: str, prop: str) -> dict:
    return {"Measure": {"Expression": {"SourceRef": {"Source": alias}}, "Property": prop}}


class ReportFieldUsageTests(unittest.TestCase):
    def test_collects_visual_measure_hierarchy_and_join_fields_only(self) -> None:
        level = {"HierarchyLevel": {"Expression": {"Hierarchy": {"Expression": {"SourceRef": {"Source": "d"}}, "Hierarchy": "Calendar"}}, "Level": "Month"}}
        report = {
            "sections": [
                {
                    "visualContainers": [
                        _visual([_column("c", "Category"), _measure("s", "Sales LY"), _measure("s", "Store Note")], {"c": "Subcategory", "s": "Sales"}),
                        _visual([level], {"d": "Date"}),
                    ]
                }
            ]
        }

        usage = report_field_usage(report, None, MODEL)

        self.assertEqual(
            usage,
            {
                "Sales": {"Amount", "ProductKey", "DateKey"},
                "Product": {"ProductKey", "SubcategoryKey"},
                "Subcategory": {"SubcategoryKey", "Category"},
                "Date": {"Date", "Month", "DateKey"},
            },
        )

    def test_reads_enhanced_report_parts_and_returns_none_without_visual_fields(self) -> None:
        part = {"visual": {"query": {"queryState": {"Values": {"projections": [{"field": {"Column": {"Expression": {"SourceRef": {"Entity": "Store"}}, "Property": "City"}}}]}}}}}

        self.assertEqual(report_field_usage(None, {"definition/pages/p1/visuals/v1/visual.json": part}, MODEL), {"Store": {"City"}})
        self.assertIsNone(report_field_usage({"sections": [{"visualContainers": []}]}, None, MODEL))


if __name__ == "__main__":
    unittest.main()

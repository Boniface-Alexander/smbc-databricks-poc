"""Read semantic model metadata from binary Power BI (.pbix) DataModel members."""

from __future__ import annotations

import zipfile
from pathlib import Path
from typing import Any

from pbixray import PBIXRay


def _pandas_dtype_to_tmsl(raw_dtype: Any) -> str:
    s = str(raw_dtype or "").strip().lower()
    if any(tok in s for tok in ("float", "decimal", "double")):
        return "double"
    if "int" in s:
        return "int64"
    if "datetime" in s or "date" in s:
        return "dateTime"
    if "bool" in s:
        return "boolean"
    return "string"


def _normalize_cardinality(raw_card: Any) -> str:
    s = str(raw_card or "").strip()
    low = s.lower().replace("_", "").replace("-", "").replace(" ", "")
    if low in ("manytomany", "m:m", "both"):
        return "manyToMany"
    if low in ("onetomany", "1:m", "1:*"):
        return "oneToMany"
    if low in ("manytoone", "m:1", "*:1"):
        return "manyToOne"
    if low in ("onetoone", "1:1"):
        return "oneToOne"
    return s


def read_pbix_model(pbix_path: str | Path) -> dict[str, Any] | None:
    """Extracts a DataModelSchema-compatible `model` dict from a binary .pbix `DataModel`."""
    p = Path(pbix_path)
    if not p.exists():
        return None
    with zipfile.ZipFile(p, "r") as zf:
        if "DataModel" not in zf.namelist():
            return None

    model = PBIXRay(str(p))

    tables_map: dict[str, dict[str, Any]] = {}
    for tname in getattr(model, "tables", []) or []:
        t_str = str(tname or "").strip()
        if t_str and t_str not in tables_map:
            tables_map[t_str] = {"name": t_str, "columns": [], "measures": []}

    schema_df = getattr(model, "schema", None)
    if schema_df is not None and not schema_df.empty:
        for row in schema_df.to_dict(orient="records"):
            t_str = str(row.get("TableName") or "").strip()
            c_str = str(row.get("ColumnName") or "").strip()
            if not t_str or not c_str:
                continue
            tbl = tables_map.setdefault(t_str, {"name": t_str, "columns": [], "measures": []})
            tbl["columns"].append({"name": c_str, "dataType": _pandas_dtype_to_tmsl(row.get("PandasDataType"))})

    dax_df = getattr(model, "dax_measures", None)
    if dax_df is not None and not dax_df.empty:
        for row in dax_df.to_dict(orient="records"):
            t_str = str(row.get("TableName") or "").strip()
            m_str = str(row.get("Name") or "").strip()
            expr = "" if row.get("Expression") is None else str(row.get("Expression"))
            if not t_str or not m_str:
                continue
            tbl = tables_map.setdefault(t_str, {"name": t_str, "columns": [], "measures": []})
            tbl["measures"].append({"name": m_str, "expression": expr})

    relationships: list[dict[str, Any]] = []
    rel_df = getattr(model, "relationships", None)
    if rel_df is not None and not rel_df.empty:
        for row in rel_df.to_dict(orient="records"):
            ft = str(row.get("FromTableName") or "").strip()
            fc = str(row.get("FromColumnName") or "").strip()
            tt = str(row.get("ToTableName") or "").strip()
            tc = str(row.get("ToColumnName") or "").strip()
            if not (ft and fc and tt and tc):
                continue
            raw_active = row.get("IsActive")
            is_active = True if raw_active is None or raw_active != raw_active else bool(raw_active)
            rel: dict[str, Any] = {
                "fromTable": ft,
                "fromColumn": fc,
                "toTable": tt,
                "toColumn": tc,
                "isActive": is_active,
            }
            card = _normalize_cardinality(row.get("Cardinality"))
            if card:
                rel["cardinality"] = card
            cross = str(row.get("CrossFilteringBehavior") or "").strip()
            if cross:
                rel["crossFilteringBehavior"] = cross
            relationships.append(rel)

    return {"tables": list(tables_map.values()), "relationships": relationships}

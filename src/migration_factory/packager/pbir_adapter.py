from __future__ import annotations

import copy
import json
import re
from typing import Any

_DISPLAY_OPTIONS = {"FitToPage": 1, "FitToWidth": 2, "ActualSize": 3}
_PACKAGE_TYPES = {"CustomVisual": 0, "RegisteredResources": 1, "SharedResources": 2}
_ITEM_TYPES = {"CustomVisualJavascript": 0, "CustomVisualsCss": 1, "CustomVisualScreenshot": 3, "Image": 100, "CustomTheme": 201, "BaseTheme": 202}
_FIELD_KINDS = ("Column", "Measure", "Aggregation", "HierarchyLevel")
_PAGE_RE = re.compile(r"^pages/([^/]+)/page\.json$")
_VISUAL_RE = re.compile(r"^pages/([^/]+)/visuals/([^/]+)/visual\.json$")


def _normalise_paths(pbir_parts: dict[str, Any]) -> dict[str, Any]:
    return {path.replace("\\", "/").removeprefix("definition/"): doc for path, doc in pbir_parts.items() if isinstance(doc, dict)}


def _entities_in(node: Any) -> list[str]:
    if isinstance(node, dict):
        source_ref = node.get("SourceRef")
        own = [str(source_ref["Entity"])] if isinstance(source_ref, dict) and source_ref.get("Entity") else []
        return own + [e for value in node.values() for e in _entities_in(value)]
    if isinstance(node, list):
        return [e for value in node for e in _entities_in(value)]
    return []


def _alias_map(entities: list[str]) -> dict[str, str]:
    aliases: dict[str, str] = {}
    for entity in dict.fromkeys(entities):
        base = (re.sub(r"[^a-z]", "", entity.lower())[:1]) or "t"
        taken = set(aliases.values())
        aliases[entity] = next(c for c in [base, *(f"{base}{n}" for n in range(1, len(entities) + 2))] if c not in taken)
    return aliases


def _with_source_aliases(node: Any, aliases: dict[str, str]) -> Any:
    if isinstance(node, dict):
        source_ref = node.get("SourceRef")
        if isinstance(source_ref, dict) and source_ref.get("Entity") in aliases:
            return {**{k: _with_source_aliases(v, aliases) for k, v in node.items() if k != "SourceRef"}, "SourceRef": {"Source": aliases[source_ref["Entity"]]}}
        return {k: _with_source_aliases(v, aliases) for k, v in node.items()}
    if isinstance(node, list):
        return [_with_source_aliases(v, aliases) for v in node]
    return node


def _legacy_filters(filter_config: Any) -> str:
    filters = (filter_config or {}).get("filters") or []
    return json.dumps(
        [
            {
                **{k: f[k] for k in ("name", "type", "howCreated", "isHiddenInViewMode", "isLockedInViewMode") if k in f},
                "expression": f.get("field"),
                "filter": f.get("filter"),
            }
            for f in filters
            if isinstance(f, dict)
        ]
    )


def _prototype_query(query_state: dict[str, Any]) -> tuple[dict[str, Any], dict[str, list[dict[str, Any]]]]:
    projections_by_role = {
        role: [p for p in (state or {}).get("projections") or [] if isinstance(p, dict) and isinstance(p.get("field"), dict)]
        for role, state in query_state.items()
    }
    all_projections = [p for items in projections_by_role.values() for p in items]
    aliases = _alias_map([e for p in all_projections for e in _entities_in(p["field"])])

    select_by_name: dict[str, dict[str, Any]] = {}
    for p in all_projections:
        name = str(p.get("queryRef") or "")
        kind = next((k for k in _FIELD_KINDS if k in p["field"]), None)
        if name and kind and name not in select_by_name:
            select_by_name[name] = {kind: _with_source_aliases(p["field"][kind], aliases), "Name": name}

    legacy_projections = {
        role: [{"queryRef": str(p.get("queryRef") or ""), **({"active": p["active"]} if "active" in p else {})} for p in items]
        for role, items in projections_by_role.items()
        if items
    }
    prototype = {
        "Version": 2,
        "From": [{"Name": alias, "Entity": entity, "Type": 0} for entity, alias in aliases.items()],
        "Select": list(select_by_name.values()),
    }
    return prototype, legacy_projections


def _legacy_visual_container(visual_doc: dict[str, Any]) -> dict[str, Any]:
    position = visual_doc.get("position") or {}
    box = {k: position.get(k, 0) for k in ("x", "y", "z", "width", "height")}
    config: dict[str, Any] = {
        "name": visual_doc.get("name"),
        "layouts": [{"id": 0, "position": {**box, **({"tabOrder": position["tabOrder"]} if "tabOrder" in position else {})}}],
    }
    if visual_doc.get("parentGroupName"):
        config["parentGroupName"] = visual_doc["parentGroupName"]

    visual = visual_doc.get("visual")
    if isinstance(visual, dict):
        prototype, projections = _prototype_query(((visual.get("query") or {}).get("queryState")) or {})
        single: dict[str, Any] = {"visualType": visual.get("visualType")}
        if projections:
            single["projections"] = projections
            single["prototypeQuery"] = prototype
        if visual.get("objects"):
            single["objects"] = copy.deepcopy(visual["objects"])
        if visual.get("visualContainerObjects"):
            single["vcObjects"] = copy.deepcopy(visual["visualContainerObjects"])
        if "drillFilterOtherVisuals" in visual:
            single["drillFilterOtherVisuals"] = visual["drillFilterOtherVisuals"]
        if visual_doc.get("isHidden"):
            single["display"] = {"mode": "hidden"}
        config["singleVisual"] = single
    elif isinstance(visual_doc.get("visualGroup"), dict):
        config["singleVisualGroup"] = copy.deepcopy(visual_doc["visualGroup"])

    return {**box, "config": json.dumps(config), "filters": _legacy_filters(visual_doc.get("filterConfig"))}


def pbir_to_legacy_report_json(pbir_parts: dict[str, Any]) -> dict[str, Any] | None:
    parts = _normalise_paths(pbir_parts)
    pages = {m.group(1): doc for path, doc in parts.items() if (m := _PAGE_RE.match(path))}
    if not pages:
        return None

    visuals_by_page: dict[str, list[dict[str, Any]]] = {}
    for path in sorted(parts):
        m = _VISUAL_RE.match(path)
        if m:
            visuals_by_page.setdefault(m.group(1), []).append(parts[path])

    declared_order = [str(p) for p in (parts.get("pages/pages.json") or {}).get("pageOrder") or []]
    ordered_folders = [f for f in declared_order if f in pages] + sorted(f for f in pages if f not in declared_order)

    sections: list[dict[str, Any]] = []
    for ordinal, folder in enumerate(ordered_folders):
        page = pages[folder]
        page_config: dict[str, Any] = {}
        if page.get("visibility") == "HiddenInViewMode":
            page_config["visibility"] = 1
        if page.get("pageBinding"):
            page_config["pageBinding"] = page["pageBinding"]
        if page.get("objects"):
            page_config["objects"] = page["objects"]
        sections.append(
            {
                "name": page.get("name") or folder,
                "displayName": page.get("displayName") or page.get("name") or folder,
                "displayOption": _DISPLAY_OPTIONS.get(str(page.get("displayOption")), 1),
                "width": page.get("width", 1280),
                "height": page.get("height", 720),
                "ordinal": ordinal,
                "config": json.dumps(page_config),
                "filters": _legacy_filters(page.get("filterConfig")),
                "visualContainers": [_legacy_visual_container(v) for v in visuals_by_page.get(folder, [])],
            }
        )

    report = parts.get("report.json") or {}
    active_page = (parts.get("pages/pages.json") or {}).get("activePageName")
    report_config = {
        "version": "5.59",
        "themeCollection": report.get("themeCollection") or {},
        "activeSectionIndex": ordered_folders.index(active_page) if active_page in ordered_folders else 0,
        **({"objects": report["objects"]} if report.get("objects") else {}),
        **({"settings": report["settings"]} if report.get("settings") else {}),
    }
    return {
        "id": 0,
        "config": json.dumps(report_config),
        "filters": _legacy_filters(report.get("filterConfig")),
        "layoutOptimization": 0,
        "resourcePackages": [
            {
                "resourcePackage": {
                    "name": pkg.get("name"),
                    "type": _PACKAGE_TYPES.get(str(pkg.get("type")), 0),
                    "items": [
                        {"name": item.get("name"), "path": item.get("path"), "type": _ITEM_TYPES.get(str(item.get("type")), 0)}
                        for item in pkg.get("items") or []
                    ],
                    "disabled": False,
                }
            }
            for pkg in report.get("resourcePackages") or []
            if isinstance(pkg, dict)
        ],
        "publicCustomVisuals": list(report.get("publicCustomVisuals") or []),
        "sections": sections,
    }

from __future__ import annotations

import copy
import json
import re
from typing import Any

from migration_factory.validation.visual_audit import match_visuals

_ALL_POINTS = "(all data points)"
_CURRENCY_CODES = {"$": "USD", "€": "EUR", "£": "GBP"}
_VALUE_ROLES = ("Y", "Y2", "Values", "Data", "X", "Size", "TargetValue")


def _norm(text: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(text or "").lower())


def _inner_field(field_name: Any) -> str:
    return re.sub(r"^\w+\((.*)\)$", r"\1", str(field_name or ""))


def _names_match(name: str, candidates: set[str]) -> bool:
    key = _norm(name)
    return bool(key) and any(c and (key == c or (min(len(key), len(c)) > 3 and (key in c or c in key))) for c in candidates)


def _slot_names(slot: dict[str, Any]) -> set[str]:
    names = {_norm(slot.get("displayName")), _norm(_inner_field(slot.get("fieldName")))}
    for field in slot.get("fields") or []:
        if isinstance(field, dict):
            names |= {_norm(field.get("displayName")), _norm(_inner_field(field.get("fieldName")))}
    return {n for n in names if n}


def lakeview_format(pbi_format: str | None, display_units: str | None) -> dict[str, Any] | None:
    compact = bool(display_units) and not str(display_units).startswith("none")
    abbreviation = "compact" if compact else "none"
    if not pbi_format or pbi_format.lower() in ("general", "general number"):
        return {"type": "number-plain", "abbreviation": "compact"} if compact else None
    head = pbi_format.split(";")[0].replace("\\", "").replace('"', "")
    if re.search(r"[dmy]", re.sub(r"[#0.,%$€£()\s-]", "", head), re.IGNORECASE):
        return None
    decimals = len(re.sub(r"[^0#]", "", head.split(".")[1])) if "." in head else 0
    if decimals > 4:
        return None
    places = {"type": "exact", "places": decimals}
    if "%" in head:
        return {"type": "number-percent", "decimalPlaces": places}
    symbol = next((s for s in _CURRENCY_CODES if s in head), None)
    if symbol:
        fmt: dict[str, Any] = {"type": "number-currency", "currencyCode": _CURRENCY_CODES[symbol], "abbreviation": abbreviation, "decimalPlaces": places}
        if "(" in pbi_format:
            fmt["negativeSign"] = "accounting"
        return fmt
    if "#" in head or "0" in head:
        fmt = {"type": "number-plain", "abbreviation": abbreviation, "decimalPlaces": places}
        if "," not in head:
            fmt["hideGroupSeparator"] = True
        return fmt
    return None


def _value_slots(spec: dict[str, Any]) -> list[dict[str, Any]]:
    encodings = spec.get("encodings") or {}
    slots: list[dict[str, Any]] = []
    for key in ("value", "angle", "size"):
        if isinstance(encodings.get(key), dict):
            slots.append(encodings[key])
    for key in ("x", "y"):
        slot = encodings.get(key)
        if not isinstance(slot, dict):
            continue
        scale_type = str((slot.get("scale") or {}).get("type") or "")
        if scale_type == "quantitative" or slot.get("fields") or slot.get("layers"):
            slots.append(slot)
        for axis in ("primary", "secondary"):
            if isinstance(slot.get(axis), dict):
                slots.append(slot[axis])
    return slots


def _combo_layers(spec: dict[str, Any]) -> list[dict[str, Any]]:
    y = (spec.get("encodings") or {}).get("y") or {}
    layers = list(y.get("layers") or [])
    for axis in ("primary", "secondary"):
        layers.extend((y.get(axis) or {}).get("layers") or [])
    return [layer for layer in layers if isinstance(layer, dict)]


def _apply_formats(spec: dict[str, Any], bp: dict[str, Any], is_counter: bool, page_fields: set[str] | None = None) -> list[str]:
    page_fields = page_fields or set()
    bindings = [b for b in bp.get("bindings") or [] if b.get("role") in _VALUE_ROLES and not b.get("is_text")]
    display_units = bp.get("display_units")
    applied: list[str] = []
    for slot in _value_slots(spec):
        fields = {_norm(_inner_field(slot.get("fieldName")))} | {_norm(_inner_field(f.get("fieldName"))) for f in slot.get("fields") or [] if isinstance(f, dict)}
        fields |= {_norm(_inner_field(((layer.get("encodings") or {}).get("value") or {}).get("fieldName"))) for layer in slot.get("layers") or []}
        fields.discard("")
        names = _slot_names(slot) | {_norm((layer.get("encodings") or {}).get("value", {}).get("displayName")) for layer in slot.get("layers") or []}
        def _keys(b: dict[str, Any]) -> set[str]:
            return {_norm(b["label"]), _norm(str(b.get("field") or "").split("[")[-1].rstrip("]"))}

        binding = next((b for b in bindings if _keys(b) & fields), None)
        if binding is None:
            elsewhere = [b for b in bindings if _keys(b) & page_fields]
            usable = [b for b in bindings if b not in elsewhere]
            binding = next((b for b in usable if _names_match(b["label"], names)), None)
            if binding is None and len({b.get("pbi_format") for b in usable}) == 1 and usable and not elsewhere:
                binding = usable[0]
        if binding is None:
            continue
        wanted = lakeview_format(binding.get("pbi_format"), display_units if is_counter or display_units else None)
        current = slot.get("format")
        if not current and wanted:
            slot["format"] = wanted
            applied.append(f"format {binding['label']}")
        elif (
            is_counter
            and isinstance(current, dict)
            and str(display_units or "").startswith("auto")
            and current.get("type") in ("number-plain", "number-currency")
            and current.get("abbreviation") != "compact"
        ):
            current["abbreviation"] = "compact"
            applied.append(f"compact {binding['label']}")
    return applied


def _apply_colors(spec: dict[str, Any], series_colors: dict[str, str]) -> tuple[list[str], list[str]]:
    applied: list[str] = []
    unresolved: list[str] = []
    encodings = spec.get("encodings") or {}
    color_scale = ((encodings.get("color") or {}).get("scale") or {}) if isinstance(encodings.get("color"), dict) else {}
    mappings = [m for m in color_scale.get("mappings") or [] if isinstance(m, dict)]
    layers = _combo_layers(spec)
    measure_slots = [s for s in _value_slots(spec) if not s.get("layers") and "primary" not in s]
    multi_fields = next((s["fields"] for s in measure_slots if s.get("fields")), None)
    named = {_norm(n) for n in series_colors if n != _ALL_POINTS}

    ordered = sorted(series_colors.items(), key=lambda pair: pair[0] != _ALL_POINTS)
    for name, hex_color in ordered:
        done = False
        if name == _ALL_POINTS:
            bar_layers = [layer for layer in layers if layer.get("visual") == "bar"] or layers[:1]
            if mappings:
                for m in mappings:
                    if _norm(m.get("value")) not in named:
                        m["color"] = hex_color
                done = True
            elif bar_layers:
                for layer in bar_layers:
                    layer.setdefault("mark", {})["colors"] = [hex_color]
                done = True
            elif not encodings.get("color") and not multi_fields:
                spec.setdefault("mark", {})["colors"] = [hex_color]
                done = True
        else:
            for layer in layers:
                value = (layer.get("encodings") or {}).get("value") or {}
                if _names_match(name, _slot_names(value)):
                    layer.setdefault("mark", {})["colors"] = [hex_color]
                    done = True
            if not done and multi_fields:
                for index, field in enumerate(multi_fields):
                    if isinstance(field, dict) and _names_match(name, _slot_names(field)):
                        colors = list((spec.get("mark") or {}).get("colors") or [])
                        while len(colors) <= index:
                            colors.append(hex_color)
                        colors[index] = hex_color
                        spec.setdefault("mark", {})["colors"] = colors
                        done = True
            if not done:
                for m in mappings:
                    if _norm(m.get("value")) == _norm(name):
                        m["color"] = hex_color
                        done = True
            if not done and not encodings.get("color") and not layers and not multi_fields and any(_names_match(name, _slot_names(s)) for s in measure_slots):
                spec.setdefault("mark", {})["colors"] = [hex_color]
                done = True
        (applied if done else unresolved).append(name)
    return applied, unresolved


def apply_fidelity_fixes(source_visual_spec: dict[str, Any], target_doc: dict[str, Any]) -> dict[str, Any]:
    doc = copy.deepcopy(target_doc)
    matching = match_visuals(source_visual_spec, doc)
    changes: list[str] = []
    not_applied: list[str] = []
    for sv, tw in matching["pairs"]:
        bp = sv.get("blueprint") or {}
        spec = ((tw.get("layout_item") or {}).get("widget") or {}).get("spec")
        if not bp or not isinstance(spec, dict):
            continue
        where = f"'{tw.get('title') or sv['title']}' on page '{sv['page']}'"
        before = json.dumps(spec, sort_keys=True)
        formats = _apply_formats(spec, bp, tw.get("lakeview_type") == "counter", set(tw.get("page_fields") or ()))
        after_formats = json.dumps(spec, sort_keys=True)
        if formats and after_formats != before:
            changes.append(f"{where}: {', '.join(formats)}")
        applied, unresolved = _apply_colors(spec, bp.get("series_colors") or {})
        if applied and json.dumps(spec, sort_keys=True) != after_formats:
            changes.append(f"{where}: colours for {', '.join(applied)}")
        if unresolved:
            not_applied.append(f"{where}: no series named {', '.join(unresolved)} on the dashboard widget")
    palette = [c.upper() for c in source_visual_spec.get("color_palette") or [] if isinstance(c, str)]
    theme = doc.setdefault("uiSettings", {}).setdefault("theme", {})
    current = [str(c).upper() for c in theme.get("visualizationColors") or []]
    if palette and len(set(palette[:8]) & set(current)) < 0.8 * min(len(palette), 8):
        theme["visualizationColors"] = list(dict.fromkeys(palette))[:10]
        changes.append("dashboard palette set to the Power BI theme colours")
    return {"doc": doc, "changes": changes, "not_applied": not_applied}

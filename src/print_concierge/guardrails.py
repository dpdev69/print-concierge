from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any


DEFAULT_HIGH_TEMP_MATERIALS: frozenset[str] = frozenset(
    {"ABS", "ASA", "NYLON", "PA", "PC", "POLYCARBONATE"}
)

_BOUNDARY_L = r"(?<![A-Za-z0-9])"
_BOUNDARY_R = r"(?![A-Za-z0-9])"

_MODEL_BUILD_VOLUMES: tuple[tuple[re.Pattern[str], list[int]], ...] = (
    (
        re.compile(rf"{_BOUNDARY_L}a1[\s_-]*mini{_BOUNDARY_R}", re.IGNORECASE),
        [180, 180, 180],
    ),
    (
        re.compile(rf"{_BOUNDARY_L}h2d{_BOUNDARY_R}", re.IGNORECASE),
        [350, 320, 325],
    ),
    (
        re.compile(
            rf"{_BOUNDARY_L}(?:a1|p1p|p1s|x1c|x1e|x1(?:[\s_-]*carbon)?){_BOUNDARY_R}",
            re.IGNORECASE,
        ),
        [256, 256, 256],
    ),
)

# Strictly unambiguous Bambu printer names for matching inside free-form filenames/profiles
# (avoids matching generic revision tags like "part_a1.gcode.3mf").
_STRICT_NAMED_PRINTER_VOLUMES: tuple[tuple[re.Pattern[str], str, list[int]], ...] = (
    (
        re.compile(rf"{_BOUNDARY_L}h2d{_BOUNDARY_R}", re.IGNORECASE),
        "H2D",
        [350, 320, 325],
    ),
    (
        re.compile(rf"{_BOUNDARY_L}x1e{_BOUNDARY_R}", re.IGNORECASE),
        "X1E",
        [256, 256, 256],
    ),
    (
        re.compile(rf"{_BOUNDARY_L}x1c{_BOUNDARY_R}", re.IGNORECASE),
        "X1C",
        [256, 256, 256],
    ),
    (
        re.compile(rf"{_BOUNDARY_L}x1[\s_-]*carbon{_BOUNDARY_R}", re.IGNORECASE),
        "X1C",
        [256, 256, 256],
    ),
    (
        re.compile(rf"{_BOUNDARY_L}p1s{_BOUNDARY_R}", re.IGNORECASE),
        "P1S",
        [256, 256, 256],
    ),
    (
        re.compile(rf"{_BOUNDARY_L}p1p{_BOUNDARY_R}", re.IGNORECASE),
        "P1P",
        [256, 256, 256],
    ),
    (
        re.compile(
            rf"{_BOUNDARY_L}bambu(?:[\s_-]*lab)?[\s_-]+a1(?![\s_-]*mini){_BOUNDARY_R}",
            re.IGNORECASE,
        ),
        "A1",
        [256, 256, 256],
    ),
)

_EXPLICIT_TARGET_PRINTER_VOLUMES: tuple[tuple[re.Pattern[str], str, list[int]], ...] = (
    (
        re.compile(rf"{_BOUNDARY_L}a1[\s_-]*mini{_BOUNDARY_R}", re.IGNORECASE),
        "A1 mini",
        [180, 180, 180],
    ),
    *_STRICT_NAMED_PRINTER_VOLUMES,
    (
        re.compile(rf"{_BOUNDARY_L}x1{_BOUNDARY_R}", re.IGNORECASE),
        "X1",
        [256, 256, 256],
    ),
    (
        re.compile(rf"{_BOUNDARY_L}a1{_BOUNDARY_R}", re.IGNORECASE),
        "A1",
        [256, 256, 256],
    ),
)

_OPEN_FRAME_MODEL_RE = re.compile(
    rf"{_BOUNDARY_L}(?:a1[\s_-]*mini|a1|p1p){_BOUNDARY_R}",
    re.IGNORECASE,
)
_ENCLOSED_MODEL_RE = re.compile(
    rf"{_BOUNDARY_L}(?:p1s|x1c|x1e|x1(?:[\s_-]*carbon)?|h2d){_BOUNDARY_R}",
    re.IGNORECASE,
)

# Explicit nozzle patterns ONLY — deliberately never matches layer heights like "0.20mm Standard".
_NOZZLE_BEFORE_WORD_RE = re.compile(
    rf"{_BOUNDARY_L}(0\.[2468])0?[\s_-]*(?:mm[\s_-]*)?nozzle{_BOUNDARY_R}",
    re.IGNORECASE,
)
_NOZZLE_AFTER_WORD_RE = re.compile(
    rf"{_BOUNDARY_L}nozzle[\s_-]*(0\.[2468])0?(?:[\s_-]*mm)?{_BOUNDARY_R}",
    re.IGNORECASE,
)

_EMPTY_MATERIAL_VALUES = frozenset({"", "NONE", "NULL", "EMPTY", "N/A", "-"})


def extract_printer_hardware(
    printer: Mapping[str, Any],
    status: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Extract normalized hardware state (AMS trays, materials, nozzle, volume, frame)
    from Bambuddy/Bambu printer and status payloads."""
    printer_map: Mapping[str, Any] = printer if isinstance(printer, Mapping) else {}
    status_map: Mapping[str, Any] = status if isinstance(status, Mapping) else {}
    printer_caps = (
        printer_map.get("capabilities")
        if isinstance(printer_map.get("capabilities"), Mapping)
        else {}
    )
    status_caps = (
        status_map.get("capabilities")
        if isinstance(status_map.get("capabilities"), Mapping)
        else {}
    )

    ams_trays: list[dict[str, Any]] = []
    seen_slots: set[str] = set()
    loaded_materials: list[str] = []
    seen_materials: set[str] = set()

    def _add_material(raw_material: Any) -> str | None:
        mat = _normalize_material(raw_material)
        if not mat:
            return None
        if mat not in seen_materials:
            seen_materials.add(mat)
            loaded_materials.append(mat)
        return mat

    def _add_tray(slot: str, raw_material: Any, raw_color: Any = None) -> None:
        mat = _normalize_material(raw_material)
        if not mat:
            return
        slot_str = str(slot).strip()
        if not slot_str or slot_str in seen_slots:
            return
        seen_slots.add(slot_str)
        color = _clean_optional_text(raw_color)
        ams_trays.append({"slot": slot_str, "material": mat, "color": color})
        _add_material(mat)

    def _ingest_tray_list(trays: Any, *, slot_prefix: str = "") -> None:
        if not isinstance(trays, (list, tuple)):
            return
        for idx, entry in enumerate(trays):
            if not isinstance(entry, Mapping):
                continue
            raw_mat = (
                entry.get("tray_type")
                or entry.get("material")
                or entry.get("filament_type")
                or entry.get("type")
            )
            raw_slot = (
                entry.get("slot")
                if entry.get("slot") is not None
                else entry.get("id")
                if entry.get("id") is not None
                else entry.get("tray_id")
            )
            if raw_slot is None or str(raw_slot).strip() == "":
                slot_str = f"{slot_prefix}{idx + 1}" if slot_prefix else str(idx + 1)
            else:
                slot_str = f"{slot_prefix}{raw_slot}" if slot_prefix else str(raw_slot)
            raw_color = entry.get("tray_color") or entry.get("color")
            _add_tray(slot_str, raw_mat, raw_color)

    def _ingest_material_list(items: Any) -> None:
        if not isinstance(items, (list, tuple)):
            return
        for entry in items:
            if isinstance(entry, Mapping):
                raw_mat = (
                    entry.get("material")
                    or entry.get("tray_type")
                    or entry.get("filament_type")
                    or entry.get("type")
                    or entry.get("name")
                )
                raw_slot = (
                    entry.get("slot")
                    if entry.get("slot") is not None
                    else entry.get("id")
                    if entry.get("id") is not None
                    else entry.get("tray_id")
                )
                if raw_slot is not None and str(raw_slot).strip() != "":
                    _add_tray(
                        str(raw_slot),
                        raw_mat,
                        entry.get("tray_color") or entry.get("color"),
                    )
                else:
                    _add_material(raw_mat)
            elif isinstance(entry, str):
                _add_material(entry)

    # 1. Live Bambu MQTT nested AMS structure: status["ams"]["ams"][i]["tray"][j]
    status_ams = status_map.get("ams")
    if isinstance(status_ams, Mapping):
        ams_units = status_ams.get("ams")
        if isinstance(ams_units, (list, tuple)):
            for unit_idx, unit in enumerate(ams_units):
                if not isinstance(unit, Mapping):
                    continue
                unit_id = (
                    str(unit.get("id"))
                    if unit.get("id") is not None and str(unit.get("id")).strip() != ""
                    else str(unit_idx)
                )
                unit_trays = unit.get("tray")
                if isinstance(unit_trays, (list, tuple)):
                    for tray_idx, tray in enumerate(unit_trays):
                        if not isinstance(tray, Mapping):
                            continue
                        tray_id = (
                            str(tray.get("id"))
                            if tray.get("id") is not None
                            and str(tray.get("id")).strip() != ""
                            else str(tray_idx)
                        )
                        _add_tray(
                            f"ams{unit_id}:{tray_id}",
                            tray.get("tray_type")
                            or tray.get("material")
                            or tray.get("filament_type"),
                            tray.get("tray_color") or tray.get("color"),
                        )
        # status["ams"]["trays"]
        _ingest_tray_list(status_ams.get("trays"))

    # 2. External spool: status["vt_tray"] (and fallback printer["vt_tray"])
    for container in (status_map, printer_map):
        vt_tray = container.get("vt_tray")
        if isinstance(vt_tray, Mapping):
            _add_tray(
                "external",
                vt_tray.get("tray_type")
                or vt_tray.get("material")
                or vt_tray.get("filament_type")
                or vt_tray.get("type"),
                vt_tray.get("tray_color") or vt_tray.get("color"),
            )

    # 3. Normalized tray lists (status takes precedence over static printer/capabilities)
    for source in (status_map, status_caps, printer_map, printer_caps):
        _ingest_tray_list(source.get("ams_trays"))

    # 4. Loaded filaments / loaded materials lists (strings or dicts)
    for source in (status_map, status_caps, printer_map, printer_caps):
        _ingest_material_list(source.get("loaded_filaments"))
        _ingest_material_list(source.get("loaded_materials"))

    # 5. Nozzle diameter
    nozzle_diameter_mm: float | None = None
    for source in (status_map, status_caps, printer_map, printer_caps):
        for key in ("nozzle_diameter_mm", "nozzle_diameter"):
            parsed = _parse_nozzle_mm(source.get(key))
            if parsed is not None:
                nozzle_diameter_mm = parsed
                break
        if nozzle_diameter_mm is not None:
            break

    # 6. Build volume (explicit first, then inferred from Bambu printer model)
    build_volume_mm: list[int] | None = None
    for source in (status_map, status_caps, printer_map, printer_caps):
        parsed_vol = _parse_dimensions_int(source.get("build_volume_mm"))
        if parsed_vol is not None:
            build_volume_mm = parsed_vol
            break
    if build_volume_mm is None:
        model_text = _printer_model_text(printer_map, status_map)
        build_volume_mm = _infer_build_volume(model_text)

    # 7. Open frame (explicit boolean first, then inferred from Bambu printer model)
    is_open_frame: bool | None = None
    for source in (status_map, status_caps, printer_map, printer_caps):
        val = source.get("is_open_frame")
        if isinstance(val, bool):
            is_open_frame = val
            break
    if is_open_frame is None:
        model_text = _printer_model_text(printer_map, status_map)
        is_open_frame = _infer_is_open_frame(model_text)

    return {
        "ams_trays": ams_trays,
        "loaded_materials": loaded_materials,
        "nozzle_diameter_mm": nozzle_diameter_mm,
        "build_volume_mm": build_volume_mm,
        "is_open_frame": is_open_frame,
    }


def evaluate_hardware_guardrails(
    plan: Mapping[str, Any],
    *,
    high_temp_materials: Iterable[str] = DEFAULT_HIGH_TEMP_MATERIALS,
) -> tuple[list[str], list[str], dict[str, Any]]:
    """Evaluate maker hardware guardrails against a print plan mapping.

    Returns ``(reasons, risk_flags, details)`` with a 1-to-1 correspondence
    between ``reasons`` and ``risk_flags``.
    """
    plan_map: Mapping[str, Any] = plan if isinstance(plan, Mapping) else {}
    printer = (
        plan_map.get("printer")
        if isinstance(plan_map.get("printer"), Mapping)
        else {}
    )
    status: Mapping[str, Any] | None = None
    if isinstance(plan_map.get("printer_status"), Mapping):
        status = plan_map.get("printer_status")
    elif isinstance(plan_map.get("status"), Mapping):
        status = plan_map.get("status")

    hardware = extract_printer_hardware(printer, status)
    loaded_materials: list[str] = list(hardware["loaded_materials"])
    ams_trays: list[dict[str, Any]] = list(hardware["ams_trays"])
    printer_nozzle: float | None = hardware["nozzle_diameter_mm"]
    printer_volume: list[int] | None = hardware["build_volume_mm"]
    is_open_frame: bool | None = hardware["is_open_frame"]

    requested_material = _extract_requested_material(plan_map)
    matched_ams_slots = [
        tray["slot"]
        for tray in ams_trays
        if requested_material and _material_matches(requested_material, tray["material"])
    ]

    reasons: list[str] = []
    risk_flags: list[str] = []
    details: dict[str, Any] = {
        "requested_material": requested_material or None,
        "loaded_materials": loaded_materials,
        "matched_ams_slots": matched_ams_slots,
        "printer_nozzle_diameter_mm": printer_nozzle,
        "requested_nozzle_diameter_mm": None,
        "printer_build_volume_mm": printer_volume,
        "model_dimensions_mm": None,
        "model_target_printer": None,
        "is_open_frame": is_open_frame,
    }

    # 1. filament_not_loaded
    if requested_material and loaded_materials:
        if not any(
            _material_matches(requested_material, loaded)
            for loaded in loaded_materials
        ):
            reasons.append(
                f"Requested filament {requested_material} is not loaded on the printer "
                f"(loaded: {', '.join(loaded_materials)})."
            )
            risk_flags.append("filament_not_loaded")

    # 2. nozzle_size_mismatch
    requested_nozzle = _extract_requested_nozzle(plan_map)
    details["requested_nozzle_diameter_mm"] = requested_nozzle
    if (
        printer_nozzle is not None
        and requested_nozzle is not None
        and abs(printer_nozzle - requested_nozzle) > 1e-6
    ):
        reasons.append(
            f"Model or profile specifies a {requested_nozzle:g}mm nozzle, "
            f"but the target printer has a {printer_nozzle:g}mm nozzle installed."
        )
        risk_flags.append("nozzle_size_mismatch")

    # 3. build_volume_mismatch
    model_dims = _extract_model_dimensions(plan_map)
    details["model_dimensions_mm"] = model_dims
    named_target, named_target_volume = _extract_named_target_printer(plan_map)
    details["model_target_printer"] = named_target

    if printer_volume is not None:
        volume_reasons: list[str] = []
        if model_dims is not None and _exceeds_build_volume(model_dims, printer_volume):
            volume_reasons.append(
                f"Model dimensions {model_dims[0]:g}x{model_dims[1]:g}x{model_dims[2]:g}mm "
                f"exceed printer build volume "
                f"{printer_volume[0]}x{printer_volume[1]}x{printer_volume[2]}mm."
            )
        if named_target is not None and named_target_volume is not None:
            if _exceeds_build_volume(named_target_volume, printer_volume):
                volume_reasons.append(
                    f"Model metadata targets larger printer {named_target!r} "
                    f"({named_target_volume[0]}x{named_target_volume[1]}x{named_target_volume[2]}mm), "
                    f"which exceeds target printer build volume "
                    f"{printer_volume[0]}x{printer_volume[1]}x{printer_volume[2]}mm."
                )
        if volume_reasons:
            reasons.append(" ".join(volume_reasons))
            risk_flags.append("build_volume_mismatch")

    # 4. open_frame_high_temp_warning
    high_temp_set = {
        str(item).strip().upper()
        for item in high_temp_materials
        if str(item).strip()
    }
    if (
        requested_material
        and is_open_frame is True
        and any(_material_matches(requested_material, ht) for ht in high_temp_set)
    ):
        printer_model = _printer_model_text(printer, status) or "open-frame printer"
        reasons.append(
            f"High-temperature material {requested_material} on open-frame printer "
            f"{printer_model!r} is not recommended without an enclosure."
        )
        risk_flags.append("open_frame_high_temp_warning")

    return reasons, risk_flags, details


def _normalize_material(value: Any) -> str:
    if value is None or isinstance(value, bool):
        return ""
    text = str(value).strip().upper()
    if text in _EMPTY_MATERIAL_VALUES:
        return ""
    return text


def _clean_optional_text(value: Any) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip()
    return text or None


def _material_matches(requested: str, candidate: str) -> bool:
    req = _normalize_material(requested)
    cand = _normalize_material(candidate)
    if not req or not cand:
        return False
    if req == cand:
        return True
    req_tokens = set(req.split())
    cand_tokens = set(cand.split())
    if req in cand_tokens or cand in req_tokens:
        return True
    return False


def _parse_nozzle_mm(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        num = float(value)
        return num if 0.0 < num <= 5.0 else None
    if isinstance(value, str):
        cleaned = value.strip().lower()
        if not cleaned:
            return None
        if cleaned.endswith("mm"):
            cleaned = cleaned[:-2].strip()
        try:
            num = float(cleaned)
        except ValueError:
            return None
        return num if 0.0 < num <= 5.0 else None
    return None


def _parse_dimensions_float(value: Any) -> list[float] | None:
    raw: list[Any] | None = None
    if isinstance(value, (list, tuple)) and len(value) == 3:
        raw = list(value)
    elif isinstance(value, Mapping):
        if all(k in value for k in ("x", "y", "z")):
            raw = [value["x"], value["y"], value["z"]]
        elif all(k in value for k in ("X", "Y", "Z")):
            raw = [value["X"], value["Y"], value["Z"]]
    if raw is None:
        return None
    parsed: list[float] = []
    for item in raw:
        if item is None or isinstance(item, bool):
            return None
        try:
            num = float(item)
        except (TypeError, ValueError):
            return None
        if num <= 0:
            return None
        parsed.append(num)
    return parsed


def _parse_dimensions_int(value: Any) -> list[int] | None:
    dims = _parse_dimensions_float(value)
    if dims is None:
        return None
    return [int(round(d)) for d in dims]


def _printer_model_text(
    printer: Mapping[str, Any],
    status: Mapping[str, Any] | None = None,
) -> str:
    status_map = status if isinstance(status, Mapping) else {}
    for container in (printer, status_map):
        for key in ("model", "printer_model"):
            val = container.get(key)
            if val is not None:
                text = str(val).strip()
                if text and text.lower() != "unknown":
                    return text
    for container in (printer, status_map):
        for key in ("display_name", "name"):
            val = container.get(key)
            if val is not None:
                text = str(val).strip()
                if text:
                    return text
    return ""


def _infer_build_volume(model_text: str) -> list[int] | None:
    if not model_text:
        return None
    for pattern, volume in _MODEL_BUILD_VOLUMES:
        if pattern.search(model_text):
            return list(volume)
    return None


def _infer_is_open_frame(model_text: str) -> bool | None:
    if not model_text:
        return None
    if _ENCLOSED_MODEL_RE.search(model_text):
        return False
    if _OPEN_FRAME_MODEL_RE.search(model_text):
        return True
    return None


def _extract_requested_material(plan: Mapping[str, Any]) -> str:
    slicer_settings = plan.get("slicer_settings")
    if isinstance(slicer_settings, Mapping):
        material = slicer_settings.get("material")
        if isinstance(material, Mapping):
            val = material.get("type") or material.get("name")
            if val:
                return _normalize_material(val)
        elif isinstance(material, str) and material.strip():
            return _normalize_material(material)

    material_profile = plan.get("material_profile")
    if isinstance(material_profile, str) and material_profile.strip():
        return _normalize_material(material_profile.split("/", 1)[0])

    top_material = plan.get("material")
    if isinstance(top_material, Mapping):
        val = top_material.get("type") or top_material.get("name")
        if val:
            return _normalize_material(val)
    elif isinstance(top_material, str) and top_material.strip():
        return _normalize_material(top_material)
    return ""


def _extract_requested_nozzle(plan: Mapping[str, Any]) -> float | None:
    slicer = (
        plan.get("slicer_settings")
        if isinstance(plan.get("slicer_settings"), Mapping)
        else {}
    )
    slicer_profile = (
        slicer.get("profile") if isinstance(slicer.get("profile"), Mapping) else {}
    )
    top_profile = (
        plan.get("profile") if isinstance(plan.get("profile"), Mapping) else {}
    )
    model = plan.get("model") if isinstance(plan.get("model"), Mapping) else {}
    model_meta = (
        model.get("metadata") if isinstance(model.get("metadata"), Mapping) else {}
    )

    # 1. Explicit nozzle_diameter_mm / nozzle_diameter keys
    for container in (slicer_profile, slicer, top_profile, model_meta, model, plan):
        for key in ("nozzle_diameter_mm", "nozzle_diameter"):
            parsed = _parse_nozzle_mm(container.get(key))
            if parsed is not None:
                return parsed

    # 2. Explicit nozzle regex on profile / model strings (never layer heights)
    text_candidates: list[str] = []
    if isinstance(slicer_profile.get("name"), str):
        text_candidates.append(slicer_profile["name"])
    if isinstance(plan.get("profile"), str):
        text_candidates.append(plan["profile"])
    if isinstance(plan.get("material_profile"), str):
        mp = plan["material_profile"]
        text_candidates.append(mp.split("/", 1)[1] if "/" in mp else mp)
    for key in ("profile", "file_name"):
        val = model_meta.get(key)
        if isinstance(val, str):
            text_candidates.append(val)
    for key in ("file_name", "title"):
        val = model.get(key)
        if isinstance(val, str):
            text_candidates.append(val)

    for text in text_candidates:
        for pattern in (_NOZZLE_BEFORE_WORD_RE, _NOZZLE_AFTER_WORD_RE):
            match = pattern.search(text)
            if match:
                return float(match.group(1))
    return None


def _extract_model_dimensions(plan: Mapping[str, Any]) -> list[float] | None:
    model = plan.get("model") if isinstance(plan.get("model"), Mapping) else {}
    model_meta = (
        model.get("metadata") if isinstance(model.get("metadata"), Mapping) else {}
    )
    slicer = (
        plan.get("slicer_settings")
        if isinstance(plan.get("slicer_settings"), Mapping)
        else {}
    )

    for container in (model_meta, model, slicer, plan):
        for key in ("dimensions_mm", "bounding_box_mm"):
            parsed = _parse_dimensions_float(container.get(key))
            if parsed is not None:
                return parsed
    return None


def _extract_named_target_printer(
    plan: Mapping[str, Any],
) -> tuple[str | None, list[int] | None]:
    model = plan.get("model") if isinstance(plan.get("model"), Mapping) else {}
    model_meta = (
        model.get("metadata") if isinstance(model.get("metadata"), Mapping) else {}
    )
    slicer = (
        plan.get("slicer_settings")
        if isinstance(plan.get("slicer_settings"), Mapping)
        else {}
    )
    slicer_profile = (
        slicer.get("profile") if isinstance(slicer.get("profile"), Mapping) else {}
    )

    # Explicit target_printer / printer_model fields
    for container in (model_meta, model, plan):
        for key in ("target_printer", "printer_model"):
            val = container.get(key)
            if isinstance(val, str) and val.strip():
                for pattern, label, volume in _EXPLICIT_TARGET_PRINTER_VOLUMES:
                    if pattern.search(val):
                        return label, list(volume)

    # Free-form file_name / profile fields (strict unambiguous Bambu printer names)
    free_texts: list[str] = []
    for container in (model_meta, model):
        for key in ("file_name", "profile"):
            val = container.get(key)
            if isinstance(val, str) and val.strip():
                free_texts.append(val)
    if isinstance(slicer_profile.get("name"), str):
        free_texts.append(slicer_profile["name"])
    if isinstance(plan.get("profile"), str):
        free_texts.append(plan["profile"])
    if isinstance(plan.get("material_profile"), str):
        mp = plan["material_profile"]
        free_texts.append(mp.split("/", 1)[1] if "/" in mp else mp)

    for text in free_texts:
        for pattern, label, volume in _STRICT_NAMED_PRINTER_VOLUMES:
            if pattern.search(text):
                return label, list(volume)

    return None, None


def _exceeds_build_volume(
    dims: list[float] | list[int],
    build_volume: list[int],
) -> bool:
    dx, dy, dz = float(dims[0]), float(dims[1]), float(dims[2])
    bx, by, bz = float(build_volume[0]), float(build_volume[1]), float(build_volume[2])
    return max(dx, dy) > max(bx, by) or min(dx, dy) > min(bx, by) or dz > bz

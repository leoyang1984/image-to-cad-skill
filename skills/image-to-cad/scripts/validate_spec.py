"""Pre-draw geometric constraint and parameter-level dimension evidence validator (SPEC §7)."""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
from typing import Any

from shapely.geometry import LineString, Polygon

EVIDENCE_LEVELS = {"known", "scaled", "inferred", "unreadable"}


def _is_finite_pt(pt: Any) -> bool:
    return (
        isinstance(pt, (list, tuple))
        and len(pt) == 2
        and all(type(v) in (int, float) and math.isfinite(float(v)) for v in pt)
    )


def _validate_parameter_evidence(
    obj: dict[str, Any],
    obj_id: str,
    diagnostics: list[dict[str, Any]],
) -> None:
    """Validate parameter-level evidence grading and forbid inferred->known auto-promotion."""
    param_ev = obj.get("parameter_evidence")
    if not isinstance(param_ev, dict):
        return
    for param_name, entry in param_ev.items():
        if not isinstance(entry, dict):
            diagnostics.append({
                "entity_id": obj_id,
                "issue_type": "invalid_evidence_entry",
                "severity": "error",
                "location": {"parameter": param_name},
                "suggested_action": "parameter_evidence entries must be objects with level and optional source.",
            })
            continue
        level = entry.get("level")
        if level not in EVIDENCE_LEVELS:
            diagnostics.append({
                "entity_id": obj_id,
                "issue_type": "invalid_evidence_level",
                "severity": "error",
                "location": {"parameter": param_name, "level": level},
                "suggested_action": f"Use one of {sorted(EVIDENCE_LEVELS)}.",
            })
            continue
        if entry.get("promoted_from") == "inferred" and level == "known":
            diagnostics.append({
                "entity_id": obj_id,
                "issue_type": "forbidden_evidence_promotion",
                "severity": "error",
                "location": {"parameter": param_name},
                "suggested_action": "Never automatically upgrade inferred dimensions to known without explicit user/source evidence.",
            })
        if level == "known" and not (entry.get("source") or entry.get("ref") or entry.get("source_refs")):
            diagnostics.append({
                "entity_id": obj_id,
                "issue_type": "known_evidence_missing_source",
                "severity": "warning",
                "location": {"parameter": param_name},
                "suggested_action": "Attach explicit dimension text or source reference for known parameters.",
            })


def validate_spec(
    spec: dict[str, Any],
    *,
    mode: str | None = None,
) -> dict[str, Any]:
    """Validate geometry legality, topology, duplicates, conflicts, and evidence before DXF creation."""
    diagnostics: list[dict[str, Any]] = []

    if not isinstance(spec, dict):
        return {
            "valid": False,
            "scale_calibrated": False,
            "diagnostics": [{
                "entity_id": "__root__",
                "issue_type": "invalid_root",
                "severity": "error",
                "location": None,
                "suggested_action": "Spec root must be a JSON object.",
            }],
        }

    # Determine scale calibration status
    cal = spec.get("calibration")
    scale_calibrated = bool(isinstance(cal, dict) and cal.get("scale_per_px") and float(cal["scale_per_px"]) > 0)
    declared_units = spec.get("units") or (spec.get("metadata", {}) or {}).get("units")
    if declared_units in {"mm", "cm", "m", "in", "ft"} and not scale_calibrated:
        diagnostics.append({
            "entity_id": "__calibration__",
            "issue_type": "uncalibrated_physical_units",
            "severity": "error",
            "location": None,
            "suggested_action": "Provide verified calibration or keep units uncalibrated.",
        })

    # 1. Building layout checks
    if "walls" in spec or mode == "building":
        seen_ids: set[str] = set()
        walls_by_id: dict[str, dict[str, Any]] = {}
        wall_keys: set[tuple[Any, ...]] = set()
        for idx, wall in enumerate(spec.get("walls", [])):
            wid = str(wall.get("id", f"wall-{idx}"))
            if wid in seen_ids:
                diagnostics.append({
                    "entity_id": wid,
                    "issue_type": "duplicate_entity_id",
                    "severity": "error",
                    "location": wall.get("axis"),
                    "suggested_action": "Assign unique wall IDs.",
                })
            seen_ids.add(wid)
            walls_by_id[wid] = wall
            _validate_parameter_evidence(wall, wid, diagnostics)
            axis = wall.get("axis", [])
            width = wall.get("width", 0)
            if len(axis) < 2 or not (_is_finite_pt(axis[0]) and _is_finite_pt(axis[-1])):
                diagnostics.append({
                    "entity_id": wid,
                    "issue_type": "invalid_wall_axis",
                    "severity": "error",
                    "location": axis,
                    "suggested_action": "Provide two finite [x, y] endpoints.",
                })
                continue
            seg_len = math.hypot(axis[-1][0] - axis[0][0], axis[-1][1] - axis[0][1])
            if seg_len <= 1e-4 or float(width) <= 0:
                diagnostics.append({
                    "entity_id": wid,
                    "issue_type": "zero_length_or_width_wall",
                    "severity": "error",
                    "location": axis,
                    "suggested_action": "Remove zero-length wall or fix positive width.",
                })
            key = tuple(sorted((tuple(round(float(v), 3) for v in axis[0]), tuple(round(float(v), 3) for v in axis[-1]))))
            if key in wall_keys:
                diagnostics.append({
                    "entity_id": wid,
                    "issue_type": "duplicate_wall_geometry",
                    "severity": "error",
                    "location": axis,
                    "suggested_action": "Deduplicate overlapping wall definitions.",
                })
            wall_keys.add(key)

        # Opening checks against host wall
        wall_ranges: dict[str, list[tuple[str, float, float]]] = {}
        for idx, op in enumerate(spec.get("openings", [])):
            oid = str(op.get("id", f"opening-{idx}"))
            _validate_parameter_evidence(op, oid, diagnostics)
            host_id = op.get("wall")
            if host_id not in walls_by_id:
                diagnostics.append({
                    "entity_id": oid,
                    "issue_type": "missing_host_wall",
                    "severity": "error",
                    "location": {"wall": host_id},
                    "suggested_action": "Reference an existing host wall ID.",
                })
                continue
            hw = walls_by_id[host_id]
            ax = hw.get("axis", [])
            if len(ax) >= 2 and _is_finite_pt(ax[0]) and _is_finite_pt(ax[-1]):
                wlen = math.hypot(ax[-1][0] - ax[0][0], ax[-1][1] - ax[0][1])
                off = float(op.get("offset", -1))
                span = float(op.get("length", 0))
                if off < 0 or span <= 0 or off + span > wlen + 1e-6:
                    diagnostics.append({
                        "entity_id": oid,
                        "issue_type": "opening_outside_host_wall",
                        "severity": "error",
                        "location": {"wall": host_id, "offset": off, "length": span, "wall_length": round(wlen, 3)},
                        "suggested_action": "Adjust opening offset/length to fit inside host wall bounds.",
                    })
                else:
                    for other_id, s0, e0 in wall_ranges.get(host_id, []):
                        if min(off + span, e0) - max(off, s0) > 1e-4:
                            diagnostics.append({
                                "entity_id": oid,
                                "issue_type": "overlapping_openings",
                                "severity": "error",
                                "location": {"wall": host_id, "conflicts_with": other_id},
                                "suggested_action": "Separate overlapping openings along host wall.",
                            })
                    wall_ranges.setdefault(host_id, []).append((oid, off, off + span))

    # 2. Section components checks
    if "components" in spec or mode == "section":
        comp_ids: set[str] = set()
        for idx, comp in enumerate(spec.get("components", [])):
            cid = str(comp.get("id", f"comp-{idx}"))
            if cid in comp_ids:
                diagnostics.append({
                    "entity_id": cid,
                    "issue_type": "duplicate_entity_id",
                    "severity": "error",
                    "location": None,
                    "suggested_action": "Ensure unique component IDs.",
                })
            comp_ids.add(cid)
            _validate_parameter_evidence(comp, cid, diagnostics)
            if "outline" in comp:
                pts = comp["outline"]
                if not isinstance(pts, list) or len(pts) < 3 or any(not _is_finite_pt(p) for p in pts):
                    diagnostics.append({
                        "entity_id": cid,
                        "issue_type": "invalid_outline",
                        "severity": "error",
                        "location": pts,
                        "suggested_action": "Provide >= 3 finite [x, y] outline vertices.",
                    })
                else:
                    poly = Polygon(pts)
                    if not poly.is_valid or poly.area <= 1e-6:
                        diagnostics.append({
                            "entity_id": cid,
                            "issue_type": "degenerate_or_self_intersecting_polygon",
                            "severity": "error",
                            "location": pts[0],
                            "suggested_action": "Fix self-intersecting or zero-area component outline.",
                        })

    # 3. Generic / unified entities[] checks (LINE/LWPOLYLINE/ARC/CIRCLE/ELLIPSE/SPLINE/INSERT/TEXT/DIMENSION)
    if "entities" in spec:
        ent_ids: set[str] = set()
        for idx, ent in enumerate(spec.get("entities", [])):
            eid = str(ent.get("id", f"ent-{idx}"))
            if eid in ent_ids:
                diagnostics.append({
                    "entity_id": eid,
                    "issue_type": "duplicate_entity_id",
                    "severity": "error",
                    "location": None,
                    "suggested_action": "Assign unique entity IDs.",
                })
            ent_ids.add(eid)
            _validate_parameter_evidence(ent, eid, diagnostics)
            etype = str(ent.get("type", "")).upper()
            if etype == "LINE":
                s, e = ent.get("start"), ent.get("end")
                if not (_is_finite_pt(s) and _is_finite_pt(e)) or math.hypot(e[0] - s[0], e[1] - s[1]) <= 1e-5:
                    diagnostics.append({
                        "entity_id": eid,
                        "issue_type": "zero_length_or_invalid_line",
                        "severity": "error",
                        "location": s,
                        "suggested_action": "Provide distinct finite start/end points.",
                    })
            elif etype in {"ARC", "CIRCLE"}:
                r = ent.get("radius", 0)
                c = ent.get("center")
                if not _is_finite_pt(c) or not isinstance(r, (int, float)) or not math.isfinite(r) or r <= 0:
                    diagnostics.append({
                        "entity_id": eid,
                        "issue_type": "invalid_arc_or_circle",
                        "severity": "error",
                        "location": c,
                        "suggested_action": "Ensure finite center and positive radius.",
                    })
                if etype == "ARC" and ent.get("start_angle") == ent.get("end_angle"):
                    diagnostics.append({
                        "entity_id": eid,
                        "issue_type": "zero_sweep_arc",
                        "severity": "error",
                        "location": c,
                        "suggested_action": "Ensure start_angle != end_angle for ARC.",
                    })
            elif etype == "SPLINE":
                pts = ent.get("control_points", ent.get("points", []))
                if not isinstance(pts, list) or len(pts) < 4 or any(not _is_finite_pt(p) for p in pts):
                    diagnostics.append({
                        "entity_id": eid,
                        "issue_type": "invalid_spline",
                        "severity": "error",
                        "location": None,
                        "suggested_action": "Cubic SPLINE requires at least 4 finite control points.",
                    })

    # 4. Numeric dimension constraints (sum / difference / equality)
    for idx, c in enumerate(spec.get("constraints", [])):
        cid = str(c.get("id", f"constraint-{idx}"))
        ctype = c.get("type")
        if ctype not in {"sum", "difference", "equality"}:
            continue
        try:
            terms = [float(v) for v in c["terms"]]
            expected = float(c["expected"])
            tol = float(c.get("tolerance", 1.0))
            if ctype == "sum":
                actual = sum(terms)
                ok = abs(actual - expected) <= tol
            elif ctype == "difference":
                actual = terms[0] - sum(terms[1:])
                ok = abs(actual - expected) <= tol
            else:
                ok = bool(terms) and all(abs(v - expected) <= tol for v in terms)
                actual = max(terms, key=lambda v: abs(v - expected)) if terms else 0.0
            if not ok:
                diagnostics.append({
                    "entity_id": cid,
                    "issue_type": "dimension_constraint_conflict",
                    "severity": "error",
                    "location": {"actual": actual, "expected": expected, "tolerance": tol},
                    "suggested_action": "Resolve conflicting dimensions before generating DXF.",
                })
        except Exception as exc:
            diagnostics.append({
                "entity_id": cid,
                "issue_type": "malformed_constraint",
                "severity": "error",
                "location": {"error": str(exc)},
                "suggested_action": "Fix numeric constraint definition.",
            })

    has_errors = any(d["severity"] == "error" for d in diagnostics)
    return {
        "valid": not has_errors,
        "scale_calibrated": scale_calibrated,
        "error_count": sum(1 for d in diagnostics if d["severity"] == "error"),
        "warning_count": sum(1 for d in diagnostics if d["severity"] == "warning"),
        "diagnostics": diagnostics,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate image-to-CAD layout/spec before DXF generation.")
    parser.add_argument("--spec", type=Path, required=True)
    parser.add_argument("--mode", choices=("building", "section", "landscape", "pen"))
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()

    spec = json.loads(args.spec.read_text(encoding="utf-8"))
    report = validate_spec(spec, mode=args.mode)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"valid": report["valid"], "errors": report["error_count"], "warnings": report["warning_count"]}, ensure_ascii=False))
    return 0 if report["valid"] else 3


if __name__ == "__main__":
    raise SystemExit(main())

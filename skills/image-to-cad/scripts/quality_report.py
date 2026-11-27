"""Generate and validate unified quality-report.json (V1.0) from DXF readback, fidelity metrics, and semantic audits."""
from __future__ import annotations

import argparse
import json
import math
from collections import Counter
from itertools import pairwise
from pathlib import Path
from typing import Any

import ezdxf
from jsonschema import validate as jsonschema_validate

from cad_cleanliness import PROTECTED_SHORT_LAYERS
from dxf_readback import readback_dxf_entities
from fidelity_eval import evaluate_dxf_fidelity

SCHEMA_PATH = Path(__file__).resolve().parents[3] / "schemas" / "quality_report.schema.json"
STATUS_ORDER = ["PASS", "PASS_WITH_WARNINGS", "REVIEW_REQUIRED", "BLOCKED", "FAILED"]


def _canonical_seg(a: tuple[float, float], b: tuple[float, float], ndigits: int = 3) -> tuple[tuple[float, float], tuple[float, float]]:
    pa = (round(a[0], ndigits), round(a[1], ndigits))
    pb = (round(b[0], ndigits), round(b[1], ndigits))
    return (pa, pb) if pa <= pb else (pb, pa)


def _compute_geometry_and_stats(dxf_path: Path, *, short_tol: float = 0.5) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
    doc, entities = readback_dxf_entities(dxf_path)
    audit = doc.audit()
    msp = doc.modelspace()

    type_counts: Counter[str] = Counter()
    layer_counts: Counter[str] = Counter()
    dimensions: list[dict[str, Any]] = []
    for ent in msp:
        kind = ent.dxftype()
        layer = str(ent.dxf.get("layer", "0"))
        type_counts[kind] += 1
        layer_counts[layer] += 1
        if kind in {"DIMENSION", "ARC_DIMENSION", "LARGE_RADIAL_DIMENSION"}:
            dimensions.append({"handle": str(ent.dxf.get("handle", "")), "layer": layer})

    seg_seen: Counter[tuple[str, tuple[tuple[float, float], tuple[float, float]]]] = Counter()
    zero_length_ids: list[str] = []
    short_segment_ids: list[str] = []
    invalid_entities: list[str] = []
    total_segments = 0

    for item in entities:
        eid = item.entity_id or item.handle
        is_protected_short = (item.layer.upper() in PROTECTED_SHORT_LAYERS) or (
            item.dxftype in {"ARC", "CIRCLE", "ELLIPSE", "SPLINE"}
        )
        for poly in item.polylines:
            if any(not (math.isfinite(p[0]) and math.isfinite(p[1])) for p in poly):
                invalid_entities.append(eid)
                continue
            seq = [*poly, poly[0]] if item.closed else poly
            if len(seq) < 2:
                zero_length_ids.append(eid)
                continue
            poly_len = 0.0
            for a, b in pairwise(seq):
                d = math.hypot(b[0] - a[0], b[1] - a[1])
                poly_len += d
                total_segments += 1
                if d <= 1e-4:
                    zero_length_ids.append(eid)
                else:
                    if d < short_tol and not is_protected_short:
                        short_segment_ids.append(eid)
                    seg_seen[(item.layer, _canonical_seg(a, b))] += 1
            if poly_len <= 1e-4:
                zero_length_ids.append(eid)

    dup_count = sum(c - 1 for c in seg_seen.values() if c > 1)
    geometry_metrics = {
        "dxf_audit_errors": len(audit.errors),
        "dxf_audit_fixes": len(audit.fixes),
        "invalid_entity_count": len(set(invalid_entities)),
        "zero_length_count": len(set(zero_length_ids)),
        "duplicate_segment_count": dup_count,
        "short_segment_count": len(set(short_segment_ids)),
        "short_threshold": short_tol,
        "total_segments": total_segments,
    }
    entity_statistics = {
        "total_entities": sum(type_counts.values()),
        "readback_geometric_entities": len(entities),
        "entity_types": dict(sorted(type_counts.items())),
        "layers": dict(sorted(layer_counts.items())),
        "dimension_count": len(dimensions),
    }
    raw_findings = {
        "zero_length_ids": sorted(set(zero_length_ids)),
        "short_segment_ids": sorted(set(short_segment_ids)),
        "invalid_entities": sorted(set(invalid_entities)),
        "dimensions": dimensions,
        "dxf_units_code": int(doc.units),
        "insunits_header": int(doc.header.get("$INSUNITS", 0)),
    }
    return geometry_metrics, entity_statistics, [raw_findings]


def build_quality_report(
    *,
    dxf_path: Path,
    drawing_type: str,
    conversion_route: str,
    source_image_path: Path | None = None,
    comparison_dir: Path | None = None,
    route_report: dict[str, Any] | None = None,
    layout_data: dict[str, Any] | None = None,
    preflight_report: dict[str, Any] | None = None,
    repair_history: list[dict[str, Any]] | None = None,
    registration_mode: str = "auto",
    anchors: dict[str, Any] | None = None,
    allow_perspective: bool = False,
    tolerance_px: float | None = None,
    output_path: Path | None = None,
) -> dict[str, Any]:
    """Assemble and schema-validate quality-report.json V1.0."""
    route_report = route_report or {}
    layout_data = layout_data or {}
    issues: list[dict[str, Any]] = []
    unresolved_items: list[dict[str, Any]] = []
    artifacts: dict[str, Any] = {"dxf": str(dxf_path)}

    def add_issue(
        issue_type: str,
        severity: str,
        *,
        affected_entity_ids: list[str] | None = None,
        affected_region: list[float] | None = None,
        evidence: dict[str, Any] | None = None,
        suggested_action: str = "",
        repairable: bool = False,
        requires_human_review: bool = False,
    ) -> None:
        issues.append({
            "issue_id": f"ISS-{len(issues) + 1:03d}",
            "issue_type": issue_type,
            "severity": severity,
            "affected_entity_ids": affected_entity_ids or [],
            "affected_region": affected_region,
            "evidence": evidence or {},
            "suggested_action": suggested_action,
            "repairable": repairable,
            "requires_human_review": requires_human_review,
        })

    # 1. Scale evidence
    calibration = layout_data.get("calibration") or route_report.get("calibration")
    calibrated = bool(calibration and calibration.get("scale_per_px"))
    eff_short_tol = round(0.5 * float(calibration["scale_per_px"]), 6) if calibrated else 0.5
    geometry_metrics, entity_statistics, findings_list = _compute_geometry_and_stats(dxf_path, short_tol=eff_short_tol)
    raw_findings = findings_list[0]
    dxf_units_code = raw_findings["dxf_units_code"]

    scale_evidence = {
        "calibrated": calibrated,
        "units": str(calibration["units"]) if calibrated else "uncalibrated_pixels",
        "dxf_units_code": dxf_units_code,
        "scale_per_px": float(calibration["scale_per_px"]) if calibrated else None,
        "evidence_level": "scaled" if calibrated else "unreadable",
        "basis": calibration.get("basis") if calibrated else None,
    }

    if not calibrated and (dxf_units_code != 0 or entity_statistics["dimension_count"] > 0):
        add_issue(
            "uncalibrated_scale_violation",
            "critical",
            affected_entity_ids=[d["handle"] for d in raw_findings["dimensions"]],
            evidence={"dxf_units_code": dxf_units_code, "dimension_count": entity_statistics["dimension_count"]},
            suggested_action="Clear $INSUNITS to 0 or provide verified calibration before emitting real-world units/dimensions.",
            repairable=False,
            requires_human_review=True,
        )

    # 2. Geometry & cleanliness checks
    if entity_statistics["total_entities"] == 0:
        add_issue(
            "empty_dxf",
            "critical",
            evidence={"total_entities": 0},
            suggested_action="Inspect layout extraction and regenerate non-empty CAD entities.",
            repairable=False,
            requires_human_review=True,
        )
    if geometry_metrics["dxf_audit_errors"] > 0 or geometry_metrics["invalid_entity_count"] > 0:
        add_issue(
            "dxf_integrity_error",
            "critical",
            affected_entity_ids=raw_findings["invalid_entities"],
            evidence={
                "dxf_audit_errors": geometry_metrics["dxf_audit_errors"],
                "invalid_entity_count": geometry_metrics["invalid_entity_count"],
            },
            suggested_action="Repair invalid entity coordinates or DXF table references.",
            repairable=False,
            requires_human_review=True,
        )
    if geometry_metrics["zero_length_count"] > 0:
        add_issue(
            "zero_length_entities",
            "error",
            affected_entity_ids=raw_findings["zero_length_ids"],
            evidence={"count": geometry_metrics["zero_length_count"]},
            suggested_action="Remove degenerate zero-length segments.",
            repairable=True,
            requires_human_review=False,
        )
    if geometry_metrics["duplicate_segment_count"] > 0:
        add_issue(
            "duplicate_segments",
            "warning",
            evidence={"count": geometry_metrics["duplicate_segment_count"]},
            suggested_action="Deduplicate identical segments on the same layer.",
            repairable=True,
            requires_human_review=False,
        )
    if geometry_metrics["short_segment_count"] > 0:
        add_issue(
            "short_segments_detected",
            "warning",
            affected_entity_ids=raw_findings["short_segment_ids"][:20],
            evidence={"count": geometry_metrics["short_segment_count"], "threshold": geometry_metrics["short_threshold"]},
            suggested_action="Verify whether short segments belong to valid door/window/stair details before cleaning.",
            repairable=False,
            requires_human_review=True,
        )

    # 3. Visual fidelity & registration (P0 core)
    registration: dict[str, Any] = {"method": "not_run", "applied": False, "scale_locked": calibrated}
    visual_metrics: dict[str, Any] = {"evaluated": False}
    if source_image_path is not None and source_image_path.is_file():
        comp_out = comparison_dir or (dxf_path.parent / "comparison")
        fidelity = evaluate_dxf_fidelity(
            source_image_path,
            dxf_path,
            comp_out,
            calibration=calibration,
            registration_mode=registration_mode,
            anchors=anchors,
            allow_perspective=allow_perspective,
            tolerance_px=tolerance_px,
        )
        registration = fidelity["registration"]
        visual_metrics = {
            "evaluated": True,
            "target_extraction": fidelity["target_extraction"],
            "raw_metrics": fidelity["raw_metrics"],
            "registered_metrics": fidelity["registered_metrics"],
            "local_error_regions": fidelity["local_error_regions"],
        }
        artifacts["comparison"] = fidelity["artifacts"]

        if fidelity["target_extraction"]["retention_warning"]:
            add_issue(
                "target_linework_retention_low",
                "warning",
                evidence={"retention_ratio": fidelity["target_extraction"]["target_retention_ratio"]},
                suggested_action="Check preprocessing thresholds; target linework may have dropped faint source edges.",
                repairable=False,
                requires_human_review=True,
            )

        reg_m = fidelity["registered_metrics"]
        f1 = reg_m.get("edge_f1", 0.0)
        recall = reg_m.get("edge_recall", 0.0)
        precision = reg_m.get("edge_precision", 0.0)
        p95 = reg_m.get("p95_edge_distance_px")
        top_region = fidelity["local_error_regions"][0]["bbox_px"] if fidelity["local_error_regions"] else None

        if f1 < 0.25 and reg_m.get("target_edge_pixels", 0) > 0:
            add_issue(
                "severe_visual_mismatch",
                "error",
                affected_region=top_region,
                evidence={"edge_f1": f1, "edge_recall": recall, "edge_precision": precision, "p95_px": p95},
                suggested_action="Review registration, omitted features, or missing primary geometry.",
                repairable=False,
                requires_human_review=True,
            )
        else:
            if recall < 0.65 and reg_m.get("target_edge_pixels", 0) > 0:
                declared_omissions = layout_data.get("omitted") or route_report.get("out_of_scope") or []
                evidence: dict[str, Any] = {
                    "edge_recall": recall,
                    "top_region": fidelity["local_error_regions"][0] if fidelity["local_error_regions"] else None,
                }
                if declared_omissions:
                    evidence["declared_omissions"] = list(declared_omissions)
                # When non-CAD clutter (labels/hatching/dimensions) was explicitly omitted and precision is solid,
                # record the warning cleanly without falsely blocking as REVIEW_REQUIRED.
                needs_review = not (bool(declared_omissions) and precision >= 0.70 and recall >= 0.55)
                add_issue(
                    "missing_source_edges",
                    "warning",
                    affected_region=top_region,
                    evidence=evidence,
                    suggested_action="Inspect red missing-edge regions in comparison-diff.png for omitted geometry.",
                    repairable=True,
                    requires_human_review=needs_review,
                )
            if precision < 0.65 and reg_m.get("cad_edge_pixels", 0) > 0:
                add_issue(
                    "extra_cad_edges",
                    "warning",
                    affected_region=top_region,
                    evidence={"edge_precision": precision, "top_region": fidelity["local_error_regions"][0] if fidelity["local_error_regions"] else None},
                    suggested_action="Inspect blue extra-edge regions in comparison-diff.png for clutter or misclassified fills.",
                    repairable=True,
                    requires_human_review=True,
                )

    # 4. Semantic metrics & confirmations
    needs_conf = route_report.get("needs_confirmation", [])
    rel = route_report.get("relationship", {})
    arch_audit = route_report.get("architectural_audit", {})
    cleanliness = route_report.get("cleanliness", {})
    semantic_metrics = {
        "relationship_status": rel.get("status", "not_assessed"),
        "architectural_audit_status": arch_audit.get("status", "not_assessed"),
        "needs_confirmation_count": len(needs_conf),
        "dangling_seen_count": len(arch_audit.get("dangling_seen_endpoints", [])),
        "floating_solid_count": len(arch_audit.get("floating_solids", [])),
        "unclassified_linework": bool(cleanliness.get("unclassified_linework", False)),
    }

    if rel.get("status") == "fail":
        add_issue(
            "semantic_relationship_failure",
            "error",
            evidence={"relationship": rel},
            suggested_action="Fix disconnected structural joints or invalid opening placements.",
            repairable=False,
            requires_human_review=True,
        )
    if semantic_metrics["dangling_seen_count"] > 0:
        for item in arch_audit.get("dangling_seen_endpoints", []):
            add_issue(
                "dangling_seen_endpoint",
                "warning",
                affected_entity_ids=[str(item.get("component", ""))],
                evidence=item,
                suggested_action="Extend or terminate S-SEEN line onto a supporting structural edge.",
                repairable=True,
                requires_human_review=True,
            )
    if semantic_metrics["floating_solid_count"] > 0:
        add_issue(
            "floating_structural_solid",
            "error",
            affected_entity_ids=[str(x.get("component", "")) for x in arch_audit.get("floating_solids", [])],
            evidence={"floating_solids": arch_audit.get("floating_solids", [])},
            suggested_action="Verify slab/beam support connections.",
            repairable=False,
            requires_human_review=True,
        )
    if needs_conf:
        first_region: list[float] | None = None
        for item in needs_conf:
            unresolved_items.append({"kind": "needs_confirmation", "item": item})
            if first_region is None and isinstance(item, dict):
                panel = item.get("panel")
                if isinstance(panel, list) and len(panel) >= 2 and all(isinstance(p, list) and len(p) == 2 for p in panel):
                    xs = [float(p[0]) for p in panel]
                    ys = [float(p[1]) for p in panel]
                    first_region = [min(xs) - 20.0, min(ys) - 20.0, max(xs) + 20.0, max(ys) + 20.0]
        add_issue(
            "openings_require_confirmation",
            "warning",
            affected_entity_ids=[str(o.get("id", "")) for o in needs_conf if isinstance(o, dict)],
            affected_region=first_region,
            evidence={"count": len(needs_conf)},
            suggested_action="Confirm ambiguous openings with user before final engineering delivery.",
            repairable=False,
            requires_human_review=True,
        )
    if semantic_metrics["unclassified_linework"]:
        unresolved_items.append({"kind": "unclassified_linework", "layer": "S-LINEWORK"})
        add_issue(
            "unclassified_linework",
            "warning",
            evidence={"layer": "S-LINEWORK"},
            suggested_action="Classify extracted S-LINEWORK paths into architectural component layers.",
            repairable=False,
            requires_human_review=True,
        )

    # 5. Preflight blockers
    if preflight_report and preflight_report.get("blocking_issues"):
        for blk in preflight_report["blocking_issues"]:
            unresolved_items.append({"kind": "preflight_blocker", "detail": blk})
            add_issue(
                "preflight_blocker",
                "critical",
                evidence={"blocker": blk},
                suggested_action="Resolve preflight blocking issue before trusting output.",
                repairable=False,
                requires_human_review=True,
            )

    # 6. Aggregate 5-level acceptance disposition (SPEC §13)
    severities = {i["severity"] for i in issues}
    issue_types = {i["issue_type"] for i in issues}
    has_human_review = any(i["requires_human_review"] for i in issues)

    if "preflight_blocker" in issue_types:
        status = "BLOCKED"
    elif "critical" in severities or "empty_dxf" in issue_types or "dxf_integrity_error" in issue_types:
        status = "FAILED"
    elif "error" in severities or "semantic_relationship_failure" in issue_types:
        status = "FAILED"
    elif has_human_review or unresolved_items:
        status = "REVIEW_REQUIRED"
    elif "warning" in severities:
        status = "PASS_WITH_WARNINGS"
    else:
        status = "PASS"

    report = {
        "schema_version": "1.0",
        "drawing_type": drawing_type,
        "conversion_route": conversion_route,
        "status": status,
        "scale_evidence": scale_evidence,
        "registration": registration,
        "visual_metrics": visual_metrics,
        "geometry_metrics": geometry_metrics,
        "semantic_metrics": semantic_metrics,
        "entity_statistics": entity_statistics,
        "issues": issues,
        "repair_history": repair_history or [],
        "unresolved_items": unresolved_items,
        "artifacts": artifacts,
    }

    if SCHEMA_PATH.is_file():
        schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
        jsonschema_validate(instance=report, schema=schema)

    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Evaluate a DXF and generate quality-report.json V1.0.")
    parser.add_argument("--dxf", type=Path, required=True)
    parser.add_argument("--source", type=Path)
    parser.add_argument("--drawing-type", default="unknown")
    parser.add_argument("--route", default="standalone")
    parser.add_argument("--layout", type=Path)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--comparison-dir", type=Path)
    parser.add_argument("--registration", choices=("auto", "identity", "similarity", "homography"), default="auto")
    args = parser.parse_args()

    layout_data = json.loads(args.layout.read_text(encoding="utf-8")) if args.layout else {}
    route_report = json.loads(args.report.read_text(encoding="utf-8")) if args.report else {}
    res = build_quality_report(
        dxf_path=args.dxf.resolve(),
        drawing_type=args.drawing_type,
        conversion_route=args.route,
        source_image_path=args.source.resolve() if args.source else None,
        comparison_dir=args.comparison_dir.resolve() if args.comparison_dir else None,
        route_report=route_report,
        layout_data=layout_data,
        registration_mode=args.registration,
        output_path=args.output.resolve(),
    )
    print(json.dumps({"status": res["status"], "issues": len(res["issues"]), "output": str(args.output)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Bounded local-first iterative DXF repair loop with historical best tracking & forced rollback (SPEC §12)."""
from __future__ import annotations

import copy
import math
import shutil
from pathlib import Path
from typing import Any

import ezdxf

from cad_cleanliness import safe_clean_dxf
from curve_quality import optimize_curve_points
from quality_report import build_quality_report


def _score_report(rep: dict[str, Any]) -> tuple[Any, ...]:
    """Deterministic lexicographical ranking key (higher is better)."""
    gm = rep.get("geometry_metrics", {})
    sm = rep.get("semantic_metrics", {})
    vm = rep.get("visual_metrics", {}).get("registered_metrics", {}) if rep.get("visual_metrics", {}).get("evaluated") else {}

    integrity_ok = int(
        gm.get("dxf_audit_errors", 0) == 0
        and gm.get("invalid_entity_count", 0) == 0
        and rep.get("entity_statistics", {}).get("total_entities", 0) > 0
        and not any(i["issue_type"] == "uncalibrated_scale_violation" for i in rep.get("issues", []))
    )
    semantic_ok = int(
        sm.get("relationship_status") != "fail"
        and sm.get("floating_solid_count", 0) == 0
    )
    clean_score = -(gm.get("zero_length_count", 0) + gm.get("duplicate_segment_count", 0))
    f1 = float(vm.get("edge_f1", 1.0)) if vm else 1.0
    p95 = float(vm.get("p95_edge_distance_px") or 0.0)
    return (integrity_ok, semantic_ok, clean_score, round(f1, 4), -round(p95, 3))


def _compact_metrics(rep: dict[str, Any]) -> dict[str, Any]:
    gm = rep.get("geometry_metrics", {})
    vm = rep.get("visual_metrics", {}).get("registered_metrics", {}) if rep.get("visual_metrics", {}).get("evaluated") else {}
    return {
        "status": rep.get("status"),
        "total_entities": rep.get("entity_statistics", {}).get("total_entities", 0),
        "zero_length_count": gm.get("zero_length_count", 0),
        "duplicate_segment_count": gm.get("duplicate_segment_count", 0),
        "edge_f1": vm.get("edge_f1"),
        "chamfer_bidirectional_px": vm.get("chamfer_bidirectional_px"),
        "p95_edge_distance_px": vm.get("p95_edge_distance_px"),
        "issue_count": len(rep.get("issues", [])),
    }


def _apply_local_repairs(
    src_dxf: Path,
    dst_dxf: Path,
    issues: list[dict[str, Any]],
    *,
    micro_gap_tol: float = 2.5,
) -> list[str]:
    """Apply deterministic local repairs targeting specific issue types."""
    actions: list[str] = []
    shutil.copy2(src_dxf, dst_dxf)
    issue_types = {i["issue_type"] for i in issues if i.get("repairable")}

    if issue_types & {"zero_length_entities", "duplicate_segments"}:
        clean_res = safe_clean_dxf(dst_dxf, dst_dxf)
        if clean_res["removed_zero_length"]:
            actions.append(f"removed_zero_length:{clean_res['removed_zero_length']}")
        if clean_res["removed_duplicates"]:
            actions.append(f"removed_duplicates:{clean_res['removed_duplicates']}")

    # Local micro-gap closure & redundant vertex optimization on polylines
    doc = ezdxf.readfile(dst_dxf)
    msp = doc.modelspace()
    closed_cnt = 0
    opt_cnt = 0
    target_ids = {eid for i in issues for eid in i.get("affected_entity_ids", []) if eid}

    for ent in msp:
        if ent.dxftype() != "LWPOLYLINE":
            continue
        if ent.has_arc:
            continue
        pts = [(float(x), float(y)) for x, y in ent.get_points("xy")]
        if len(pts) < 3:
            continue
        layer_u = str(ent.dxf.get("layer", "0")).upper()
        handle = str(ent.dxf.get("handle", ""))
        # 1. Close micro-gapped wall/zone boundaries when gap <= micro_gap_tol
        if not ent.closed and (layer_u in {"A-WALL", "S-WALL", "S-CUT-OUTLINE", "L-ZONE"} or handle in target_ids):
            gap = math.hypot(pts[-1][0] - pts[0][0], pts[-1][1] - pts[0][1])
            if 1e-4 < gap <= micro_gap_tol:
                ent.closed = True
                closed_cnt += 1
        # 2. Simplify over-dense polyline vertices locally when safe
        if len(pts) >= 12 and ("missing_source_edges" in issue_types or "extra_cad_edges" in issue_types or handle in target_ids):
            opt = optimize_curve_points(pts, closed=bool(ent.closed), tolerance_px=0.5, corner_angle_deg=30.0)
            if opt["accepted"] and opt["after_count"] < opt["before_count"] and opt["after_count"] >= 3:
                ent.set_points(opt["points"])
                opt_cnt += 1

    if closed_cnt:
        actions.append(f"closed_micro_gaps:{closed_cnt}")
    if opt_cnt:
        actions.append(f"optimized_dense_polylines:{opt_cnt}")
    if closed_cnt or opt_cnt:
        doc.saveas(dst_dxf)

    return actions


def run_repair_loop(
    *,
    dxf_path: Path,
    work_dir: Path,
    drawing_type: str,
    conversion_route: str,
    source_image_path: Path | None = None,
    route_report: dict[str, Any] | None = None,
    layout_data: dict[str, Any] | None = None,
    preflight_report: dict[str, Any] | None = None,
    max_repairs: int = 3,
    registration_mode: str = "auto",
) -> dict[str, Any]:
    """Run bounded local repair loop, keeping historical best version and rolling back regressions."""
    work_dir.mkdir(parents=True, exist_ok=True)
    best_dxf = work_dir / "best.dxf"
    shutil.copy2(dxf_path, best_dxf)

    best_report = build_quality_report(
        dxf_path=best_dxf,
        drawing_type=drawing_type,
        conversion_route=conversion_route,
        source_image_path=source_image_path,
        comparison_dir=work_dir / "best_comparison",
        route_report=route_report,
        layout_data=layout_data,
        preflight_report=preflight_report,
        registration_mode=registration_mode,
    )
    best_score = _score_report(best_report)
    repair_history: list[dict[str, Any]] = []

    for round_idx in range(1, max(0, max_repairs) + 1):
        repairable_issues = [i for i in best_report.get("issues", []) if i.get("repairable")]
        if not repairable_issues:
            break

        cand_dxf = work_dir / f"round_{round_idx}.dxf"
        actions = _apply_local_repairs(best_dxf, cand_dxf, repairable_issues)
        if not actions:
            break

        before_metrics = _compact_metrics(best_report)
        before_ids = {i["issue_type"] for i in best_report.get("issues", [])}

        cand_report = build_quality_report(
            dxf_path=cand_dxf,
            drawing_type=drawing_type,
            conversion_route=conversion_route,
            source_image_path=source_image_path,
            comparison_dir=work_dir / f"round_{round_idx}_comparison",
            route_report=route_report,
            layout_data=layout_data,
            preflight_report=preflight_report,
            registration_mode=registration_mode,
        )
        after_metrics = _compact_metrics(cand_report)
        after_ids = {i["issue_type"] for i in cand_report.get("issues", [])}
        cand_score = _score_report(cand_report)

        # Explicit regression checks (SPEC §12.4)
        rollback_reason: str | None = None
        if cand_score < best_score:
            rollback_reason = "overall_quality_score_degraded"
        if before_metrics.get("edge_f1") is not None and after_metrics.get("edge_f1") is not None:
            if after_metrics["edge_f1"] < before_metrics["edge_f1"] - 0.015:
                rollback_reason = "edge_f1_degraded"
        if before_metrics.get("p95_edge_distance_px") is not None and after_metrics.get("p95_edge_distance_px") is not None:
            if after_metrics["p95_edge_distance_px"] > before_metrics["p95_edge_distance_px"] + 1.0:
                rollback_reason = "p95_distance_degraded"
        if best_report["scale_evidence"]["calibrated"] and not cand_report["scale_evidence"]["calibrated"]:
            rollback_reason = "calibration_lost"
        if cand_report["entity_statistics"]["dimension_count"] < best_report["entity_statistics"]["dimension_count"]:
            rollback_reason = "confirmed_dimensions_lost"

        accepted = rollback_reason is None
        repair_history.append({
            "round": round_idx,
            "actions": actions,
            "before_metrics": before_metrics,
            "after_metrics": after_metrics,
            "resolved_issue_types": sorted(before_ids - after_ids),
            "new_issue_types": sorted(after_ids - before_ids),
            "accepted": accepted,
            "rollback_reason": rollback_reason,
        })

        if accepted:
            shutil.copy2(cand_dxf, best_dxf)
            best_report = cand_report
            best_score = cand_score
        else:
            # Keep best_dxf intact (rollback!) and stop further degradation
            break

    # Persist final best DXF back to target path and write updated quality-report.json with full repair_history
    shutil.copy2(best_dxf, dxf_path)
    final_report = copy.deepcopy(best_report)
    final_report["repair_history"] = repair_history
    final_report["artifacts"]["dxf"] = str(dxf_path)
    return {
        "best_dxf": str(dxf_path),
        "quality_report": final_report,
        "repair_history": repair_history,
    }

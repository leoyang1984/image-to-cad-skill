"""Unit tests for P1 modules: preflight, validate_spec, curve_quality, path_geometry, cad_cleanliness, semantic_audit."""
from __future__ import annotations

import json
import math
import subprocess
import sys
from pathlib import Path

import ezdxf
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills" / "image-to-cad" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from cad_cleanliness import audit_cad_cleanliness, safe_clean_dxf  # noqa: E402
from curve_quality import audit_curve_geometry, optimize_curve_points, select_curve_primitive  # noqa: E402
from path_geometry import add_native_path, parse_path  # noqa: E402
from preflight import run_preflight  # noqa: E402
from semantic_audit import audit_building_plan_semantics, audit_landscape_semantics  # noqa: E402
from validate_spec import validate_spec  # noqa: E402

CONVERT = SCRIPTS / "convert.py"


def test_preflight_detects_skew_interference_and_blocks_missing_calibration(tmp_path: Path) -> None:
    d2 = ROOT / "tests" / "fixtures" / "D_linework" / "D2_tilted_linework" / "source.png"
    rep_d2 = run_preflight(d2, output_path=tmp_path / "pf_d2.json")
    assert "image_skew" in rep_d2["detected_issues"]
    assert abs(rep_d2["input_quality"]["dominant_skew_deg"]) > 0.7
    assert rep_d2["blocking_issues"] == []

    e1 = ROOT / "tests" / "fixtures" / "E_interference" / "E1_colored_plan" / "source.png"
    rep_e1 = run_preflight(e1, profile="strict-dimensioned", output_path=tmp_path / "pf_e1.json")
    assert "fill_or_texture_interference" in rep_e1["detected_issues"]
    assert any("calibration" in b.lower() for b in rep_e1["blocking_issues"])
    assert rep_e1["recommended_route"] == "manual_input_required"

    # Blank tiny image blocks cleanly
    tiny = tmp_path / "tiny.png"
    Image.new("RGB", (60, 60), "white").save(tiny)
    rep_tiny = run_preflight(tiny, output_path=tmp_path / "pf_tiny.json")
    assert rep_tiny["blocking_issues"]


def test_validate_spec_evidence_and_constraints() -> None:
    bad_spec = {
        "units": "mm",  # no calibration!
        "walls": [
            {
                "id": "w1",
                "axis": [[0, 0], [100, 0]],
                "width": 12,
                "parameter_evidence": {
                    "width": {"level": "known", "promoted_from": "inferred"},
                },
            }
        ],
        "openings": [
            {"id": "op1", "wall": "w1", "offset": 90, "length": 20, "kind": "door"}
        ],
        "constraints": [
            {"id": "sum-1", "type": "sum", "terms": [100, 200], "expected": 350, "tolerance": 1.0}
        ],
    }
    res = validate_spec(bad_spec, mode="building")
    assert res["valid"] is False
    types = {d["issue_type"] for d in res["diagnostics"]}
    assert "uncalibrated_physical_units" in types
    assert "forbidden_evidence_promotion" in types
    assert "opening_outside_host_wall" in types
    assert "dimension_constraint_conflict" in types


def test_curve_fitting_bulge_and_corner_preservation(tmp_path: Path) -> None:
    # 1. Path geometry A (circular arc bulge) and Q (quadratic)
    segs, closed = parse_path("M 20 100 L 80 100 A 30 30 0 0 1 140 100 Z", 200)
    assert closed is True
    doc = ezdxf.new("R2010")
    ent = add_native_path(doc.modelspace(), segs, closed, {"layer": "L-WALK"})
    assert ent.dxftype() == "LWPOLYLINE" and ent.has_arc

    # 2. Circle/Arc primitive selection
    thetas = [i * 2.0 * math.pi / 24.0 for i in range(24)]
    circle_pts = [(100.0 + 40.0 * math.cos(t), 100.0 + 40.0 * math.sin(t)) for t in thetas]
    sel_c = select_curve_primitive(circle_pts, closed=True, tolerance_px=1.0)
    assert sel_c["entity_type"] == "CIRCLE"
    assert abs(sel_c["radius"] - 40.0) < 0.5

    arc_pts = [(100.0 + 40.0 * math.cos(t), 100.0 + 40.0 * math.sin(t)) for t in thetas[:10]]
    sel_a = select_curve_primitive(arc_pts, closed=False, tolerance_px=1.0)
    assert sel_a["entity_type"] == "ARC"

    # 3. Corner-preserving optimization reduces dense points while keeping sharp corner
    dense = [(float(i), 0.0) for i in range(0, 41, 2)] + [(40.0, float(j)) for j in range(2, 41, 2)]
    opt = optimize_curve_points(dense, closed=False, tolerance_px=0.5, corner_angle_deg=35.0)
    assert opt["accepted"] is True
    assert opt["after_count"] < opt["before_count"]
    assert (40.0, 0.0) in opt["points"]
    assert opt["corners_preserved"] >= 1

    # 4. Self-intersection audit
    bowtie = [(0, 0), (10, 10), (10, 0), (0, 10)]
    aud = audit_curve_geometry(bowtie, closed=True)
    assert aud["self_intersecting"] is True


def test_cad_cleanliness_protects_door_and_stair_short_segments(tmp_path: Path) -> None:
    dxf = tmp_path / "clean_test.dxf"
    doc = ezdxf.new("R2010")
    doc.layers.new("A-WALL")
    doc.layers.new("A-DOOR")
    msp = doc.modelspace()
    # Legitimate 1.2px short hinge detail on protected A-DOOR layer
    msp.add_line((10, 10), (11.2, 10), dxfattribs={"layer": "A-DOOR"})
    # Duplicate lines and zero-length line on A-WALL
    msp.add_line((0, 0), (100, 0), dxfattribs={"layer": "A-WALL"})
    msp.add_line((100, 0), (0, 0), dxfattribs={"layer": "A-WALL"})
    msp.add_line((50, 50), (50, 50), dxfattribs={"layer": "A-WALL"})
    doc.saveas(dxf)

    findings = audit_cad_cleanliness(dxf, short_tol=2.0)
    assert findings["auto_fixable"]["duplicate_segment_count"] == 1
    assert len(findings["auto_fixable"]["zero_length_ids"]) == 1
    assert findings["semantic_review"]["protected_short_segments_ignored"] == 1

    cleaned = tmp_path / "cleaned.dxf"
    res = safe_clean_dxf(dxf, cleaned)
    assert res["removed_duplicates"] == 1 and res["removed_zero_length"] == 1
    # Verify A-DOOR short hinge line is STILL preserved!
    saved = ezdxf.readfile(cleaned)
    door_ents = [e for e in saved.modelspace() if e.dxf.layer == "A-DOOR"]
    assert len(door_ents) == 1


def test_semantic_audits_plan_and_landscape() -> None:
    apt = json.loads((ROOT / "examples" / "apartment.json").read_text(encoding="utf-8"))
    plan_res = audit_building_plan_semantics(apt)
    assert plan_res["status"] == "pass"

    garden = json.loads((ROOT / "examples" / "garden.json").read_text(encoding="utf-8"))
    land_res = audit_landscape_semantics(garden)
    assert land_res["orthogonal_constraints_applied"] is False
    assert land_res["status"] == "pass"

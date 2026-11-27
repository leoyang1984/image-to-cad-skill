"""Unit and integration tests for P0: dxf_readback, fidelity_eval, quality_report, and convert.py CLI."""
from __future__ import annotations

import json
import math
import subprocess
import sys
from pathlib import Path

import cv2
import ezdxf
import numpy as np
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills" / "image-to-cad" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from dxf_readback import readback_dxf_entities, render_delivery_preview, render_eval_mask  # noqa: E402
from fidelity_eval import evaluate_dxf_fidelity, extract_target_linework  # noqa: E402
from quality_report import build_quality_report  # noqa: E402

CONVERT = SCRIPTS / "convert.py"


def _make_sample_dxf(path: Path, *, with_dim: bool = False, units: int = 0) -> None:
    doc = ezdxf.new("R2010")
    doc.units = units
    msp = doc.modelspace()
    # Outer box using LINE + LWPOLYLINE with bulge
    msp.add_lwpolyline([(40, 40), (260, 40), (260, 180), (40, 180)], close=True, dxfattribs={"layer": "A-WALL"})
    # Bulge semicircle on LWPOLYLINE
    msp.add_lwpolyline([(100, 110, 0, 0, 1.0), (160, 110, 0, 0, 0.0)], close=False, dxfattribs={"layer": "L-WALK"})
    msp.add_circle((200, 110), 20, dxfattribs={"layer": "L-FORM"})
    msp.add_arc((80, 90), 25, 0, 90, dxfattribs={"layer": "A-DOOR"})
    msp.add_ellipse((150, 70), major_axis=(20, 0), ratio=0.5, dxfattribs={"layer": "L-ZONE"})
    msp.add_spline([(50, 150), (100, 130), (150, 160), (200, 140)], dxfattribs={"layer": "P-OUTLINE"})
    blk = doc.blocks.new("WIN_BLK")
    blk.add_line((0, 0), (30, 0))
    msp.add_blockref("WIN_BLK", (120, 40), dxfattribs={"layer": "A-WINDOW"})
    if with_dim:
        dim = msp.add_linear_dim(base=(150, 20), p1=(40, 40), p2=(260, 40), dxfattribs={"layer": "A-DIM"})
        dim.render()
    doc.saveas(path)


def test_dxf_readback_all_entities_and_dual_render(tmp_path: Path) -> None:
    dxf = tmp_path / "sample.dxf"
    _make_sample_dxf(dxf, with_dim=True, units=0)
    _, entities = readback_dxf_entities(dxf)
    kinds = {e.dxftype for e in entities}
    assert {"LWPOLYLINE", "CIRCLE", "ARC", "ELLIPSE", "SPLINE", "LINE"} <= kinds

    # Layer filtering excludes A-DIM and renders uniform evaluation mask
    eval_res = render_eval_mask(dxf, (300, 220))
    assert eval_res["mask"].shape == (220, 300)
    assert np.count_nonzero(eval_res["mask"]) > 100
    assert "A-DIM" not in eval_res["layers_rendered"]

    # Delivery preview works completely without PyMuPDF
    png_out = tmp_path / "delivery.png"
    prev_res = render_delivery_preview(dxf, png_out, dpi=120)
    assert png_out.is_file() and prev_res["size_bytes"] > 1000


def test_fidelity_exact_and_missing_extra_detection(tmp_path: Path) -> None:
    w, h = 320, 240
    # Source image has two rectangles
    src = Image.new("RGB", (w, h), "white")
    draw = ImageDraw.Draw(src)
    draw.rectangle((40, 40, 140, 180), outline="black", width=2)
    draw.rectangle((180, 60, 270, 160), outline="black", width=2)
    src_path = tmp_path / "src.png"
    src.save(src_path)

    # Exact DXF (y_dxf = h - 1 - y_img)
    doc_exact = ezdxf.new("R2010")
    doc_exact.units = 0
    msp = doc_exact.modelspace()
    msp.add_lwpolyline([(40, h - 1 - 40), (140, h - 1 - 40), (140, h - 1 - 180), (40, h - 1 - 180)], close=True)
    msp.add_lwpolyline([(180, h - 1 - 60), (270, h - 1 - 60), (270, h - 1 - 160), (180, h - 1 - 160)], close=True)
    exact_dxf = tmp_path / "exact.dxf"
    doc_exact.saveas(exact_dxf)

    res_exact = evaluate_dxf_fidelity(src_path, exact_dxf, tmp_path / "comp_exact", registration_mode="identity")
    m_exact = res_exact["registered_metrics"]
    assert m_exact["edge_f1"] >= 0.90
    assert m_exact["chamfer_bidirectional_px"] <= 1.2
    assert (tmp_path / "comp_exact" / "comparison-diff.png").is_file()
    assert (tmp_path / "comp_exact" / "comparison-heatmap.png").is_file()

    # Missing second rectangle -> recall drops significantly
    doc_miss = ezdxf.new("R2010")
    doc_miss.units = 0
    doc_miss.modelspace().add_lwpolyline([(40, h - 1 - 40), (140, h - 1 - 40), (140, h - 1 - 180), (40, h - 1 - 180)], close=True)
    miss_dxf = tmp_path / "miss.dxf"
    doc_miss.saveas(miss_dxf)
    res_miss = evaluate_dxf_fidelity(src_path, miss_dxf, tmp_path / "comp_miss", registration_mode="identity")
    assert res_miss["registered_metrics"]["edge_recall"] < 0.70
    assert res_miss["local_error_regions"], "Expected local hotspot region for missing rectangle"


def test_registration_recovers_shift_and_rotation_and_locks_scale(tmp_path: Path) -> None:
    w, h = 360, 260
    base = np.full((h, w, 3), 255, dtype=np.uint8)
    cv2.rectangle(base, (70, 50), (280, 200), (20, 20, 20), 2)
    cv2.line(base, (170, 50), (170, 200), (20, 20, 20), 2)

    # Rotate source by 3.0 degrees and shift by (6, -4)
    mat = cv2.getRotationMatrix2D((w / 2.0, h / 2.0), 3.0, 1.0)
    mat[0, 2] += 6.0
    mat[1, 2] -= 4.0
    warped_src = cv2.warpAffine(base, mat, (w, h), borderValue=(255, 255, 255))
    src_path = tmp_path / "tilted_src.png"
    cv2.imwrite(str(src_path), warped_src)

    doc = ezdxf.new("R2010")
    doc.units = 0
    msp = doc.modelspace()
    msp.add_lwpolyline([(70, h - 1 - 50), (280, h - 1 - 50), (280, h - 1 - 200), (70, h - 1 - 200)], close=True)
    msp.add_line((170, h - 1 - 50), (170, h - 1 - 200))
    dxf_path = tmp_path / "unaligned.dxf"
    doc.saveas(dxf_path)

    res = evaluate_dxf_fidelity(src_path, dxf_path, tmp_path / "comp_reg", registration_mode="similarity")
    assert res["registration"]["applied"] is True
    assert res["registered_metrics"]["edge_f1"] > res["raw_metrics"]["edge_f1"]
    assert res["registered_metrics"]["chamfer_bidirectional_px"] < res["raw_metrics"]["chamfer_bidirectional_px"]

    # Scale locking: with calibrated scale, 18% CAD shrink must NOT be hidden by scaling
    doc_small = ezdxf.new("R2010")
    doc_small.units = 4
    # Draw 18% smaller rectangle in calibrated mm (10 mm/px)
    s = 10.0 * 0.82
    doc_small.modelspace().add_lwpolyline(
        [(70 * s, (h - 1 - 50) * s), (280 * s, (h - 1 - 50) * s), (280 * s, (h - 1 - 200) * s), (70 * s, (h - 1 - 200) * s)],
        close=True,
    )
    small_dxf = tmp_path / "small_cal.dxf"
    doc_small.saveas(small_dxf)
    res_cal = evaluate_dxf_fidelity(
        src_path,
        small_dxf,
        tmp_path / "comp_cal",
        calibration={"units": "mm", "scale_per_px": 10.0, "origin_px": [0.0, float(h - 1)]},
        registration_mode="similarity",
    )
    assert res_cal["registration"]["scale_locked"] is True
    assert abs(res_cal["registration"]["params"]["scale"] - 1.0) < 1e-6


def test_target_linework_retains_walls_under_color_fill_interference() -> None:
    e1_img = ROOT / "tests" / "fixtures" / "E_interference" / "E1_colored_plan" / "source.png"
    src = cv2.imread(str(e1_img), cv2.IMREAD_COLOR)
    assert src is not None
    info = extract_target_linework(src, suppress_color_fills=True)
    assert info["target_retention_ratio"] >= 0.72
    assert info["retention_warning"] is False


def test_quality_report_dispositions_and_cli_hook(tmp_path: Path) -> None:
    dxf_bad = tmp_path / "bad_scale.dxf"
    _make_sample_dxf(dxf_bad, with_dim=True, units=0)
    rep_bad = build_quality_report(
        dxf_path=dxf_bad,
        drawing_type="building",
        conversion_route="building/direct",
        output_path=tmp_path / "qr_bad.json",
    )
    assert rep_bad["status"] == "FAILED"
    assert any(i["issue_type"] == "uncalibrated_scale_violation" for i in rep_bad["issues"])

    # Preflight blocker -> BLOCKED
    dxf_ok = tmp_path / "ok.dxf"
    _make_sample_dxf(dxf_ok, with_dim=False, units=0)
    rep_blk = build_quality_report(
        dxf_path=dxf_ok,
        drawing_type="building",
        conversion_route="building/direct",
        preflight_report={"blocking_issues": ["Severely blurred image"]},
        output_path=tmp_path / "qr_blk.json",
    )
    assert rep_blk["status"] == "BLOCKED"

    # CLI convert.py evaluate + --quality-report hook on A1_apartment
    a1_src = ROOT / "tests" / "fixtures" / "A_plan" / "A1_apartment" / "source.png"
    a1_layout = ROOT / "tests" / "fixtures" / "A_plan" / "A1_apartment" / "layout.json"
    out_dir = tmp_path / "a1_out"
    subprocess.run(
        [
            sys.executable,
            str(CONVERT),
            "building",
            "--source",
            str(a1_src),
            "--layout",
            str(a1_layout),
            "--quality-report",
            "--output",
            str(out_dir),
        ],
        check=True,
    )
    qr = json.loads((out_dir / "quality-report.json").read_text(encoding="utf-8"))
    assert qr["schema_version"] == "1.0"
    assert qr["visual_metrics"]["evaluated"] is True
    assert qr["visual_metrics"]["registered_metrics"]["edge_f1"] > 0.75
    assert qr["status"] == "REVIEW_REQUIRED"  # A1 has 1 unresolved opening ('unclear-panel')

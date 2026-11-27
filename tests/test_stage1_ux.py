"""Stage 1 UX & engineering improvements tests (default top-bottom diff, --overwrite, linework, building calibration, protected door arcs)."""
from __future__ import annotations

import json
import math
import subprocess
import sys
from pathlib import Path

import cv2
import ezdxf
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills" / "image-to-cad" / "scripts"
CONVERT = SCRIPTS / "convert.py"


def _make_sample_plan(path: Path, size: tuple[int, int] = (240, 180)) -> None:
    img = Image.new("RGB", size, "white")
    draw = ImageDraw.Draw(img)
    draw.rectangle((40, 40, 200, 140), outline="black", width=4)
    # Interior door wall stub + two dust specks
    draw.line((120, 40, 120, 140), fill="black", width=3)
    draw.point((10, 10), fill="black")
    draw.point((12, 10), fill="black")
    img.save(path)


def test_default_top_bottom_and_grid_ref_generated(tmp_path: Path) -> None:
    src = tmp_path / "plan.png"
    _make_sample_plan(src)
    layout = tmp_path / "layout.json"
    layout.write_text(
        json.dumps({
            "crop_xyxy": [0, 0, 240, 180],
            "walls": [
                {"id": "n", "axis": [[40, 40], [200, 40]], "width": 8},
                {"id": "s", "axis": [[40, 140], [200, 140]], "width": 8},
                {"id": "w", "axis": [[40, 40], [40, 140]], "width": 8},
                {"id": "e", "axis": [[200, 40], [200, 140]], "width": 8},
            ],
            "openings": [],
            "regularization": [],
            "omitted": [],
        }),
        encoding="utf-8",
    )
    out = tmp_path / "out"
    subprocess.run(
        [sys.executable, str(CONVERT), "building", "--source", str(src), "--layout", str(layout), "--output", str(out)],
        check=True,
    )
    tb = out / "comparison-top-bottom.png"
    gr = out / "grid-ref.png"
    assert tb.is_file() and gr.is_file()
    tb_img = cv2.imread(str(tb))
    gr_img = cv2.imread(str(gr))
    assert tb_img is not None and tb_img.shape[0] > 360
    assert gr_img is not None and gr_img.shape[:2] == (180, 240)


def test_overwrite_flag_replaces_atomically(tmp_path: Path) -> None:
    src = tmp_path / "plan.png"
    _make_sample_plan(src)
    layout = tmp_path / "layout.json"
    layout.write_text(
        json.dumps({
            "crop_xyxy": [0, 0, 240, 180],
            "walls": [{"id": "n", "axis": [[40, 40], [200, 40]], "width": 8}],
            "openings": [],
            "regularization": [],
            "omitted": [],
        }),
        encoding="utf-8",
    )
    out = tmp_path / "out"
    subprocess.run(
        [sys.executable, str(CONVERT), "building", "--source", str(src), "--layout", str(layout), "--output", str(out)],
        check=True,
    )
    # Without --overwrite must fail cleanly
    fail = subprocess.run(
        [sys.executable, str(CONVERT), "building", "--source", str(src), "--layout", str(layout), "--output", str(out)],
        capture_output=True,
        text=True,
    )
    assert fail.returncode != 0
    assert "Output already exists" in fail.stderr

    # With --overwrite must succeed and replace contents
    subprocess.run(
        [sys.executable, str(CONVERT), "building", "--source", str(src), "--layout", str(layout), "--overwrite", "--output", str(out)],
        check=True,
    )
    assert (out / "redrawn.dxf").is_file() and (out / "comparison-top-bottom.png").is_file()


def test_standalone_linework_with_crop_and_speckle(tmp_path: Path) -> None:
    src = tmp_path / "full_sheet.png"
    _make_sample_plan(src, (300, 220))
    out = tmp_path / "lw_out"
    subprocess.run(
        [
            sys.executable,
            str(CONVERT),
            "linework",
            "--source",
            str(src),
            "--crop-xyxy",
            "20",
            "20",
            "260",
            "180",
            "--drop-speckle-px",
            "6",
            "--quality-report",
            "--output",
            str(out),
        ],
        check=True,
    )
    assert (out / "redrawn.dxf").is_file()
    assert (out / "comparison-top-bottom.png").is_file()
    gr = cv2.imread(str(out / "grid-ref.png"))
    assert gr is not None and gr.shape[:2] == (160, 240)
    qr = json.loads((out / "quality-report.json").read_text(encoding="utf-8"))
    assert qr["conversion_route"] == "linework/linework"


def test_building_calibration_physical_units_and_door_arcs(tmp_path: Path) -> None:
    src = tmp_path / "plan.png"
    _make_sample_plan(src)
    layout = tmp_path / "layout_cal.json"
    # 10 mm per px -> 160px north wall = 1600 mm, 12px paired doors = 120 mm radius
    layout.write_text(
        json.dumps({
            "crop_xyxy": [0, 0, 240, 180],
            "calibration": {
                "units": "mm",
                "scale_per_px": 10.0,
                "origin_px": [40, 140],
                "basis": "Dimension 1600 mm across 160 px north wall",
            },
            "walls": [
                {"id": "n", "axis": [[40, 40], [200, 40]], "width": 8},
                {"id": "s", "axis": [[40, 140], [200, 140]], "width": 8},
                {"id": "w", "axis": [[40, 40], [40, 140]], "width": 8},
                {"id": "e", "axis": [[200, 40], [200, 140]], "width": 8},
            ],
            "openings": [
                {"id": "door_1a", "wall": "s", "offset": 60, "length": 12, "kind": "door", "hinge": "start", "side": 1, "certainty": "clear"},
                {"id": "door_1b", "wall": "s", "offset": 73, "length": 12, "kind": "door", "hinge": "end", "side": 1, "certainty": "clear"},
            ],
            "regularization": [],
            "omitted": ["room_labels"],
        }),
        encoding="utf-8",
    )
    out = tmp_path / "cal_out"
    subprocess.run(
        [
            sys.executable,
            str(CONVERT),
            "building",
            "--source",
            str(src),
            "--layout",
            str(layout),
            "--quality-report",
            "--output",
            str(out),
        ],
        check=True,
    )
    doc = ezdxf.readfile(out / "redrawn.dxf")
    assert doc.units == 4  # mm
    # Verify door ARC radii scaled to 12 * 10 = 120.0 mm
    arcs = [
        part
        for ent in doc.modelspace()
        if ent.dxftype() == "INSERT"
        for part in ent.virtual_entities()
        if part.dxftype() == "ARC"
    ]
    assert len(arcs) == 2
    assert all(math.isclose(a.dxf.radius, 120.0, abs_tol=1e-4) for a in arcs)

    qr = json.loads((out / "quality-report.json").read_text(encoding="utf-8"))
    assert qr["scale_evidence"]["calibrated"] is True
    assert qr["scale_evidence"]["units"] == "mm"
    assert qr["scale_evidence"]["dxf_units_code"] == 4
    # Paired door arcs must NOT raise false short_segments_detected warnings
    assert qr["geometry_metrics"]["short_segment_count"] == 0
    assert not any(iss["issue_type"] == "short_segments_detected" for iss in qr["issues"])


def test_calibrated_feet_no_short_segment_false_positive_on_thin_walls(tmp_path: Path) -> None:
    src = tmp_path / "plan_ft.png"
    _make_sample_plan(src)
    layout = tmp_path / "layout_ft.json"
    # 0.1 ft/px -> 4px wall cap width is 0.4 ft (< 0.5 if hardcoded, but valid > 0.05 ft scaled short_tol)
    layout.write_text(
        json.dumps({
            "crop_xyxy": [0, 0, 240, 180],
            "calibration": {"units": "ft", "scale_per_px": 0.1, "origin_px": [0, 179]},
            "walls": [
                {"id": "n", "axis": [[40, 40], [200, 40]], "width": 4},
                {"id": "s", "axis": [[40, 140], [200, 140]], "width": 4},
                {"id": "w", "axis": [[40, 40], [40, 140]], "width": 4},
                {"id": "e", "axis": [[200, 40], [200, 140]], "width": 4},
                {"id": "mid", "axis": [[120, 40], [120, 140]], "width": 4},
            ],
            "openings": [],
            "regularization": [],
            "omitted": [],
        }),
        encoding="utf-8",
    )
    out = tmp_path / "ft_out"
    subprocess.run(
        [sys.executable, str(CONVERT), "building", "--source", str(src), "--layout", str(layout), "--quality-report", "--output", str(out)],
        check=True,
    )
    qr = json.loads((out / "quality-report.json").read_text(encoding="utf-8"))
    assert qr["geometry_metrics"]["short_segment_count"] == 0
    assert qr["geometry_metrics"]["short_threshold"] == 0.05
    assert not any(iss["issue_type"] == "short_segments_detected" for iss in qr["issues"])

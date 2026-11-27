"""Tests for self-healing wall corner envelopes in building.py."""
from __future__ import annotations

import json
import sys
from pathlib import Path

from PIL import Image, ImageDraw
import ezdxf
from shapely import union_all
from shapely.geometry import Polygon

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "skills" / "image-to-cad" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from building import _miter_corner_patches, compile_layout  # noqa: E402


def _make_blank_source(path: Path, size: tuple[int, int] = (240, 200)) -> None:
    img = Image.new("RGB", size, "white")
    ImageDraw.Draw(img).rectangle((20, 20, size[0] - 20, size[1] - 20), outline="black", width=2)
    img.save(path)


def test_l_and_oblique_corners_heal_without_notch(tmp_path: Path) -> None:
    src = tmp_path / "plan.png"
    _make_blank_source(src)
    out = tmp_path / "out"
    out.mkdir()
    model = {
        "source": str(src),
        "crop_xyxy": [0, 0, 240, 200],
        "walls": [
            {"id": "w_north", "axis": [[40, 40], [160, 40]], "width": 12},
            {"id": "w_west", "axis": [[40, 40], [40, 140]], "width": 12},
            {"id": "w_diag1", "axis": [[160, 40], [200, 100]], "width": 10},
            {"id": "w_diag2", "axis": [[200, 100], [160, 160]], "width": 10},
            {"id": "w_south", "axis": [[40, 140], [160, 160]], "width": 12},
        ],
        "openings": [
            {"id": "win1", "wall": "w_west", "offset": 40, "length": 20, "kind": "window", "certainty": "clear"},
        ],
        "regularization": [],
        "omitted": [],
    }
    compile_layout(model, out)
    doc = ezdxf.readfile(out / "redrawn.dxf")
    wall_polys = [
        Polygon(ent.get_points("xy"))
        for ent in doc.modelspace()
        if ent.dxf.layer == "A-WALL" and ent.dxftype() == "LWPOLYLINE" and ent.closed
    ]
    assert wall_polys, "Expected closed A-WALL boundary polylines"
    # Verify outer NW L-corner (x=34..40, y=159..165 in CAD y-up = y_img=34..40) is completely filled (zero notch)
    # In CAD y-up: fh=200 -> image y=40 is CAD y=159. Top outer corner of w_north/w_west is [34..40, 159..165].
    merged = union_all(wall_polys)
    outer_box = Polygon([(34.5, 159.5), (39.5, 159.5), (39.5, 164.5), (34.5, 164.5)])
    assert merged.contains(outer_box), "Outer NW corner must be completely enclosed with zero notch"


def test_t_junction_face_touch_heals_without_bridging_gaps() -> None:
    walls = [
        {"id": "main", "axis": [[0, 20], [200, 20]], "width": 10},
        # Starts cleanly on main's south face (y=25) -> should generate a T-patch
        {"id": "part_touch", "axis": [[100, 25], [100, 120]], "width": 8},
        # Stops 8px clear of main's south face (y=33) -> deliberate doorway gap, must NOT bridge
        {"id": "part_gap", "axis": [[150, 33], [150, 120]], "width": 8},
    ]
    patches = _miter_corner_patches(walls)
    assert len(patches) == 1
    cx, cy = patches[0].centroid.x, patches[0].centroid.y
    assert abs(cx - 100.0) < 1e-6 and abs(cy - 20.0) < 1e-6

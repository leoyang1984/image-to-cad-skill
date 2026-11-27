"""Unit and integration tests for P2: bounded repair_loop, rollback protection, HTML review upgrade, and studio integration."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import ezdxf
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "skills" / "image-to-cad" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import repair_loop  # noqa: E402
from review_page import attach_quality_report_to_html  # noqa: E402

CONVERT = SCRIPTS / "convert.py"


def test_repair_loop_fixes_duplicates_and_respects_max_rounds(tmp_path: Path) -> None:
    w, h = 240, 180
    src = Image.new("RGB", (w, h), "white")
    ImageDraw.Draw(src).rectangle((40, 40, 200, 140), outline="black", width=2)
    src_path = tmp_path / "src.png"
    src.save(src_path)

    dxf_path = tmp_path / "dirty.dxf"
    doc = ezdxf.new("R2010")
    doc.units = 0
    doc.layers.new("A-WALL")
    msp = doc.modelspace()
    # Valid rectangle edges + 1 duplicate edge + 1 zero-length line
    msp.add_line((40, h - 1 - 40), (200, h - 1 - 40), dxfattribs={"layer": "A-WALL"})
    msp.add_line((200, h - 1 - 40), (40, h - 1 - 40), dxfattribs={"layer": "A-WALL"})  # duplicate
    msp.add_line((200, h - 1 - 40), (200, h - 1 - 140), dxfattribs={"layer": "A-WALL"})
    msp.add_line((200, h - 1 - 140), (40, h - 1 - 140), dxfattribs={"layer": "A-WALL"})
    msp.add_line((40, h - 1 - 140), (40, h - 1 - 40), dxfattribs={"layer": "A-WALL"})
    msp.add_line((100, 100), (100, 100), dxfattribs={"layer": "A-WALL"})  # zero-length
    doc.saveas(dxf_path)

    res = repair_loop.run_repair_loop(
        dxf_path=dxf_path,
        work_dir=tmp_path / "work",
        drawing_type="building",
        conversion_route="building/direct",
        source_image_path=src_path,
        max_repairs=3,
    )
    qr = res["quality_report"]
    assert qr["geometry_metrics"]["zero_length_count"] == 0
    assert qr["geometry_metrics"]["duplicate_segment_count"] == 0
    assert len(res["repair_history"]) == 1
    assert res["repair_history"][0]["accepted"] is True


def test_repair_loop_rolls_back_on_regression(tmp_path: Path, monkeypatch) -> None:
    w, h = 240, 180
    src = Image.new("RGB", (w, h), "white")
    ImageDraw.Draw(src).rectangle((40, 40, 200, 140), outline="black", width=2)
    src_path = tmp_path / "src.png"
    src.save(src_path)

    dxf_path = tmp_path / "base.dxf"
    doc = ezdxf.new("R2010")
    doc.units = 0
    doc.layers.new("A-WALL")
    msp = doc.modelspace()
    msp.add_lwpolyline([(40, h - 1 - 40), (200, h - 1 - 40), (200, h - 1 - 140), (40, h - 1 - 140)], close=True, dxfattribs={"layer": "A-WALL"})
    msp.add_line((10, 10), (10, 10), dxfattribs={"layer": "A-WALL"})  # triggers repairable issue
    doc.saveas(dxf_path)

    # Inject a buggy repair function that wipes out valid wall geometry
    def destructive_repair(src_dxf: Path, dst_dxf: Path, issues: list) -> list[str]:
        bad_doc = ezdxf.new("R2010")
        bad_doc.units = 0
        bad_doc.modelspace().add_line((5, 5), (20, 5))  # wrong geometry!
        bad_doc.saveas(dst_dxf)
        return ["simulated_destructive_edit"]

    monkeypatch.setattr(repair_loop, "_apply_local_repairs", destructive_repair)
    res = repair_loop.run_repair_loop(
        dxf_path=dxf_path,
        work_dir=tmp_path / "work_rb",
        drawing_type="building",
        conversion_route="building/direct",
        source_image_path=src_path,
        max_repairs=3,
    )
    assert len(res["repair_history"]) == 1
    assert res["repair_history"][0]["accepted"] is False
    assert res["repair_history"][0]["rollback_reason"] in {
        "overall_quality_score_degraded",
        "edge_f1_degraded",
        "p95_distance_degraded",
    }
    # Original wall polyline must still be intact after rollback!
    final_doc = ezdxf.readfile(dxf_path)
    assert any(e.dxftype() == "LWPOLYLINE" for e in final_doc.modelspace())


def test_convert_repair_and_html_review_upgrade(tmp_path: Path) -> None:
    a1_src = ROOT / "tests" / "fixtures" / "A_plan" / "A1_apartment" / "source.png"
    a1_layout = ROOT / "tests" / "fixtures" / "A_plan" / "A1_apartment" / "layout.json"
    out_dir = tmp_path / "a1_repair"
    subprocess.run(
        [
            sys.executable,
            str(CONVERT),
            "building",
            "--source",
            str(a1_src),
            "--layout",
            str(a1_layout),
            "--repair",
            "--output",
            str(out_dir),
        ],
        check=True,
    )
    html = (out_dir / "review.html").read_text(encoding="utf-8")
    assert 'id="quality-panel"' in html
    assert 'id="toggle-side-by-side"' in html
    assert 'id="source-opacity"' in html
    assert 'id="show-diff"' in html
    assert 'class="jump-issue"' in html
    assert (out_dir / "quality-report.json").is_file()

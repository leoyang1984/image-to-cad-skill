"""Deterministic, license-clean 5-category (A-E) benchmark fixture generator for Phase 1+."""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[2]
FIXTURES_DIR = ROOT / "tests" / "fixtures"
EXAMPLES_DIR = ROOT / "examples"


def _draw_thick_line(draw: ImageDraw.ImageDraw, p0: tuple[float, float], p1: tuple[float, float], width: float, fill: Any) -> None:
    x0, y0 = p0
    x1, y1 = p1
    dx, dy = x1 - x0, y1 - y0
    length = math.hypot(dx, dy)
    if length <= 1e-6:
        return
    nx, ny = -dy / length * (width / 2.0), dx / length * (width / 2.0)
    poly = [(x0 + nx, y0 + ny), (x1 + nx, y1 + ny), (x1 - nx, y1 - ny), (x0 - nx, y0 - ny)]
    draw.polygon(poly, fill=fill)


def _draw_building_raster(layout: dict[str, Any], out_png: Path, *, add_interference: bool = False) -> None:
    _, _, w, h = layout["crop_xyxy"]
    img = Image.new("RGB", (w, h), (255, 255, 255))
    draw = ImageDraw.Draw(img)

    if add_interference:
        # Category E: colored room fills, grid texture, drop shadow, and text clutter
        draw.rectangle((48, 48, 374, 414), fill=(224, 236, 245))
        draw.rectangle((386, 48, 912, 294), fill=(242, 234, 218))
        draw.rectangle((386, 306, 654, 594), fill=(228, 240, 228))
        draw.rectangle((666, 306, 912, 594), fill=(245, 228, 228))
        for x in range(390, 910, 18):
            draw.line((x, 52, x, 290), fill=(210, 202, 188), width=1)
        for y in range(52, 290, 18):
            draw.line((390, y, 910, y), fill=(210, 202, 188), width=1)
        # Drop shadow under furniture & walls
        draw.rectangle((120, 120, 240, 210), fill=(195, 200, 205))
        draw.rectangle((112, 112, 232, 202), outline=(120, 120, 120), width=2)
        draw.text((150, 250), "LIVING ROOM 24.5m2", fill=(90, 90, 90))
        draw.text((480, 150), "DINING & KITCHEN", fill=(90, 90, 90))
        draw.text((460, 440), "BEDROOM 01", fill=(90, 90, 90))

    walls_by_id = {w_item["id"]: w_item for w_item in layout["walls"]}
    for wall in layout["walls"]:
        p0, p1 = wall["axis"]
        _draw_thick_line(draw, tuple(p0), tuple(p1), float(wall["width"]), (25, 25, 25))

    for op in layout.get("openings", []):
        wall = walls_by_id[op["wall"]]
        ax0, ay0 = wall["axis"][0]
        ax1, ay1 = wall["axis"][1]
        dx, dy = ax1 - ax0, ay1 - ay0
        length = math.hypot(dx, dy)
        ux, uy = dx / length, dy / length
        nx, ny = -uy, ux
        off = float(op["offset"])
        span = float(op["length"])
        thick = float(wall["width"]) + 2.0
        px, py = ax0 + ux * off, ay0 + uy * off
        qx, qy = px + ux * span, py + uy * span
        poly = [
            (px + nx * thick / 2, py + ny * thick / 2),
            (qx + nx * thick / 2, qy + ny * thick / 2),
            (qx - nx * thick / 2, qy - ny * thick / 2),
            (px - nx * thick / 2, py - ny * thick / 2),
        ]
        draw.polygon(poly, fill=(255, 255, 255))
        kind = op["kind"]
        if kind == "window":
            for d in (-wall["width"] / 3, 0.0, wall["width"] / 3):
                draw.line((px + nx * d, py + ny * d, qx + nx * d, qy + ny * d), fill=(40, 40, 40), width=1)
        elif kind == "door":
            hinge_end = op["hinge"]
            side = op["side"]
            hx, hy = (qx if hinge_end == "end" else px) + nx * side * wall["width"] / 2, (
                qy if hinge_end == "end" else py
            ) + ny * side * wall["width"] / 2
            ox, oy = hx + nx * side * span, hy + ny * side * span
            draw.line((hx, hy, ox, oy), fill=(35, 35, 35), width=2)
            bbox = (hx - span, hy - span, hx + span, hy + span)
            ang_closed = math.degrees(math.atan2(
                (hy + 0) - hy + (uy if hinge_end == "start" else -uy) * span,
                (ux if hinge_end == "start" else -ux) * span,
            )) % 360
            ang_open = math.degrees(math.atan2(ny * side * span, nx * side * span)) % 360
            diff = (ang_open - ang_closed) % 360
            start_a, end_a = (ang_closed, ang_open) if diff < 180 else (ang_open, ang_closed)
            draw.arc(bbox, start=start_a, end=end_a, fill=(35, 35, 35), width=2)
        elif kind == "garage":
            for d in (-wall["width"] / 5, wall["width"] / 5):
                draw.line((px + nx * d, py + ny * d, qx + nx * d, qy + ny * d), fill=(40, 40, 40), width=2)

    out_png.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_png)


def _eval_cubic(p0: tuple[float, float], p1: tuple[float, float], p2: tuple[float, float], p3: tuple[float, float], steps: int = 24) -> list[tuple[float, float]]:
    pts: list[tuple[float, float]] = []
    for i in range(steps + 1):
        t = i / steps
        mt = 1.0 - t
        x = mt**3 * p0[0] + 3 * mt**2 * t * p1[0] + 3 * mt * t**2 * p2[0] + t**3 * p3[0]
        y = mt**3 * p0[1] + 3 * mt**2 * t * p1[1] + 3 * mt * t**2 * p2[1] + t**3 * p3[1]
        pts.append((x, y))
    return pts


def _sample_svg_path(d: str) -> tuple[list[tuple[float, float]], bool]:
    tokens = iter(d.split())
    if next(tokens, None) != "M":
        raise ValueError("Path must start with M")
    start = cur = (float(next(tokens)), float(next(tokens)))
    pts = [cur]
    closed = False
    for cmd in tokens:
        if cmd == "L":
            nxt = (float(next(tokens)), float(next(tokens)))
            pts.append(nxt)
            cur = nxt
        elif cmd == "C":
            h1 = (float(next(tokens)), float(next(tokens)))
            h2 = (float(next(tokens)), float(next(tokens)))
            end = (float(next(tokens)), float(next(tokens)))
            pts.extend(_eval_cubic(cur, h1, h2, end)[1:])
            cur = end
        elif cmd == "Z":
            closed = True
            if cur != start:
                pts.append(start)
            break
    return pts, closed


def _draw_paths_raster(frame: list[int], paths: list[dict[str, Any]], out_png: Path, *, stroke_w: int = 2, add_noise: bool = False) -> None:
    _, _, w, h = frame
    img = Image.new("RGB", (w, h), (255, 255, 255))
    draw = ImageDraw.Draw(img)
    for item in paths:
        pts, closed = _sample_svg_path(item["d"])
        if len(pts) >= 2:
            draw.line(pts, fill=(24, 24, 24), width=stroke_w)
            if closed and pts[0] != pts[-1]:
                draw.line([pts[-1], pts[0]], fill=(24, 24, 24), width=stroke_w)
    out_png.parent.mkdir(parents=True, exist_ok=True)
    if add_noise:
        arr = np.asarray(img, dtype=np.int16)
        rng = np.random.default_rng(42)
        noise = rng.normal(0.0, 5.0, size=arr.shape).astype(np.int16)
        arr = np.clip(arr + noise, 0, 255).astype(np.uint8)
        # Slight 1.2 degree scan tilt
        mat = cv2.getRotationMatrix2D((w / 2.0, h / 2.0), 1.2, 1.0)
        arr = cv2.warpAffine(arr, mat, (w, h), borderValue=(252, 252, 252))
        cv2.imwrite(str(out_png), cv2.cvtColor(arr, cv2.COLOR_RGB2BGR))
    else:
        img.save(out_png)


def _draw_section_raster(layout: dict[str, Any], out_png: Path, *, with_interference: bool = False) -> None:
    _, _, w, h = layout["frame"]
    img = Image.new("RGB", (w, h), (255, 255, 255))
    draw = ImageDraw.Draw(img)

    if with_interference:
        # Earth hatch under ground + decorative shading + text
        for x in range(10, w - 10, 14):
            draw.line((x, 340, x - 12, 372), fill=(185, 185, 185), width=1)
        draw.rectangle((100, 120, 390, 315), fill=(240, 242, 245))
        draw.text((200, 210), "SECTION A-A", fill=(100, 100, 100))

    for comp in layout["components"]:
        kind = comp["kind"]
        if "outline" in comp:
            pts = [tuple(p) for p in comp["outline"]]
            fill = (255, 255, 255) if kind in {"door", "window", "unresolved"} else (210, 214, 218)
            draw.polygon(pts, fill=fill, outline=(25, 25, 25), width=2)
        elif "paths" in comp:
            for p in comp["paths"]:
                draw.line([tuple(pt) for pt in p], fill=(40, 40, 40), width=2)
        elif "axis" in comp:
            draw.line([tuple(pt) for pt in comp["axis"]], fill=(30, 30, 30), width=3)

    for gl in layout.get("ground_line", []):
        if isinstance(gl[0], (int, float)):
            draw.line([tuple(p) for p in layout["ground_line"]], fill=(15, 15, 15), width=4)
            break
        draw.line([tuple(p) for p in gl], fill=(15, 15, 15), width=4)

    out_png.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_png)


def build_all() -> dict[str, Any]:
    FIXTURES_DIR.mkdir(parents=True, exist_ok=True)
    cases: list[dict[str, Any]] = []

    # A1: Architectural floor plan (clean)
    a1_dir = FIXTURES_DIR / "A_plan" / "A1_apartment"
    a1_layout = json.loads((EXAMPLES_DIR / "apartment.json").read_text(encoding="utf-8"))
    _draw_building_raster(a1_layout, a1_dir / "source.png", add_interference=False)
    (a1_dir / "layout.json").write_text(json.dumps(a1_layout, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    cases.append({
        "case_id": "A1_apartment",
        "category": "A_plan",
        "title": "建筑平面图：标准户型含墙体/门窗/车库门",
        "mode": "building",
        "input_route": "direct",
        "source": str((a1_dir / "source.png").relative_to(ROOT)),
        "layout": str((a1_dir / "layout.json").relative_to(ROOT)),
        "has_calibration": False,
        "omitted": ["text", "hatch", "furniture"],
    })

    # B1: Architectural section (semantic direct)
    b1_dir = FIXTURES_DIR / "B_section" / "B1_section_semantic"
    b1_layout = {
        "schema_version": 1,
        "frame": [0, 0, 640, 420],
        "interpretation": "human",
        "components": [
            {"id": "west-wall", "kind": "wall", "outline": [[60, 90], [78, 90], [78, 330], [60, 330]]},
            {"id": "east-wall", "kind": "wall", "outline": [[520, 90], [538, 90], [538, 330], [520, 330]]},
            {"id": "ground-slab", "kind": "slab", "outline": [[60, 330], [538, 330], [538, 348], [60, 348]]},
            {"id": "mid-slab", "kind": "slab", "outline": [[78, 210], [360, 210], [360, 226], [78, 226]]},
            {"id": "roof-slab", "kind": "slab", "outline": [[50, 74], [548, 74], [548, 90], [50, 90]]},
            {"id": "mid-col", "kind": "column", "outline": [[342, 226], [360, 226], [360, 330], [342, 330]]},
            {"id": "west-win", "kind": "window", "host": "west-wall", "outline": [[56, 130], [82, 130], [82, 190], [56, 190]]},
            {"id": "stair", "kind": "stair", "paths": [[[360, 330], [360, 306], [388, 306], [388, 282], [416, 282], [416, 258], [444, 258], [444, 234], [472, 234], [472, 210]]]},
            {"id": "soffit", "kind": "seen", "paths": [[[78, 102], [520, 102]]]},
        ],
        "relationships": [
            {"from": "west-wall", "to": "ground-slab", "type": "connects"},
            {"from": "east-wall", "to": "ground-slab", "type": "connects"},
            {"from": "mid-slab", "to": "west-wall", "type": "connects"},
            {"from": "mid-col", "to": "mid-slab", "type": "connects"},
            {"from": "mid-col", "to": "ground-slab", "type": "connects"},
        ],
        "ground_line": [[15, 348], [60, 348], [538, 348], [620, 348]],
        "presentation": {"cut_outline": True},
        "calibration": {"units": "mm", "scale_per_px": 25.0, "origin_px": [60, 330], "basis": "fixture 25mm/px"},
    }
    _draw_section_raster(b1_layout, b1_dir / "source.png", with_interference=False)
    (b1_dir / "layout.json").write_text(json.dumps(b1_layout, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    cases.append({
        "case_id": "B1_section_semantic",
        "category": "B_section",
        "title": "建筑剖面图：多层墙板柱梯+1:1标定",
        "mode": "section",
        "input_route": "direct",
        "source": str((b1_dir / "source.png").relative_to(ROOT)),
        "layout": str((b1_dir / "layout.json").relative_to(ROOT)),
        "has_calibration": True,
        "omitted": ["earth_hatch"],
    })

    # C1: Landscape plan (curved paths)
    c1_dir = FIXTURES_DIR / "C_landscape" / "C1_garden"
    c1_layout = json.loads((EXAMPLES_DIR / "garden.json").read_text(encoding="utf-8"))
    _draw_paths_raster(c1_layout["frame"], c1_layout["paths"], c1_dir / "source.png", stroke_w=2)
    (c1_dir / "layout.json").write_text(json.dumps(c1_layout, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    cases.append({
        "case_id": "C1_garden",
        "category": "C_landscape",
        "title": "景观平面图：自由曲线步道/水池/亭子",
        "mode": "landscape",
        "input_route": "direct",
        "source": str((c1_dir / "source.png").relative_to(ROOT)),
        "layout": str((c1_dir / "layout.json").relative_to(ROOT)),
        "has_calibration": False,
        "omitted": ["planting_texture"],
    })

    # D1: Clean perspective strokes
    d1_dir = FIXTURES_DIR / "D_linework" / "D1_pen_lines"
    d1_layout = {
        "schema_version": 1,
        "frame": [0, 0, 480, 320],
        "interpretation": "human",
        "paths": [
            {"id": "roof-ridge", "layer": "P-OUTLINE", "d": "M 60 120 L 240 50 L 420 120"},
            {"id": "roof-curve", "layer": "P-OUTLINE", "d": "M 60 120 C 160 100 320 100 420 120"},
            {"id": "facade-left", "layer": "P-FRAME", "d": "M 80 120 L 80 260 L 400 260 L 400 120"},
            {"id": "door-arch", "layer": "P-ENTRANCE", "d": "M 200 260 L 200 190 C 200 160 280 160 280 190 L 280 260"},
            {"id": "win-left", "layer": "P-PANEL", "d": "M 110 155 L 165 155 L 165 215 L 110 215 Z"},
            {"id": "win-right", "layer": "P-PANEL", "d": "M 315 155 L 370 155 L 370 215 L 315 215 Z"},
            {"id": "ground-step", "layer": "P-CONTEXT", "d": "M 40 260 L 440 260"},
        ],
    }
    _draw_paths_raster(d1_layout["frame"], d1_layout["paths"], d1_dir / "source.png", stroke_w=2)
    (d1_dir / "layout.json").write_text(json.dumps(d1_layout, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    cases.append({
        "case_id": "D1_pen_lines",
        "category": "D_linework",
        "title": "干净线稿：建筑透视可编辑笔画",
        "mode": "pen",
        "input_route": "direct",
        "source": str((d1_dir / "source.png").relative_to(ROOT)),
        "layout": str((d1_dir / "layout.json").relative_to(ROOT)),
        "has_calibration": False,
        "omitted": ["shading"],
    })

    # D2: Slightly tilted clean linework (automatic linework extraction)
    d2_dir = FIXTURES_DIR / "D_linework" / "D2_tilted_linework"
    d2_paths = [
        {"id": "box1", "d": "M 70 60 L 410 60 L 410 260 L 70 260 Z"},
        {"id": "div1", "d": "M 240 60 L 240 260"},
        {"id": "diag", "d": "M 70 160 L 240 160"},
    ]
    _draw_paths_raster([0, 0, 480, 320], d2_paths, d2_dir / "source.png", stroke_w=2, add_noise=True)
    cases.append({
        "case_id": "D2_tilted_linework",
        "category": "D_linework",
        "title": "轻度倾斜线稿：自动矢量化提取",
        "mode": "section",
        "input_route": "linework",
        "source": str((d2_dir / "source.png").relative_to(ROOT)),
        "layout": None,
        "has_calibration": False,
        "omitted": [],
    })

    # E1: Interference-heavy floor plan (color fills, grid texture, shadows, text)
    e1_dir = FIXTURES_DIR / "E_interference" / "E1_colored_plan"
    _draw_building_raster(a1_layout, e1_dir / "source.png", add_interference=True)
    (e1_dir / "layout.json").write_text(json.dumps(a1_layout, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    cases.append({
        "case_id": "E1_colored_plan",
        "category": "E_interference",
        "title": "干扰型平面：彩色填充/网格纹理/阴影/文字干扰",
        "mode": "building",
        "input_route": "direct",
        "source": str((e1_dir / "source.png").relative_to(ROOT)),
        "layout": str((e1_dir / "layout.json").relative_to(ROOT)),
        "has_calibration": False,
        "omitted": ["room_color_fill", "floor_grid", "furniture", "text"],
    })

    # E2: Interference-heavy section with automatic linework extraction (stress test)
    e2_dir = FIXTURES_DIR / "E_interference" / "E2_hatched_section"
    e2_layout = json.loads(json.dumps(b1_layout))
    e2_layout.pop("calibration", None)
    _draw_section_raster(e2_layout, e2_dir / "source.png", with_interference=True)
    cases.append({
        "case_id": "E2_hatched_section",
        "category": "E_interference",
        "title": "干扰型剖面：土方斜线/填充/文字下自动线稿提取",
        "mode": "section",
        "input_route": "linework",
        "source": str((e2_dir / "source.png").relative_to(ROOT)),
        "layout": None,
        "has_calibration": False,
        "omitted": ["earth_hatch", "text"],
    })

    manifest = {"schema_version": 1, "cases": cases}
    (FIXTURES_DIR / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return manifest


if __name__ == "__main__":
    data = build_all()
    print(f"Generated {len(data['cases'])} fixtures in {FIXTURES_DIR}")

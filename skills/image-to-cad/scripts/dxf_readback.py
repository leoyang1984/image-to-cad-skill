"""Standardized DXF readback and dual-mode headless rendering (zero PyMuPDF/AGPL dependencies)."""
from __future__ import annotations

import math
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable

# Configure writable matplotlib cache directory before importing matplotlib
_MPL_CACHE = Path(tempfile.gettempdir()) / "image-to-cad-mpl"
_MPL_CACHE.mkdir(parents=True, exist_ok=True)
os.environ.setdefault("MPLCONFIGDIR", str(_MPL_CACHE))

import cv2  # noqa: E402
import ezdxf  # noqa: E402
import matplotlib  # noqa: E402

matplotlib.use("Agg")

import matplotlib.pyplot as plt  # noqa: E402
import numpy as np  # noqa: E402
from ezdxf.addons.drawing import Frontend, RenderContext, config, layout  # noqa: E402
from ezdxf.addons.drawing.matplotlib import MatplotlibBackend  # noqa: E402
from ezdxf.math import BoundingBox2d  # noqa: E402
from ezdxf.path import make_path  # noqa: E402

DEFAULT_ANNOTATION_EXCLUDE_LAYERS = {
    "A-AXIS",
    "A-AXIS-BUBL",
    "A-DIM",
    "A-FRAME",
    "A-ROOM",
    "A-TEXT",
    "S-GRID",
    "S-LEVEL",
    "S-ROOM",
    "S-CUT-FILL",
}


@dataclass
class ReadbackEntity:
    """Normalized polyline/point representation extracted directly from a saved DXF."""

    handle: str
    dxftype: str
    layer: str
    polylines: list[list[tuple[float, float]]]
    closed: bool
    entity_id: str | None = None


def _extract_entity_id(entity: Any) -> str | None:
    for appid in ("REDRAW_PILOT", "I2CAD_SECTION", "I2CAD_PEN_LINE", "LANDSCAPE", "CAD_STUDIO"):
        try:
            if entity.has_xdata(appid):
                data = entity.get_xdata(appid)
                if data:
                    return str(data[0].value)
        except Exception:
            continue
    return None


def _dedup_polyline(pts: list[tuple[float, float]], *, closed: bool) -> list[tuple[float, float]]:
    cleaned: list[tuple[float, float]] = []
    for p in pts:
        if cleaned and math.hypot(p[0] - cleaned[-1][0], p[1] - cleaned[-1][1]) <= 1e-6:
            continue
        cleaned.append(p)
    if closed and len(cleaned) > 1 and math.hypot(cleaned[-1][0] - cleaned[0][0], cleaned[-1][1] - cleaned[0][1]) <= 1e-6:
        cleaned.pop()
    return cleaned


def _entity_polylines(ent: Any, *, flatten_distance: float = 0.25) -> tuple[list[list[tuple[float, float]]], bool]:
    kind = ent.dxftype()
    if kind == "LINE":
        return [[(float(ent.dxf.start.x), float(ent.dxf.start.y)), (float(ent.dxf.end.x), float(ent.dxf.end.y))]], False

    if kind == "LWPOLYLINE":
        closed = bool(ent.closed)
        has_bulge = bool(getattr(ent, "has_arc", False)) or any(
            abs(float(pt[0])) > 1e-9 for pt in ent.get_points("b")
        )
        if has_bulge:
            path = make_path(ent)
            pts = _dedup_polyline([(float(p.x), float(p.y)) for p in path.flattening(flatten_distance)], closed=closed)
            return ([pts] if len(pts) >= 2 else []), closed
        pts = _dedup_polyline([(float(x), float(y)) for x, y in ent.get_points("xy")], closed=closed)
        return ([pts] if len(pts) >= 2 else []), closed

    if kind == "POLYLINE":
        closed = bool(ent.is_closed)
        try:
            path = make_path(ent)
            pts = _dedup_polyline([(float(p.x), float(p.y)) for p in path.flattening(flatten_distance)], closed=closed)
            return ([pts] if len(pts) >= 2 else []), closed
        except Exception:
            pts = _dedup_polyline([(float(v.dxf.location.x), float(v.dxf.location.y)) for v in ent.vertices], closed=closed)
            return ([pts] if len(pts) >= 2 else []), closed

    if kind == "CIRCLE":
        cx, cy = float(ent.dxf.center.x), float(ent.dxf.center.y)
        r = float(ent.dxf.radius)
        if r <= 0:
            return [], False
        steps = max(24, min(256, int(round(2.0 * math.pi * r / max(flatten_distance, 0.2)))))
        thetas = np.linspace(0.0, 2.0 * math.pi, steps, endpoint=False)
        pts = [(cx + r * float(math.cos(t)), cy + r * float(math.sin(t))) for t in thetas]
        return [pts], True

    if kind == "ARC":
        cx, cy = float(ent.dxf.center.x), float(ent.dxf.center.y)
        r = float(ent.dxf.radius)
        if r <= 0:
            return [], False
        start = float(ent.dxf.start_angle)
        end = float(ent.dxf.end_angle)
        sweep = (end - start) % 360.0
        if sweep <= 1e-6:
            sweep = 360.0
        arc_len = 2.0 * math.pi * r * (sweep / 360.0)
        steps = max(8, min(180, int(round(arc_len / max(flatten_distance, 0.2)))))
        thetas = np.deg2rad(np.linspace(start, start + sweep, steps + 1))
        pts = [(cx + r * float(math.cos(t)), cy + r * float(math.sin(t))) for t in thetas]
        return [pts], False

    if kind == "ELLIPSE":
        try:
            closed = bool(math.isclose(abs(ent.dxf.end_param - ent.dxf.start_param), 2 * math.pi, abs_tol=1e-4))
            path = make_path(ent)
            pts = _dedup_polyline([(float(p.x), float(p.y)) for p in path.flattening(flatten_distance)], closed=closed)
            return ([pts] if len(pts) >= 2 else []), closed
        except Exception:
            return [], False

    if kind == "SPLINE":
        try:
            closed = bool(ent.closed)
            pts = _dedup_polyline([(float(p[0]), float(p[1])) for p in ent.flattening(flatten_distance)], closed=closed)
            return ([pts] if len(pts) >= 2 else []), closed
        except Exception:
            return [], False

    return [], False


def readback_dxf_entities(
    dxf_path: Path,
    *,
    include_layers: Iterable[str] | None = None,
    exclude_layers: Iterable[str] | None = None,
    respect_layer_visibility: bool = False,
    flatten_distance: float = 0.25,
) -> tuple[ezdxf.document.Drawing, list[ReadbackEntity]]:
    """Read native geometric entities directly from a saved DXF file."""
    doc = ezdxf.readfile(dxf_path)
    inc = {s.upper() for s in include_layers} if include_layers is not None else None
    exc = {s.upper() for s in exclude_layers} if exclude_layers is not None else set()

    results: list[ReadbackEntity] = []
    msp = doc.modelspace()

    def walk(parent: Any, ent: Any, parent_layer: str | None = None, parent_id: str | None = None) -> None:
        kind = ent.dxftype()
        raw_layer = str(ent.dxf.get("layer", "0"))
        layer = parent_layer if (parent_layer and raw_layer == "0") else raw_layer
        layer_upper = layer.upper()
        if respect_layer_visibility and layer in doc.layers and doc.layers.get(layer).is_off():
            return
        if inc is not None and layer_upper not in inc:
            return
        if layer_upper in exc:
            return

        eid = parent_id or _extract_entity_id(ent)
        if kind == "INSERT":
            for child in ent.virtual_entities():
                walk(parent, child, parent_layer=layer, parent_id=eid)
            return

        polylines, closed = _entity_polylines(ent, flatten_distance=flatten_distance)
        if polylines:
            results.append(
                ReadbackEntity(
                    handle=str(parent.dxf.get("handle", "")),
                    dxftype=kind,
                    layer=layer,
                    polylines=polylines,
                    closed=closed,
                    entity_id=eid,
                )
            )

    for entity in msp:
        walk(entity, entity)

    return doc, results


def default_dxf_to_pixel_fn(
    frame_wh: tuple[int, int],
    *,
    calibration: dict[str, Any] | None = None,
    crop_origin: tuple[float, float] = (0.0, 0.0),
) -> Callable[[tuple[float, float]], tuple[float, float]]:
    """Create a standard DXF -> pixel coordinate mapper matching image-to-cad conventions."""
    _, height = frame_wh
    if calibration:
        scale = float(calibration["scale_per_px"])
        ox, oy = calibration.get("origin_px", [0.0, float(height - 1)])

        def mapper(pt: tuple[float, float]) -> tuple[float, float]:
            return float(pt[0]) / scale + float(ox), float(oy) - float(pt[1]) / scale

        return mapper

    ox, oy = crop_origin

    def mapper(pt: tuple[float, float]) -> tuple[float, float]:
        return float(pt[0]) - float(ox), float(height - 1.0 - pt[1]) - float(oy)

    return mapper


def render_eval_mask(
    dxf_path: Path,
    canvas_wh: tuple[int, int],
    *,
    dxf_to_px: Callable[[tuple[float, float]], tuple[float, float]] | None = None,
    calibration: dict[str, Any] | None = None,
    include_layers: Iterable[str] | None = None,
    exclude_layers: Iterable[str] | None = None,
    stroke_px: int = 2,
    respect_layer_visibility: bool = False,
) -> dict[str, Any]:
    """Render saved DXF linework at uniform stroke width onto an evaluation mask (uint8 0/255)."""
    width, height = int(canvas_wh[0]), int(canvas_wh[1])
    if width <= 0 or height <= 0:
        raise ValueError(f"Invalid canvas size: {canvas_wh}")

    exc = set(DEFAULT_ANNOTATION_EXCLUDE_LAYERS) if exclude_layers is None else set(exclude_layers)
    doc, entities = readback_dxf_entities(
        dxf_path,
        include_layers=include_layers,
        exclude_layers=exc,
        respect_layer_visibility=respect_layer_visibility,
    )
    mapper = dxf_to_px or default_dxf_to_pixel_fn((width, height), calibration=calibration)

    mask = np.zeros((height, width), dtype=np.uint8)
    drawn_segments = 0
    for item in entities:
        for poly in item.polylines:
            pts = np.array(
                [[int(round(px)), int(round(py))] for px, py in (mapper(p) for p in poly)],
                dtype=np.int32,
            )
            if len(pts) >= 2:
                cv2.polylines(mask, [pts], bool(item.closed), 255, int(max(1, stroke_px)), cv2.LINE_AA)
                drawn_segments += len(pts) - 1 + (1 if item.closed else 0)

    return {
        "mask": mask,
        "entity_count": len(entities),
        "segment_count": drawn_segments,
        "layers_rendered": sorted({e.layer for e in entities}),
        "dxf_units": int(doc.units),
    }


def render_delivery_preview(
    dxf_path: Path,
    png_path: Path,
    *,
    render_box: tuple[float, float, float, float] | None = None,
    canvas_px: tuple[int, int] | None = None,
    dpi: int = 192,
    exclude_layers: Iterable[str] | None = None,
) -> dict[str, Any]:
    """Render a white-background delivery PNG directly from DXF using MatplotlibBackend (no PyMuPDF)."""
    doc = ezdxf.readfile(dxf_path)
    msp = doc.modelspace()
    exc = {s.upper() for s in exclude_layers} if exclude_layers is not None else set()

    if render_box is not None:
        xmin, ymin, xmax, ymax = [float(v) for v in render_box]
    else:
        from ezdxf import bbox as ezdxf_bbox

        visible = [
            e for e in msp
            if str(e.dxf.get("layer", "0")).upper() not in exc
            and not (
                str(e.dxf.get("layer", "0")) in doc.layers
                and doc.layers.get(str(e.dxf.get("layer", "0"))).is_off()
            )
        ]
        ext = ezdxf_bbox.extents(visible, fast=True) if visible else ezdxf_bbox.extents(msp, fast=True)
        if not ext.has_data:
            xmin, ymin, xmax, ymax = 0.0, 0.0, 100.0, 100.0
        else:
            pad_x = max(ext.size.x, 1.0) * 0.02
            pad_y = max(ext.size.y, 1.0) * 0.02
            xmin = float(ext.extmin.x) - pad_x
            ymin = float(ext.extmin.y) - pad_y
            xmax = float(ext.extmax.x) + pad_x
            ymax = float(ext.extmax.y) + pad_y

    span_x = max(xmax - xmin, 1.0)
    span_y = max(ymax - ymin, 1.0)

    if canvas_px is not None:
        out_w, out_h = int(canvas_px[0]), int(canvas_px[1])
        fig_w = out_w / float(dpi)
        fig_h = out_h / float(dpi)
    else:
        if span_x >= span_y:
            fig_w = 10.0
            fig_h = max(3.5, min(10.0, fig_w * span_y / span_x))
        else:
            fig_h = 10.0
            fig_w = max(3.5, min(10.0, fig_h * span_x / span_y))

    cfg = config.Configuration(background_policy=config.BackgroundPolicy.WHITE, lineweight_scaling=1.5)
    figure = plt.figure(figsize=(fig_w, fig_h), dpi=dpi)
    axes = figure.add_axes([0.0, 0.0, 1.0, 1.0])
    axes.set_aspect("equal", adjustable="box")
    axes.axis("off")

    def filter_fn(ent: Any) -> bool:
        layer = str(ent.dxf.get("layer", "0"))
        if layer.upper() in exc:
            return False
        if layer in doc.layers and doc.layers.get(layer).is_off():
            return False
        return True

    try:
        Frontend(RenderContext(doc), MatplotlibBackend(axes, adjust_figure=False), cfg).draw_layout(
            msp, finalize=True, filter_func=filter_fn
        )
        axes.set_aspect("equal", adjustable="box")
        axes.set_xlim(xmin, xmax)
        axes.set_ylim(ymin, ymax)
        png_path.parent.mkdir(parents=True, exist_ok=True)
        save_kwargs: dict[str, Any] = {"facecolor": "white", "dpi": dpi}
        if canvas_px is None:
            save_kwargs.update({"bbox_inches": "tight", "pad_inches": 0.03})
        figure.savefig(png_path, **save_kwargs)
    finally:
        plt.close(figure)

    return {
        "path": str(png_path),
        "size_bytes": png_path.stat().st_size,
        "render_box": [xmin, ymin, xmax, ymax],
    }

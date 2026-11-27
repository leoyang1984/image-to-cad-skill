"""Compile the shared absolute M/L/C/Q/A/Z path format into native DXF geometry (LINE, LWPOLYLINE with bulge, ARC, CIRCLE, SPLINE)."""
from __future__ import annotations

import math
from math import isfinite
from typing import Any


def _elevate_quadratic(p0: tuple[float, float], p1: tuple[float, float], p2: tuple[float, float]) -> tuple[tuple[float, float], tuple[float, float], tuple[float, float]]:
    c1 = (p0[0] + (2.0 / 3.0) * (p1[0] - p0[0]), p0[1] + (2.0 / 3.0) * (p1[1] - p0[1]))
    c2 = (p2[0] + (2.0 / 3.0) * (p1[0] - p2[0]), p2[1] + (2.0 / 3.0) * (p1[1] - p2[1]))
    return c1, c2, p2


def _arc_to_bulge(
    p0: tuple[float, float],
    p1: tuple[float, float],
    rx: float,
    ry: float,
    large_arc: int,
    sweep_svg: int,
) -> float | None:
    """Convert circular SVG arc segment (in CAD y-up coords) into DXF LWPOLYLINE bulge if rx == ry."""
    if abs(rx - ry) > 1e-4 or rx <= 0:
        return None
    dx = p1[0] - p0[0]
    dy = p1[1] - p0[1]
    chord = math.hypot(dx, dy)
    if chord <= 1e-6 or chord > 2.0 * rx + 1e-5:
        return None
    half_c = min(rx, chord * 0.5)
    # Central angle theta in (0, 2*pi)
    half_theta = math.asin(max(-1.0, min(1.0, half_c / rx)))
    theta = 2.0 * half_theta
    if large_arc:
        theta = 2.0 * math.pi - theta
    bulge_mag = math.tan(theta / 4.0)
    # Note: y was flipped from SVG y-down to CAD y-up, so SVG sweep=1 (CW in screen) becomes CCW (+bulge) in CAD
    sign = 1.0 if sweep_svg == 1 else -1.0
    return sign * bulge_mag


def parse_path(path: str, height: float, *, width: float | None = None) -> tuple[list[tuple[Any, ...]], bool]:
    if not isinstance(path, str):
        raise ValueError("A path requires an M/L/C/Q/A/Z command string")
    tokens = iter(path.split())

    def scalar() -> float:
        try:
            v = float(next(tokens))
        except (StopIteration, ValueError) as error:
            raise ValueError("Incomplete or invalid path scalar") from error
        if not isfinite(v):
            raise ValueError("Path scalar must be finite")
        return v

    def point() -> tuple[float, float]:
        x, y = scalar(), scalar()
        if width is not None and not (-0.5 <= x <= width - 0.5 and -0.5 <= y <= height - 0.5):
            raise ValueError("Path coordinates fall outside the reference frame")
        return x, height - 1 - y

    if next(tokens, None) != "M":
        raise ValueError("An outline must begin with M")
    start = current = point()
    segments: list[tuple[Any, ...]] = []
    closed = False
    for command in tokens:
        if command == "L":
            end = point()
            segments.append((current, end))
        elif command == "C":
            handle1, handle2, end = point(), point(), point()
            segments.append((current, handle1, handle2, end))
        elif command == "Q":
            ctrl, end = point(), point()
            h1, h2, _ = _elevate_quadratic(current, ctrl, end)
            segments.append((current, h1, h2, end))
        elif command == "A":
            rx, ry = scalar(), scalar()
            x_rot = scalar()
            large_arc = int(round(scalar()))
            sweep = int(round(scalar()))
            end = point()
            bulge = _arc_to_bulge(current, end, rx, ry, large_arc, sweep) if abs(x_rot) <= 1e-6 else None
            if bulge is None:
                raise ValueError("Unsupported elliptical or invalid A arc segment")
            segments.append(("ARC_BULGE", current, end, bulge))
        elif command == "Z":
            closed = True
            if current != start:
                segments.append((current, start))
            if next(tokens, None) is not None:
                raise ValueError("Z must end the outline")
            break
        else:
            raise ValueError(f"Unsupported outline command {command}")
        current = end
    if not segments:
        raise ValueError("An outline requires at least one segment")
    return segments, closed


def add_native_path(modelspace: Any, segments: list[tuple[Any, ...]], closed: bool, attrs: dict[str, Any], *, single_line: bool = False) -> Any:
    # Support chains of straight + circular arc bulge segments as native bulged LWPOLYLINE
    if any(seg[0] == "ARC_BULGE" for seg in segments):
        if all(seg[0] == "ARC_BULGE" or len(seg) == 2 for seg in segments):
            # Single standalone arc -> native DXF ARC if requested/possible? Bulged LWPOLYLINE is exact & editable!
            lw_pts: list[tuple[float, float, float, float, float]] = []
            for idx, seg in enumerate(segments):
                if seg[0] == "ARC_BULGE":
                    _, p0, p1, bulge = seg
                    lw_pts.append((p0[0], p0[1], 0.0, 0.0, bulge))
                    if idx == len(segments) - 1 and not closed:
                        lw_pts.append((p1[0], p1[1], 0.0, 0.0, 0.0))
                else:
                    p0, p1 = seg
                    lw_pts.append((p0[0], p0[1], 0.0, 0.0, 0.0))
                    if idx == len(segments) - 1 and not closed:
                        lw_pts.append((p1[0], p1[1], 0.0, 0.0, 0.0))
            return modelspace.add_lwpolyline(lw_pts, close=closed, dxfattribs=attrs)

    start = segments[0][0]
    if all(len(segment) == 2 for segment in segments):
        if single_line and len(segments) == 1 and not closed:
            return modelspace.add_line(*segments[0], dxfattribs=attrs)
        vertices = [start, *(segment[-1] for segment in segments)]
        if closed:
            vertices.pop()
        return modelspace.add_lwpolyline(vertices, close=closed, dxfattribs=attrs)

    # Triple internal knots preserve deliberate corners in a chain of cubics.
    controls = [start]
    for segment in segments:
        if segment[0] == "ARC_BULGE":
            _, a, b, _ = segment
            controls.extend((
                (2 * a[0] + b[0]) / 3, (2 * a[1] + b[1]) / 3,
            ))
            controls.extend(((a[0] + 2 * b[0]) / 3, (a[1] + 2 * b[1]) / 3))
            controls.append(b)
        elif len(segment) == 2:
            a, b = segment
            controls.extend((
                tuple((2 * x + y) / 3 for x, y in zip(a, b)),
                tuple((x + 2 * y) / 3 for x, y in zip(a, b)),
                b,
            ))
        else:
            controls.extend(segment[1:])
    count = len(segments)
    knots = [0] * 4 + [k for k in range(1, count) for _ in range(3)] + [count] * 4
    entity = modelspace.add_open_spline(controls, degree=3, knots=knots, dxfattribs=attrs)
    entity.closed = closed
    return entity

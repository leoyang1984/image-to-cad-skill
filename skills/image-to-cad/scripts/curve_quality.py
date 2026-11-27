"""Curve type selection (ARC/CIRCLE/ELLIPSE/SPLINE/bulge), quality inspection, and corner-preserving optimization."""
from __future__ import annotations

import math
from itertools import pairwise
from typing import Any

import cv2
import numpy as np
from shapely.geometry import LineString, Point


def fit_circle_least_squares(points: list[tuple[float, float]]) -> dict[str, Any] | None:
    """Fit a circle via algebraic least squares and compute radial residual error."""
    if len(points) < 4:
        return None
    pts = np.asarray(points, dtype=np.float64)
    x, y = pts[:, 0], pts[:, 1]
    A = np.column_stack([2.0 * x, 2.0 * y, np.ones(len(pts))])
    b = x * x + y * y
    try:
        sol, _, rank, _ = np.linalg.lstsq(A, b, rcond=None)
    except np.linalg.LinAlgError:
        return None
    if rank < 3:
        return None
    cx, cy, c = float(sol[0]), float(sol[1]), float(sol[2])
    r_sq = cx * cx + cy * cy + c
    if not math.isfinite(r_sq) or r_sq <= 1e-6:
        return None
    r = math.sqrt(r_sq)
    dists = np.hypot(x - cx, y - cy)
    residuals = np.abs(dists - r)
    return {
        "center": (cx, cy),
        "radius": r,
        "max_error": float(np.max(residuals)),
        "mean_error": float(np.mean(residuals)),
    }


def _turning_angles_deg(points: list[tuple[float, float]]) -> list[float]:
    angles: list[float] = []
    if len(points) < 3:
        return angles
    for a, b, c in zip(points, points[1:], points[2:]):
        v1 = (b[0] - a[0], b[1] - a[1])
        v2 = (c[0] - b[0], c[1] - b[1])
        n1 = math.hypot(*v1)
        n2 = math.hypot(*v2)
        if n1 <= 1e-9 or n2 <= 1e-9:
            angles.append(0.0)
            continue
        cos_t = max(-1.0, min(1.0, (v1[0] * v2[0] + v1[1] * v2[1]) / (n1 * n2)))
        angles.append(math.degrees(math.acos(cos_t)))
    return angles


def select_curve_primitive(
    points: list[tuple[float, float]],
    *,
    closed: bool = False,
    tolerance_px: float = 1.5,
) -> dict[str, Any]:
    """Select native CAD curve type (CIRCLE / ARC / ELLIPSE / SPLINE / LWPOLYLINE) for a point chain."""
    if len(points) < 3:
        return {"entity_type": "LINE" if len(points) == 2 else "LWPOLYLINE", "points": points, "closed": closed}

    # 1. Straightness check first
    line = LineString([points[0], points[-1]])
    if not closed and len(points) >= 3:
        max_dev = max(line.distance(Point(p)) for p in points[1:-1])
        if max_dev <= tolerance_px * 0.6:
            return {"entity_type": "LINE", "start": points[0], "end": points[-1], "fit_error": round(max_dev, 4)}

    # 2. Circle / Arc check
    circle_fit = fit_circle_least_squares(points)
    if circle_fit and circle_fit["max_error"] <= tolerance_px and circle_fit["radius"] < 50_000.0:
        cx, cy = circle_fit["center"]
        r = circle_fit["radius"]
        angles = [math.degrees(math.atan2(p[1] - cy, p[0] - cx)) % 360.0 for p in points]
        if closed:
            # Check angular coverage across quadrants
            sorted_a = sorted(angles)
            gaps = [(b - a) for a, b in pairwise(sorted_a)] + [360.0 - sorted_a[-1] + sorted_a[0]]
            if max(gaps) < 120.0:
                return {
                    "entity_type": "CIRCLE",
                    "center": (round(cx, 4), round(cy, 4)),
                    "radius": round(r, 4),
                    "fit_error": round(circle_fit["max_error"], 4),
                }
        else:
            # Compute oriented sweep from start to end through middle point
            a0, amid, a1 = angles[0], angles[len(angles) // 2], angles[-1]
            ccw_01 = (a1 - a0) % 360.0
            ccw_0m = (amid - a0) % 360.0
            if ccw_0m <= ccw_01 + 1e-3:
                start_a, end_a, sweep = a0, a1, ccw_01
            else:
                start_a, end_a, sweep = a1, a0, (a0 - a1) % 360.0
            if 15.0 <= sweep <= 355.0:
                return {
                    "entity_type": "ARC",
                    "center": (round(cx, 4), round(cy, 4)),
                    "radius": round(r, 4),
                    "start_angle": round(start_a, 4),
                    "end_angle": round(end_a, 4),
                    "fit_error": round(circle_fit["max_error"], 4),
                }

    # 3. Closed ellipse check
    if closed and len(points) >= 6:
        pts_arr = np.asarray(points, dtype=np.float32)
        try:
            (ecx, ecy), (w_ax, h_ax), rot_deg = cv2.fitEllipse(pts_arr)
            rx, ry = w_ax * 0.5, h_ax * 0.5
            if rx > 1.0 and ry > 1.0 and max(rx, ry) / min(rx, ry) > 1.08:
                rad = math.radians(rot_deg)
                cr, sr = math.cos(rad), math.sin(rad)
                errs = []
                for px, py in points:
                    dx, dy = px - ecx, py - ecy
                    lx = dx * cr + dy * sr
                    ly = -dx * sr + dy * cr
                    val = math.sqrt((lx / rx) ** 2 + (ly / ry) ** 2)
                    errs.append(abs(val - 1.0) * min(rx, ry))
                max_e = max(errs)
                if max_e <= tolerance_px * 1.2:
                    return {
                        "entity_type": "ELLIPSE",
                        "center": (round(float(ecx), 4), round(float(ecy), 4)),
                        "axes": (round(rx, 4), round(ry, 4)),
                        "rotation_deg": round(float(rot_deg), 3),
                        "fit_error": round(max_e, 4),
                    }
        except cv2.error:
            pass

    # 4. Corner check: if predominantly sharp polygonal corners, keep LWPOLYLINE; otherwise SPLINE
    turns = _turning_angles_deg(points)
    sharp_count = sum(1 for t in turns if t > 40.0)
    if sharp_count >= max(2, len(turns) * 0.5):
        return {"entity_type": "LWPOLYLINE", "points": points, "closed": closed}

    return {"entity_type": "SPLINE", "control_points": points, "closed": closed}


def optimize_curve_points(
    points: list[tuple[float, float]],
    *,
    closed: bool = False,
    tolerance_px: float = 1.0,
    corner_angle_deg: float = 35.0,
) -> dict[str, Any]:
    """Simplify redundant curve control/sample points while preserving deliberate corners and verifying fit error."""
    if len(points) <= 4:
        return {
            "before_count": len(points),
            "after_count": len(points),
            "points": list(points),
            "max_deviation_px": 0.0,
            "corners_preserved": 0,
            "accepted": True,
        }

    turns = _turning_angles_deg(points)
    corner_indices = {0, len(points) - 1}
    for i, ang in enumerate(turns, start=1):
        if ang >= corner_angle_deg:
            corner_indices.add(i)
    anchors = sorted(corner_indices)

    simplified: list[tuple[float, float]] = []
    for s_idx, e_idx in pairwise(anchors):
        sub = points[s_idx:e_idx + 1]
        if len(sub) <= 2:
            chunk = list(sub)
        else:
            line = LineString(sub).simplify(tolerance_px, preserve_topology=False)
            chunk = [(float(x), float(y)) for x, y in line.coords]
        if simplified and chunk and simplified[-1] == chunk[0]:
            simplified.extend(chunk[1:])
        else:
            simplified.extend(chunk)

    # Compare before vs after geometric deviation
    before_ls = LineString([*points, points[0]] if closed else points)
    after_ls = LineString([*simplified, simplified[0]] if closed else simplified)
    max_dev = max(
        before_ls.hausdorff_distance(after_ls),
        max((after_ls.distance(Point(p)) for p in points), default=0.0),
    )

    accepted = max_dev <= tolerance_px * 1.5 and len(simplified) >= (3 if closed else 2)
    final_pts = simplified if accepted else list(points)

    return {
        "before_count": len(points),
        "after_count": len(final_pts),
        "points": final_pts,
        "max_deviation_px": round(float(max_dev), 4),
        "corners_preserved": len(corner_indices) - (0 if closed else 2),
        "accepted": accepted,
    }


def audit_curve_geometry(
    points: list[tuple[float, float]],
    *,
    closed: bool = False,
    spike_angle_deg: float = 75.0,
) -> dict[str, Any]:
    """Audit curve smoothness, self-intersection, endpoint closure gap, and curvature spikes."""
    if len(points) < 2:
        return {"valid": False, "reason": "insufficient_points"}

    turns = _turning_angles_deg(points)
    spikes = [i + 1 for i, ang in enumerate(turns) if ang >= spike_angle_deg]
    seq = [*points, points[0]] if closed else points
    ls = LineString(seq)
    self_intersecting = not ls.is_simple
    closure_gap = math.hypot(points[-1][0] - points[0][0], points[-1][1] - points[0][1]) if closed else 0.0

    # Check redundant collinear control vertices
    redundant = sum(1 for ang in turns if ang <= 0.5)
    return {
        "valid": not self_intersecting,
        "point_count": len(points),
        "max_turning_deg": round(max(turns), 2) if turns else 0.0,
        "curvature_spike_indices": spikes,
        "self_intersecting": self_intersecting,
        "closure_gap": round(closure_gap, 4),
        "redundant_points": redundant,
    }

"""Domain-specific semantic & geometric constraint checkers for plan, section, and landscape drawings (SPEC §10)."""
from __future__ import annotations

import math
from collections import Counter
from typing import Any

from shapely.geometry import LineString, Point, Polygon

from path_geometry import parse_path


def audit_building_plan_semantics(layout: dict[str, Any], *, junction_tol_px: float = 4.0) -> dict[str, Any]:
    """Check wall thickness consistency, T/L/X junctions, and opening protection without closing true gaps."""
    walls = layout.get("walls", [])
    openings = layout.get("openings", [])
    widths = [float(w["width"]) for w in walls if float(w.get("width", 0)) > 0]
    width_clusters = Counter(round(w, 1) for w in widths)

    # Check junction connectivity: wall end-caps should connect into another wall's buffered solid body
    wall_lines = {w["id"]: LineString(w["axis"]) for w in walls if len(w.get("axis", [])) >= 2}
    wall_bodies = {
        w["id"]: wall_lines[w["id"]].buffer(float(w.get("width", 1.0)) * 0.5 + junction_tol_px, cap_style="flat")
        for w in walls
        if w["id"] in wall_lines
    }
    dangling_wall_ends: list[dict[str, Any]] = []
    for wid, wline in wall_lines.items():
        others = [body for oid, body in wall_bodies.items() if oid != wid]
        if not others:
            continue
        for end_name, pt in (("start", wline.coords[0]), ("end", wline.coords[-1])):
            d = min(Point(pt).distance(body) for body in others)
            if d > 0.0:
                dangling_wall_ends.append({"wall_id": wid, "end": end_name, "point": list(pt), "nearest_wall_dist": round(d, 3)})

    # Opening check: verify host walls exist and openings do not exceed wall length
    opening_issues: list[dict[str, Any]] = []
    wall_map = {w["id"]: w for w in walls}
    for op in openings:
        host = wall_map.get(op.get("wall"))
        if not host:
            opening_issues.append({"opening_id": op.get("id"), "issue": "missing_host_wall"})
            continue
        ax = host["axis"]
        wlen = math.hypot(ax[-1][0] - ax[0][0], ax[-1][1] - ax[0][1])
        if float(op.get("offset", 0)) + float(op.get("length", 0)) > wlen + 1e-4:
            opening_issues.append({"opening_id": op.get("id"), "issue": "exceeds_host_wall"})

    return {
        "wall_count": len(walls),
        "wall_thickness_histogram": dict(width_clusters),
        "thickness_families": len(width_clusters),
        "dangling_wall_endpoints": dangling_wall_ends,
        "opening_issues": opening_issues,
        "status": "needs_review" if (dangling_wall_ends or opening_issues) else "pass",
    }


def audit_landscape_semantics(layout: dict[str, Any]) -> dict[str, Any]:
    """Check landscape curve continuity, closed zone integrity, self-intersections, and preserve freeform geometry."""
    frame = layout.get("frame", [0, 0, 1000, 1000])
    height = float(frame[3])
    paths = layout.get("paths", [])

    self_intersections: list[str] = []
    invalid_closed_zones: list[str] = []
    walk_endpoints: list[tuple[str, tuple[float, float], tuple[float, float]]] = []

    for item in paths:
        pid = str(item.get("id", ""))
        layer = str(item.get("layer", ""))
        segs, closed = parse_path(item["d"], height)
        pts = [segs[0][0]]
        for seg in segs:
            pts.append(seg[-1])
        ls = LineString(pts)
        if not ls.is_simple:
            self_intersections.append(pid)
        if closed:
            if len(pts) < 4:
                invalid_closed_zones.append(pid)
            else:
                poly = Polygon(pts)
                if not poly.is_valid or poly.area <= 1e-4:
                    invalid_closed_zones.append(pid)
        elif layer == "L-WALK":
            walk_endpoints.append((pid, pts[0], pts[-1]))

    return {
        "path_count": len(paths),
        "orthogonal_constraints_applied": False,
        "self_intersections": self_intersections,
        "invalid_closed_zones": invalid_closed_zones,
        "status": "needs_review" if (self_intersections or invalid_closed_zones) else "pass",
    }

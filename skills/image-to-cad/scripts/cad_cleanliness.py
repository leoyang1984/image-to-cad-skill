"""Independent CAD cleanliness & editability auditor with protected-detail short-segment safety (SPEC §11)."""
from __future__ import annotations

import math
from collections import Counter
from itertools import pairwise
from pathlib import Path
from typing import Any

import ezdxf
from shapely.geometry import LineString, Point

from dxf_readback import readback_dxf_entities

# Protected architectural detail layers where short segments (hinges, window bars, stair treads) are legitimate!
PROTECTED_SHORT_LAYERS = {
    "A-DOOR",
    "A-WINDOW",
    "A-GARAGE-DOOR",
    "A-STAIR",
    "A-OPENING-REVIEW",
    "S-DOOR",
    "S-WINDOW",
    "S-DOOR-PROJECTED",
    "S-STAIR",
    "S-LEVEL",
    "S-GRID",
    "P-DETAIL",
}


def _canon_seg(a: tuple[float, float], b: tuple[float, float], ndigits: int = 3) -> tuple[tuple[float, float], tuple[float, float]]:
    pa = (round(a[0], ndigits), round(a[1], ndigits))
    pb = (round(b[0], ndigits), round(b[1], ndigits))
    return (pa, pb) if pa <= pb else (pb, pa)


def audit_cad_cleanliness(
    dxf_path: Path,
    *,
    short_tol: float = 2.0,
    isolation_gap: float = 8.0,
    allow_hatch: bool = False,
) -> dict[str, Any]:
    """Audit CAD cleanliness independently of visual similarity, distinguishing auto-fixable vs semantic vs manual."""
    doc, entities = readback_dxf_entities(dxf_path)
    msp = doc.modelspace()

    missing_blocks: list[str] = []
    unexpected_hatches: list[str] = []
    undefined_layers: list[str] = []
    defined_layers = {layer.dxf.name for layer in doc.layers}

    for ent in msp:
        kind = ent.dxftype()
        layer = str(ent.dxf.get("layer", "0"))
        if layer not in defined_layers and layer != "0":
            undefined_layers.append(layer)
        if kind == "INSERT" and ent.dxf.name not in doc.blocks:
            missing_blocks.append(str(ent.dxf.name))
        if kind == "HATCH" and not allow_hatch:
            unexpected_hatches.append(str(ent.dxf.get("handle", "")))

    seg_records: list[dict[str, Any]] = []
    dup_counter: Counter[tuple[str, tuple[tuple[float, float], tuple[float, float]]]] = Counter()
    zero_length_ids: list[str] = []
    protected_short_segments: list[dict[str, Any]] = []
    unprotected_short_segments: list[dict[str, Any]] = []
    open_endpoints: list[tuple[str, tuple[float, float], tuple[float, float], float, str]] = []

    for item in entities:
        eid = item.entity_id or item.handle
        layer_u = item.layer.upper()
        for poly in item.polylines:
            seq = [*poly, poly[0]] if item.closed else poly
            if len(seq) < 2:
                zero_length_ids.append(eid)
                continue
            total_len = 0.0
            for a, b in pairwise(seq):
                d = math.hypot(b[0] - a[0], b[1] - a[1])
                total_len += d
                if d <= 1e-4:
                    zero_length_ids.append(eid)
                else:
                    dup_counter[(layer_u, _canon_seg(a, b))] += 1
                    seg_records.append({"id": eid, "layer": layer_u, "a": a, "b": b, "len": d})
                    if d < short_tol:
                        rec = {"entity_id": eid, "layer": item.layer, "length": round(d, 4)}
                        if layer_u in PROTECTED_SHORT_LAYERS:
                            protected_short_segments.append(rec)
                        else:
                            unprotected_short_segments.append(rec)
            if total_len <= 1e-4:
                zero_length_ids.append(eid)
            if not item.closed and len(poly) >= 2:
                open_endpoints.append((eid, poly[0], poly[-1], total_len, layer_u))

    duplicate_count = sum(c - 1 for c in dup_counter.values() if c > 1)

    # Check partial collinear overlaps on the same layer
    overlapping_pairs: list[dict[str, Any]] = []
    by_layer: dict[str, list[dict[str, Any]]] = {}
    for seg in seg_records:
        by_layer.setdefault(seg["layer"], []).append(seg)
    for layer_u, segs in by_layer.items():
        if len(segs) > 400:
            continue
        for i in range(len(segs)):
            s1 = segs[i]
            l1 = LineString([s1["a"], s1["b"]])
            for j in range(i + 1, len(segs)):
                s2 = segs[j]
                if _canon_seg(s1["a"], s1["b"]) == _canon_seg(s2["a"], s2["b"]):
                    continue
                l2 = LineString([s2["a"], s2["b"]])
                inter = l1.intersection(l2)
                if inter.geom_type in {"LineString", "MultiLineString"} and inter.length > 0.25:
                    overlapping_pairs.append({
                        "layer": layer_u,
                        "entity_ids": [s1["id"], s2["id"]],
                        "overlap_length": round(float(inter.length), 3),
                    })

    # Isolated short stray fragments (open paths < 4 * short_tol far from all other endpoints)
    isolated_stray: list[dict[str, Any]] = []
    all_pts = [pt for _, p0, p1, _, _ in open_endpoints for pt in (p0, p1)]
    for idx, (eid, p0, p1, plen, layer_u) in enumerate(open_endpoints):
        if layer_u in PROTECTED_SHORT_LAYERS or plen >= isolation_gap:
            continue
        other_pts = [pt for j, (_, op0, op1, _, _) in enumerate(open_endpoints) if j != idx for pt in (op0, op1)]
        if not other_pts:
            continue
        d0 = min(math.hypot(p0[0] - q[0], p0[1] - q[1]) for q in other_pts)
        d1 = min(math.hypot(p1[0] - q[0], p1[1] - q[1]) for q in other_pts)
        if min(d0, d1) > isolation_gap:
            isolated_stray.append({"entity_id": eid, "layer": layer_u, "length": round(plen, 3), "min_dist": round(min(d0, d1), 3)})

    findings = {
        "auto_fixable": {
            "zero_length_ids": sorted(set(zero_length_ids)),
            "duplicate_segment_count": duplicate_count,
        },
        "semantic_review": {
            "overlapping_collinear_pairs": overlapping_pairs[:20],
            "isolated_stray_fragments": isolated_stray[:20],
            "unprotected_short_segments": unprotected_short_segments[:20],
            "protected_short_segments_ignored": len(protected_short_segments),
        },
        "manual_required": {
            "missing_blocks": sorted(set(missing_blocks)),
            "unexpected_hatches": unexpected_hatches,
            "undefined_layers": sorted(set(undefined_layers)),
        },
    }
    return findings


def safe_clean_dxf(dxf_path: Path, out_path: Path | None = None) -> dict[str, Any]:
    """Deterministically remove ONLY zero-length & exact same-layer duplicates; never delete short segments blindly."""
    doc = ezdxf.readfile(dxf_path)
    msp = doc.modelspace()
    seen_lines: set[tuple[str, tuple[tuple[float, float], tuple[float, float]]]] = set()
    to_delete: list[Any] = []
    removed_zero = 0
    removed_dup = 0

    for ent in list(msp):
        kind = ent.dxftype()
        layer = str(ent.dxf.get("layer", "0")).upper()
        if kind == "LINE":
            p0 = (float(ent.dxf.start.x), float(ent.dxf.start.y))
            p1 = (float(ent.dxf.end.x), float(ent.dxf.end.y))
            if math.hypot(p1[0] - p0[0], p1[1] - p0[1]) <= 1e-4:
                to_delete.append(ent)
                removed_zero += 1
                continue
            key = (layer, _canon_seg(p0, p1))
            if key in seen_lines:
                to_delete.append(ent)
                removed_dup += 1
                continue
            seen_lines.add(key)

    for ent in to_delete:
        msp.delete_entity(ent)

    target = out_path or dxf_path
    doc.saveas(target)
    return {
        "applied": bool(to_delete),
        "removed_zero_length": removed_zero,
        "removed_duplicates": removed_dup,
        "output_dxf": str(target),
    }

"""Image registration, target linework extraction, edge-distance fidelity metrics, and 4-color diff visualization."""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Callable, Iterable

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont
from scipy.optimize import minimize

from dxf_readback import DEFAULT_ANNOTATION_EXCLUDE_LAYERS, render_eval_mask


_CJK_FONT_CANDIDATES = (
    "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/google-noto-cjk/NotoSansCJKsc-Regular.otf",
)
_ASCII_FONT_CANDIDATES = (
    "/usr/share/fonts/TTF/DejaVuSans.ttf",
    "/usr/share/fonts/dejavu/DejaVuSans.ttf",
    "/System/Library/Fonts/Helvetica.ttc",
)


def _select_font(size: int) -> tuple[ImageFont.ImageFont | ImageFont.FreeTypeFont, bool]:
    for path in _CJK_FONT_CANDIDATES:
        if Path(path).is_file():
            try:
                return ImageFont.truetype(path, size), True
            except OSError:
                continue
    for path in _ASCII_FONT_CANDIDATES:
        if Path(path).is_file():
            try:
                return ImageFont.truetype(path, size), False
            except OSError:
                continue
    return ImageFont.load_default(), False


def render_top_bottom_comparison(
    source_bgr: np.ndarray,
    preview_bgr: np.ndarray,
    out_path: Path,
    *,
    top_label: str | None = None,
    bottom_label: str | None = None,
    footer_text: str | None = None,
    max_width: int = 2400,
) -> Path:
    """Render a 1:1 horizontally aligned vertical comparison image (top: original, bottom: CAD)."""
    src_rgb = cv2.cvtColor(source_bgr, cv2.COLOR_BGR2RGB)
    cad_rgb = cv2.cvtColor(preview_bgr, cv2.COLOR_BGR2RGB)
    src_pil = Image.fromarray(src_rgb)
    cad_pil = Image.fromarray(cad_rgb)

    target_w = min(max_width, max(src_pil.width, cad_pil.width))
    src_h = max(1, round(src_pil.height * target_w / max(1, src_pil.width)))
    cad_h = max(1, round(cad_pil.height * target_w / max(1, cad_pil.width)))
    src_rs = src_pil.resize((target_w, src_h), Image.Resampling.LANCZOS)
    cad_rs = cad_pil.resize((target_w, cad_h), Image.Resampling.LANCZOS)

    font_hdr, has_cjk = _select_font(20)
    font_foot, _ = _select_font(16)
    pad_x = 32
    top_bar_h = 50
    mid_bar_h = 56
    foot_h = 40 if footer_text else 20

    t_label = top_label or (f"原图（{src_pil.width}x{src_pil.height}）" if has_cjk else f"ORIGINAL SOURCE ({src_pil.width}x{src_pil.height})")
    b_label = bottom_label or ("识别重构 CAD 预览" if has_cjk else "RECOGNIZED CAD PREVIEW")
    if not has_cjk:
        if top_label and any(ord(c) > 127 for c in top_label):
            t_label = f"ORIGINAL SOURCE ({src_pil.width}x{src_pil.height})"
        if bottom_label and any(ord(c) > 127 for c in bottom_label):
            b_label = "RECOGNIZED CAD PREVIEW"
        if footer_text and any(ord(c) > 127 for c in footer_text):
            footer_text = None

    canvas_w = target_w + 2 * pad_x
    canvas_h = top_bar_h + src_h + mid_bar_h + cad_h + foot_h
    canvas = Image.new("RGB", (canvas_w, canvas_h), (248, 249, 251))
    draw = ImageDraw.Draw(canvas)

    draw.rectangle([0, 0, canvas_w, top_bar_h], fill=(32, 38, 46))
    draw.text((pad_x, 12), t_label, fill=(245, 247, 250), font=font_hdr)
    canvas.paste(src_rs, (pad_x, top_bar_h))
    draw.rectangle([pad_x - 1, top_bar_h - 1, pad_x + target_w, top_bar_h + src_h], outline=(205, 210, 218), width=2)

    y_mid = top_bar_h + src_h
    draw.rectangle([0, y_mid, canvas_w, y_mid + mid_bar_h], fill=(238, 242, 246))
    draw.line([(0, y_mid + 1), (canvas_w, y_mid + 1)], fill=(180, 190, 204), width=2)
    draw.text((pad_x, y_mid + 16), b_label, fill=(24, 32, 42), font=font_hdr)

    y_bot = y_mid + mid_bar_h
    canvas.paste(cad_rs, (pad_x, y_bot))
    draw.rectangle([pad_x - 1, y_bot - 1, pad_x + target_w, y_bot + cad_h], outline=(205, 210, 218), width=2)

    if footer_text:
        draw.text((pad_x, y_bot + cad_h + 10), footer_text, fill=(90, 98, 110), font=font_foot)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_path, quality=95)
    return out_path


def render_grid_reference(
    source_bgr: np.ndarray,
    out_path: Path,
    *,
    step_px: int = 50,
    major_step_px: int = 100,
) -> Path:
    """Save a coordinate-labeled grid overlay on top of source_bgr for screenshot-guided refinement."""
    h, w = source_bgr.shape[:2]
    grid = source_bgr.copy()
    for x in range(0, w, max(10, step_px)):
        is_major = x % major_step_px == 0
        col = (255, 190, 120) if is_major else (238, 228, 215)
        cv2.line(grid, (x, 0), (x, h - 1), col, 1)
        if is_major:
            cv2.putText(grid, str(x), (x + 2, 14), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (200, 60, 0), 1, cv2.LINE_AA)
            cv2.putText(grid, str(x), (x + 2, h - 5), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (200, 60, 0), 1, cv2.LINE_AA)
    for y in range(0, h, max(10, step_px)):
        is_major = y % major_step_px == 0
        col = (255, 190, 120) if is_major else (238, 228, 215)
        cv2.line(grid, (0, y), (w - 1, y), col, 1)
        if is_major:
            cv2.putText(grid, str(y), (3, y + 13), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (200, 60, 0), 1, cv2.LINE_AA)
            cv2.putText(grid, str(y), (max(3, w - 34), y + 13), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (200, 60, 0), 1, cv2.LINE_AA)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(out_path), grid)
    return out_path


def extract_target_linework(
    source_bgr: np.ndarray,
    *,
    suppress_color_fills: bool = True,
    keep_dark_ink_only: bool = False,
) -> dict[str, Any]:
    """Extract clean target linework mask from source image and verify retention of strong source edges."""
    h, w = source_bgr.shape[:2]
    gray = cv2.cvtColor(source_bgr, cv2.COLOR_BGR2GRAY)
    hsv = cv2.cvtColor(source_bgr, cv2.COLOR_BGR2HSV)

    # Strong high-contrast structural edges for self-check (SPEC §8.3)
    # High hysteresis thresholds focus on strong architectural ink rather than faint fills/grids.
    raw_canny = (cv2.Canny(gray, 140, 260) > 0).astype(np.uint8)

    if suppress_color_fills:
        # Neutral / low-saturation dark lines vs colored room fills, soft shadows, and light grid textures
        sat = hsv[:, :, 1]
        val = hsv[:, :, 2]
        has_dark_ink = float(np.mean(gray < 110)) > 0.003
        if has_dark_ink:
            ink = (gray < 135) & (sat < 85)
        else:
            neutral_dark = (val < 185) & (sat < 65)
            adaptive = cv2.adaptiveThreshold(
                gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 25, 10
            ) > 0
            ink = neutral_dark | (adaptive & (sat < 85))
    else:
        median_luma = float(np.median(gray))
        if median_luma > 230.0:
            ink = gray < 205
        else:
            ink = cv2.adaptiveThreshold(
                gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 25, 8
            ) > 0

    ink_u8 = (ink.astype(np.uint8)) * 255
    # Extract clean edge skeleton/boundary of target ink so thick walls compare fairly on edges
    edge_u8 = cv2.Canny(ink_u8, 50, 150)
    # Also include thin 1-2px strokes directly where Canny may double-trace or miss 1px lines
    thin_ink = cv2.morphologyEx(ink_u8, cv2.MORPH_GRADIENT, np.ones((3, 3), np.uint8))
    target_edges = ((edge_u8 > 0) | (thin_ink > 0)).astype(np.uint8) * 255

    # Verify target_linework did not drop strong structural edges from original image
    raw_count = int(np.count_nonzero(raw_canny))
    if raw_count > 0:
        dilated_target = cv2.dilate(target_edges, np.ones((5, 5), np.uint8))
        retained = int(np.count_nonzero((raw_canny > 0) & (dilated_target > 0)))
        retention_ratio = float(retained / raw_count)
    else:
        retention_ratio = 1.0

    return {
        "target_ink_mask": ink_u8,
        "target_edge_mask": target_edges,
        "raw_source_edge_mask": (raw_canny * 255).astype(np.uint8),
        "raw_source_edge_pixels": raw_count,
        "target_edge_pixels": int(np.count_nonzero(target_edges)),
        "target_retention_ratio": round(retention_ratio, 4),
        "retention_warning": retention_ratio < 0.72,
    }


def _edges_from_binary_mask(mask_u8: np.ndarray) -> np.ndarray:
    binary = (mask_u8 > 0).astype(np.uint8) * 255
    grad = cv2.morphologyEx(binary, cv2.MORPH_GRADIENT, np.ones((3, 3), np.uint8))
    edges = ((grad > 0) | (cv2.Canny(binary, 50, 150) > 0)).astype(np.uint8) * 255
    return edges


def _compute_edge_metrics(
    target_edges: np.ndarray,
    cad_edges: np.ndarray,
    *,
    tolerance_px: float,
    scale_per_px: float | None = None,
    units: str | None = None,
) -> dict[str, Any]:
    t_pts = target_edges > 0
    c_pts = cad_edges > 0
    t_count = int(np.count_nonzero(t_pts))
    c_count = int(np.count_nonzero(c_pts))

    if t_count == 0 or c_count == 0:
        return {
            "target_edge_pixels": t_count,
            "cad_edge_pixels": c_count,
            "tolerance_px": round(tolerance_px, 3),
            "edge_recall": 0.0,
            "edge_precision": 0.0,
            "edge_f1": 0.0,
            "chamfer_cad_to_target_px": None,
            "chamfer_target_to_cad_px": None,
            "chamfer_bidirectional_px": None,
            "median_edge_distance_px": None,
            "p95_cad_to_target_px": None,
            "p95_target_to_cad_px": None,
            "p95_edge_distance_px": None,
            "dist_to_target": None,
            "dist_to_cad": None,
        }

    dist_to_target = cv2.distanceTransform((~t_pts).astype(np.uint8), cv2.DIST_L2, 3)
    dist_to_cad = cv2.distanceTransform((~c_pts).astype(np.uint8), cv2.DIST_L2, 3)

    d_c2t = dist_to_target[c_pts]
    d_t2c = dist_to_cad[t_pts]

    precision = float(np.mean(d_c2t <= tolerance_px))
    recall = float(np.mean(d_t2c <= tolerance_px))
    f1 = (2.0 * precision * recall / (precision + recall)) if (precision + recall) > 1e-9 else 0.0

    chamfer_c2t = float(np.mean(d_c2t))
    chamfer_t2c = float(np.mean(d_t2c))
    chamfer_bi = 0.5 * (chamfer_c2t + chamfer_t2c)

    p95_c2t = float(np.percentile(d_c2t, 95))
    p95_t2c = float(np.percentile(d_t2c, 95))
    p95_bi = max(p95_c2t, p95_t2c)
    median_bi = 0.5 * (float(np.median(d_c2t)) + float(np.median(d_t2c)))

    result: dict[str, Any] = {
        "target_edge_pixels": t_count,
        "cad_edge_pixels": c_count,
        "tolerance_px": round(float(tolerance_px), 3),
        "edge_recall": round(recall, 4),
        "edge_precision": round(precision, 4),
        "edge_f1": round(f1, 4),
        "chamfer_cad_to_target_px": round(chamfer_c2t, 3),
        "chamfer_target_to_cad_px": round(chamfer_t2c, 3),
        "chamfer_bidirectional_px": round(chamfer_bi, 3),
        "median_edge_distance_px": round(median_bi, 3),
        "p95_cad_to_target_px": round(p95_c2t, 3),
        "p95_target_to_cad_px": round(p95_t2c, 3),
        "p95_edge_distance_px": round(p95_bi, 3),
        "dist_to_target": dist_to_target,
        "dist_to_cad": dist_to_cad,
    }
    if scale_per_px is not None and scale_per_px > 0 and units:
        result["physical_units"] = units
        result["scale_per_px"] = float(scale_per_px)
        result["chamfer_bidirectional_units"] = round(chamfer_bi * float(scale_per_px), 3)
        result["p95_edge_distance_units"] = round(p95_bi * float(scale_per_px), 3)
    return result


def _similarity_matrix(dx: float, dy: float, theta_deg: float, scale: float, center: tuple[float, float]) -> np.ndarray:
    cx, cy = center
    rad = math.radians(theta_deg)
    ca = math.cos(rad) * scale
    sa = math.sin(rad) * scale
    tx = (1.0 - ca) * cx + sa * cy + dx
    ty = -sa * cx + (1.0 - ca) * cy + dy
    return np.array([[ca, -sa, tx], [sa, ca, ty]], dtype=np.float64)


def _fit_similarity_from_anchors(
    cad_pts: np.ndarray,
    src_pts: np.ndarray,
    *,
    scale_locked: bool,
) -> tuple[np.ndarray, float, float, tuple[float, float]]:
    mat, _ = cv2.estimateAffinePartial2D(cad_pts, src_pts, method=cv2.RANSAC, ransacReprojThreshold=4.0)
    if mat is None:
        raise ValueError("Failed to estimate similarity transform from anchor points")
    a, b = float(mat[0, 0]), float(mat[0, 1])
    est_scale = math.hypot(a, b)
    theta_deg = math.degrees(math.atan2(float(mat[1, 0]), a))
    if scale_locked and est_scale > 1e-6:
        # Enforce rigid SE(2) when engineering scale is calibrated
        mat[:2, :2] /= est_scale
        cad_mean = cad_pts.mean(axis=0)
        src_mean = src_pts.mean(axis=0)
        rotated = mat[:2, :2] @ cad_mean
        mat[:, 2] = src_mean - rotated
        est_scale = 1.0
    return mat, theta_deg, est_scale, (float(mat[0, 2]), float(mat[1, 2]))


def _optimize_similarity_chamfer(
    cad_edges: np.ndarray,
    target_edges: np.ndarray,
    *,
    scale_locked: bool,
) -> tuple[np.ndarray, dict[str, Any]]:
    h, w = target_edges.shape[:2]
    center = (w / 2.0, h / 2.0)
    ys, xs = np.nonzero(cad_edges > 0)
    if len(xs) == 0 or np.count_nonzero(target_edges > 0) == 0:
        return np.array([[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]], dtype=np.float64), {
            "dx": 0.0, "dy": 0.0, "theta_deg": 0.0, "scale": 1.0
        }

    # Subsample CAD edge pixels deterministically for fast registration optimization
    stride = max(1, len(xs) // 2500)
    pts_x = xs[::stride].astype(np.float64)
    pts_y = ys[::stride].astype(np.float64)
    pts_hom = np.vstack([pts_x, pts_y, np.ones_like(pts_x)])

    dist_map = cv2.distanceTransform((target_edges == 0).astype(np.uint8), cv2.DIST_L2, 3)

    def objective(params: np.ndarray) -> float:
        dx, dy, theta_deg = float(params[0]), float(params[1]), float(params[2])
        scale = 1.0 if scale_locked else float(params[3])
        if abs(dx) > w * 0.15 or abs(dy) > h * 0.15 or abs(theta_deg) > 15.0:
            return 1e6
        if not scale_locked and not (0.85 <= scale <= 1.15):
            return 1e6
        mat = _similarity_matrix(dx, dy, theta_deg, scale, center)
        proj = mat @ pts_hom
        px = np.rint(proj[0]).astype(np.int32)
        py = np.rint(proj[1]).astype(np.int32)
        in_bounds = (px >= 0) & (px < w) & (py >= 0) & (py < h)
        if np.count_nonzero(in_bounds) < 0.25 * len(px):
            return 1e5
        oob_penalty = float(np.count_nonzero(~in_bounds)) * 40.0
        d_vals = dist_map[py[in_bounds], px[in_bounds]]
        # Robust truncated Huber-like chamfer cost
        cost = float(np.mean(np.minimum(d_vals, 25.0))) + oob_penalty / len(px)
        return cost

    # Coarse angle sweep (-6 to +6 deg) to escape local minima on tilted scans
    best_x = np.array([0.0, 0.0, 0.0] if scale_locked else [0.0, 0.0, 0.0, 1.0], dtype=np.float64)
    best_cost = objective(best_x)
    for ang in (-4.0, -2.0, -1.0, 0.0, 1.0, 2.0, 4.0):
        cand = np.array([0.0, 0.0, ang] if scale_locked else [0.0, 0.0, ang, 1.0], dtype=np.float64)
        c = objective(cand)
        if c < best_cost:
            best_cost = c
            best_x = cand

    res = minimize(objective, best_x, method="Powell", options={"maxiter": 180, "xtol": 1e-2, "ftol": 1e-3})
    opt = res.x if res.fun < best_cost else best_x
    dx, dy, theta_deg = float(opt[0]), float(opt[1]), float(opt[2])
    scale = 1.0 if scale_locked else float(opt[3])
    mat = _similarity_matrix(dx, dy, theta_deg, scale, center)
    return mat, {
        "dx": round(dx, 3),
        "dy": round(dy, 3),
        "theta_deg": round(theta_deg, 3),
        "scale": round(scale, 5),
    }


def _grid_local_errors(
    target_edges: np.ndarray,
    cad_edges: np.ndarray,
    dist_to_target: np.ndarray | None,
    dist_to_cad: np.ndarray | None,
    *,
    tolerance_px: float,
    cols: int = 6,
    rows: int = 4,
) -> list[dict[str, Any]]:
    if dist_to_target is None or dist_to_cad is None:
        return []
    h, w = target_edges.shape[:2]
    cw = max(1, math.ceil(w / cols))
    ch = max(1, math.ceil(h / rows))
    regions: list[dict[str, Any]] = []
    for r in range(rows):
        for c in range(cols):
            x1, y1 = c * cw, r * ch
            x2, y2 = min(w, (c + 1) * cw), min(h, (r + 1) * ch)
            if x2 <= x1 or y2 <= y1:
                continue
            t_sub = target_edges[y1:y2, x1:x2] > 0
            c_sub = cad_edges[y1:y2, x1:x2] > 0
            tc = int(np.count_nonzero(t_sub))
            cc = int(np.count_nonzero(c_sub))
            if tc == 0 and cc == 0:
                continue
            miss_px = int(np.count_nonzero(dist_to_cad[y1:y2, x1:x2][t_sub] > tolerance_px)) if tc else 0
            extra_px = int(np.count_nonzero(dist_to_target[y1:y2, x1:x2][c_sub] > tolerance_px)) if cc else 0
            miss_ratio = miss_px / max(1, tc)
            extra_ratio = extra_px / max(1, cc)
            local_p95 = max(
                float(np.percentile(dist_to_cad[y1:y2, x1:x2][t_sub], 95)) if tc else 0.0,
                float(np.percentile(dist_to_target[y1:y2, x1:x2][c_sub], 95)) if cc else 0.0,
            )
            severity_score = miss_px + extra_px + 5.0 * local_p95
            if miss_px > 0 or extra_px > 0:
                regions.append({
                    "cell": [r, c],
                    "bbox_px": [x1, y1, x2, y2],
                    "target_edge_pixels": tc,
                    "cad_edge_pixels": cc,
                    "missing_pixels": miss_px,
                    "extra_pixels": extra_px,
                    "missing_ratio": round(miss_ratio, 4),
                    "extra_ratio": round(extra_ratio, 4),
                    "local_p95_px": round(local_p95, 3),
                    "score": round(severity_score, 2),
                })
    regions.sort(key=lambda item: -item["score"])
    return regions[:8]


def _render_visual_bundle(
    source_bgr: np.ndarray,
    cad_mask_reg: np.ndarray,
    target_edges: np.ndarray,
    cad_edges_reg: np.ndarray,
    reg_metrics: dict[str, Any],
    local_regions: list[dict[str, Any]],
    out_dir: Path,
    *,
    tolerance_px: float,
) -> dict[str, str]:
    out_dir.mkdir(parents=True, exist_ok=True)
    h, w = source_bgr.shape[:2]

    # 1. Side-by-side
    cad_bgr = np.full((h, w, 3), 255, dtype=np.uint8)
    cad_bgr[cad_mask_reg > 0] = (30, 30, 30)
    side = np.hstack([source_bgr, cad_bgr])
    side_path = out_dir / "comparison-side-by-side.png"
    cv2.imwrite(str(side_path), side)

    # 2. Semi-transparent overlay
    overlay = (source_bgr.astype(np.float32) * 0.60 + 255.0 * 0.40).astype(np.uint8)
    overlay[cad_mask_reg > 0] = (34, 160, 58)
    overlay_path = out_dir / "comparison-overlay.png"
    cv2.imwrite(str(overlay_path), overlay)

    # 3. 4-color difference map (SPEC §8.5):
    # Green = matched, Red = missing, Blue = extra, Orange = shifted beyond strict tolerance
    diff = np.full((h, w, 3), 255, dtype=np.uint8)
    dist_t = reg_metrics.get("dist_to_target")
    dist_c = reg_metrics.get("dist_to_cad")
    t_pts = target_edges > 0
    c_pts = cad_edges_reg > 0

    if dist_t is not None and dist_c is not None:
        strict_tol = max(1.0, tolerance_px * 0.5)
        matched_t = t_pts & (dist_c <= strict_tol)
        matched_c = c_pts & (dist_t <= strict_tol)
        shifted_t = t_pts & (dist_c > strict_tol) & (dist_c <= tolerance_px * 2.0)
        shifted_c = c_pts & (dist_t > strict_tol) & (dist_t <= tolerance_px * 2.0)
        missing_t = t_pts & (dist_c > tolerance_px * 2.0)
        extra_c = c_pts & (dist_t > tolerance_px * 2.0)

        diff[missing_t] = (40, 40, 225)     # Red: missing
        diff[extra_c] = (225, 110, 30)      # Blue: extra
        diff[shifted_t | shifted_c] = (20, 145, 245)  # Orange: shifted
        diff[matched_t | matched_c] = (34, 165, 58)   # Green: matched

    cv2.putText(
        diff,
        "Green: Match | Red: Missing | Blue: Extra | Orange: Shifted",
        (12, 24),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.55,
        (40, 40, 40),
        1,
        cv2.LINE_AA,
    )
    diff_path = out_dir / "comparison-diff.png"
    cv2.imwrite(str(diff_path), diff)

    # 4. Local error heatmap
    heat_canvas = (source_bgr.astype(np.float32) * 0.45 + 255.0 * 0.55).astype(np.uint8)
    if dist_t is not None and dist_c is not None:
        err_field = np.zeros((h, w), dtype=np.float32)
        err_field[t_pts] = np.maximum(err_field[t_pts], dist_c[t_pts])
        err_field[c_pts] = np.maximum(err_field[c_pts], dist_t[c_pts])
        err_dilated = cv2.dilate(err_field, np.ones((7, 7), np.uint8))
        norm_err = np.clip(err_dilated / max(tolerance_px * 4.0, 1.0) * 255.0, 0, 255).astype(np.uint8)
        heat = cv2.applyColorMap(norm_err, cv2.COLORMAP_JET)
        active = norm_err > 12
        heat_canvas[active] = (
            heat_canvas[active].astype(np.float32) * 0.35 + heat[active].astype(np.float32) * 0.65
        ).astype(np.uint8)
    heat_path = out_dir / "comparison-heatmap.png"
    cv2.imwrite(str(heat_path), heat_canvas)

    # 5. Top-bottom 1:1 horizontally aligned visual comparison
    tb_path = out_dir / "comparison-top-bottom.png"
    f1_val = reg_metrics.get("edge_f1", "—")
    prec_val = reg_metrics.get("edge_precision", "—")
    chamfer_val = reg_metrics.get("chamfer_bidirectional_px", "—")
    render_top_bottom_comparison(
        source_bgr,
        cad_bgr,
        tb_path,
        footer_text=f"1:1 Aligned | Edge Precision: {prec_val} | Edge F1: {f1_val} | Bidirectional Chamfer: {chamfer_val} px",
    )

    artifacts = {
        "side_by_side_png": str(side_path),
        "top_bottom_png": str(tb_path),
        "overlay_png": str(overlay_path),
        "diff_png": str(diff_path),
        "heatmap_png": str(heat_path),
    }

    # 5. Up to 3 highest-error region crops
    for idx, region in enumerate(local_regions[:3], 1):
        x1, y1, x2, y2 = region["bbox_px"]
        pad = 16
        cx1, cy1 = max(0, x1 - pad), max(0, y1 - pad)
        cx2, cy2 = min(w, x2 + pad), min(h, y2 + pad)
        crop = diff[cy1:cy2, cx1:cx2]
        crop_path = out_dir / f"crop-issue-{idx}.png"
        cv2.imwrite(str(crop_path), crop)
        artifacts[f"issue_crop_{idx}_png"] = str(crop_path)

    return artifacts


def evaluate_dxf_fidelity(
    source_image_path: Path,
    dxf_path: Path,
    output_dir: Path,
    *,
    dxf_to_px: Callable[[tuple[float, float]], tuple[float, float]] | None = None,
    calibration: dict[str, Any] | None = None,
    registration_mode: str = "auto",
    anchors: dict[str, Any] | None = None,
    allow_perspective: bool = False,
    suppress_color_fills: bool = True,
    tolerance_px: float | None = None,
    exclude_layers: Iterable[str] | None = None,
) -> dict[str, Any]:
    """Evaluate geometric fidelity of a saved DXF against its source image."""
    src_bgr = cv2.imread(str(source_image_path), cv2.IMREAD_COLOR)
    if src_bgr is None:
        raise ValueError(f"Cannot read source image: {source_image_path}")
    h, w = src_bgr.shape[:2]

    tol = float(tolerance_px) if tolerance_px is not None else max(2.5, round(0.0035 * min(w, h), 2))
    target_info = extract_target_linework(src_bgr, suppress_color_fills=suppress_color_fills)
    target_edges = target_info["target_edge_mask"]

    readback = render_eval_mask(
        dxf_path,
        (w, h),
        dxf_to_px=dxf_to_px,
        calibration=calibration,
        exclude_layers=DEFAULT_ANNOTATION_EXCLUDE_LAYERS if exclude_layers is None else exclude_layers,
        stroke_px=2,
    )
    cad_mask_raw = readback["mask"]
    cad_edges_raw = _edges_from_binary_mask(cad_mask_raw)

    scale_per_px = float(calibration["scale_per_px"]) if calibration and calibration.get("scale_per_px") else None
    units = str(calibration["units"]) if calibration and calibration.get("units") else None
    scale_locked = bool(scale_per_px is not None)

    raw_metrics = _compute_edge_metrics(
        target_edges,
        cad_edges_raw,
        tolerance_px=tol,
        scale_per_px=scale_per_px,
        units=units,
    )

    # Registration step
    reg_applied = False
    reg_method = "identity"
    reg_params: dict[str, Any] = {"dx": 0.0, "dy": 0.0, "theta_deg": 0.0, "scale": 1.0}
    matrix_3x3: list[list[float]] = [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]]
    cad_mask_reg = cad_mask_raw
    cad_edges_reg = cad_edges_raw

    if registration_mode == "homography":
        if not allow_perspective or not anchors:
            raise ValueError("homography registration requires allow_perspective=True and explicit anchors")
        src_pts = np.asarray(anchors["source_points"], dtype=np.float32)
        cad_pts = np.asarray(anchors["cad_points"], dtype=np.float32)
        H, _ = cv2.findHomography(cad_pts, src_pts, cv2.RANSAC, 4.0)
        if H is None:
            raise ValueError("Failed to compute homography matrix")
        cad_mask_reg = cv2.warpPerspective(cad_mask_raw, H, (w, h), flags=cv2.INTER_NEAREST, borderValue=0)
        cad_edges_reg = _edges_from_binary_mask(cad_mask_reg)
        reg_applied = True
        reg_method = "homography_explicit"
        matrix_3x3 = H.tolist()
    elif anchors and anchors.get("source_points") and anchors.get("cad_points"):
        src_pts = np.asarray(anchors["source_points"], dtype=np.float32)
        cad_pts = np.asarray(anchors["cad_points"], dtype=np.float32)
        M, theta_deg, est_scale, (tx, ty) = _fit_similarity_from_anchors(cad_pts, src_pts, scale_locked=scale_locked)
        cad_mask_reg = cv2.warpAffine(cad_mask_raw, M, (w, h), flags=cv2.INTER_NEAREST, borderValue=0)
        cad_edges_reg = _edges_from_binary_mask(cad_mask_reg)
        reg_applied = True
        reg_method = "rigid_anchors" if scale_locked else "similarity_anchors"
        reg_params = {"dx": round(tx, 3), "dy": round(ty, 3), "theta_deg": round(theta_deg, 3), "scale": round(est_scale, 5)}
        matrix_3x3 = [M[0].tolist(), M[1].tolist(), [0.0, 0.0, 1.0]]
    elif registration_mode in {"auto", "similarity"}:
        # Only run automatic similarity/rigid alignment if raw alignment isn't already near-exact
        raw_chamfer = raw_metrics.get("chamfer_bidirectional_px")
        if raw_chamfer is not None and (registration_mode == "similarity" or raw_chamfer > 1.2):
            M, reg_params = _optimize_similarity_chamfer(cad_edges_raw, target_edges, scale_locked=scale_locked)
            cand_mask = cv2.warpAffine(cad_mask_raw, M, (w, h), flags=cv2.INTER_NEAREST, borderValue=0)
            cand_edges = _edges_from_binary_mask(cand_mask)
            cand_metrics = _compute_edge_metrics(target_edges, cand_edges, tolerance_px=tol)
            cand_chamfer = cand_metrics.get("chamfer_bidirectional_px")
            if cand_chamfer is not None and cand_chamfer < raw_chamfer * 0.95:
                cad_mask_reg = cand_mask
                cad_edges_reg = cand_edges
                reg_applied = True
                reg_method = "rigid_chamfer" if scale_locked else "similarity_chamfer"
                matrix_3x3 = [M[0].tolist(), M[1].tolist(), [0.0, 0.0, 1.0]]

    reg_metrics = (
        _compute_edge_metrics(
            target_edges,
            cad_edges_reg,
            tolerance_px=tol,
            scale_per_px=scale_per_px,
            units=units,
        )
        if reg_applied
        else raw_metrics
    )

    local_regions = _grid_local_errors(
        target_edges,
        cad_edges_reg,
        reg_metrics.get("dist_to_target"),
        reg_metrics.get("dist_to_cad"),
        tolerance_px=tol,
    )
    artifacts = _render_visual_bundle(
        src_bgr,
        cad_mask_reg,
        target_edges,
        cad_edges_reg,
        reg_metrics,
        local_regions,
        output_dir,
        tolerance_px=tol,
    )

    # Strip large numpy distance maps from serializable summary
    clean_raw = {k: v for k, v in raw_metrics.items() if k not in {"dist_to_target", "dist_to_cad"}}
    clean_reg = {k: v for k, v in reg_metrics.items() if k not in {"dist_to_target", "dist_to_cad"}}

    return {
        "image_size_px": [w, h],
        "target_extraction": {
            "raw_source_edge_pixels": target_info["raw_source_edge_pixels"],
            "target_edge_pixels": target_info["target_edge_pixels"],
            "target_retention_ratio": target_info["target_retention_ratio"],
            "retention_warning": target_info["retention_warning"],
        },
        "readback": {
            "entity_count": readback["entity_count"],
            "segment_count": readback["segment_count"],
            "layers_rendered": readback["layers_rendered"],
            "dxf_units": readback["dxf_units"],
        },
        "registration": {
            "method": reg_method,
            "applied": reg_applied,
            "scale_locked": scale_locked,
            "params": reg_params,
            "matrix_3x3": matrix_3x3,
        },
        "raw_metrics": clean_raw,
        "registered_metrics": clean_reg,
        "local_error_regions": local_regions,
        "artifacts": artifacts,
        "note": "Visual similarity metrics assess geometric linework alignment, not verified physical engineering dimensions.",
    }

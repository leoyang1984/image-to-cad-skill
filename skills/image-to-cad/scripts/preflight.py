"""Input quality preflight, clutter/skew estimation, and processing route recommendation."""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from jsonschema import validate as jsonschema_validate

from image_input import load_image

PREFLIGHT_SCHEMA = Path(__file__).resolve().parents[3] / "schemas" / "preflight_report.schema.json"
PROFILES = {"strict-dimensioned", "general", "hybrid", "visual-trace", "geometry-only"}
ROUTES = {
    "direct_geometric_reconstruction",
    "image_vectorization",
    "architectural_semantic_reconstruction",
    "linework_cleanup_then_reconstruction",
    "dimension_driven_reconstruction",
    "hybrid_reconstruction",
    "manual_input_required",
}


def _estimate_skew_and_perspective(gray: np.ndarray, w: int, h: int) -> tuple[float, float]:
    min_len = max(24.0, min(w, h) * 0.08)
    lsd = cv2.createLineSegmentDetector(0)
    raw = lsd.detect(gray)[0]
    if raw is None or len(raw) < 3:
        return 0.0, 0.0
    small_tilts: list[float] = []
    non_ortho_count = 0
    total = 0
    for seg in raw[:, 0, :]:
        x1, y1, x2, y2 = [float(v) for v in seg]
        dx, dy = x2 - x1, y2 - y1
        if math.hypot(dx, dy) < min_len:
            continue
        total += 1
        ang = math.degrees(math.atan2(dy, dx)) % 180.0
        d_h = ang if ang <= 90.0 else ang - 180.0
        d_v = ang - 90.0
        nearest = d_h if abs(d_h) <= abs(d_v) else d_v
        if abs(nearest) <= 10.0:
            small_tilts.append(nearest)
        else:
            non_ortho_count += 1
    skew_deg = float(np.median(small_tilts)) if len(small_tilts) >= 2 else 0.0
    perspective_risk = float(non_ortho_count / max(1, total))
    return round(skew_deg, 3), round(perspective_risk, 4)


def run_preflight(
    source_path: Path,
    *,
    drawing_type: str = "auto",
    profile: str = "general",
    layout_data: dict[str, Any] | None = None,
    calibration: dict[str, Any] | None = None,
    page: int = 1,
    dpi: int = 200,
    min_short_edge: int = 240,
    output_path: Path | None = None,
) -> dict[str, Any]:
    """Inspect source image readability, skew, interference, and scale evidence before conversion."""
    if profile not in PROFILES:
        raise ValueError(f"Unsupported profile: {profile}")

    warnings: list[str] = []
    blocking_issues: list[str] = []
    detected_issues: list[str] = []
    preprocessing_required: list[str] = []

    if not source_path.is_file():
        blocking_issues.append(f"Source file not found: {source_path}")
        report = {
            "schema_version": "1.0",
            "drawing_type": drawing_type,
            "input_quality": {"readable": False},
            "detected_issues": ["missing_input"],
            "scale_evidence": {"has_calibration": False, "units": "uncalibrated"},
            "recommended_route": "manual_input_required",
            "preprocessing_required": [],
            "warnings": warnings,
            "blocking_issues": blocking_issues,
        }
        if output_path is not None:
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return report

    try:
        bgr, meta = load_image(source_path, page=page, dpi=dpi)
    except Exception as exc:
        blocking_issues.append(f"Unreadable input image/PDF: {exc}")
        report = {
            "schema_version": "1.0",
            "drawing_type": drawing_type,
            "input_quality": {"readable": False},
            "detected_issues": ["unreadable_input"],
            "scale_evidence": {"has_calibration": False, "units": "uncalibrated"},
            "recommended_route": "manual_input_required",
            "preprocessing_required": [],
            "warnings": warnings,
            "blocking_issues": blocking_issues,
        }
        if output_path is not None:
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return report

    h, w = bgr.shape[:2]
    short_edge = min(w, h)
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)

    contrast_std = float(gray.std())
    blur_var = float(cv2.Laplacian(gray, cv2.CV_64F).var())
    edges = cv2.Canny(gray, 55, 165)
    line_density = float(np.mean(edges > 0))
    color_fill_ratio = float(np.mean((hsv[:, :, 1] > 35) & (hsv[:, :, 2] > 120)))
    midtone_clutter_ratio = float(np.mean((gray >= 115) & (gray <= 235)))
    dark_ink_ratio = float(np.mean(gray < 115))

    # Border clipping check: foreground ink touching extreme 2px frame
    border_ink = np.concatenate([
        gray[:2, :].ravel(),
        gray[-2:, :].ravel(),
        gray[:, :2].ravel(),
        gray[:, -2:].ravel(),
    ])
    border_ink_ratio = float(np.mean(border_ink < 140))

    skew_deg, perspective_risk = _estimate_skew_and_perspective(gray, w, h)

    if short_edge < 120:
        detected_issues.append("resolution_critically_low")
        blocking_issues.append(f"Image short edge ({short_edge} px) is below minimum 120 px.")
    elif short_edge < min_short_edge:
        detected_issues.append("low_resolution")
        warnings.append(f"Low resolution (short edge {short_edge} px < {min_short_edge} px).")

    if contrast_std < 5.0 and dark_ink_ratio < 0.001:
        detected_issues.append("blank_or_uniform_image")
        blocking_issues.append("Image appears blank or lacks foreground contrast.")
    elif contrast_std < 18.0:
        detected_issues.append("low_contrast")
        warnings.append(f"Low global contrast (std={contrast_std:.1f}).")
        preprocessing_required.append("contrast_normalization")

    if blur_var < 12.0 and dark_ink_ratio > 0.002:
        detected_issues.append("severely_blurred")
        blocking_issues.append(f"Image is severely blurred (Laplacian variance={blur_var:.1f}).")
    elif blur_var < 45.0:
        detected_issues.append("moderate_blur")
        warnings.append(f"Moderate blur detected (Laplacian variance={blur_var:.1f}).")

    if abs(skew_deg) >= 0.5:
        detected_issues.append("image_skew")
        warnings.append(f"Detected global tilt of {skew_deg:+.2f} deg.")
        preprocessing_required.append("deskew_or_registration")

    if border_ink_ratio > 0.08:
        detected_issues.append("border_clipping_risk")
        warnings.append("Foreground linework touches image borders; check for cropped walls/elements.")

    if color_fill_ratio > 0.08 or midtone_clutter_ratio > 0.25:
        detected_issues.append("fill_or_texture_interference")
        warnings.append("Significant colored fills, shading, or midtone clutter detected.")
        preprocessing_required.append("color_fill_and_clutter_suppression")

    if line_density > 0.14:
        detected_issues.append("high_line_or_hatch_density")
        warnings.append(f"High edge density ({line_density:.3f}); hatching or text clutter likely.")
        preprocessing_required.append("hatch_and_text_filtering")

    if drawing_type in {"auto", "building", "section"} and perspective_risk > 0.35 and abs(skew_deg) < 2.0:
        detected_issues.append("possible_perspective_or_diagonal_geometry")
        warnings.append(f"Non-orthogonal geometry ratio is high ({perspective_risk:.2f}); verify whether perspective or diagonal plan.")

    # Scale evidence check
    cal = calibration or (layout_data.get("calibration") if layout_data else None)
    has_cal = bool(cal and cal.get("scale_per_px"))
    scale_evidence = {
        "has_calibration": has_cal,
        "units": str(cal["units"]) if has_cal else "uncalibrated",
        "scale_per_px": float(cal["scale_per_px"]) if has_cal else None,
        "basis": cal.get("basis") if has_cal else None,
    }
    if profile == "strict-dimensioned" and not has_cal:
        detected_issues.append("missing_calibration_for_strict_mode")
        blocking_issues.append("strict-dimensioned profile requires verified scale calibration.")

    # Route recommendation (SPEC §6.2)
    inferred_type = drawing_type
    if inferred_type == "auto":
        if perspective_risk > 0.40 and line_density < 0.08:
            inferred_type = "landscape_or_perspective"
        else:
            inferred_type = "architectural_plan_or_section"

    if blocking_issues:
        recommended_route = "manual_input_required"
    elif has_cal and profile == "strict-dimensioned":
        recommended_route = "dimension_driven_reconstruction"
    elif "fill_or_texture_interference" in detected_issues or "high_line_or_hatch_density" in detected_issues:
        recommended_route = "linework_cleanup_then_reconstruction"
    elif inferred_type in {"building", "section", "architectural_plan_or_section"}:
        recommended_route = "architectural_semantic_reconstruction"
    elif inferred_type in {"landscape", "landscape_or_perspective"}:
        recommended_route = "direct_geometric_reconstruction"
    else:
        recommended_route = "image_vectorization"

    report = {
        "schema_version": "1.0",
        "drawing_type": inferred_type,
        "input_quality": {
            "readable": True,
            "source_sha256": meta["source_sha256"],
            "width_px": w,
            "height_px": h,
            "short_edge_px": short_edge,
            "grayscale_stddev": round(contrast_std, 2),
            "laplacian_variance": round(blur_var, 2),
            "line_density": round(line_density, 4),
            "color_fill_ratio": round(color_fill_ratio, 4),
            "midtone_clutter_ratio": round(midtone_clutter_ratio, 4),
            "border_ink_ratio": round(border_ink_ratio, 4),
            "dominant_skew_deg": skew_deg,
            "non_orthogonal_ratio": perspective_risk,
        },
        "detected_issues": detected_issues,
        "scale_evidence": scale_evidence,
        "recommended_route": recommended_route,
        "preprocessing_required": sorted(set(preprocessing_required)),
        "warnings": warnings,
        "blocking_issues": blocking_issues,
    }

    if PREFLIGHT_SCHEMA.is_file():
        jsonschema_validate(instance=report, schema=json.loads(PREFLIGHT_SCHEMA.read_text(encoding="utf-8")))

    if output_path is not None:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="Preflight an image/PDF before image-to-CAD conversion.")
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--drawing-type", default="auto")
    parser.add_argument("--profile", choices=sorted(PROFILES), default="general")
    parser.add_argument("--layout", type=Path)
    parser.add_argument("--page", type=int, default=1)
    parser.add_argument("--dpi", type=int, default=200)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    layout_data = json.loads(args.layout.read_text(encoding="utf-8")) if args.layout else None
    rep = run_preflight(
        args.source.resolve(),
        drawing_type=args.drawing_type,
        profile=args.profile,
        layout_data=layout_data,
        page=args.page,
        dpi=args.dpi,
        output_path=args.output.resolve(),
    )
    print(json.dumps({"recommended_route": rep["recommended_route"], "blocking_issues": len(rep["blocking_issues"]), "warnings": len(rep["warnings"])}, ensure_ascii=False))
    return 3 if rep["blocking_issues"] else 0


if __name__ == "__main__":
    raise SystemExit(main())

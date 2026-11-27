# Changelog

All notable changes to `image-to-cad-skill` are documented in this file.

## [1.0.0-quality] - 2026-11-27

### Added
- **Phase 0 & Phase 1**:
  - Added source audit and gap analysis report ([docs/quality-enhancement/gap-analysis.md](docs/quality-enhancement/gap-analysis.md)) and staged implementation plan ([docs/quality-enhancement/implementation-plan.md](docs/quality-enhancement/implementation-plan.md)).
  - Added deterministic 5-category (`A_plan`, `B_section`, `C_landscape`, `D_linework`, `E_interference`) fixture builder and baseline runner ([tests/benchmark/](tests/benchmark/)) with locked baseline report ([docs/quality-enhancement/baseline-report.md](docs/quality-enhancement/baseline-report.md)).
- **P0 (Fidelity & Reporting)**:
  - Added `skills/image-to-cad/scripts/dxf_readback.py`: standardized readback for `LINE`, `LWPOLYLINE` (including `bulge`), `ARC`, `CIRCLE`, `ELLIPSE`, `SPLINE`, and `INSERT`, plus uniform-stroke evaluation masks and `MatplotlibBackend` delivery previews without AGPL `PyMuPDF`.
  - Added `skills/image-to-cad/scripts/fidelity_eval.py`: interference-aware target linework extraction, rigid/similarity registration (scale-locked when calibrated), Edge Recall/Precision/F1, bidirectional Chamfer, P95 edge distance, local error regions, and 4-color diff / heatmap visualizations.
  - Added `skills/image-to-cad/scripts/quality_report.py` and `schemas/quality_report.schema.json` with 5-level disposition (`PASS`, `PASS_WITH_WARNINGS`, `REVIEW_REQUIRED`, `BLOCKED`, `FAILED`).
- **P1 (Preflight, Evidence, Curves & Semantics)**:
  - Added `skills/image-to-cad/scripts/preflight.py` and `schemas/preflight_report.schema.json`.
  - Added `skills/image-to-cad/scripts/validate_spec.py` with parameter-level dimension evidence checks (`known`, `scaled`, `inferred`, `unreadable`) preventing `inferred -> known` auto-promotion.
  - Extended `skills/image-to-cad/scripts/path_geometry.py` (`A` circular arc bulge, `Q` quadratic Bezier) and added `skills/image-to-cad/scripts/curve_quality.py`.
  - Added `skills/image-to-cad/scripts/cad_cleanliness.py` (with short-segment protection for doors/windows/stairs/details) and `skills/image-to-cad/scripts/semantic_audit.py`.
- **P2 (Repair Loop & Review UI)**:
  - Added `skills/image-to-cad/scripts/repair_loop.py` with bounded local-first repairs (`max_repairs=3`), historical best tracking, and regression rollback.
  - Upgraded `skills/image-to-cad/scripts/review_page.py` with side-by-side mode, source opacity slider, 4-color diff/heatmap overlays, and interactive issue region jump/highlight.
  - Extended `skills/image-to-cad/scripts/convert.py` with `preflight`, `evaluate`, `--quality-report`, and `--repair` while keeping default output behavior backward-compatible.

### Changed
- Updated `review_page.py::write_section_review` to fall back cleanly to `dxf_readback.render_delivery_preview` when `PyMuPDF` is unavailable.

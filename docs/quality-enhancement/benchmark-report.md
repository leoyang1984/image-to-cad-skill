# 新旧版本质量对照报告（Benchmark Report V1.0）

> 对应规范：《Image-to-CAD Quality Enhancement V1.0》第 15.2 节
> 基线版本：`2e86b7fbf4b755228d41bc6fcabc35b607da3bf1`（[baseline-metrics.json](baseline-metrics.json)）
> 升级版本：P0 + P1 + P2 完整闭环（`--repair`，[benchmark-metrics.json](benchmark-metrics.json)）

## 1. 分类型对照结果（不以整体平均值掩盖单路线表现）

| Case ID | 类别 | 基线状态 / 耗时 | 升级状态 / 耗时 | Edge Recall | Edge Precision | Edge F1 | Chamfer (px) | P95 (px) | 重复 / 零长 | 修正轮次 |
| --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: | :---: | ---: |
| `A1_apartment` | `A_plan` | PASS (812ms) | **REVIEW_REQUIRED** (1575ms) | 0.8845 | 0.7252 | **0.797** | 1.625 | 5.73 | 0 / 0 | 0 |
| `B1_section_semantic` | `B_section` | FAIL (436ms) | **PASS** (1168ms) | 1.0 | 0.9747 | **0.9872** | 0.903 | 1.91 | 0 / 0 | 0 |
| `C1_garden` | `C_landscape` | PASS (496ms) | **PASS** (1243ms) | 0.9999 | 0.9847 | **0.9923** | 0.84 | 1.91 | 0 / 0 | 0 |
| `D1_pen_lines` | `D_linework` | PASS (412ms) | **PASS** (1045ms) | 0.9966 | 0.995 | **0.9958** | 0.925 | 1.91 | 0 / 0 | 0 |
| `D2_tilted_linework` | `D_linework` | PASS (408ms) | **REVIEW_REQUIRED** (1127ms) | 1.0 | 1.0 | **1.0** | 0.947 | 1.91 | 0 / 0 | 0 |
| `E1_colored_plan` | `E_interference` | PASS (815ms) | **REVIEW_REQUIRED** (1543ms) | 0.7673 | 0.789 | **0.778** | 8.403 | 104.095 | 0 / 0 | 0 |
| `E2_hatched_section` | `E_interference` | PASS (419ms) | **REVIEW_REQUIRED** (1072ms) | 1.0 | 1.0 | **1.0** | 0.843 | 1.91 | 0 / 0 | 0 |

## 2. 关键改进验证

1. **AGPL 运行时依赖解除**：`B1_section_semantic` 在基线版本因缺少 `PyMuPDF` 直接失败（`FAIL`），升级版本通过 `dxf_readback.py` 的无头 `MatplotlibBackend` 渲染后恢复为 `PASS`（`Edge F1 = 0.9872`、`P95 = 1.91 px`、`audit_errors = 0`）。
2. **可量化保真与闭环质量报告**：全部 7 个测试案例均产出符合 `schemas/quality_report.schema.json` 的 `quality-report.json` 与四色差异图/热力图，并在 `A1_apartment`、`D2_tilted_linework`、`E1_colored_plan`、`E2_hatched_section` 上诚实标记 `REVIEW_REQUIRED`（含未确认开口或未分类 `S-LINEWORK`），不再以表面零报错掩盖语义待确认项。
3. **干扰型图纸目标线稿分离**：`E1_colored_plan` 在剔除彩色填充与浅灰纹理干扰后，Edge Recall 由初版 0.3202 提升至 0.7673（F1 0.4556 → 0.7780）。
4. **图元整洁度与保护性校验**：全量案例 `zero_length_count == 0`、`duplicate_segment_count == 0`、`dxf_audit_errors == 0`。

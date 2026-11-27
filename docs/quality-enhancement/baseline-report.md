# 质量基线报告（Phase 1 Baseline Report）

> 对应规范：《Image-to-CAD Quality Enhancement V1.0》Phase 1（第 5 节）
> 基线代码版本：`2e86b7fbf4b755228d41bc6fcabc35b607da3bf1`（未修改原始核心算法）
> 运行环境：`Python 3.11.16`（无 `pymupdf` 的跨平台 MIT/BSD 运行时）

## 1. 基线测试总表

| Case ID | 类别 | 模式 / 路线 | 状态 | 耗时 (ms) | 图元总数 | 图元类型 | 审计错误 | 预览生成 | 已知基线问题 |
| --- | --- | --- | --- | ---: | ---: | --- | ---: | :---: | --- |
| `A1_apartment` | `A_plan` | `building/direct` | **PASS** | 811.9 | 23 | `INSERT:13, LWPOLYLINE:10` | 0 | 是 | 缺少独立 `preflight`、`quality-report.json` 与双边边缘几何保真指标（Recall/Precision/F1/P95） |
| `B1_section_semantic` | `B_section` | `section/direct` | **FAIL** | 436.3 | 0 | `—` | — | 否 | 执行失败：`AssertionError: Python module PyMuPDF is required: https://pypi.org/project/PyMuPDF/` |
| `C1_garden` | `C_landscape` | `landscape/direct` | **PASS** | 495.6 | 8 | `LWPOLYLINE:2, SPLINE:6` | 0 | 是 | 缺少独立 `preflight`、`quality-report.json` 与双边边缘几何保真指标（Recall/Precision/F1/P95） |
| `D1_pen_lines` | `D_linework` | `pen/direct` | **PASS** | 411.6 | 7 | `LINE:1, LWPOLYLINE:4, SPLINE:2` | 0 | 是 | 缺少独立 `preflight`、`quality-report.json` 与双边边缘几何保真指标（Recall/Precision/F1/P95） |
| `D2_tilted_linework` | `D_linework` | `section/linework` | **PASS** | 408.0 | 6 | `LWPOLYLINE:6` | 0 | 是 | 仅输出 `S-LINEWORK`，无倾斜校正、无配准与边缘 F1/Chamfer 量化指标 |
| `E1_colored_plan` | `E_interference` | `building/direct` | **PASS** | 814.7 | 23 | `INSERT:13, LWPOLYLINE:10` | 0 | 是 | 缺少独立 `preflight`、`quality-report.json` 与双边边缘几何保真指标（Recall/Precision/F1/P95） |
| `E2_hatched_section` | `E_interference` | `section/linework` | **PASS** | 419.4 | 27 | `LINE:13, LWPOLYLINE:14` | 0 | 是 | 无输入预检与干扰分离，土方斜线/文字均被矢量化为未分类线稿（`S-LINEWORK`） |

## 2. 逐案例基线观察与关键发现

1. **AGPL 运行时依赖阻断（`B1_section_semantic`）**：`section` 路线启用 `presentation.cut_outline` 后，`review_page.py::write_section_review` 硬编码调用 `PyMuPdfBackend`；在未安装 AGPL `pymupdf` 的环境中直接崩溃，导致无法产出 `redrawn.dxf` 与 `cad-preview.png`。
2. **干扰分离与输入预检缺失（`E1_colored_plan`、`E2_hatched_section`）**：当采用自动 `linework` 提取处理含土方斜线、阴影与文字的图纸时，全部干扰像素均被直接细化为 `LINE`/`LWPOLYLINE`（`E2_hatched_section` 产生大量未分类碎线段），且无前置预检告警或阻断。
3. **缺少统一图像配准与边缘量化指标（全量案例）**：所有路线均未计算 `Edge Recall`、`Edge Precision`、`Edge F1`、双向 `Chamfer Distance` 与 `P95 Edge Distance`，无法客观判断 `D2_tilted_linework`（1.2° 倾斜）或局部漏绘/偏移程度。
4. **缺少结构化 `quality-report.json` 与局部修正闭环**：现有 `report.json` 仅在各路线各自记录局部统计，缺少统一 5 级验收状态（`PASS` / `PASS_WITH_WARNINGS` / `REVIEW_REQUIRED` / `BLOCKED` / `FAILED`）和可定位的问题清单 `issues[]`。

## 3. 基线数据锁定声明

- 本次采集结果已同步固化至 [baseline-metrics.json](baseline-metrics.json)，作为后续 P0/P1/P2 新旧版本同集对照的唯一基线依据。

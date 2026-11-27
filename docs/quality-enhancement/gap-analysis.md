# 源码审计与差距分析报告（Gap Analysis）

> 对应规范：《Image-to-CAD Quality Enhancement V1.0》Phase 0（第 4 节、第 19 节）
> 审计日期：2026-11-27

---

## 1. 审计对象与 Git Commit 记录

| 仓库 | 角色 | Git Commit（精确 SHA） | 分支 / 来源 |
| --- | --- | --- | --- |
| `leoyang1984/image-to-cad-skill` | 现有生产项目（主改造目标） | `2e86b7fbf4b755228d41bc6fcabc35b607da3bf1` | `vendor/image-to-cad-skill` (`main`) |
| `pengxiaoan/autocad-dwg-redraw-skill` | 参考技术项目（只读研究） | `ed182ec5966caaaf1d82d6ad4015435a27a8a909` | GitHub `main`（只读克隆至 `/tmp/ref-autocad-dwg-redraw-skill`） |
| `cad-agent-studio` | 上层调度工作室（集成宿主） | `339dbdbc4aa78c7973b04892ffb81201a9c2fc2d` | 当前工作区 (`main`) |

---

## 2. 许可证与合规审查（SPEC §4.3）

### 2.1 `image-to-cad-skill` 许可现状
- **主项目协议**：MIT License（[LICENSE](../../LICENSE)，`Copyright (c) 2026 LeoYang`）。
- **第三方运行时依赖**（见 [requirements.txt](../../skills/image-to-cad/requirements.txt) 与 [THIRD-PARTY-NOTICES.md](../../THIRD-PARTY-NOTICES.md)）：
  - 宽松开源栈：`numpy` (BSD-3-Clause)、`opencv-python-headless` (Apache-2.0)、`shapely` (BSD-3-Clause)、`ezdxf` (MIT)、`Pillow` (MIT-CMU)、`pypdfium2` (Apache-2.0 / BSD-3-Clause)。
  - **AGPL-3.0 风险点**：`pymupdf==1.28.2` 为 **AGPL-3.0**。当前仅在 [pen_dxf.py](../../skills/image-to-cad/scripts/pen_dxf.py#L9) 与 [review_page.py::write_section_review](../../skills/image-to-cad/scripts/review_page.py#L75) 中用于将 DXF/SVG 光栅化为 `cad-preview.png`。
  - **外层对比**：`cad-agent-studio` 的 [core/renderer/render.py](../../../../core/renderer/render.py) 已采用 `ezdxf.addons.drawing.matplotlib.MatplotlibBackend` + `svg.SVGBackend` + `pypdfium2`，完全未引入 `PyMuPDF`。

### 2.2 `autocad-dwg-redraw-skill` 许可现状
- **缺失开源协议**：经检查 `/tmp/ref-autocad-dwg-redraw-skill` 全仓，**不存在 `LICENSE` 文件，源文件中亦无 MIT / Apache / BSD / GPL 等开源授权声明**。
- **平台与依赖限制**：
  - `skills/autocad-image-redraw/scripts/draw_image_spec.py` 与 `inspect_dwg_output.py` 强依赖 Windows `pywin32`（`pythoncom`、`win32com.client`）及本地安装的 AutoCAD COM。
  - `render_dxf_preview.py`（`ezdxf.addons.drawing.pymupdf.PyMuPdfBackend`）与 `pdf_vector_to_dxf.py`（`import fitz`）依赖 AGPL-3.0 的 PyMuPDF。
- **合规红线**：依据 SPEC §4.3，由于参考仓库无明确开源授权，**严禁复制其任何源码、测试数据、Prompt 模板或文档文本**；仅允许研究公开的工程方法论（输入质量预检、参数级证据分级、双边距离变换边缘误差量化、结构化报告契约），并基于通用算法从零独立实现。

---

## 3. 现有 `image-to-cad-skill` 源码与工作流盘点（SPEC §4.1）

### 3.1 入口与转换路线（`skills/image-to-cad/scripts/convert.py`）
1. **`prepare`**（[convert.py::prepare_image](../../skills/image-to-cad/scripts/convert.py#L11-L18) + [image_input.py::load_image](../../skills/image-to-cad/scripts/image_input.py#L12-L68)）：
   - 通过 `pypdfium2` 渲染单页 PDF，或通过 `Pillow` 读取静态图并执行 `ImageOps.exif_transpose`，Alpha 通道白底合成，记录 `source_sha256`、`encoded_to_pixel_matrix` 与 `max_pixels=40_000_000` 保护；不隐式裁剪或缩放。
2. **`building`**（[building.py::compile_layout](../../skills/image-to-cad/scripts/building.py#L54-L215)）：
   - 接收 `walls`、`openings`、`stairs`；用 Shapely 做墙体 buffer 并集 + 洞口差分切割，裁剪边界扣除；生成 `A-WALL` / `A-DOOR` / `A-WINDOW` / `A-GARAGE-DOOR` / `A-OPENING-REVIEW` / `A-STAIR` 图层与门窗块参照 `INSERT`。
   - 自带 DXF 回读检验（[building.py::read_native](../../skills/image-to-cad/scripts/building.py#L31-L52)）：计算墙体 `hausdorff_distance <= 1e-6`、检查重复墙段、校验洞口不被穿过；保留 `certainty: needs_confirmation` 与 `needs_confirmation` 清单。
3. **`landscape`**（[landscape.py::write_landscape_dxf](../../skills/image-to-cad/scripts/landscape.py#L22-L38) + [path_geometry.py](../../skills/image-to-cad/scripts/path_geometry.py#L5-L71)）：
   - 解析 `M/L/C/Z` 路径，纯线段编译为 `LINE` / `LWPOLYLINE`，含三次贝塞尔 `C` 的路径编译为带三重内节点（保留尖角）的 3 次 `SPLINE`，并写入 `LANDSCAPE` XDATA。
   - **局限**：不支持显式 `ARC`（`A` 命令）、`CIRCLE`、`ELLIPSE` 或带 `bulge` 的 `LWPOLYLINE`；无曲线拟合误差/曲率突变/自相交/控制点冗余检测。
4. **`section`**（[section.py::compile_section](../../skills/image-to-cad/scripts/section.py#L420-L521) + [section_drafting.py](../../skills/image-to-cad/scripts/section_drafting.py) + [linework.py](../../skills/image-to-cad/scripts/linework.py)）：
   - 支持三条路线：`direct`、`simplified`（强制 `--approved` + SHA-256 校验）与 `linework`（[linework.py::extract_linework](../../skills/image-to-cad/scripts/linework.py#L80-L118)：Otsu 二值化 + Zhang-Suen 细化 + 拓扑追踪 + `approxPolyDP` 落盘到 `S-LINEWORK`）。
   - 已有正则化（[regularize.py](../../skills/image-to-cad/scripts/regularize.py)：共线合并 `merge_collinear`、端点吸附 `snap_endpoints`、轴线拉直 `straighten_axis`、矩形轮廓规整 `straighten_outline`，且带 `protected_openings` 保护）。
   - 已有专业审计（[section_drafting.py::audit_architectural_logic](../../skills/image-to-cad/scripts/section_drafting.py#L309-L381)：检查 `dangling_seen_endpoints` 悬空看线、`floating_solids` 浮空楼板/梁、投影门支撑面及 `calibration` 1:1 物理单位换算）。
5. **`pen`**（[pen_lines.py](../../skills/image-to-cad/scripts/pen_lines.py) + [pen_dxf.py](../../skills/image-to-cad/scripts/pen_dxf.py)）：
   - `lines` 模式编译可编辑 `P-OUTLINE`/`P-PANEL`/`P-FRAME`/`P-DETAIL`/`P-CONTEXT`/`P-ENTRANCE` 路径并由 `audit_lines` 校验无重复笔画与 XDATA 完整性；`hatch` 模式仅在明确请求灰度笔触时生成 4 级灰度 `HATCH`。
6. **审查页面**（[review_page.py](../../skills/image-to-cad/scripts/review_page.py) + [preview_primitives.py](../../skills/image-to-cad/scripts/preview_primitives.py)）：
   - 生成离线单页 `review.html`，支持原图/简化图/DXF 切换、0.45 半透明叠加、图层 checkbox 开关、滚轮缩放、拖拽平移与 DXF 下载。
7. **已有回归测试**（[.github/workflows/ci.yml](../../.github/workflows/ci.yml)）：
   - `examples/smoke.py`、`examples/section_smoke.py`、`examples/pen_lines_smoke.py`、`examples/demo.py`（纯合成数据，无真实多品类测试集与量化质量基线）。

### 3.2 `cad-agent-studio` 外层已有相关能力（供衔接参考）
- [core/renderer/render.py](../../../../core/renderer/render.py)：无头 `MatplotlibBackend` + `SVGBackend` 渲染、像素判空检测 `_pixel_blank_check`、`render_image_overlay`（仅计算单一 `edge_overlap_ratio`，未做图像配准与双向边缘距离）、`render_dxf_diff`（仅新旧 DXF 差异）。
- [core/validator/checks.py](../../../../core/validator/checks.py) & [runner.py](../../../../core/validator/runner.py) & [autofix.py](../../../../core/validator/autofix.py)：9 类 DXF 质量检查、有界 2 轮确定性自动修复（`apply_safe_autofix`），但尚无基于历史最优 F1/Chamfer 指标的回退机制。
- [skills/image-to-cad/envelope_postprocess.py](../../../../skills/image-to-cad/envelope_postprocess.py)：Workflow A 中对 `building` 模式的 `A-WALL` 做斜接（miter）闭合包络后处理。
- [skills/image-to-cad/visual_ruler.py](../../../../skills/image-to-cad/visual_ruler.py)：坐标标尺网格生成与 Hough 初筛辅助图。

---

## 4. 参考项目可借鉴机制提取（去 AutoCAD / COM 化）

逐一审计 `autocad-dwg-redraw-skill/skills/autocad-image-redraw/scripts/` 后，五个候选脚本的实际功能与可用性如下：

| 参考脚本 | 实际实现与依赖 | 可借鉴思想（去 AutoCAD 化后） |
| --- | --- | --- |
| `preflight_image_redraw.py` | OpenCV + Pillow 检查短边分辨率、灰度标准差（对比度）、Laplacian 方差（模糊）、暗/亮像素占比、EXIF 方向、锚点与单位合规，输出 `pass`/`pass_with_warnings`/`blocked` | **可借鉴**：量化输入指标 + Profile/路线门禁；需补充倾斜角、透视形变、文字/填充干扰度与处理路线推荐。 |
| `validate_image_redraw_spec.py` | 校验 JSON 结构、`evidence_level` (`known`/`scaled`/`inferred`/`unreadable`)、`confidence`、`view_id` 关联、数字约束 (`sum`/`difference`/`equality`) | **可借鉴**：证据等级与约束校验思想；需升级为**参数级**（而非仅实体级）证据记录，并增强几何拓扑/重复/冲突检查。 |
| `render_dxf_preview.py` | 用 `ezdxf` + `PyMuPdfBackend` 审计 DXF 并渲染固定 A1–A4 PDF/PNG + 图层/实体统计 | **思想已有更优替代**：`image-to-cad-skill` 应避免 `PyMuPDF`（AGPL-3.0），改用 `MatplotlibBackend`/`SVG` + `OpenCV` 建立统一 `geometry_eval` 与 `delivery_preview` 双模式回读。 |
| `inspect_dwg_output.py` | 通过 `win32com.client` 启动 Windows AutoCAD 遍历 ModelSpace 实体与 `INSUNITS` | **不适合引入**：强依赖 Windows + AutoCAD COM，违反 SPEC §3；其所需检查均应通过 `ezdxf` 在无头 Python 中完成。 |
| `compare_redraw.py` | 手工 4+ 锚点 `cv2.findHomography` + `warpPerspective`（支持分 `views`），Canny 边缘 + `cv2.distanceTransform` 计算双向中位数/P95 像素距离、阈值覆盖率与红/蓝/绿差异图 | **高价值借鉴**：双边 `distanceTransform` 计算 P95/中位数边缘距离与覆盖率；需升级为**自动+锚点混合配准**、默认限制为**平移/旋转/等比例缩放**（禁止默认自由透视掩盖错误）、增加 **Edge Precision/Recall/F1**、**双向 Chamfer**、**局部误差热力图**及**物理单位同步换算**。 |

---

## 5. 核心差距分析矩阵（SPEC §4.4）

> 分类标准：`已完整实现` / `已部分实现` / `尚未实现` / `不适合引入` / `需要进一步验证`

| 能力 | 现有实现 | 参考实现 | 实际差距 | 改进建议 | 优先级 |
| --- | --- | --- | --- | --- | --- |
| **1. 原图加载与 PDF 栅格化** | `image_input.py::load_image`（EXIF 矩阵、pypdfium2、SHA-256、白底合成、防隐式缩放） | `preflight_image_redraw.py` 仅用 `ImageOps.exif_transpose` | **已完整实现**（已有实现优于参考库，支持 PDF 与变换矩阵留痕） | 保持现有实现，由新预检模块直接复用 | — |
| **2. 输入质量预检与路线推荐** | 仅 `convert.py::drawing_arguments` 做 CLI 参数检查；`linework.py::extract_linework` 被动报超限 | `preflight_image_redraw.py`（分辨率/对比度/模糊/暗亮比/Profile 门禁） | **尚未实现**（无前置图像质量、倾斜、透视、裁切、填充/文字干扰检测，无 `preflight-report.json`） | 新增 `preflight.py`，生成 `preflight-report.json` 与推荐处理路线，严重阻塞时中止出图 | **P1** |
| **3. 统一几何规格与实体覆盖** | `building.py` / `section.py` / `landscape.py` / `pen_lines.py` 各有独立 JSON 格式 | `image-redraw-spec.md`（统一 `views` / `calibration` / `constraints` / `entities`） | **已部分实现**（已有各专业强校验 JSON，但缺少统一的 `ARC`/`CIRCLE`/`ELLIPSE`/`DIMENSION` 表达、来源区域、待确认字段与通用约束校验） | 在现有 `layout.json` 上增量扩展统一可选元数据与约束字段，保持向后兼容 | **P1** |
| **4. 参数级尺寸证据分级** | `section_drafting.py::parse_calibration` 仅记录整体 `calibration` 与 `basis`；`building.py`/`section.py` 仅有 `certainty` | `validate_image_redraw_spec.py` 支持实体级 `evidence_level` (`known`/`scaled`/`inferred`/`unreadable`) | **尚未实现**（缺少**具体参数级**如墙厚/坐标/洞宽的 4 级证据记录及防自动升级约束） | 引入参数级 `evidence` 结构，严格禁止 `inferred` 自动升级为 `known` | **P1** |
| **5. 绘图前几何约束校验** | `building.py::compile_layout` 与 `section.py::compile_section` 内置拓扑检查；`regularize.py::segment_quality` | `validate_image_redraw_spec.py`（数字 `sum`/`difference`/`equality` + 基础非空检查） | **已部分实现**（缺少通用绘图前独立校验器 `validate_spec.py` 统一拦截零长/无效圆弧/非法样条/尺寸链冲突） | 新增绘图前约束校验器，输出含实体 ID、问题类型、位置与修复建议的诊断 | **P1** |
| **6. 标准化 DXF 回读渲染** | `building.py::read_native`（无 bulge/CIRCLE/ELLIPSE）；`review_page.py::write_section_review`（依赖 AGPL `PyMuPdfBackend`）；`cad-agent-studio` 有 `core/renderer/render.py` | `render_dxf_preview.py`（依赖 `PyMuPdfBackend`） | **已部分实现**（缺无 AGPL 依赖的统一回读渲染器，未区分统一线宽几何评价视图与交付预览视图，且 `read_native` 未完整支持 `ARC`/`CIRCLE`/`ELLIPSE`/bulge） | 新增 `dxf_readback.py`，从落盘 DXF 全量解析原生实体，支持图层过滤及 `geometry_eval` / `delivery_preview` 双模式 | **P0** |
| **7. 图像配准（Registration）** | 仅假设像素 frame 完全一致（`review_page.py` 直接叠合，`simplified` 尺寸不一致仅 stderr 警告并强制拉伸） | `compare_redraw.py::register_views`（手工锚点单应性矩阵 `findHomography`） | **尚未实现**（无平移/旋转/等比缩放自动配准，未锁定已标定缩放因子，未分别记录配准前后误差） | 新增刚性/相似配准模块（默认禁止非等比形变，仅在显式透视依据下启用单应性） | **P0** |
| **8. 比较目标划分与边缘误差量化** | `cad-agent-studio::render_image_overlay` 仅算单一 `edge_overlap_ratio`；`image-to-cad-skill` 无量化边缘指标 | `compare_redraw.py`（Canny + `distanceTransform` 中位/P95 距离与阈值覆盖率） | **尚未实现**（缺少目标线稿掩码提取与原图校验、Edge Recall/Precision/F1、双向 Chamfer、P95、局部热区定位与物理单位误差） | 新增 `fidelity_eval.py`，实现目标线稿分离+核验、全套边缘指标、四色差异图与热区裁剪 | **P0** |
| **9. 曲线类型选择与质量优化** | `path_geometry.py::add_native_path` 支持直线转 `LWPOLYLINE`、贝塞尔转保留尖角的 `SPLINE` | `image_to_dxf_open_source.py` 仅支持 `HoughCircles` 与多段线近似（较弱） | **已部分实现**（缺圆弧/椭圆/`bulge` 原生识别与选择，缺曲率突变/自相交/拟合误差检测与控制点抽稀对照） | 新增 `curve_quality.py` 并扩展 `path_geometry.py`，支持 `ARC`/`CIRCLE`/`ELLIPSE`/`bulge` 与拟合优化前后对照 | **P1** |
| **10. 建筑/景观专业语义约束** | `building.py`（宿主/开口检查）、`section_drafting.py::audit_architectural_logic`（悬空看线/浮空构件/投影门） | 无建筑/景观专业语义逻辑 | **已部分实现**（建筑平面缺墙厚一致性/柱网/T-X 连接深入校验；景观平面缺连续性/闭合区/自相交专题审计） | 增强平面/剖面/景观三套独立验收规则，严格防止跨路线误用正交约束 | **P1** |
| **11. 图面整洁度与可编辑性审计** | `regularize.py::segment_quality` 与 `section.py` 同层重叠检查；`cad-agent-studio` 有 `audit_dxf_geometry` | `inspect_dwg_output.py`（依赖 Windows AutoCAD COM） | **已部分实现**（缺独立于图像相似度的 CAD 整洁度检查器 `cad_cleanliness.py`，缺异常短线/孤立杂线/冗余控制点/实体碎片化分级分类） | 新增 `cad_cleanliness.py`，区分可确定修复/需语义判断/需人工确认，保护门窗细部与踏步短线 | **P1** |
| **12. 自动质量修正闭环与回退** | `image-to-cad-skill` 无自动修正闭环；`cad-agent-studio` 有 `autofix.py`（最多 2 轮，无指标回退） | 仅文档描述人工迭代 | **尚未实现**（无局部区域优先修复、无基于 P0 指标的历史最优保存与退化强制回退、无 3 轮迭代记录） | 在 P0 指标与 `quality-report.json` 成熟后实施 `repair_loop.py`（确定性算法优先 + 局部修复 + 最优回退） | **P2** |
| **13. 统一质量报告与验收状态** | `report.json` 各模式字段不统一，无标准 `status` 五级枚举与结构化 `issues[]` | `image-redraw-validation.md` 定义了 5 级状态与基础报告结构 | **已部分实现**（缺少统一 `quality-report.json` Schema、5 维度拆分及可定位到区域/实体 ID 的 `issues[]`） | 新增 `quality_report.py` 与 `quality_report.schema.json`，实现 5 级状态与严格防误放行门禁 | **P0** |
| **14. HTML 质量审查界面** | `review_page.py::write_review_page`（支持底图/DXF 开关、半透明叠合、图层控制、缩放平移） | 无交互式 HTML 审查页（仅输出静态 PNG） | **已部分实现**（缺并排视图、透明度滑块、四色差异/热力图切换、点击 `issues[]` 定位缩放、历史版本切换与未确认尺寸提示） | 在 `review_page.py` 上增量扩展，保持 100% 离线单文件可用 | **P2** |
| **15. AutoCAD COM / 原生 DWG 读写** | 无 | `dwg_redraw.py` / `draw_image_spec.py` / `inspect_dwg_output.py` | **不适合引入**（违反 SPEC §3 强制跨平台、无 AutoCAD 依赖约束） | 明确排除，所有生成与回读基于 `ezdxf` 无头实现 | — |
| **16. 矢量 PDF 路径直接提取** | `image_input.py` 仅将 PDF 栅格化为 PNG | `pdf_vector_to_dxf.py`（用 `fitz` 提取矢量 PDF 路径） | **需要进一步验证**（若未来需要矢量 PDF 直出，应评估 `pypdfium2` 或 `pdfminer` 等非 AGPL 方案，不纳入本次 V1.0 核心主线） | 记录为后续演进候选，不在 V1.0 盲目扩功能 | — |

---

## 6. 5 类质量基线测试集盘点（为 Phase 1 准备）

经核查，当前仓库已有测试数据及缺口如下：
- **已有可用**：
  - `docs/cases/demo-building.png` + `examples/apartment.json`（A 类建筑平面基础样例）
  - `docs/cases/demo-landscape.png` + `examples/garden.json`（C 类景观平面基础样例）
  - `docs/cases/demo-pen.png` + `examples/pen_lines_smoke.py`（D 类透视/干净线稿基础样例）
  - `examples/section_smoke.py`（B 类剖面合成回归逻辑）
- **待补充缺口（Phase 1 构建）**：
  - **A 类**：圆弧墙体、复杂 T/X 墙连接、柱网与尺寸标注样例。
  - **B 类**：含楼梯、坡道、多层楼板、标高与投影门的高分辨率剖面参考图。
  - **C 类**：自由曲线交叉、多闭合铺装与道路边界样例。
  - **D 类**：扫描折痕/倾斜/手绘线稿样例。
  - **E 类**：含彩色填充、材质纹理、阴影、等高线及密集文字标注干扰的测试样本。

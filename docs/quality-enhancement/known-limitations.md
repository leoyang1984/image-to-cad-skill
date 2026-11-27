# 已知限制与后续改进建议（Known Limitations V1.0）

> 对应规范：《Image-to-CAD Quality Enhancement V1.0》第 17 节

---

## 1. 当前已知限制

1. **视觉语义与图纸自动识别边界**：
   - `building` / `section` / `landscape` / `pen(lines)` 的高精度语义重构路线仍依赖结构化布局输入（来自视觉模型、Agent 读图或人工准备）；自动矢量化路径 `section --input-route linework` 仅输出未分类的 `S-LINEWORK` 图层，需人工或后续分类器补充建筑构件语义。
2. **传统 `pen --representation hatch` 路径仍保留 `PyMuPDF`**：
   - 在未安装 `PyMuPDF`（AGPL-3.0）的纯 MIT/BSD 环境下，`convert.py pen --representation hatch`（依赖 `pen_dxf.py`）仍会在导入期报错；而 `building`、`landscape`、`section`（含 `cut_outline`/`poche` 交付预览）及 `pen --representation lines` 均已彻底脱离 `PyMuPDF`。
3. **重度干扰图纸的目标线稿分离精度（`E1_colored_plan`）**：
   - 当原图包含深灰文字标注或深色家具投影（灰度低于 135）时，通用基于灰度/饱和度的目标线稿提取仍会将其计入 `target_edge_pixels`，导致 Recall 偏保守（`E1_colored_plan` 为 `0.7673`）。
4. **单应性透视配准需显式锚点**：
   - 自动配准默认严格限制为刚性/相似变换（平移、旋转、等比例缩放），禁止自动自由透视形变掩盖几何失真；手机斜拍强透视图的配准仍需提供 4+ 对显式锚点并开启 `allow_perspective=True`。
5. **矢量 PDF 路径直出**：
   - 当前 `image_input.py` 通过 `pypdfium2` 将 PDF 栅格化后处理，尚未接入非 AGPL 的矢量 PDF 路径直取通道。

---

## 2. 后续演进建议

1. **OCR + 文本区域掩码剥离**：在 `fidelity_eval.py` 与 `preflight.py` 中引入轻量文本/标注框检测掩码，进一步净化 `E` 类干扰型图纸的目标线稿评价。
2. **`pen_dxf.py` 去 `PyMuPDF` 化**：将 `pen_dxf.py` 的 SVG→PNG 光栅化迁移至 `MatplotlibBackend` 或无头 Cairo/resvg 方案，使全仓库 100% 脱离 AGPL 运行时依赖。
3. **交互式 HTML 版本对比增强**：在 `review_page.py` 中扩展多轮 `repair_history` DXF 快照直切对照（当前展示了指标与轮次摘要）。
4. **矢量 PDF 通道评估**：评估基于 `pypdfium2` 原生路径对象接口提取矢量 PDF 线段与贝塞尔曲线的可行性。

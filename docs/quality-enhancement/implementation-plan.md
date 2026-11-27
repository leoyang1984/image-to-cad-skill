# Image-to-CAD Quality Enhancement V1.0 — 分阶段技术实施计划

> 对应规范：《Image-to-CAD Quality Enhancement V1.0》（第 5–20 节）
> 前置依据：[gap-analysis.md](gap-analysis.md)（审计基线 Commit：`2e86b7fbf4b755228d41bc6fcabc35b607da3bf1`）
> 当前状态：**Phase 0 已完成，等待项目负责人审查确认后进入 Phase 1 与核心代码开发（SPEC §19）。**

---

## 1. 总体实施路线与依赖门禁

严格遵循 SPEC §16 优先级分层，**在 P0 建立可靠、可重复的质量度量体系之前，不得提前实施 P2 自动修正闭环**：

```mermaid
flowchart LR
    P0["Phase 0: 审计与差距分析 (已完成)"] --> Gate{"人工确认门禁"}
    Gate -->|确认| P1["Phase 1: 5类测试集与质量基线"]
    P1 --> M0["P0: 标准化DXF回读 + 配准 + 误差量化 + 统一质量报告"]
    M0 --> GateP0{"基线与指标校准确认"}
    GateP0 -->|通过| M1["P1: 输入预检 + 参数级证据 + 曲线增强 + 语义与整洁度"]
    M1 --> M2["P2: 局部自愈闭环 (<=3轮/最优回退) + HTML审查升级 + 回归验收"]
    M2 --> Studio["同步 cad-agent-studio 薄适配层"]
```

---

## 2. 技术栈与许可证红线

1. **核心运行时（无 AutoCAD / 无 Windows COM / 无 GUI）**：
   - `Python >= 3.11`、`ezdxf>=1.4.5`、`shapely>=2.0`、`numpy>=2.0`、`scipy>=1.13`（用于距离变换、样条/圆弧最小二乘拟合与配准优化）、`opencv-python-headless>=4.10`、`Pillow>=10`、`matplotlib>=3.8`（Agg 无头后端）、`pypdfium2>=4.30`、`jsonschema>=4.22`。
2. **AGPL-3.0 隔离策略**：
   - 严禁在新建模块（尤其是 `dxf_readback.py`）中引入 `PyMuPDF`（`fitz` / `PyMuPdfBackend`）。
   - Phase 4 标准化 DXF 回读统一采用 `ezdxf` 原生几何光栅化（用于 `geometry_eval` 精确像素评估）与 `ezdxf.addons.drawing.matplotlib.MatplotlibBackend` / `svg.SVGBackend`（用于 `delivery_preview`），逐步消除对 `PyMuPDF` 的强依赖。
3. **跨平台兼容性**：
   - 全部文件路径操作使用 `pathlib.Path`，不依赖平台特定字体硬编码；无头渲染在导入 `matplotlib` 前强制 `matplotlib.use("Agg")` 并使用临时可写缓存目录。

---

## 3. 分阶段任务拆解与模块设计

### 3.1 Phase 1：5 类测试集与不可篡改质量基线

- **产出文件**：
  - `tests/fixtures/`（按 `A_plan` / `B_section` / `C_landscape` / `D_linework` / `E_interference` 组织合法授权/合成测试用例与元信息清单 `manifest.json`）
  - `tests/benchmark/run_baseline.py`
  - `docs/quality-enhancement/baseline-report.md`
- **关键动作**：
  - 复用 `docs/cases/` 与 `examples/` 现有样例，补齐 B 类剖面与 E 类强干扰（彩色填充、材质、阴影、等高线、密集文字）合成与授权测试样本。
  - 固定随机种子、DPI、路由与布局输入，运行基线版 `convert.py` 记录：实体数与类型分布、耗时、DXF 回读预览、`audit` 结果、已知缺陷与人工基线评分。
  - **门禁**：基线数据生成并锁定后不得事后篡改，作为新旧对照基准。

---

### 3.2 P0（Phase 4 + Phase 9）：标准化回读、图像配准、误差量化与质量报告

> 本阶段解决“怎么客观衡量图纸画得好不好”，所有计算模块 **100% 独立实现**，不复制任何无授权参考代码。

#### 模块 A：`skills/image-to-cad/scripts/dxf_readback.py`
- **职责**：直接读取最终落盘的 `redrawn.dxf`，解析所有实体（`LINE`、`LWPOLYLINE` 含 `bulge` 离散、`ARC`、`CIRCLE`、`ELLIPSE`、`SPLINE`、`INSERT` 递归展开、`TEXT`/`MTEXT`/`DIMENSION`）。
- **核心接口**：
  - `readback_dxf_entities(dxf_path, *, include_layers=None, exclude_layers=None) -> list[ReadbackEntity]`
  - `render_eval_mask(dxf_path, canvas_size, transform, *, stroke_px=2, exclude_layers=...) -> np.ndarray`（统一白色背景 + 统一细线宽二值/抗锯齿掩码，供配准与边缘度量）
  - `render_delivery_preview(dxf_path, png_path, *, dpi=200) -> dict`（保留图层颜色、线宽与虚线型，无 `PyMuPDF` 依赖）
- **硬性约束**：禁止使用 DXF 生成前的中间 SVG 替代最终 DXF 回读。

#### 模块 B：`skills/image-to-cad/scripts/fidelity_eval.py`
- **职责**：完成目标线稿提取与核验、图像配准、双边边缘距离度量、局部热区定位与四色可视化差异图产出。
- **技术细节**：
  1. **目标区域拆分**：
     - 区分 `source_image`（原图）、`target_linework`（去除非目标色块填充/文字/阴影后的目标掩码，并执行与原图高对比边缘的覆盖率核验，防止预处理误丢墙体/主轮廓）与 `cad_mask`（DXF 回读掩码）。
  2. **受控图像配准**：
     - 支持 `identity`（同帧像素）、`similarity`（平移 $dx, dy$ + 旋转 $\theta$ + 等比例缩放 $s$）及**仅在预检/输入明确声明透视变形时启用**的 `homography`。
     - 当存在可靠工程比例标定（`calibration`）时，**强制锁定缩放比例 $s$**，禁止以自动缩放掩盖真实工程尺寸误差。
     - 同时输出 `raw_metrics`（原始坐标误差）与 `registered_metrics`（配准后形状误差）及变换参数。
  3. **量化指标计算**：
     - 在匹配容差 $\tau$（默认结合短边分辨率与线宽自适应，如 `max(2.0, 0.003 * min(W, H))` px，并支持物理单位 mm 同步换算）下计算：
       - `edge_recall`（目标线稿被 DXF 覆盖比例，漏绘反向指标）
       - `edge_precision`（DXF 线条命中目标线稿比例，多绘反向指标）
       - `edge_f1`
       - `chamfer_bidirectional_px`（双向平均最近邻边缘距离）
       - `p95_edge_distance_px`（双向 95 分位边缘距离，捕捉局部严重偏移）
       - `grid_error_cells`（$N \times N$ 分块局部漏绘/多绘/偏移统计，输出 Top-K 问题包围盒 `affected_region`）
  4. **可视化差异图输出**：
     - `comparison-side-by-side.png`、`comparison-overlay.png`
     - `comparison-diff.png`（严格统一配色：**绿色**=匹配，**红色**=漏绘，**蓝色**=多绘，**橙色**=超容差偏移）
     - `comparison-heatmap.png` 与高误差局部裁剪图 `crop-issue-*.png`

#### 模块 C：`skills/image-to-cad/scripts/quality_report.py` & `schemas/quality_report.schema.json`
- **职责**：聚合预检、几何约束、P0 视觉保真、专业语义与图面整洁度指标，生成标准 `quality-report.json`。
- **5 级验收状态判定规则**：
  - `BLOCKED`：预检阻断、缺少必需标定/输入，或无法可靠继续。
  - `FAILED`：文件损坏、`ezdxf.audit()` 错误、关键几何非法或核心指标严重不达标。
  - `REVIEW_REQUIRED`：存在关键构件语义疑问、未解决冲突、`needs_confirmation` 开口、或将无标定图像误标为真实工程尺寸。
  - `PASS_WITH_WARNINGS`：通过全部强制检查，存在非阻塞告警。
  - `PASS`：通过全部强制检查且无待人工确认阻断项。
- **防伪造约束**：存在关键构件缺失/错误时禁止标记 `PASS`；5 个维度（`visual_metrics`、工程尺寸证据、建筑语义、CAD 图元质量、可编辑性）独立呈现，不用单一总分掩盖严重问题。

---

### 3.3 P1（Phase 2 + Phase 3 + Phase 5 + Phase 6 + Phase 7）：预检、证据管理、曲线与专业语义

#### 模块 D：`skills/image-to-cad/scripts/preflight.py`
- 输出 `preflight-report.json`，包含：
  - `drawing_type`、`input_quality`（分辨率、Laplacian 清晰度、对比度、全局倾斜角、透视/裁切风险、线条密度、文字/填充干扰估计）
  - `detected_issues`、`scale_evidence`、`recommended_route`（直接几何重建 / 图像矢量化 / 建筑语义重建 / 线稿清理后重建 / 尺寸驱动重建 / 混合重建 / 人工补充后重建）
  - `preprocessing_required`、`warnings`、`blocking_issues`

#### 模块 E：统一规格扩展、参数级证据与绘图前校验（`validate_spec.py` + Schema 扩展）
- **零破坏扩展**：在现有 `building` / `section` / `landscape` / `pen` 布局 JSON 中增量允许：
  - 实体级元数据：`id`、`component_type`、`source_region`、`constraints`、`pending_confirmations`
  - **参数级 `evidence` 映射**：例如 `{"width": {"value": 240, "level": "known", "ref": "dim-01"}, "axis": {"level": "scaled", "ref": "cal-01"}}`，严格限制等级为 `known` / `scaled` / `inferred` / `unreadable`。
  - 强制规则：绝不将 `inferred` 自动升级为 `known`；缺失可靠比例尺时标定状态强制为未完成工程标定。
- **绘图前约束校验 `validate_spec.py`**：拦截零长、无效圆弧、非法样条、非法图层、重复定义、端点脱节、跨宿主洞口及尺寸链冲突，返回对象 ID、问题类型、坐标与建议操作。

#### 模块 F：`skills/image-to-cad/scripts/curve_quality.py` & `path_geometry.py` 扩展
- **曲线类型识别与原生导出**：在 `path_geometry.py` 中补充 `ARC`、`CIRCLE`、`ELLIPSE` 与带 `bulge` 的 `LWPOLYLINE` 原生编译支持；对扫描/提取轮廓按几何误差（圆度/椭圆残差 vs 自由样条残差）自动优选曲线图元，禁止全量碎直线离散。
- **曲线质量审计与优化**：检测拟合误差、端点连续性（$G^0/G^1$）、曲率突变毛刺、自相交与冗余控制点；**保留真实设计尖角**，仅在几何误差容差内简化冗余节点并记录优化前后对比。

#### 模块 G：专业语义与独立图面整洁度（`cad_cleanliness.py` + 建筑/景观校验扩展）
- **建筑平面**：增强墙体 T/L/X 交接、同族墙厚一致性、门窗宿主连续性、柱网交接校验，显式保护真实门洞与结构变形缝。
- **建筑剖面**：强化标高线一致性、楼板-墙-柱支撑链、楼梯踏步起止落位及无土方/无关材料填充默认原则。
- **景观平面**：校验步道边界连续性、闭合区完整性与自相交，**明确禁用建筑正交强制规整**。
- **`cad_cleanliness.py`**：独立于像素相似度的 CAD 检查（重复线、部分重叠线、零长实体、孤立杂线、非法图层、无效 `INSERT`、碎片化多段线）。按“确定可自动清理 / 需语义判定 / 必须人工确认”三级分类，**禁止仅凭短线长度直接删除实体**（保护门窗细部与楼梯踏步），所有自动清理记录回滚日志。

---

### 3.4 P2（Phase 8 + Phase 10 + 回归对比）：局部自愈闭环与审查界面升级

#### 模块 H：`skills/image-to-cad/scripts/repair_loop.py`
- **执行链路**：`输入预检 -> 路线选择 -> 规格生成 -> 绘图前校验 -> DXF 生成 -> 回读 -> 配准与误差分析 -> 语义与整洁度检查 -> 局部修正/交付`。
- **修正策略**：
  1. 确定性算法优先修复重复图元、零长线、容差内微断点、冗余样条节点、图层规范错误。
  2. 仅针对 `issues[]` 定位的 `affected_region` / `affected_entity_ids` 局部修正，严禁因局部问题整体推翻重绘。
  3. 默认上限 `max_repairs = 3`（可配置）；每轮保存快照与全套指标；若出现关键指标（F1 / P95 / 语义错误数）恶化、关键构件丢失或 `known` 尺寸被破坏，**立即拒绝本轮修改并回退至历史最优版本**，最终交付历史最优结果与 `unresolved_items[]`。

#### 模块 I：离线 HTML 审查页扩展（`review_page.py`）
- 保持单文件零 Web 服务离线可用，新增：
  - 并排模式 / 叠合模式切换与原图透明度连续滑动条
  - 四色差异层（漏绘/多绘/偏移）与误差热力图开关
  - 右侧/底部结构化 `issues[]` 面板，点击问题自动高亮并平滑缩放到对应 `affected_region`
  - `repair_history[]` 迭代版本切换与指标对比栏、未确认/未标定尺寸醒目标签

#### 模块 J：`cad-agent-studio` 集成适配（[adapter.py](../../../../skills/image-to-cad/adapter.py)、[workflow_a.py](../../../../workflows/workflow_a.py)、[workflow_d.py](../../../../workflows/workflow_d.py)）
- 透传 `--preflight`、`--quality-report` 等参数与产出，将 `quality-report.json` 映射至 `workspace/<task-id>/validation.json`，保证两条生产线共用一套高质量底座。

---

## 4. 目录与文件变更预览

```text
vendor/image-to-cad-skill/
├── docs/quality-enhancement/
│   ├── gap-analysis.md                 [Phase 0 已产出]
│   ├── implementation-plan.md          [Phase 0 已产出]
│   ├── baseline-report.md              [Phase 1 产出]
│   ├── quality-metrics.md              [P0 产出]
│   ├── acceptance-criteria.md          [P0/Phase 1 产出]
│   ├── benchmark-report.md             [P2 验收产出]
│   └── known-limitations.md            [P2 验收产出]
├── schemas/
│   ├── quality_report.schema.json      [P0 新增]
│   └── preflight_report.schema.json    [P1 新增]
├── skills/image-to-cad/scripts/
│   ├── dxf_readback.py                 [P0 新增]
│   ├── fidelity_eval.py                [P0 新增]
│   ├── quality_report.py               [P0 新增]
│   ├── preflight.py                    [P1 新增]
│   ├── validate_spec.py                [P1 新增]
│   ├── curve_quality.py                [P1 新增]
│   ├── cad_cleanliness.py              [P1 新增]
│   ├── repair_loop.py                  [P2 新增]
│   ├── path_geometry.py                [P1 扩展]
│   ├── building.py / section.py / landscape.py [P1 扩展]
│   ├── review_page.py                  [P2 扩展]
│   └── convert.py                      [P0–P2 编排接入]
└── tests/                              [Phase 1–P2 pytest 与基准测试]
```

---

## 5. 测试与验收方案（SPEC §15）

1. **自动化单元测试矩阵**：
   - 使用 `.venv/bin/pytest` 覆盖预检、DXF 全实体回读、刚性/相似配准（含标定缩放锁定校验）、边缘 F1/Chamfer/P95 数值精度、曲线拟合与尖角保护、参数级尺寸证据禁升格、短线保护性整洁度、自动修正回退上限（`max_repairs=3`）与 `quality-report.json` Schema。
2. **现有能力零回归**：
   - `examples/smoke.py`、`examples/section_smoke.py`、`examples/pen_lines_smoke.py`、`examples/demo.py` 及 `cad-agent-studio` 全量 `pytest` 全部保持通过。
3. **新旧版本分类型对照（SPEC §15.2）**：
   - 在 Phase 1 固化的 5 类测试集上，按 A/B/C/D/E 类别**分别统计**（不以整体平均值掩盖单路线下降）：`Edge Recall`、`Edge Precision`、`Edge F1`、`P95 边缘偏差`、`曲线拟合误差`、`建筑语义错误数`、`重复图元`、`异常短线`、`执行时间`。
4. **阈值制定原则（SPEC §15.3）**：
   - 阈值仅在 Phase 1 基线数据测量完成后结合图纸类型客观设定并写入 `acceptance-criteria.md`，严禁预先编造指标或事后降低标准凑通过。

---

## 6. 风险与应对

| 风险 | 影响 | 缓解措施 |
| --- | --- | --- |
| 参考仓库无开源协议 | 知识产权与合规风险 | 严禁复制代码/样本/文档，仅独立实现公开算法并保留审查记录 |
| `PyMuPDF` (AGPL-3.0) 传染风险 | 商用/分发受限 | P0 `dxf_readback.py` 彻底基于 `ezdxf` + `OpenCV` / `Matplotlib` / `SVG`，剥离强依赖 |
| 局部自动修正造成关键构件或已知尺寸损坏 | 越修越差 | 强制对比修正前后指标与 `known` 尺寸守恒，恶化即拒绝并回退历史最优 |
| E 类干扰图纸目标线稿提取过严导致误判 | 把本应省略的填充算作漏绘，或误删真实墙线 | 区分 `target_linework` 与 `omitted` 清单，并对 `target_linework` 抽检原图强边缘覆盖率 |
| `cad-agent-studio` 与子模块双端逻辑重复 | 维护分裂 | 度量与回读核心下沉至 `image-to-cad-skill`，`cad-agent-studio` 保持薄适配透传 |

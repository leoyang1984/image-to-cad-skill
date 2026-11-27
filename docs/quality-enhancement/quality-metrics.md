# 图纸质量指标定义（Quality Metrics V1.0）

> 对应规范：《Image-to-CAD Quality Enhancement V1.0》第 8、13 节
> 核心原则：视觉保真度、工程尺寸准确性、建筑语义准确性、CAD 图元质量与可编辑性**五维独立呈现**，禁止用单一综合分数掩盖局部严重缺陷。

---

## 1. 视觉保真度指标（`visual_metrics`，来自 `fidelity_eval.py`）

所有边缘距离均基于 `dxf_readback.py::render_eval_mask` 从**最终落盘 DXF** 回读渲染的统一线宽掩码与目标线稿掩码计算：

| 指标字段 | 数学/算法定义 | 物理意义 |
| --- | --- | --- |
| `edge_recall` | $\frac{\|\{p \in E_{\text{target}} : d(p, E_{\text{cad}}) \le \tau\}\|}{\|E_{\text{target}}\|}$ | 目标线稿被 DXF 覆盖的比例（低值代表**漏绘**） |
| `edge_precision` | $\frac{\|\{q \in E_{\text{cad}} : d(q, E_{\text{target}}) \le \tau\}\|}{\|E_{\text{cad}}\|}$ | DXF 线条命中目标线稿的比例（低值代表**多绘/杂线**） |
| `edge_f1` | $\frac{2 \cdot P \cdot R}{P + R}$ | 漏绘与多绘的调和综合评价 |
| `chamfer_bidirectional_px` | $\frac{1}{2}(\bar{d}_{C \to T} + \bar{d}_{T \to C})$ | 双向平均最近邻边缘偏差（px） |
| `p95_edge_distance_px` | $\max(P_{95}(d_{C \to T}), P_{95}(d_{T \to C}))$ | 捕捉局部较大偏移或缺失的最坏 5% 边缘距离（px） |
| `chamfer_bidirectional_units` / `p95_edge_distance_units` | 仅当存在可靠 `calibration` 时乘以 `scale_per_px` 换算 | 物理长度单位下的参考边缘偏差（不作为施工精度证明） |
| `target_retention_ratio` | 预处理后的目标线稿对原图强 Canny 边缘的 5px 邻域覆盖率 | 防止干扰清理阶段误删真实墙体/主轮廓 |
| `local_error_regions[]` | $6 \times 4$ 网格分块统计缺绘/多绘像素数与局部 P95，按严重度降序 | 为局部自动修正（P2）与 HTML 审查跳转提供精确包围盒 |

### 匹配容差 $\tau$
- 默认自适应公式：`tolerance_px = max(2.5, round(0.0035 * min(W, H), 2))`。
- 明确区分 `raw_metrics`（原始像素坐标）与 `registered_metrics`（受控配准后）。当存在工程比例标定时，`registration.scale_locked = true`（仅允许刚性平移+小角度旋转，严禁自动缩放掩盖尺寸错误）。

---

## 2. CAD 几何与整洁度指标（`geometry_metrics` & `entity_statistics`）

| 指标字段 | 含义 | 说明 |
| --- | --- | --- |
| `dxf_audit_errors` / `dxf_audit_fixes` | `ezdxf.audit()` 错误与自修复数 | 必须为 `0` |
| `invalid_entity_count` | 非有限坐标、非法圆弧/圆/块参照数量 | 必须为 `0` |
| `zero_length_count` | 零长度线段或退化多段线数量 | 应为 `0`（闭合样条已去重首尾点） |
| `duplicate_segment_count` | 同图层无向重复线段数量 | 应为 `0` |
| `short_segment_count` | 低于 `short_threshold` 的短线段数量 | **仅作告警统计，禁止仅凭长度自动删除**（保护门窗细部与踏步） |

---

## 3. 工程尺寸证据与语义指标（`scale_evidence` & `semantic_metrics`）

- **`scale_evidence`**：显式记录 `calibrated`（bool）、`units`、`dxf_units_code`（未标定强制为 `0`）、`scale_per_px`、`evidence_level`（`known` / `scaled` / `inferred` / `unreadable`）。
- **`semantic_metrics`**：记录 `relationship_status`、`architectural_audit_status`、`needs_confirmation_count`、`dangling_seen_count`、`floating_solid_count`、`unclassified_linework`。

---

## 4. 五级验收状态（`status`）

1. **`PASS`**：所有几何、完整性、标定一致性和语义检查通过，且无 `requires_human_review` 项。
2. **`PASS_WITH_WARNINGS`**：核心检查通过，仅存在非阻塞告警（如轻微局部偏差、保护性短线提示）。
3. **`REVIEW_REQUIRED`**：存在待确认开口（`needs_confirmation`）、未分类线稿（`S-LINEWORK`）、悬空看线或需要人工确认的语义/边缘问题。
4. **`BLOCKED`**：输入预检阻断或缺少当前路线必需前提（如未提供可靠标定却要求 `strict-dimensioned` 输出）。
5. **`FAILED`**：DXF 审计错误、空图、非法实体、未标定下违规输出真实尺寸/单位，或语义连接失败/严重视觉失配。

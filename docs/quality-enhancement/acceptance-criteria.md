# 图纸质量验收阈值与基线对照标准（Acceptance Criteria V1.0）

> 对应规范：《Image-to-CAD Quality Enhancement V1.0》第 15.3、15.4 节
> 制定依据：基于 Phase 1 与 P0 实测数据（[baseline-metrics.json](baseline-metrics.json) 与 [p0-metrics.json](p0-metrics.json)）客观设定；一旦确定并锁定，**严禁为使测试通过而事后降低标准**。

---

## 1. P0 实测对照基数（用于锚定合理阈值）

| 测试案例 | 类别 | 基线状态 | P0 实测状态 | Recall | Precision | Edge F1 | Chamfer (px) | P95 (px) |
| --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: |
| `A1_apartment` | `A_plan` | PASS | `REVIEW_REQUIRED` | 0.8845 | 0.7252 | 0.7970 | 1.625 | 5.730 |
| `B1_section_semantic` | `B_section` | **FAIL**（PyMuPDF） | `PASS` | 1.0000 | 0.9747 | 0.9872 | 0.903 | 1.910 |
| `C1_garden` | `C_landscape` | PASS | `PASS` | 0.9999 | 0.9847 | 0.9923 | 0.840 | 1.910 |
| `D1_pen_lines` | `D_linework` | PASS | `PASS` | 0.9966 | 0.9950 | 0.9958 | 0.925 | 1.910 |
| `D2_tilted_linework` | `D_linework` | PASS | `REVIEW_REQUIRED` | 1.0000 | 1.0000 | 1.0000 | 0.748 | 1.910 |
| `E1_colored_plan` | `E_interference` | PASS | `REVIEW_REQUIRED` | 0.3202 | 0.7894 | 0.4556 | 18.434 | 105.432 |
| `E2_hatched_section` | `E_interference` | PASS | `REVIEW_REQUIRED` | 0.8409 | 1.0000 | 0.9136 | 1.690 | 15.280 |

> **关键实测洞察**：`E1_colored_plan` 暴露出当原图含室内网格材质、投影与文字标注而 `omitted` 未在目标线稿提取阶段排除时，直接边缘比较会产生虚低召回率（0.3202）；这是 P1 阶段重点攻克的真实痛点，而非调低阈值。

---

## 2. 按图纸类型的锁定验收阈值（V1.0）

### 2.1 强制全局门禁（所有图纸类型必须满足）
- `dxf_audit_errors == 0` 且 `invalid_entity_count == 0` 且 `zero_length_count == 0`
- `total_entities > 0`
- 未标定模式：`dxf_units_code == 0` 且 `dimension_count == 0`（严禁将推断/像素尺寸伪装为真实工程尺寸）
- `duplicate_segment_count == 0`（自动清理或合规闭合后）

### 2.2 分类型视觉保真阈值（与各自处理路线匹配）

| 图纸类型 | 适用路线 | 最低 Edge Recall | 最低 Edge Precision | 最低 Edge F1 | 最大 Chamfer (px) | 最大 P95 (px) | 语义/拓扑强制门禁 |
| --- | --- | ---: | ---: | ---: | ---: | ---: | --- |
| **A 类：建筑平面图** | `building` | `>= 0.85` | `>= 0.70` | `>= 0.78` | `<= 2.5` | `<= 8.0` | `opening_checks` 无阻断；待确认开口显式入 `REVIEW_REQUIRED` |
| **B 类：建筑剖面图** | `section` (semantic) | `>= 0.90` | `>= 0.90` | `>= 0.90` | `<= 2.0` | `<= 5.0` | `relationship_status != "fail"`；无悬空看线与浮空实体 |
| **C 类：景观平面图** | `landscape` | `>= 0.92` | `>= 0.90` | `>= 0.92` | `<= 2.0` | `<= 5.0` | 自由曲线无正交强制变形、无自相交 |
| **D 类：干净线稿/透视** | `pen/lines`, `linework` | `>= 0.92` | `>= 0.92` | `>= 0.92` | `<= 2.0` | `<= 5.0` | 笔画/线稿无重复；倾斜输入经配准后恢复对齐 |
| **E 类：干扰型图纸**（目标升级后） | `building`/`section` + 干扰抑制 | `>= 0.80` | `>= 0.75` | `>= 0.78` | `<= 4.0` | `<= 15.0` | 干扰填充/阴影/文字不混入主构件层，关键墙体/洞口不漏绘 |

---

## 3. 最低验收红线（SPEC §15.4）

1. 所有现有核心功能回归测试（`smoke.py` 无 PyMuPDF 依赖路线、`section_smoke.py`、`pen_lines_smoke.py`、`cad-agent-studio` 全套 pytest）通过。
2. 不引入 AutoCAD 或 Windows 专属运行时依赖，不新增 AGPL-3.0 强依赖。
3. 每次自动修复迭代保留历史最优版本并支持回退，达到上限后不以更差结果覆盖最优结果。

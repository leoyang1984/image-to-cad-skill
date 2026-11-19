# 建筑剖面布局与导出

用 Reconstruct 把剖面表达为能继续设计的底图。助手或设计师从原图判断构件与空间关系，Python 按布局编译。原图用于判断保留哪些构件以及它们的连接、方向和遮挡。位置和边界可以在有证据时整理。

## 运行

```bash
.venv/bin/python skills/image-to-cad/scripts/convert.py section \
  --intent reconstruct --source reference.png --layout section.json --output section-v1
```

附带经确认的简化稿时加 `--simplified approved.png --approved`。可用 `--approved-sha256 <SHA-256>` 固定同一版本。已有干净线稿可跳过布局参数，执行 `--input-route linework`。它在 `S-LINEWORK` 输出未分类线条，生成可继续编辑的布局 JSON。补充语义之后可用 `--layout` 重新编译。

## 数据格式

`frame` 为 `[0, 0, width, height]`，与归一化后的源图一致。点用像素中心坐标，x 向右，y 向下。DXF 使用 `height - 1 - y`，单位未校准。编译结果写入 `source_image`，含源文件名、SHA-256 和坐标系。再次编译该布局时用同一份源图。可选 `focus: [x1, y1, x2, y2]` 用于预览和 DXF 初始视图，保留全图坐标。

下面的最小例子对应 600 × 400 像素图。墙和楼板相接。墙上的洞口有可见范围，窗型待确认。

```json
{
  "schema_version": 1,
  "frame": [0, 0, 600, 400],
  "interpretation": "human",
  "components": [
    {"id": "w1", "kind": "wall", "axis": [[80, 60], [80, 340]], "thickness": 14},
    {"id": "s1", "kind": "slab", "outline": [[87, 320], [480, 320], [480, 340], [87, 340]]},
    {"id": "o1", "kind": "unresolved", "host": "w1", "outline": [[71, 125], [89, 125], [89, 190], [71, 190]]}
  ],
  "relationships": [{"from": "w1", "to": "s1", "type": "connects"}],
  "omitted": ["材料填充", "人物"],
  "regularization": ["规整近似水平的楼板"],
  "unresolved_questions": ["o1 的窗型待确认"]
}
```

- `id` 全图唯一。 `kind` 可取 `wall`、`slab`、`beam`、`column`、`door`、`window`、`stair`、`ramp`、`foundation`、`unresolved`、`linework`。分别对应 `S-WALL`、`S-SLAB`、`S-BEAM`、`S-COLUMN`、`S-DOOR`、`S-WINDOW`、`S-STAIR`、`S-RAMP`、`S-FOUNDATION`、`S-REVIEW` 和 `S-LINEWORK`。
- 结构实体用闭合 `outline`（可省末尾的起点），或 `axis` 加像素 `thickness`。两者都有时以轮廓画实体。可用 `paths` 记录多条可编辑折线，例如踏步或玻璃分格。给构件加 `certainty: "needs_confirmation"` 和 `notes` 可保留辨认限制，`unresolved` 自动标待确认。
- `door`、`window` 需提供 `host`（墙 ID）及切口 `outline`。可判断洞口但类型不明时用带宿主的 `unresolved`。只看见投影线、宿主未知时用无宿主 `unresolved` 和可见几何。洞口不碰宿主、多个切口重叠或切掉整墙会报错。明确类型的洞口可用 `paths` 指定符号，省略时按宿主墙厚自动夹紧绘制双线外框及双玻璃/门扇符号（墙过薄时退回中线）。
- `relationships` 中 `connects` 检查两构件是否相接。坡道的 `axis` 从实际起点写到终点。用 `ramp_start` 与 `ramp_end` 从坡道分别指向相邻的楼板 ID。遮挡使关系不明时设 `certainty: "needs_confirmation"`，保留推断边界。报告记录各端距离与高差，供人工核查。未声明的关系不会被推断。
- `interpretation` 可用 `human`、`agent`、`model_assisted` 或 `unspecified`。程序线条提取自动写 `automatic_linework`。用 `omitted`、`regularization`、`unresolved_questions` 记录取舍、人工规整和待查问题。

## 剖切轮廓、看线与标注

剖到的墙、梁、板、柱、基础和有实体轮廓的坡道用粗线表达。剖切面后方可见的梁底、墙边或玻璃边线，可用 `kind: "seen"` 和 `paths` 放到细线层 `S-SEEN`。先根据原图区分剖切和投影，再记录可辨认的楼面，可用其 `y` 对齐同一楼面的投影门。仅在原图有依据时统一同类构件厚度、楼层间距或门高，保留原图的错层、开口和踏步。

下面是可追加的字段。示例中的 `s1` 指向本层的楼板构件，`l1` 的 `y` 对应楼板顶面。

```json
{
  "calibration": {
    "units": "mm",
    "scale_per_px": 33.867,
    "origin_px": [133, 586],
    "basis": "scale bar 15 ft = 4572 mm / 135 px",
    "cross_check_scale_per_px": 33.383
  },
  "ground_line": [[0, 543], [84, 543], [292, 543], [292, 634]],
  "voids": [
    {"id": "void-atrium", "bounds": [401, 333, 551, 540]}
  ],
  "rooms": [
    {"id": "rm-dining", "label": "4. DINING", "position": [476, 526], "max_width": 95}
  ],
  "levels": [
    {"id": "l1", "y": 320, "marker_x": [495, 590], "label": "首层", "elevation": "+0.000"}
  ],
  "grids": [
    {"id": "grid-a", "x": 90, "span": [45, 360], "label": "A", "bubble_x": 68}
  ],
  "presentation": {"cut_outline": true, "poche": false}
}
```

- `calibration` 为可选的 1:1 工程单位校准（布局与构件仍按原图像素编写，导出 DXF 与预览时统一按 `(x - ox) * scale` 与 `(oy - y) * scale` 换算）。`units` 支持 `mm`、`cm`、`m`、`in`、`ft`。提供 `cross_check_scale_per_px` 时报告自动记录比例尺与标高校核偏差百分比。无明确比例尺或两个以上已知标高差时省略该字段，保持未校准像素单位。
- `ground_line` 为室外及地下室外侧剖切地坪折线（或折线数组），输出在特粗实线层 `S-GROUND`（线宽 `0.80 mm`），与建筑主体共同建立地上/地下图底关系。
- `voids` 表达双层高或挑空洞口区域，可填 `bounds: [x1, y1, x2, y2]` 自动展开虚线交叉 `X`，或填自定义 `paths`，输出在点虚线层 `S-VOID`（`SECTION_DASHED` 线型，避免与结构斜撑混淆）。
- `rooms` 为可选房间功能标注文字，位于细线层 `S-ROOM`（线宽 `0.13 mm`），按 `max_width` 自动缩放居中排版，便于设计交接并在 CAD 中随时开关。
- `levels` 的 `id` 唯一，`y` 为原图像素坐标。只有提供 `marker_x: [左, 右]` 和 `label` 或 `elevation` 时才输出 `S-LEVEL`。标高文字按原图转写。
- `grids` 的 `id` 唯一，`x` 及 `span: [上, 下]` 定位垂直轴线，`label` 为轴号。可用 `bubble_x` 向旁边错开轴号圆，`bubble_position` 支持 `"bottom"`（默认）或 `"top"`（立面常用上方轴号圆），相应在 `span` 底部或顶部留出轴号空间。轴线、轴号和文字都在 `S-GRID`。
- 会切开剖切墙的门继续用 `kind: "door"` 和 `host`。仅在剖切面后方看见的门，可在 `components` 使用 `{"id":"d1","kind":"projected_door","level":"l1","slab":"s1","x":140,"width":32,"height":72,"door_type":"swing","hinge":"left"}`。编译器检查门底由指定楼板支承，并检查门框是否侵入剖切结构。投影门在 `S-DOOR-PROJECTED` 输出可编辑线条，不切墙。`door_type` 可用 `plain`、`swing`、`double`、`sliding` 或 `elevator`。若原图立面未画开启方向斜线（仅画框与把手），可设 `swing_symbol: "none"` 改绘把手短竖线；不确定时设 `certainty: "needs_confirmation"`，仅绘轮廓。有门型但合页位置不明时省略 `hinge`。楼面或支承无法判断时，用 `unresolved` 保留可见几何。
- `presentation.cut_outline` 启用 `S-CUT-OUTLINE`，在洞口切割后合并相接的剖切结构边界，保留洞口和中庭等内部留白。完整被连续轮廓覆盖的结构图层初始关闭，可在 CAD 或对照页重新打开，原有构件仍可逐件编辑。含独立细部路径或只有轴线的坡道，其图层初始可见。
- 同时设置 `presentation.poche: true` 时，另在 `S-CUT-FILL` 加灰色剖切填充。填充分层并保留孔洞，省略该选项时保持纯线条结构底图。

## 建筑设计逻辑审查与红线

从“视觉临摹”迈向“可继续设计的工程底图”，在编译与回读阶段遵循以下 6 项审查：

1. **工程比例校准**：图面存在比例尺或两个以上明确标高差时，通过 `calibration` 导出 1:1 真实工程单位并在报告写明来源与偏差；无依据时不猜测。
2. **结构传力闭环**：检查屋面板、露台板与大跨转换区域是否有柱、墙、转换梁，或经已锚固 `S-SEEN` 后台墙柱传递支承；无依据的孤立板/梁写入 `architectural_audit.floating_solids`。
3. **图底与地坪层级**：剖切地坪用最粗 `S-GROUND`，剖切轮廓用 `S-CUT-OUTLINE`（`0.50`），剖切洞口/楼梯用 `0.25`，看线/挑空用 `0.18`。
4. **看线不得悬空**：所有 `S-SEEN` 非闭合线段端点（裁切框边界外）须落接于结构边界、`ground_line`、楼梯、洞口或其他看线上；编译器自动扫描并写入 `architectural_audit.dangling_seen_endpoints`。
5. **线型语义明确**：挑空区域使用虚线 `S-VOID`，定位轴线使用点划线 `S-GRID`，不把虚线语义画成连续实线。
6. **严禁无依据脑补**：原图未绘出的防水/保温/找平做法层、缺失的轴号、未绘制的基础尺寸不得自行编造；推断性结构补充（如无大样的地下室接地薄板）必须标 `certainty: "needs_confirmation"` 并记入 `unresolved_questions`。

## 规整与开口保护

容差按图像较短边换算为像素，范围为 0–0.02。局部线段长度与构件厚度会进一步限制移动量。

| `tolerances` 字段 | 默认值 | 作用 |
| --- | --- | --- |
| `tolerance_ratio` | 0.001 | 轻微斜轴与近似平行边界规整的最大位移依据，也用来标记短线。 |
| `relationship_ratio` | 0.002 | 检查已声明构件关系的距离阈值。 |
| `gap_ratio` | 0 | 只对同一未分类构件内、相向且只有唯一候选的短断线做吸附。确认是画线断口后再开启。 |

普通线条会清理重复和共线部分。规则保留已声明连接、靠得很近的构件、宿主墙、坡道方向和踏步。对某一实体设 `"rectify": false` 可保留近斜或近矩形轮廓。重要留白可在顶层 `protected_openings` 用多边形数组标出，阻止附近的端点吸附与共线合并。宿主洞口和待确认开口的轮廓也会加入保护区。报告保存各项程序规整的修改前后坐标。

线稿路线用 Otsu 二值化、细化笔画、提取连通路径及闭合轮廓、折线简化和重复清理。粗笔画只提取一条中心路径。保留曲线外观、灰度或纹理时使用 Trace。已有线稿的轮廓可能代表构件双边界，也可能只是画法，分类和洞口确认仍需要看原图。

## 回读与报告

| 指标 | 检查 |
| --- | --- |
| Relationship | 已声明连接、宿主洞口切割、投影门支承与避让、坡道端点与走向、未知构件和未声明的坡道端点。连通性需要结合原图人工判断。 |
| Geometry | 闭合轮廓合法性、重合边（已声明 `connects` 的同层无重叠接缝自动豁免）、同类实体重叠、短线与规整记录。短踏步可能是合法几何。 |
| Architectural Audit | `dangling_seen_endpoints`（非边界悬空 `S-SEEN` 端点扫描）与 `floating_solids`（孤立无支撑板/梁提示），不阻断导出。 |
| Editability | DXF 回读（含单位校验）、图层、构件 ID（XDATA）、构件用原生 LINE/LWPOLYLINE，可选表现和标注单独计数。 |
| Cleanliness | 填充和文字是否位于选用的专用图层，是否仍有未分类线条。杂纹或有意保留的投影线由视觉验收判断。 |

输出 `redrawn.dxf`、`cad-preview.png`、`layout.json`、`report.json` 和 `review.html`。使用确认稿时还生成 `cleaned.png`。对照页可切换原图、确认稿、DXF 和各构件层。相同布局、源图和设置生成相同图元，DXF 保存元数据可能含时间。设计修改优先从布局或 DXF 构件着手。

合成回归可用 `python examples/section_smoke.py` 运行，覆盖无填充剖面、多层剖面、门窗与通行构件、剖切表现和投影门校验、1:1 比例校准与工程绘图层、建筑逻辑审计、保护区、简化稿版本和普通线稿提取。

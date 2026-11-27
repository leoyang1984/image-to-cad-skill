"""Run unmodified baseline convert.py on Phase 1 fixtures and persist baseline metrics."""
from __future__ import annotations

import json
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import ezdxf

ROOT = Path(__file__).resolve().parents[2]
CONVERT = ROOT / "skills" / "image-to-cad" / "scripts" / "convert.py"
MANIFEST = ROOT / "tests" / "fixtures" / "manifest.json"
OUT_JSON = ROOT / "docs" / "quality-enhancement" / "baseline-metrics.json"
OUT_MD = ROOT / "docs" / "quality-enhancement" / "baseline-report.md"


def run_case(case: dict[str, Any], work_dir: Path) -> dict[str, Any]:
    out_dir = work_dir / case["case_id"]
    cmd = [
        sys.executable,
        str(CONVERT),
        case["mode"],
        "--source",
        str(ROOT / case["source"]),
        "--output",
        str(out_dir),
    ]
    if case.get("layout"):
        cmd.extend(["--layout", str(ROOT / case["layout"])])
    if case["mode"] == "section" and case.get("input_route"):
        cmd.extend(["--input-route", case["input_route"]])

    t0 = time.perf_counter()
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    result: dict[str, Any] = {
        "case_id": case["case_id"],
        "category": case["category"],
        "title": case["title"],
        "mode": case["mode"],
        "input_route": case["input_route"],
        "returncode": proc.returncode,
        "elapsed_ms": elapsed_ms,
        "stderr": proc.stderr.strip(),
        "dxf_generated": False,
        "audit_errors": None,
        "audit_fixes": None,
        "entity_count": 0,
        "entity_types": {},
        "layers": {},
        "preview_generated": False,
        "report_summary": {},
    }

    dxf_path = out_dir / "redrawn.dxf"
    if dxf_path.is_file():
        result["dxf_generated"] = True
        doc = ezdxf.readfile(dxf_path)
        audit = doc.audit()
        result["audit_errors"] = len(audit.errors)
        result["audit_fixes"] = len(audit.fixes)
        types = Counter(ent.dxftype() for ent in doc.modelspace())
        layers = Counter(ent.dxf.layer for ent in doc.modelspace())
        result["entity_count"] = sum(types.values())
        result["entity_types"] = dict(types)
        result["layers"] = dict(layers)
    result["preview_generated"] = (out_dir / "cad-preview.png").is_file()
    report_path = out_dir / "report.json"
    if report_path.is_file():
        result["report_summary"] = json.loads(report_path.read_text(encoding="utf-8"))
    return result


def render_markdown(records: list[dict[str, Any]]) -> str:
    lines = [
        "# 质量基线报告（Phase 1 Baseline Report）",
        "",
        "> 对应规范：《Image-to-CAD Quality Enhancement V1.0》Phase 1（第 5 节）",
        "> 基线代码版本：`2e86b7fbf4b755228d41bc6fcabc35b607da3bf1`（未修改原始核心算法）",
        f"> 运行环境：`Python {sys.version.split()[0]}`（无 `pymupdf` 的跨平台 MIT/BSD 运行时）",
        "",
        "## 1. 基线测试总表",
        "",
        "| Case ID | 类别 | 模式 / 路线 | 状态 | 耗时 (ms) | 图元总数 | 图元类型 | 审计错误 | 预览生成 | 已知基线问题 |",
        "| --- | --- | --- | --- | ---: | ---: | --- | ---: | :---: | --- |",
    ]
    for r in records:
        status = "PASS" if r["returncode"] == 0 else "FAIL"
        types_str = ", ".join(f"{k}:{v}" for k, v in sorted(r["entity_types"].items())) or "—"
        audit_err = str(r["audit_errors"]) if r["audit_errors"] is not None else "—"
        preview_ok = "是" if r["preview_generated"] else "否"
        issue = "—"
        if r["returncode"] != 0:
            last_line = r["stderr"].splitlines()[-1] if r["stderr"] else "unknown error"
            issue = f"执行失败：`{last_line}`"
        elif r["input_route"] == "linework" and r["category"] == "E_interference":
            issue = "无输入预检与干扰分离，土方斜线/文字均被矢量化为未分类线稿（`S-LINEWORK`）"
        elif r["input_route"] == "linework":
            issue = "仅输出 `S-LINEWORK`，无倾斜校正、无配准与边缘 F1/Chamfer 量化指标"
        else:
            issue = "缺少独立 `preflight`、`quality-report.json` 与双边边缘几何保真指标（Recall/Precision/F1/P95）"
        lines.append(
            f"| `{r['case_id']}` | `{r['category']}` | `{r['mode']}/{r['input_route']}` | **{status}** | "
            f"{r['elapsed_ms']:.1f} | {r['entity_count']} | `{types_str}` | {audit_err} | {preview_ok} | {issue} |"
        )

    lines.extend([
        "",
        "## 2. 逐案例基线观察与关键发现",
        "",
        "1. **AGPL 运行时依赖阻断（`B1_section_semantic`）**：`section` 路线启用 `presentation.cut_outline` 后，`review_page.py::write_section_review` 硬编码调用 `PyMuPdfBackend`；在未安装 AGPL `pymupdf` 的环境中直接崩溃，导致无法产出 `redrawn.dxf` 与 `cad-preview.png`。",
        "2. **干扰分离与输入预检缺失（`E1_colored_plan`、`E2_hatched_section`）**：当采用自动 `linework` 提取处理含土方斜线、阴影与文字的图纸时，全部干扰像素均被直接细化为 `LINE`/`LWPOLYLINE`（`E2_hatched_section` 产生大量未分类碎线段），且无前置预检告警或阻断。",
        "3. **缺少统一图像配准与边缘量化指标（全量案例）**：所有路线均未计算 `Edge Recall`、`Edge Precision`、`Edge F1`、双向 `Chamfer Distance` 与 `P95 Edge Distance`，无法客观判断 `D2_tilted_linework`（1.2° 倾斜）或局部漏绘/偏移程度。",
        "4. **缺少结构化 `quality-report.json` 与局部修正闭环**：现有 `report.json` 仅在各路线各自记录局部统计，缺少统一 5 级验收状态（`PASS` / `PASS_WITH_WARNINGS` / `REVIEW_REQUIRED` / `BLOCKED` / `FAILED`）和可定位的问题清单 `issues[]`。",
        "",
        "## 3. 基线数据锁定声明",
        "",
        "- 本次采集结果已同步固化至 [baseline-metrics.json](baseline-metrics.json)，作为后续 P0/P1/P2 新旧版本同集对照的唯一基线依据。",
    ])
    return "\n".join(lines) + "\n"


def main() -> None:
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    records: list[dict[str, Any]] = []
    with TemporaryDirectory() as scratch:
        work = Path(scratch)
        for case in manifest["cases"]:
            records.append(run_case(case, work))

    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps({"commit": "2e86b7fbf4b755228d41bc6fcabc35b607da3bf1", "records": records}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    OUT_MD.write_text(render_markdown(records), encoding="utf-8")
    print(f"Wrote baseline report for {len(records)} cases to {OUT_MD}")


if __name__ == "__main__":
    main()

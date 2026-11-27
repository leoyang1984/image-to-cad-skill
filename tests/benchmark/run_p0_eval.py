"""Run P0 quality evaluation across all Phase 1 (A-E) fixtures and report quantitative metrics."""
from __future__ import annotations

import json
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "skills" / "image-to-cad" / "scripts"
CONVERT = SCRIPTS / "convert.py"
MANIFEST = ROOT / "tests" / "fixtures" / "manifest.json"
OUT_JSON = ROOT / "docs" / "quality-enhancement" / "p0-metrics.json"


def eval_case(case: dict[str, Any], work: Path) -> dict[str, Any]:
    out_dir = work / case["case_id"]
    cmd = [
        sys.executable,
        str(CONVERT),
        case["mode"],
        "--source",
        str(ROOT / case["source"]),
        "--quality-report",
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

    qr_path = out_dir / "quality-report.json"
    qr = json.loads(qr_path.read_text(encoding="utf-8")) if qr_path.is_file() else {}
    return {
        "case_id": case["case_id"],
        "category": case["category"],
        "mode": case["mode"],
        "input_route": case["input_route"],
        "returncode": proc.returncode,
        "elapsed_ms": elapsed_ms,
        "stderr": proc.stderr.strip(),
        "status": qr.get("status"),
        "entity_statistics": qr.get("entity_statistics", {}),
        "registration": qr.get("registration", {}),
        "raw_metrics": qr.get("visual_metrics", {}).get("raw_metrics", {}),
        "registered_metrics": qr.get("visual_metrics", {}).get("registered_metrics", {}),
        "geometry_metrics": qr.get("geometry_metrics", {}),
        "semantic_metrics": qr.get("semantic_metrics", {}),
        "issue_count": len(qr.get("issues", [])),
        "issue_types": [i["issue_type"] for i in qr.get("issues", [])],
    }


def main() -> None:
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    with TemporaryDirectory() as scratch:
        work = Path(scratch)
        records = [eval_case(c, work) for c in manifest["cases"]]
    OUT_JSON.write_text(json.dumps({"records": records}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    for r in records:
        rm = r["registered_metrics"]
        print(
            f"{r['case_id']:22s} | rc={r['returncode']} | status={str(r['status']):18s} | "
            f"R={rm.get('edge_recall')} P={rm.get('edge_precision')} F1={rm.get('edge_f1')} "
            f"Chamfer={rm.get('chamfer_bidirectional_px')} P95={rm.get('p95_edge_distance_px')}"
        )


if __name__ == "__main__":
    main()

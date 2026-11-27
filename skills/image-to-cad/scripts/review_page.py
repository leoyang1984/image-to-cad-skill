"""Build the offline, single-canvas plan review page."""
import base64
import html
import json

import cv2
import numpy as np

from building import read_native
from preview_primitives import paths_svg, render


def data_uri(path, media_type):
    return f"data:{media_type};base64," + base64.b64encode(path.read_bytes()).decode()

def write_overlay_page(out, frame, *, source_path, simplified_path, dxf, labels, title,
                       views, filename, download_name=None, focus=None,
                       stroke_widths=None, vector_preview=False, source_label='原图',
                       calibration=None):
    left, top, right, bottom = frame
    width, height = right-left, bottom-top
    doc, paths = read_native(dxf, (left, top), bottom, calibration=calibration)
    groups = {}
    for path in paths:
        groups.setdefault(path['layer'], []).append(path)
    svg_parts = []
    legend = []
    if focus:
        x1, y1, x2, y2 = focus
        xmin, ymin, xmax, ymax = int(x1), int(y1), int(x2 + 1), int(y2 + 1)
    else:
        xmin, ymin, xmax, ymax = 0, 0, width, height
    preview_size = [xmax - xmin, ymax - ymin]
    # Keep large input sheets inexpensive. SVG keeps the full-resolution vectors.
    zoom = 2 if preview_size[0] * preview_size[1] <= 2_500_000 else 1
    preview = render([], preview_size, zoom=zoom)
    layer_order = stroke_widths if stroke_widths is not None else groups
    for layer in layer_order:
        if layer not in groups:
            continue
        objects = groups[layer]
        stroke_width = stroke_widths[layer] if stroke_widths is not None else None
        rgb = tuple(doc.layers.get(layer).rgb or (34, 34, 34))
        color = '#{:02x}{:02x}{:02x}'.format(*rgb)
        layer_name = html.escape(layer, quote=True)
        svg_parts.append(f'<g data-layer="{layer_name}">{paths_svg(objects, color, stroke_width)}</g>')
        legend.append(f'<label style="color:{color}"><input type="checkbox" data-toggle="{layer_name}" checked> {labels[layer]}</label>')
        # Use the rendered DXF paths as an antialiased coverage mask.
        local = [obj | {'coordinates': [(x - xmin, y - ymin) for x, y in obj['coordinates']]}
                 for obj in objects]
        stroke = max(1, round(zoom * stroke_width)) if stroke_width is not None else zoom
        ink = render(local, preview_size, zoom=zoom, stroke=stroke)[:, :, 0]
        mask = ink < 255
        coverage = ((255 - ink[mask]) / np.float32(235))[:, None]
        preview[mask] = preview[mask] * (1 - coverage) + coverage * np.asarray(rgb[::-1])
    if not cv2.imwrite(str(out/'cad-preview.png'), preview):
        raise OSError('Could not write DXF readback preview')
    if vector_preview:
        vector_box = (f'{focus[0]} {focus[1]} {focus[2] - focus[0]} {focus[3] - focus[1]}'
                      if focus else f'-.5 -.5 {width} {height}')
        (out / 'cad-vector.svg').write_text(
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="{vector_box}">{"".join(svg_parts)}</svg>\n',
            encoding='utf-8',
        )
    write_review_page(out, frame, source_path=source_path, simplified_path=simplified_path, dxf=dxf,
                      title=title, views=views, filename=filename, download_name=download_name,
                      focus=focus, svg_parts=svg_parts, legend=legend, source_label=source_label)
    return doc


def write_section_review(out, frame, *, source_path, simplified_path, dxf, labels, title,
                         views, filename, focus=None, calibration=None):
    """Render the saved DXF, including optional hatches, dashes and annotations."""
    import ezdxf
    from ezdxf.addons.drawing import Frontend, RenderContext, config, layout, svg
    from ezdxf.math import BoundingBox2d
    import section_drafting
    from dxf_readback import render_delivery_preview

    doc = ezdxf.readfile(dxf)
    space = doc.modelspace()
    width, height = frame[2:]
    px_to_dxf, _, _, _ = section_drafting.make_coord_transforms(frame, calibration)
    bounds = BoundingBox2d([px_to_dxf((-.5, height - .5)), px_to_dxf((width - .5, -.5))])
    preview_bounds = bounds
    page_w, page_h = width, height
    if focus:
        x1, y1, x2, y2 = focus
        preview_bounds = BoundingBox2d([px_to_dxf((x1, y2)), px_to_dxf((x2, y1))])
        page_w, page_h = x2 - x1, y2 - y1
    settings = config.Configuration(background_policy=config.BackgroundPolicy.WHITE,
                                    lineweight_scaling=1.6)
    try:
        from ezdxf.addons.drawing.pymupdf import PyMuPdfBackend

        backend = PyMuPdfBackend()
        Frontend(RenderContext(doc), backend, settings).draw_layout(space)
        preview = backend.get_pixmap_bytes(
            layout.Page(page_w, page_h, units=layout.Units.px), fmt='png',
            dpi=192 if page_w * page_h <= 2_500_000 else 96, render_box=preview_bounds,
        )
        (out / 'cad-preview.png').write_bytes(preview)
    except (AssertionError, ImportError):
        render_box = (
            float(preview_bounds.extmin.x),
            float(preview_bounds.extmin.y),
            float(preview_bounds.extmax.x),
            float(preview_bounds.extmax.y),
        )
        zoom = 2 if page_w * page_h <= 2_500_000 else 1
        render_delivery_preview(
            dxf,
            out / 'cad-preview.png',
            render_box=render_box,
            canvas_px=(int(round(page_w * zoom)), int(round(page_h * zoom))),
            dpi=96,
        )

    settings = settings.with_changes(background_policy=config.BackgroundPolicy.OFF)
    page = layout.Page(width, height, units=layout.Units.px)
    groups, legend = [], []
    used = {ent.dxf.layer for ent in space}
    for name, label in labels.items():
        if name not in used:
            continue
        layer = doc.layers.get(name)
        off = layer.is_off()
        try:
            layer.on()
            backend = svg.SVGBackend()
            Frontend(RenderContext(doc), backend, settings).draw_layout(
                space, filter_func=lambda ent: ent.dxf.layer == name)
            vector = backend.get_string(page, render_box=bounds, xml_declaration=False)
        finally:
            if off:
                layer.off()
        # Embed independently so style rules generated for one SVG stay in that layer.
        encoded = base64.b64encode(vector.encode()).decode()
        display = ' display="none"' if off else ''
        checked = '' if off else ' checked'
        escaped = html.escape(name, quote=True)
        groups.append(f'<g data-layer="{escaped}"{display}><image x="-.5" y="-.5" '
                      f'width="{width}" height="{height}" href="data:image/svg+xml;base64,{encoded}"/></g>')
        color = '#{:02x}{:02x}{:02x}'.format(*layer.rgb)
        legend.append(f'<label style="color:{color}"><input type="checkbox" data-toggle="{escaped}"'
                      f'{checked}> {html.escape(label)}</label>')
    write_review_page(out, frame, source_path=source_path, simplified_path=simplified_path, dxf=dxf,
                      title=title, views=views, filename=filename, focus=focus,
                      svg_parts=groups, legend=legend)
    return doc


def write_trace_review(out, frame, *, source_path, simplified_path, dxf, hatches):
    groups = {}
    for hatch in hatches:
        groups.setdefault(hatch['layer'], []).append(hatch)
    svg_parts, legend = [], []
    for layer, entries in groups.items():
        color = '#{:02x}{:02x}{:02x}'.format(*entries[0]['rgb'])
        shapes = []
        for hatch in entries:
            data = ' '.join('M' + ' L'.join(f'{x:.8f},{y:.8f}' for x, y in ring) + ' Z'
                            for ring in hatch['rings'])
            shapes.append(f'<path d="{data}" fill="{color}" fill-rule="evenodd"/>')
        svg_parts.append(f'<g data-layer="{layer}">{"".join(shapes)}</g>')
        legend.append(f'<label style="color:{color}"><input type="checkbox" data-toggle="{layer}" checked> {layer}</label>')
    write_review_page(out, frame, source_path=source_path, simplified_path=simplified_path, dxf=dxf,
                      title='钢笔线稿描摹查看', views={}, filename='review.html',
                      svg_parts=svg_parts, legend=legend,
                      source_label='原图' if simplified_path else '确认稿')


def _quality_drawer_html(quality_report: dict | None, width: int, height: int) -> tuple[str, str, str]:
    if not quality_report:
        return "", "", ""
    status = html.escape(str(quality_report.get("status", "UNKNOWN")))
    scale_ev = quality_report.get("scale_evidence", {})
    calibrated = bool(scale_ev.get("calibrated"))
    scale_badge = (
        f'<span class="badge ok">已标定 ({html.escape(str(scale_ev.get("units", "")))})</span>'
        if calibrated
        else '<span class="badge warn">未标定工程比例（像素坐标）</span>'
    )
    vm = quality_report.get("visual_metrics", {})
    reg_m = vm.get("registered_metrics", {}) if vm.get("evaluated") else {}
    metrics_html = (
        f"Recall: <b>{reg_m.get('edge_recall', '—')}</b> | "
        f"Precision: <b>{reg_m.get('edge_precision', '—')}</b> | "
        f"F1: <b>{reg_m.get('edge_f1', '—')}</b> | "
        f"Chamfer: <b>{reg_m.get('chamfer_bidirectional_px', '—')} px</b> | "
        f"P95: <b>{reg_m.get('p95_edge_distance_px', '—')} px</b>"
        if reg_m
        else "视觉指标未评估"
    )
    rep_hist = quality_report.get("repair_history", [])
    rep_html = f" | 自动修正轮次: <b>{len(rep_hist)}</b>" if rep_hist else ""

    rows = []
    for iss in quality_report.get("issues", []):
        iid = html.escape(str(iss.get("issue_id", "")))
        itype = html.escape(str(iss.get("issue_type", "")))
        sev = html.escape(str(iss.get("severity", "info")))
        action = html.escape(str(iss.get("suggested_action", "")))
        region = iss.get("affected_region")
        if isinstance(region, list) and len(region) == 4:
            rx1, ry1, rx2, ry2 = [float(v) for v in region]
            btn = f'<button type="button" class="jump-issue" data-region="{rx1},{ry1},{rx2},{ry2}">定位区域</button>'
        else:
            btn = '<span class="muted">全局</span>'
        rows.append(
            f'<tr><td><code>{iid}</code></td><td><span class="sev-{sev}">{sev}</span></td>'
            f'<td><code>{itype}</code></td><td>{action}</td><td>{btn}</td></tr>'
        )
    issues_table = (
        '<table class="issue-table"><thead><tr><th>ID</th><th>级别</th><th>类型</th><th>建议处理</th><th>位置</th></tr></thead>'
        f'<tbody>{"".join(rows)}</tbody></table>'
        if rows
        else '<p class="muted">无待处理质量问题。</p>'
    )
    panel = (
        '<section id="quality-panel" class="quality-panel">'
        f'<div class="q-header"><strong>质量报告状态：</strong><span class="badge">{status}</span> {scale_badge}'
        f'<span class="q-metrics">{metrics_html}{rep_html}</span></div>'
        f'<details open><summary>结构化问题清单（{len(rows)} 项）</summary>{issues_table}</details>'
        '</section>'
    )
    return panel, status, ""


def write_review_page(out, frame, *, source_path, simplified_path, dxf, title, views, filename,
                      svg_parts, legend, focus=None, download_name=None, source_label='原图',
                      quality_report=None, comparison_dir=None):
    left, top, right, bottom = frame
    width, height = right - left, bottom - top
    source_type = 'image/jpeg' if source_path.suffix.lower() in ('.jpg', '.jpeg') else 'image/png'
    source = data_uri(source_path, source_type)
    dxf_uri = data_uri(dxf, 'application/dxf')
    view_box = f'-.5 -.5 {width} {height}'
    source_image = f'<image href="{source}" x="-.5" y="-.5" width="{width}" height="{height}" preserveAspectRatio="none"/>'
    generated_image = ''
    simplified_toggle = ''
    if simplified_path is not None:
        generated_type = 'image/jpeg' if simplified_path.suffix.lower() in ('.jpg', '.jpeg') else 'image/png'
        generated = data_uri(simplified_path, generated_type)
        generated_image = f'<image href="{generated}" x="-.5" y="-.5" width="{width}" height="{height}" preserveAspectRatio="none"/>'
        simplified_toggle = '<label><input id="show-simplified" type="checkbox" checked> 已确认简化图</label>'

    comp_dir = comparison_dir if comparison_dir is not None else (out / 'comparison')
    diff_layer = ''
    diff_toggle = ''
    heat_layer = ''
    heat_toggle = ''
    if comp_dir.is_dir():
        diff_png = comp_dir / 'comparison-diff.png'
        heat_png = comp_dir / 'comparison-heatmap.png'
        if diff_png.is_file():
            diff_uri = data_uri(diff_png, 'image/png')
            diff_layer = f'<image href="{diff_uri}" x="-.5" y="-.5" width="{width}" height="{height}" preserveAspectRatio="none"/>'
            diff_toggle = '<label><input id="show-diff" type="checkbox"> 四色差异图</label>'
        if heat_png.is_file():
            heat_uri = data_uri(heat_png, 'image/png')
            heat_layer = f'<image href="{heat_uri}" x="-.5" y="-.5" width="{width}" height="{height}" preserveAspectRatio="none"/>'
            heat_toggle = '<label><input id="show-heatmap" type="checkbox"> 误差热力图</label>'

    quality_panel, _, _ = _quality_drawer_html(quality_report, width, height)

    page = """<!doctype html>
<html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>PAGE_TITLE</title>
<style>
body{margin:0;background:#f3f4f0;color:#25362e;font:15px system-ui}
header,main{padding:16px 24px}h1{margin:0 0 8px;font-size:22px}
button{font:inherit;padding:5px 10px;margin-right:8px;background:white;border:1px solid #aab8af;border-radius:5px;cursor:pointer}
a{color:#155648}nav{display:flex;gap:10px;align-items:center;flex-wrap:wrap}
fieldset{display:flex;gap:12px;align-items:center;flex-wrap:wrap;margin:10px 0;padding:6px 10px 9px;border:1px solid #d1d9d0;border-radius:5px}
legend{font-weight:600}
main{padding-top:0}
.canvas-wrap{display:grid;grid-template-columns:1fr;gap:12px}
.canvas-wrap.side-by-side{grid-template-columns:1fr 1fr}
svg,.side-panel{width:100%;height:clamp(360px,64vh,900px);display:block;background:white;border:1px solid #d1d9d0;border-radius:7px;cursor:grab;touch-action:none;user-select:none}
.side-panel{display:none;overflow:hidden;position:relative;cursor:default}
.canvas-wrap.side-by-side .side-panel{display:flex;align-items:center;justify-content:center}
.side-panel img{max-width:100%;max-height:100%;object-fit:contain}
svg.dragging{cursor:grabbing}
svg path{stroke-width:1.35}
.quality-panel{margin:12px 0;padding:12px 14px;background:#fff;border:1px solid #d1d9d0;border-radius:7px}
.q-header{display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-bottom:8px}
.badge{padding:2px 8px;border-radius:4px;background:#e4ebe6;font-weight:600;font-size:13px}
.badge.ok{background:#daf3e3;color:#145a32}.badge.warn{background:#fdf0d5;color:#8a5300}
.q-metrics{font-size:13px;color:#3d5247}
.issue-table{width:100%;border-collapse:collapse;font-size:13px;margin-top:8px}
.issue-table th,.issue-table td{border-bottom:1px solid #e7ece7;padding:5px 8px;text-align:left}
.sev-critical,.sev-error{color:#b42318;font-weight:700}.sev-warning{color:#b54708;font-weight:600}
.muted{color:#68776f}
</style>
<header><h1>PAGE_TITLE</h1>
<p>切换底图、四色差异图与构件图层查看偏差。点击问题清单可自动定位到对应区域。</p>
<fieldset><legend>图层与对比模式</legend>
<label><input id="show-source" type="checkbox" checked> SOURCE_LABEL</label>
SIMPLIFIED_TOGGLE
<label><input id="show-dxf" type="checkbox" checked> DXF</label>
DIFF_TOGGLE
HEAT_TOGGLE
<label>底图透明度 <input id="source-opacity" type="range" min="0" max="100" value="45" style="width:90px"></label>
<label><input id="toggle-side-by-side" type="checkbox"> 并排对照</label>
</fieldset>
<fieldset><legend>DXF 图层</legend>LAYER_LEGEND</fieldset>
<nav><button id="zoom-in" aria-label="放大">＋</button><button id="zoom-out" aria-label="缩小">−</button>
<button id="full">恢复全图</button>VIEW_BUTTONS
<a href="DXF_URI" download="DXF_NAME">下载 DXF</a></nav></header>
<main>
QUALITY_PANEL
<div id="canvas-wrap" class="canvas-wrap">
<div class="side-panel" id="side-source"><img src="SOURCE_DATA_URI" alt="原图并排参考"></div>
<svg id="drawing" viewBox="INITIAL_BOX" aria-label="原图、简化图与 DXF 的叠合画布">
<g id="source">SOURCE_IMAGE</g>
<g id="simplified">GENERATED_IMAGE</g>
<g id="diff" visibility="hidden">DIFF_LAYER</g>
<g id="heatmap" visibility="hidden">HEAT_LAYER</g>
<g id="dxf">CAD_PATHS</g>
<rect id="issue-highlight" x="0" y="0" width="0" height="0" fill="none" stroke="#f59e0b" stroke-width="3" stroke-dasharray="6 4" visibility="hidden"/>
</svg>
</div>
<p>在图上滚动缩放，按住拖动平移。坐标以原图像素计，请注意比例标定状态。</p></main>
<script>
const drawing = document.getElementById("drawing");
const views = VIEW_MAP;
const fullWidth = Number(views.full.split(" ")[2]);
function currentBox() {
  const {x, y, width, height} = drawing.viewBox.baseVal;
  return {x, y, width, height};
}
function setBox(x, y, width, height) {
  drawing.setAttribute("viewBox", [x, y, width, height].join(" "));
}
function zoom(factor, anchor) {
  const {x, y, width, height} = currentBox();
  const targetWidth = Math.max(fullWidth / 16, Math.min(fullWidth * 2, width * factor));
  const ratio = targetWidth / width;
  const {x: cx, y: cy} = anchor ?? {x: x + width / 2, y: y + height / 2};
  setBox(cx + (x - cx) * ratio, cy + (y - cy) * ratio, targetWidth, height * ratio);
}
for (const [id, box] of Object.entries(views)) {
  const btn = document.getElementById(id);
  if (btn) btn.onclick = () => {
    drawing.setAttribute("viewBox", box);
    document.getElementById("issue-highlight")?.setAttribute("visibility", "hidden");
  };
}
document.getElementById("zoom-in").onclick = () => zoom(1 / 1.25);
document.getElementById("zoom-out").onclick = () => zoom(1.25);
drawing.addEventListener("wheel", event => {
  if (!event.deltaY) return;
  const matrix = drawing.getScreenCTM();
  if (!matrix) return;
  event.preventDefault();
  const cursor = new DOMPoint(event.clientX, event.clientY).matrixTransform(matrix.inverse());
  zoom(event.deltaY < 0 ? 1 / 1.12 : 1.12, cursor);
}, {passive: false});
let drag;
drawing.addEventListener("pointerdown", event => {
  if (event.button !== 0 || drag) return;
  const matrix = drawing.getScreenCTM();
  if (!matrix) return;
  const inverse = matrix.inverse();
  const start = new DOMPoint(event.clientX, event.clientY).matrixTransform(inverse);
  drag = {id: event.pointerId, inverse, start, box: currentBox()};
  drawing.setPointerCapture(event.pointerId);
  drawing.classList.add("dragging");
});
drawing.addEventListener("pointermove", event => {
  if (drag?.id !== event.pointerId) return;
  const point = new DOMPoint(event.clientX, event.clientY).matrixTransform(drag.inverse);
  const {x, y, width, height} = drag.box;
  setBox(x + drag.start.x - point.x, y + drag.start.y - point.y, width, height);
});
drawing.addEventListener("lostpointercapture", event => {
  if (drag?.id !== event.pointerId) return;
  drag = undefined;
  drawing.classList.remove("dragging");
});
const files = ["source", "simplified", "dxf", "diff", "heatmap"].filter(id => document.getElementById("show-" + id));
const opacitySlider = document.getElementById("source-opacity");
function updateFiles() {
  const visible = files.filter(id => document.getElementById("show-" + id).checked);
  const srcOp = opacitySlider ? (Number(opacitySlider.value) / 100).toFixed(2) : "0.45";
  for (const id of files) {
    const group = document.getElementById(id);
    group.setAttribute("visibility", visible.includes(id) ? "visible" : "hidden");
    if (id === "source" || id === "simplified") {
      group.setAttribute("opacity", visible.length > 1 ? srcOp : "1");
    } else if (id === "diff" || id === "heatmap") {
      group.setAttribute("opacity", "0.85");
    } else {
      group.setAttribute("opacity", "1");
    }
  }
}
for (const id of files) document.getElementById("show-" + id).onchange = updateFiles;
if (opacitySlider) opacitySlider.oninput = updateFiles;
updateFiles();
const sideToggle = document.getElementById("toggle-side-by-side");
if (sideToggle) {
  sideToggle.onchange = () => {
    document.getElementById("canvas-wrap").classList.toggle("side-by-side", sideToggle.checked);
  };
}
for (const toggle of document.querySelectorAll("[data-toggle]")) {
  toggle.onchange = () => document.querySelector('[data-layer="' + toggle.dataset.toggle + '"]')
    .setAttribute("display", toggle.checked ? "inline" : "none");
}
for (const btn of document.querySelectorAll(".jump-issue")) {
  btn.onclick = () => {
    const [x1, y1, x2, y2] = btn.dataset.region.split(",").map(Number);
    const pad = 24;
    const vx = Math.max(-0.5, x1 - pad);
    const vy = Math.max(-0.5, y1 - pad);
    const vw = Math.max(40, (x2 - x1) + pad * 2);
    const vh = Math.max(40, (y2 - y1) + pad * 2);
    setBox(vx, vy, vw, vh);
    const hl = document.getElementById("issue-highlight");
    if (hl) {
      hl.setAttribute("x", x1);
      hl.setAttribute("y", y1);
      hl.setAttribute("width", Math.max(1, x2 - x1));
      hl.setAttribute("height", Math.max(1, y2 - y1));
      hl.setAttribute("visibility", "visible");
    }
  };
}
</script></html>"""
    for token, value in {
        'DXF_URI': dxf_uri, 'INITIAL_BOX': (
            f'{focus[0]} {focus[1]} {focus[2] - focus[0]} {focus[3] - focus[1]}' if focus else view_box
        ), 'SOURCE_IMAGE': source_image, 'SOURCE_DATA_URI': source,
        'GENERATED_IMAGE': generated_image, 'CAD_PATHS': ''.join(svg_parts),
        'SOURCE_LABEL': source_label,
        'SIMPLIFIED_TOGGLE': simplified_toggle,
        'DIFF_TOGGLE': diff_toggle, 'DIFF_LAYER': diff_layer,
        'HEAT_TOGGLE': heat_toggle, 'HEAT_LAYER': heat_layer,
        'QUALITY_PANEL': quality_panel,
        'LAYER_LEGEND': '　'.join(legend),
        'PAGE_TITLE': html.escape(title), 'DXF_NAME': html.escape(download_name or dxf.name, quote=True),
        'VIEW_BUTTONS': ''.join(
            f'<button id="{html.escape(key, quote=True)}">{html.escape(label)}</button>'
            for key, (label, _) in views.items()
        ),
        'VIEW_MAP': json.dumps({'full': view_box, **{key: box for key, (_, box) in views.items()}}),
    }.items():
        page = page.replace(token, value)
    (out/filename).write_text(page, encoding='utf-8')


def attach_quality_report_to_html(html_path, quality_report, comparison_dir, frame):
    """Inject quality-report drawer and comparison diff/heatmap layers into an existing review.html."""
    if not html_path.is_file() or not quality_report:
        return
    width, height = frame[2] - frame[0], frame[3] - frame[1]
    text = html_path.read_text(encoding='utf-8')
    panel_html, _, _ = _quality_drawer_html(quality_report, width, height)
    if panel_html and '<section id="quality-panel"' not in text:
        text = text.replace('<div id="canvas-wrap"', panel_html + '\n<div id="canvas-wrap"', 1)
    if comparison_dir is not None and comparison_dir.is_dir():
        diff_png = comparison_dir / 'comparison-diff.png'
        heat_png = comparison_dir / 'comparison-heatmap.png'
        if diff_png.is_file() and 'id="show-diff"' not in text:
            diff_uri = data_uri(diff_png, 'image/png')
            text = text.replace(
                '<label><input id="show-dxf" type="checkbox" checked> DXF</label>',
                '<label><input id="show-dxf" type="checkbox" checked> DXF</label>\n<label><input id="show-diff" type="checkbox"> 四色差异图</label>',
                1,
            )
            text = text.replace(
                '<g id="diff" visibility="hidden"></g>',
                f'<g id="diff" visibility="hidden"><image href="{diff_uri}" x="-.5" y="-.5" width="{width}" height="{height}" preserveAspectRatio="none"/></g>',
                1,
            )
        if heat_png.is_file() and 'id="show-heatmap"' not in text:
            heat_uri = data_uri(heat_png, 'image/png')
            text = text.replace(
                '<label><input id="show-dxf" type="checkbox" checked> DXF</label>',
                '<label><input id="show-dxf" type="checkbox" checked> DXF</label>\n<label><input id="show-heatmap" type="checkbox"> 误差热力图</label>',
                1,
            )
            text = text.replace(
                '<g id="heatmap" visibility="hidden"></g>',
                f'<g id="heatmap" visibility="hidden"><image href="{heat_uri}" x="-.5" y="-.5" width="{width}" height="{height}" preserveAspectRatio="none"/></g>',
                1,
            )
    html_path.write_text(text, encoding='utf-8')

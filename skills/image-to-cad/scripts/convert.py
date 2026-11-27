#!/usr/bin/env python3
"""Generate audited CAD from a structured plan or an approved pen drawing."""
import argparse
import json
import shutil
import sys
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

def prepare_image(source, target, page=1, dpi=200):
    import cv2
    from image_input import load_image

    image, metadata = load_image(source, page=page, dpi=dpi)
    if not cv2.imwrite(str(target), image):
        raise OSError(f'Could not write {target}')
    return metadata


def export_drawing(args, out):
    import cv2
    from review_page import write_overlay_page, write_section_review
    from building import compile_layout
    from landscape import LAYERS, write_landscape_dxf

    model = json.loads(args.layout.read_text(encoding='utf-8')) if args.layout else None
    with TemporaryDirectory() as scratch:
        source = Path(scratch) / 'source.png'
        metadata = prepare_image(args.source, source)
        width, height = metadata['width'], metadata['height']
        frame = [0, 0, width, height]
        if getattr(args, 'crop_xyxy', None):
            img_full = cv2.imread(str(source))
            if img_full is None:
                raise ValueError(f'Could not read image: {args.source}')
            fh, fw = img_full.shape[:2]
            cx1, cy1, cx2, cy2 = [int(v) for v in args.crop_xyxy]
            if not (0 <= cx1 < cx2 <= fw and 0 <= cy1 < cy2 <= fh):
                raise ValueError('Invalid --crop-xyxy bounds')
            cv2.imwrite(str(source), img_full[cy1:cy2, cx1:cx2])
            width, height = cx2 - cx1, cy2 - cy1
            frame = [0, 0, width, height]
            metadata['width'], metadata['height'] = width, height
            metadata['source_sha256'] = sha256(source.read_bytes()).hexdigest()
        simplified = simplified_meta = None
        if args.simplified:
            simplified = out / 'cleaned.png'
            simplified_meta = prepare_image(args.simplified, simplified)
        extraction = None
        report, views = {}, {}
        write_preview = write_overlay_page
        if args.mode in ('section', 'linework'):
            from section import LAYERS as SECTION_LAYERS, compile_section
            from section_drafting import LAYERS as DRAFTING_LAYERS

            if model is None:
                from linework import extract_linework

                raster = cv2.imread(str(source))
                if getattr(args, 'drop_speckle_px', 0) > 0:
                    gray = cv2.cvtColor(raster, cv2.COLOR_BGR2GRAY)
                    mask = (gray < int(getattr(args, 'ink_threshold', 170))).astype('uint8')
                    import numpy as np

                    num_labels, labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
                    cleaned = np.full_like(gray, 255)
                    min_area = int(args.drop_speckle_px)
                    for idx in range(1, num_labels):
                        area = int(stats[idx, cv2.CC_STAT_AREA])
                        bw = int(stats[idx, cv2.CC_STAT_WIDTH])
                        bh = int(stats[idx, cv2.CC_STAT_HEIGHT])
                        if area >= min_area or max(bw, bh) >= max(4, min_area - 2):
                            cleaned[labels == idx] = 0
                    raster = cv2.cvtColor(cleaned, cv2.COLOR_GRAY2BGR)
                model, extraction = extract_linework(raster, frame)
            if not isinstance(model, dict) or not isinstance(model.get('source_image', {}), dict):
                raise ValueError('Section layout and source_image must be objects')
            prior_hash = model.get('source_image', {}).get('sha256')
            if prior_hash and prior_hash != metadata['source_sha256']:
                raise ValueError('The section layout source hash differs from the supplied source')
            model, report = compile_section(model, frame, out / 'redrawn.dxf')
            model.update(source_image={
                'name': args.source.name, 'sha256': metadata['source_sha256'],
                'coordinate_system': metadata['coordinate_system'],
            }, input_route=args.input_route or ('linework' if args.mode == 'linework' else None))
            if model.get('focus'):
                x1, y1, x2, y2 = model['focus']
                views['section-focus'] = ('放大剖面', f'{x1} {y1} {x2 - x1} {y2 - y1}')
            if report['presentation_layers'] or {'seen', 'projected_door'} & report['component_counts'].keys() or model.get('calibration'):
                write_preview = write_section_review
            labels = {layer: label for layer, (label, _, _) in DRAFTING_LAYERS.items()}
            labels.update({layer: label for layer, label, _ in SECTION_LAYERS.values()})
            title = '光栅线稿矢量化查看' if args.mode == 'linework' else '建筑剖面叠合查看'
        elif args.mode == 'building':
            if model['crop_xyxy'] != frame:
                raise ValueError('The layout frame must match the source image')
            model.update(source=str(source), colored_components=True, symbol_blocks=True)
            compile_layout(model, out)
            labels = {
                'A-WALL': '墙体', 'A-DOOR': '平开门', 'A-WINDOW': '窗',
                'A-GARAGE-DOOR': '车库门', 'A-OPENING-REVIEW': '待确认开口', 'A-STAIR': '楼梯',
            }
            title = '建筑平面图叠合查看'
        else:
            if model['frame'] != frame:
                raise ValueError('The layout frame must match the source image')
            ids = [path['id'] for path in model['paths']]
            if not ids or len(ids) != len(set(ids)):
                raise ValueError('Landscape paths need unique IDs and cannot be empty')
            write_landscape_dxf(model, out / 'redrawn.dxf')
            labels = {layer: label for layer, (label, _) in LAYERS.items()}
            title = '景观平面图叠合查看'
        filename = 'review.html' if args.mode in ('section', 'linework') else f'{args.output.name}-review.html'
        preview_kwargs = {'calibration': model.get('calibration')} if (
            write_preview is write_section_review or args.mode == 'building'
        ) else {}
        saved = write_preview(
            out, frame, source_path=source, simplified_path=simplified,
            dxf=out / 'redrawn.dxf', labels=labels, title=title, views=views, filename=filename,
            focus=model.get('focus') if args.mode in ('section', 'linework') else None,
            **preview_kwargs,
        )
        if not len(saved.modelspace()) or cv2.imread(str(out / 'cad-preview.png')) is None:
            raise ValueError('The readback has no previewable entities')
        audit = saved.audit()
        if audit.errors or audit.fixes:
            raise ValueError('DXF audit requires repair')
        report_file = out / 'report.json'
        if args.mode in ('section', 'linework'):
            from section import audit_section

            audit_section(saved, model, report)
            if extraction:
                report['linework_extraction'] = extraction
                report['limitations'].append('Raster extraction produces unclassified linework; building semantics require interpretation.')
        elif report_file.exists():
            report = json.loads(report_file.read_text())
        if filename != 'review.html':
            shutil.copyfile(out / filename, out / 'review.html')
        types = {entity.dxftype() for entity in saved.modelspace()}
        report.setdefault('relationship', {
            'status': 'needs_review' if report.get('needs_confirmation') else (
                'pass' if report.get('opening_checks') else 'not_assessed'
            ),
            'hosted_openings': report.get('opening_checks', []),
        })
        report.setdefault('geometry', {'status': 'pass', 'dxf_audit_errors': len(audit.errors)})
        report.setdefault('editability', {
            'status': 'pass', 'entity_types': sorted(types), 'geometry_is_layered': True,
        })
        report.setdefault('cleanliness', {
            'status': 'pass', 'has_hatch': 'HATCH' in types, 'has_text': bool(types & {'TEXT', 'MTEXT'}),
            'visual_review_required': True,
        })
        report.update(entities=len(saved.modelspace()), source_sha256=metadata['source_sha256'],
                      review_page=filename)
        if simplified_meta:
            size = [simplified_meta['width'], simplified_meta['height']]
            report['simplified_size_px'] = size
            report['simplified_frame_match'] = size == [width, height]
            if not report['simplified_frame_match']:
                print('warning: the simplified image differs in size from the source; '
                      'the review page stretches it to the source frame', file=sys.stderr)
        model['source'] = args.source.name
        if args.simplified:
            model['simplified'] = args.simplified_name
        (out / 'layout.json').write_text(json.dumps(model, ensure_ascii=False, indent=2) + '\n')
        return report


def export_pen_hatch(args, out, approved_hash):
    from pen_dxf import convert_pen
    from review_page import write_trace_review

    cleaned = out / 'cleaned.png'
    report = convert_pen(args.simplified, out)
    prepare_image(args.simplified, cleaned)
    model_file = out / 'layout.json'
    model = json.loads(model_file.read_text(encoding='utf-8'))
    model['approved_image'] = {'name': args.simplified_name, 'sha256': approved_hash}
    original = cleaned
    if args.source:
        original = out.parent / 'pen-reference.png'
        metadata = prepare_image(args.source, original)
        report['source_frame_match'] = report['frame_px'] == [metadata['width'], metadata['height']]
        report['source_sha256'] = metadata['source_sha256']
    write_trace_review(out, model['frame'], source_path=original,
                       simplified_path=cleaned if args.source else None,
                       dxf=out / 'redrawn.dxf', hatches=model['hatches'])
    model_file.write_text(json.dumps(model, ensure_ascii=False, separators=(',', ':')) + '\n',
                          encoding='utf-8')
    report.update(
        representation='hatch', review_page='review.html', relationship={'status': 'not_assessed'},
        geometry={'status': 'pass', 'valid_hatch_boundaries': report['entities']},
        editability={'status': 'pass', 'entity_types': ['HATCH'], 'geometry_is_layered': True},
        cleanliness={'status': 'needs_review', 'visual_review_required': True},
    )
    return report


def export_pen_lines(args, out, approved_hash):
    from pen_lines import LAYERS, audit_lines, compile_lines
    from review_page import write_overlay_page

    model = json.loads(args.layout.read_text(encoding='utf-8'))
    if not isinstance(model, dict) or not isinstance(model.get('source_image', {}), dict):
        raise ValueError('Pen layout and source_image must be objects')
    cleaned, simplified_metadata = None, None
    if args.simplified:
        cleaned = out / 'cleaned.png'
        simplified_metadata = prepare_image(args.simplified, cleaned)
        model['approved_image'] = {'name': args.simplified_name, 'sha256': approved_hash}
    if args.source:
        original = out.parent / 'pen-reference.png'
        metadata = prepare_image(args.source, original)
        reference_name = args.source.name
    else:
        original, metadata = cleaned, simplified_metadata
        reference_name = args.simplified_name
    width, height = metadata['width'], metadata['height']
    frame = [0, 0, width, height]
    reference_hash = metadata['source_sha256']
    prior_hash = model.get('source_image', {}).get('sha256')
    if prior_hash and prior_hash != reference_hash:
        raise ValueError('The pen layout source hash differs from the supplied reference')
    model.update(intent='trace', representation='lines', source_image={
        'name': reference_name, 'sha256': reference_hash,
        'coordinate_system': metadata['coordinate_system'],
    })
    dxf = out / 'redrawn.dxf'
    expected = compile_lines(model, frame, dxf)
    doc = write_overlay_page(
        out, frame, source_path=original, simplified_path=cleaned if args.source else None,
        dxf=dxf, labels={layer: style[0] for layer, style in LAYERS.items()},
        title='透视线稿与 DXF 对照', views={}, filename='review.html', focus=model.get('focus'),
        stroke_widths={layer: style[3] for layer, style in LAYERS.items()}, vector_preview=True,
        source_label='原图' if args.source else '确认稿',
    )
    report = audit_lines(doc, expected)
    report.update(frame_px=[width, height], source_sha256=reference_hash,
                  interpretation=model.get('interpretation', 'unspecified'),
                  out_of_scope=model.get('omitted', []),
                  unresolved_questions=model.get('unresolved_questions', []))
    if simplified_metadata:
        size = [simplified_metadata['width'], simplified_metadata['height']]
        report.update(simplified_size_px=size, simplified_frame_match=size == [width, height])
        if size != [width, height]:
            print('warning: the review page stretches the simplified image to the source frame',
                  file=sys.stderr)
    (out / 'layout.json').write_text(json.dumps(model, ensure_ascii=False, indent=2) + '\n',
                                    encoding='utf-8')
    return report


def drawing_arguments(parser, args):
    if args.mode in ('prepare', 'evaluate', 'preflight'):
        return
    if args.mode == 'linework':
        args.intent = args.intent or 'reconstruct'
        args.input_route = 'linework'
        args.simplified = None
        args.approved = False
        args.approved_sha256 = None
        args.layout = None
        if args.source and args.source.suffix.lower() == '.pdf':
            parser.error('Run prepare with the desired PDF page and DPI, then use its PNG as --source')
        return
    expected = 'trace' if args.mode == 'pen' else 'reconstruct'
    if args.intent and args.intent != expected:
        parser.error(f'{args.mode} supports --intent {expected}')
    args.intent = expected
    if args.simplified and not args.approved:
        parser.error('Obtain explicit user approval before exporting this simplified image')
    if args.approved_sha256 and not args.simplified:
        parser.error('--approved-sha256 requires --simplified')
    if args.source and args.source.suffix.lower() == '.pdf':
        parser.error('Run prepare with the desired PDF page and DPI, then use its PNG as --source')
    args.input_route = args.input_route or ('simplified' if args.simplified else 'direct')
    if (args.input_route == 'simplified') != bool(args.simplified):
        parser.error('Use --simplified together with the simplified input route')
    if args.mode == 'pen':
        if args.representation is None:
            args.representation = 'hatch' if args.simplified and not args.layout else 'lines'
        if args.representation == 'lines':
            if not args.layout or not (args.source or args.simplified):
                parser.error('Pen lines require --layout and --source or --simplified')
        elif not args.simplified or args.layout:
            parser.error('Pen hatch requires --simplified and does not accept --layout')
    if args.mode == 'section' and args.input_route != 'linework' and not args.layout:
        parser.error('Provide --layout, or select --input-route linework for automatic extraction')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='mode', required=True)
    prepare = commands.add_parser('prepare', help='Normalize an image or render one PDF page to PNG')
    prepare.add_argument('source', type=Path)
    prepare.add_argument('--page', type=int, default=1)
    prepare.add_argument('--dpi', type=int, default=200)
    prepare.add_argument('--overwrite', action='store_true', help='Replace output file if it already exists')
    prepare.add_argument('--output', type=Path, required=True)
    linework_cmd = commands.add_parser('linework', help='Extract unclassified CAD linework directly from an architectural drawing image')
    linework_cmd.add_argument('--source', type=Path, required=True)
    linework_cmd.add_argument('--crop-xyxy', nargs=4, type=int, metavar=('X1', 'Y1', 'X2', 'Y2'))
    linework_cmd.add_argument('--drop-speckle-px', type=int, default=6)
    linework_cmd.add_argument('--ink-threshold', type=int, default=170)
    linework_cmd.add_argument('--intent', choices=('reconstruct', 'trace'))
    linework_cmd.add_argument('--quality-report', action='store_true')
    linework_cmd.add_argument('--repair', action='store_true')
    linework_cmd.add_argument('--max-repairs', type=int, default=3)
    linework_cmd.add_argument('--overwrite', action='store_true', help='Atomically replace existing output directory on success')
    linework_cmd.add_argument('--output', type=Path, required=True)
    preflight_cmd = commands.add_parser('preflight', help='Inspect input image quality, skew, clutter, and route recommendation')
    preflight_cmd.add_argument('--source', type=Path, required=True)
    preflight_cmd.add_argument('--drawing-type', default='auto')
    preflight_cmd.add_argument('--profile', default='general')
    preflight_cmd.add_argument('--layout', type=Path)
    preflight_cmd.add_argument('--output', type=Path, required=True)
    evaluate = commands.add_parser('evaluate', help='Evaluate an existing DXF against source image and write quality-report.json')
    evaluate.add_argument('--dxf', type=Path, required=True)
    evaluate.add_argument('--source', type=Path)
    evaluate.add_argument('--drawing-type', default='unknown')
    evaluate.add_argument('--route', default='standalone')
    evaluate.add_argument('--layout', type=Path)
    evaluate.add_argument('--report', type=Path)
    evaluate.add_argument('--comparison-dir', type=Path)
    evaluate.add_argument('--registration', choices=('auto', 'identity', 'similarity', 'homography'), default='auto')
    evaluate.add_argument('--output', type=Path, required=True)
    for mode in ('building', 'landscape', 'section', 'pen'):
        command = commands.add_parser(mode)
        command.add_argument('--source', type=Path, required=mode != 'pen')
        command.add_argument('--layout', type=Path, required=mode in ('building', 'landscape'))
        if mode == 'pen':
            command.add_argument('--representation', choices=('lines', 'hatch'),
                                 help='Editable lines with a layout, or legacy HATCH with a simplified image alone')
        if mode == 'section':
            command.add_argument('--input-route', choices=('direct', 'simplified', 'linework'))
        else:
            command.set_defaults(input_route=None)
        command.add_argument('--intent', choices=('reconstruct', 'trace'))
        command.add_argument('--simplified', type=Path)
        command.add_argument('--approved', action='store_true',
                             help='The user explicitly approved this exact simplified image')
        command.add_argument('--approved-sha256',
                             help='Optionally pin the approved image bytes to a SHA-256 digest')
        command.add_argument('--quality-report', action='store_true',
                             help='Emit standardized quality-report.json and P0 comparison artifacts')
        command.add_argument('--repair', action='store_true',
                             help='Run bounded local repair loop (up to 3 rounds) with historical best rollback')
        command.add_argument('--max-repairs', type=int, default=3)
        command.add_argument('--overwrite', action='store_true', help='Atomically replace existing output directory on success')
        command.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()

    drawing_arguments(parser, args)
    if args.mode == 'preflight':
        from preflight import run_preflight

        layout_data = json.loads(args.layout.read_text(encoding='utf-8')) if args.layout else None
        rep = run_preflight(
            args.source.resolve(),
            drawing_type=args.drawing_type,
            profile=args.profile,
            layout_data=layout_data,
            output_path=args.output.resolve(),
        )
        print(json.dumps({'recommended_route': rep['recommended_route'], 'blocking_issues': len(rep['blocking_issues'])}, ensure_ascii=False))
        return
    if args.mode == 'evaluate':
        from quality_report import build_quality_report

        layout_data = json.loads(args.layout.read_text(encoding='utf-8')) if args.layout else {}
        route_report = json.loads(args.report.read_text(encoding='utf-8')) if args.report else {}
        res = build_quality_report(
            dxf_path=args.dxf.resolve(),
            drawing_type=args.drawing_type,
            conversion_route=args.route,
            source_image_path=args.source.resolve() if args.source else None,
            comparison_dir=args.comparison_dir.resolve() if args.comparison_dir else None,
            route_report=route_report,
            layout_data=layout_data,
            registration_mode=args.registration,
            output_path=args.output.resolve(),
        )
        print(json.dumps({'status': res['status'], 'issues': len(res['issues']), 'output': str(args.output)}, ensure_ascii=False))
        return
    if args.output.exists() and not getattr(args, 'overwrite', False):
        parser.error(f'Output already exists: {args.output}')
    if args.mode == 'prepare':
        if args.output.suffix.lower() != '.png' or args.dpi <= 0:
            parser.error('Use a .png output and a positive DPI')
        args.output.parent.mkdir(parents=True, exist_ok=True)
        print(json.dumps(prepare_image(args.source, args.output, args.page, args.dpi), ensure_ascii=False))
        return

    args.output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=args.output.parent) as scratch:
        out = Path(scratch) / 'deliverables'
        out.mkdir()
        approved_hash = None
        if args.simplified:
            args.simplified_name = args.simplified.name
            snapshot = Path(scratch) / ('approved' + args.simplified.suffix)
            shutil.copyfile(args.simplified, snapshot)
            approved_hash = sha256(snapshot.read_bytes()).hexdigest()
            if args.approved_sha256 and approved_hash != args.approved_sha256.lower():
                parser.error('The simplification does not match --approved-sha256')
            args.simplified = snapshot
        if args.mode == 'pen':
            export = export_pen_lines if args.representation == 'lines' else export_pen_hatch
            report = export(args, out, approved_hash)
        else:
            report = export_drawing(args, out)
        if approved_hash:
            report['approved_image_sha256'] = approved_hash
        report.setdefault('units', 'uncalibrated raster pixels')
        report.update(mode=args.mode, intent=args.intent, input_route=args.input_route)
        (out / 'report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')

        # Persist default 1:1 top-bottom comparison & grid coordinate reference for designer review / screenshot micro-edits
        ref_src = getattr(args, 'source', None) or getattr(args, 'simplified', None)
        cropped_eval_src = None
        if ref_src is not None and Path(ref_src).is_file():
            import cv2
            from fidelity_eval import render_grid_reference, render_top_bottom_comparison

            ref_bgr = cv2.imread(str(ref_src), cv2.IMREAD_COLOR)
            if ref_bgr is not None and getattr(args, 'crop_xyxy', None):
                cx1, cy1, cx2, cy2 = [int(v) for v in args.crop_xyxy]
                ref_bgr = ref_bgr[cy1:cy2, cx1:cx2]
                cropped_eval_src = Path(scratch) / 'cropped_source.png'
                cv2.imwrite(str(cropped_eval_src), ref_bgr)
            preview_bgr = cv2.imread(str(out / 'cad-preview.png'), cv2.IMREAD_COLOR) if (out / 'cad-preview.png').is_file() else None
            if ref_bgr is not None:
                render_grid_reference(ref_bgr, out / 'grid-ref.png')
                if preview_bgr is not None:
                    render_top_bottom_comparison(ref_bgr, preview_bgr, out / 'comparison-top-bottom.png')

        if getattr(args, 'quality_report', False) or getattr(args, 'repair', False):
            from review_page import attach_quality_report_to_html
            import cv2
            from fidelity_eval import render_top_bottom_comparison

            out_layout = json.loads((out / 'layout.json').read_text(encoding='utf-8')) if (out / 'layout.json').is_file() else {}
            src_img = cropped_eval_src or (args.source.resolve() if getattr(args, 'source', None) else None)
            if getattr(args, 'repair', False):
                from repair_loop import run_repair_loop

                rep_res = run_repair_loop(
                    dxf_path=out / 'redrawn.dxf',
                    work_dir=Path(scratch) / 'repair',
                    drawing_type=args.mode,
                    conversion_route=f"{args.mode}/{args.input_route or 'direct'}",
                    source_image_path=src_img,
                    route_report=report,
                    layout_data=out_layout,
                    max_repairs=max(0, int(getattr(args, 'max_repairs', 3))),
                )
                qr_data = rep_res['quality_report']
                best_comp = Path(scratch) / 'repair' / 'best_comparison'
                if best_comp.is_dir():
                    shutil.copytree(best_comp, out / 'comparison', dirs_exist_ok=True)
                (out / 'quality-report.json').write_text(json.dumps(qr_data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
            else:
                from quality_report import build_quality_report

                qr_data = build_quality_report(
                    dxf_path=out / 'redrawn.dxf',
                    drawing_type=args.mode,
                    conversion_route=f"{args.mode}/{args.input_route or 'direct'}",
                    source_image_path=src_img,
                    comparison_dir=out / 'comparison',
                    route_report=report,
                    layout_data=out_layout,
                    output_path=out / 'quality-report.json',
                )
            # Refresh top-bottom comparison using full-color cad-preview.png and metrics footer
            if src_img is not None and src_img.is_file() and (out / 'cad-preview.png').is_file():
                s_bgr = cv2.imread(str(src_img), cv2.IMREAD_COLOR)
                p_bgr = cv2.imread(str(out / 'cad-preview.png'), cv2.IMREAD_COLOR)
                if s_bgr is not None and p_bgr is not None:
                    reg_m = qr_data.get('visual_metrics', {}).get('registered_metrics', {})
                    ents = qr_data.get('entity_statistics', {}).get('total_entities', '—')
                    st = qr_data.get('status', '')
                    footer = (
                        f"Status: {st} | Entities: {ents} | "
                        f"Precision: {reg_m.get('edge_precision', '—')} | Edge F1: {reg_m.get('edge_f1', '—')} | "
                        f"Chamfer: {reg_m.get('chamfer_bidirectional_px', '—')} px"
                    )
                    render_top_bottom_comparison(s_bgr, p_bgr, out / 'comparison-top-bottom.png', footer_text=footer)
                    if (out / 'comparison').is_dir():
                        shutil.copyfile(out / 'comparison-top-bottom.png', out / 'comparison' / 'comparison-top-bottom.png')
            frame_box = out_layout.get('frame') or out_layout.get('crop_xyxy')
            if frame_box and len(frame_box) == 4:
                attach_quality_report_to_html(out / 'review.html', qr_data, out / 'comparison', frame_box)
        if args.output.exists():
            if not getattr(args, 'overwrite', False):
                parser.error(f'Output already exists: {args.output}')
            backup = Path(scratch) / 'prev_output'
            args.output.rename(backup)
        out.rename(args.output)
    print(args.output.resolve())


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError) as error:
        raise SystemExit(f'error: {error}') from None

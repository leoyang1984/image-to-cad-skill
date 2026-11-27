"""Regression cases for interpreted sections and clean line extraction."""
import copy
import hashlib
import json
from pathlib import Path
from subprocess import run
import sys
from tempfile import TemporaryDirectory

import ezdxf
from ezdxf.tools.text_size import text_size
from PIL import Image, ImageDraw
from shapely import LineString, Polygon

from smoke import CONVERT

FRAME = [0, 0, 600, 400]


def rect(kind, name, x1, y1, x2, y2, **data):
    return {'kind': kind, 'id': name, 'outline': [[x1, y1], [x2, y1], [x2, y2], [x1, y2]], **data}


def relation(a, b, role='connects'):
    return {'from': a, 'to': b, 'type': role}


def execute(work, name, components=None, relationships=(), *, source='source.png', extra=(), **data):
    result = work / name
    args = [sys.executable, str(CONVERT), 'section', '--intent', 'reconstruct',
            '--source', str(work / source), '--output', str(result), *extra]
    if components is not None:
        layout = work / f'{name}.json'
        layout.write_text(json.dumps({'schema_version': 1, 'frame': FRAME, 'interpretation': 'human',
                                      'components': components, 'relationships': list(relationships), **data}))
        args += ['--layout', str(layout)]
    finished = run(args, text=True, capture_output=True)
    return result, finished


def read_result(result, finished, *, cleaned=False, additional_types=(), expected_units=0):
    assert not finished.returncode, finished.stderr
    expected = {'redrawn.dxf', 'cad-preview.png', 'layout.json', 'report.json', 'review.html', 'comparison-top-bottom.png', 'grid-ref.png'}
    assert {p.name for p in result.iterdir()} == expected | ({'cleaned.png'} if cleaned else set())
    dxf = ezdxf.readfile(result / 'redrawn.dxf')
    audit = dxf.audit()
    assert not audit.errors and not audit.fixes and dxf.units == expected_units
    assert len(dxf.modelspace())
    assert {e.dxftype() for e in dxf.modelspace()} <= {'LINE', 'LWPOLYLINE', *additional_types}
    with Image.open(result / 'cad-preview.png') as preview:
        assert preview.convert('L').getextrema()[0] < 200
    return (dxf, json.loads((result / 'report.json').read_text()),
            json.loads((result / 'layout.json').read_text()))


def entities(doc):
    grouped = {}
    for entity in doc.modelspace():
        if not entity.has_xdata('I2CAD_SECTION'):
            continue
        name = entity.get_xdata('I2CAD_SECTION')[0].value
        if entity.dxftype() == 'LINE':
            a, b = entity.dxf.start, entity.dxf.end
            pts, closed = [(a.x, 399 - a.y), (b.x, 399 - b.y)], False
        else:
            pts = [(x, 399 - y) for x, y in entity.get_points('xy')]
            closed = entity.closed
        grouped.setdefault(name, []).append((entity.dxf.layer, closed, pts))
    return grouped


def simple(work):
    parts = [
        rect('wall', 'wall', 45, 75, 60, 345),
        rect('slab', 'floor', 60, 330, 470, 345),
        {'id': 'independent-beam', 'kind': 'beam', 'axis': [[100, 105], [400, 105.3]], 'thickness': 12},
        {'id': 'pier', 'kind': 'column', 'outline': [[510, 80], [530, 80.2], [530.2, 290], [510, 290]]},
    ]
    links = [relation('wall', 'floor')]
    dxf, report, model = read_result(*execute(work, 'simple', parts, links))
    assert report['relationship']['status'] == 'pass'
    assert len(report['regularization_changes']) == 2
    assert model['components'][2]['axis'][0][1] == model['components'][2]['axis'][1][1]
    assert len({point[0] for point in model['components'][3]['outline']}) == 2
    again, _, _ = read_result(*execute(work, 'simple-repeat', parts, links))
    assert entities(again) == entities(dxf)
    replay, _, _ = read_result(*execute(work, 'simple-replay', model['components'], model['relationships'],
                                         source_image=model['source_image']))
    assert entities(replay) == entities(dxf)


def multi_level(work):
    parts = [rect('column', 'column', 90, 40, 110, 355),
             rect('foundation', 'base', 70, 355, 130, 375)]
    links = [relation('column', 'base')]
    for index, y in enumerate((90, 195, 330), 1):
        parts.append(rect('slab', f'level-{index}', 110, y, 490, y + 16))
        links.append(relation('column', f'level-{index}'))
    parts.append(rect('beam', 'upper-beam', 130, 106, 470, 120))
    links.append(relation('upper-beam', 'level-1'))
    _, report, _ = read_result(*execute(work, 'multi-level', parts, links))
    assert report['component_counts']['slab'] == 3
    assert report['relationship']['status'] == 'pass'
    assert all(r['status'] == 'pass' for r in report['relationship']['connections'])
    moved = copy.deepcopy(parts)
    moved[-1] = rect('beam', 'upper-beam', 130, 122, 470, 140)
    _, bad_report, _ = read_result(*execute(work, 'disconnected', moved, links))
    assert bad_report['relationship']['status'] == 'fail'
    assert bad_report['relationship']['connections'][-1]['status'] == 'disconnected'


def circulation(work):
    parts = [
        rect('wall', 'wall', 60, 50, 75, 330),
        rect('door', 'door', 57, 255, 78, 330, host='wall'),
        rect('window', 'window', 57, 135, 78, 190, host='wall'),
        rect('unresolved', 'unknown', 57, 80, 78, 100, host='wall'),
        rect('slab', 'lower', 75, 330, 170, 345),
        rect('slab', 'upper', 400, 220, 550, 235),
        {'id': 'ramp', 'kind': 'ramp', 'axis': [[170, 330], [290, 271], [400, 220]]},
        {'id': 'stair', 'kind': 'stair', 'paths': [[[405, 218], [405, 205], [418, 205],
                                                 [418, 192], [431, 192], [431, 179]]]},
        {'id': 'spans', 'kind': 'linework',
         'paths': [[[19, 160], [54, 160]], [[80, 160], [110, 160]],
                   [[100, 360], [130, 360]], [[131, 360], [180, 360]],
                   [[220, 360], [250, 360]], [[240, 360], [270, 360]],
                   [[250, 360], [220, 360]], [[300, 360], [320, 360]], [[325, 360], [345, 360]]]},
    ]
    links = [relation('ramp', 'lower', 'ramp_start'), relation('ramp', 'upper', 'ramp_end')]
    barrier = [[321, 353], [324, 353], [324, 367], [321, 367]]
    dxf, report, layout = read_result(*execute(work, 'circulation', parts, links, protected_openings=[barrier],
                                                 tolerances={'gap_ratio': .02}))
    assert report['relationship']['status'] == 'needs_review'
    assert report['relationship']['ramps']['ramp']['elevation_change_px'] == 110
    assert len(report['relationship']['hosted_openings']) == 3
    drawn = entities(dxf)
    for _, closed, pts in drawn['wall']:
        assert closed and Polygon(pts).is_valid
        for item in parts[1:4]:
            opening = Polygon(item['outline']).buffer(-.001)
            assert not LineString([*pts, pts[0]]).intersects(opening)
    assert drawn['stair'][0][2] == [tuple(p) for p in parts[7]['paths'][0]]
    spans = {tuple(path) for _, _, path in drawn['spans']}
    assert ((100, 360), (180, 360)) in spans
    assert ((220, 360), (270, 360)) in spans
    assert ((300, 360), (320, 360)) in spans and ((325, 360), (345, 360)) in spans
    assert len(spans) == 6
    assert layout['source_image']['sha256'] == hashlib.sha256((work / 'source.png').read_bytes()).hexdigest()
    malformed = copy.deepcopy(parts)
    malformed[1]['host'] = 'missing'
    bad, process = execute(work, 'invalid-host', malformed, links)
    assert process.returncode and 'unknown wall host' in process.stderr and not bad.exists()


def drafting(work):
    parts = [
        rect('slab', 'floor', 60, 320, 420, 336),
        rect('slab', 'roof', 60, 85, 420, 100),
        rect('wall', 'west', 60, 100, 75, 320),
        rect('wall', 'east', 405, 100, 420, 320),
        {'id': 'soffit', 'kind': 'seen', 'paths': [[[75, 110], [405, 110]]]},
        {'id': 'door', 'kind': 'projected_door', 'level': 'l1', 'slab': 'floor',
         'x': 120, 'width': 34, 'height': 70, 'door_type': 'swing', 'hinge': 'left'},
        {'id': 'uncertain', 'kind': 'projected_door', 'level': 'l1', 'slab': 'floor',
         'x': 240, 'width': 34, 'height': 70, 'door_type': 'elevator', 'certainty': 'needs_confirmation'},
    ]
    level_label = 'This long floor label should fit inside its marker line'
    levels = [{'id': 'l1', 'y': 320, 'marker_x': [465, 580], 'label': level_label, 'elevation': '+0.000'}]
    grids = [{'id': 'a', 'x': 66, 'span': [50, 350], 'label': 'A', 'bubble_x': 44}]
    result, finished = execute(work, 'drafting', parts, levels=levels, grids=grids,
                               presentation={'cut_outline': True, 'poche': True})
    dxf, report, model = read_result(result, finished, additional_types={'HATCH', 'TEXT', 'CIRCLE'})
    drawn = entities(dxf)
    assert set(drawn) == {part['id'] for part in parts}
    drafts = list(dxf.modelspace())
    cut = [e for e in drafts if e.dxf.layer == 'S-CUT-OUTLINE']
    fills = [e for e in drafts if e.dxftype() == 'HATCH']
    assert len(cut) == 2 and all(e.closed for e in cut)  # Outer contour and the preserved void.
    assert len(fills) == 1 and len(fills[0].paths) == 2
    assert dxf.layers.get('S-WALL').is_off() and dxf.layers.get('S-SLAB').is_off()
    assert dxf.layers.get('S-CUT-OUTLINE').dxf.lineweight > dxf.layers.get('S-SEEN').dxf.lineweight
    assert dxf.layers.get('S-GRID').dxf.linetype == 'SECTION_CENTER'
    text = {e.dxf.text: e for e in drafts if e.dxftype() == 'TEXT'}
    assert set(text) == {'A', level_label, '+0.000'}
    assert text[level_label].dxf.insert.x + text_size(text[level_label]).width <= 580
    assert drawn['door'][0][2][0] == (120, 320) and len(drawn['door']) == 3
    assert len(drawn['uncertain']) == 1
    assert not report['relationship']['hosted_openings']
    assert len(report['relationship']['projected_doors']) == 2
    assert model['levels'] == levels and model['grids'] == grids
    html = (result / 'review.html').read_text()
    assert 'data-toggle="S-WALL">' in html and 'data-layer="S-WALL" display="none"' in html
    assert 'data-toggle="S-CUT-FILL" checked' in html and 'data-toggle="S-LEVEL" checked' in html
    with Image.open(result / 'cad-preview.png') as preview:
        # Solid structure is gray, while the ring's central void remains white.
        assert preview.getpixel((160, 185))[:3] == (184, 190, 197)
        assert preview.getpixel((400, 400))[:3] == (255, 255, 255)

    outline, _, _ = read_result(*execute(work, 'outline-only', parts[:5],
                                          presentation={'cut_outline': True}))
    assert outline.modelspace().query('LWPOLYLINE[layer=="S-CUT-OUTLINE"]')
    assert 'S-CUT-FILL' not in outline.layers

    for label, x, error in [('floating', 435, 'does not stand on slab'),
                            ('overlapping', 58, 'overlaps cut structure')]:
        broken = copy.deepcopy(parts[:6])
        broken[-1]['x'] = x
        failed, process = execute(work, label, broken, levels=levels)
        assert process.returncode and error in process.stderr and not failed.exists()


def engineering_drafting(work):
    calibration = {
        'units': 'mm', 'scale_per_px': 25.0, 'origin_px': [60, 320],
        'basis': 'smoke 25mm/px', 'cross_check_scale_per_px': 24.5,
    }
    parts = [
        rect('slab', 'slab-a', 60, 320, 220, 336),
        rect('slab', 'slab-b', 220, 320, 420, 338),
        rect('slab', 'roof', 60, 85, 420, 100),
        rect('wall', 'west', 60, 100, 75, 320),
        rect('window', 'win', 55, 160, 80, 240, host='west'),
        rect('wall', 'east', 405, 100, 420, 320),
        {'id': 'soffit', 'kind': 'seen', 'paths': [[[75, 110], [405, 110]]]},
        {'id': 'door', 'kind': 'projected_door', 'level': 'l1', 'slab': 'slab-b',
         'x': 260, 'width': 34, 'height': 70, 'door_type': 'swing', 'hinge': 'left',
         'swing_symbol': 'none'},
    ]
    links = [
        relation('west', 'slab-a'), relation('west', 'roof'),
        relation('east', 'slab-b'), relation('east', 'roof'),
        relation('slab-a', 'slab-b'),
    ]
    levels = [{'id': 'l1', 'y': 320, 'marker_x': [450, 560], 'elevation': '+0.000'}]
    grids = [{'id': 'ga', 'x': 60, 'span': [50, 350], 'label': 'G', 'bubble_position': 'top'}]
    ground = [[10, 336], [60, 336], [420, 338], [560, 338]]
    voids = [{'id': 'v1', 'bounds': [120, 140, 200, 300]}]
    rooms = [{'id': 'r1', 'label': 'ATRIUM', 'position': [160, 220], 'max_width': 70}]
    dxf, report, _ = read_result(
        *execute(work, 'engineering', parts, links, levels=levels, grids=grids, ground_line=ground,
                 voids=voids, rooms=rooms, calibration=calibration,
                 presentation={'cut_outline': True, 'poche': True}),
        additional_types={'HATCH', 'TEXT', 'CIRCLE'}, expected_units=4,
    )
    assert report['units'] == 'mm (1:1 calibrated)' and report['dxf_units_code'] == 4
    assert report['calibration']['scale_discrepancy_pct'] == 2.0
    assert report['geometry']['duplicate_edges_on_same_layer'] == 0
    assert report['geometry']['status'] == 'pass'
    assert report['architectural_audit'] == {'dangling_seen_endpoints': [], 'floating_solids': [], 'status': 'pass'}
    assert dxf.layers.get('S-GROUND').dxf.lineweight == 80
    assert dxf.layers.get('S-VOID').dxf.linetype == 'SECTION_DASHED'
    assert dxf.layers.get('S-WINDOW').dxf.lineweight == 25
    top_circle = next(e for e in dxf.modelspace() if e.dxf.layer == 'S-GRID' and e.dxftype() == 'CIRCLE')
    assert top_circle.dxf.center.y > (320 - 50) * 25.0
    ground_pts = next(e for e in dxf.modelspace() if e.dxf.layer == 'S-GROUND').get_points('xy')
    assert ground_pts[0] == (-1250.0, -400.0)
    atrium = next(e for e in dxf.modelspace() if e.dxf.layer == 'S-ROOM' and e.dxftype() == 'TEXT')
    assert atrium.dxf.text == 'ATRIUM' and atrium.get_placement()[1] == (2500.0, 2500.0, 0.0)
    win_ents = [e for e in dxf.modelspace() if e.has_xdata('I2CAD_SECTION') and e.get_xdata('I2CAD_SECTION')[0].value == 'win']
    assert len(win_ents) == 6
    assert all(0.0 <= p.x <= 375.0 for e in win_ents for p in (e.dxf.start, e.dxf.end))
    door_ents = [e for e in dxf.modelspace() if e.has_xdata('I2CAD_SECTION') and e.get_xdata('I2CAD_SECTION')[0].value == 'door']
    assert len(door_ents) == 3

    bad_parts = [
        *parts,
        {'id': 'dangling', 'kind': 'seen', 'paths': [[[120, 200], [180, 200]]]},
        rect('slab', 'float', 450, 150, 520, 165),
    ]
    _, audit_rep, _ = read_result(
        *execute(work, 'engineering-audit', bad_parts, links, levels=levels, ground_line=ground,
                 calibration=calibration, presentation={'cut_outline': True}),
        additional_types={'TEXT'}, expected_units=4,
    )
    arch = audit_rep['architectural_audit']
    assert arch['status'] == 'needs_review'
    assert {e['component'] for e in arch['dangling_seen_endpoints']} == {'dangling'}
    assert {e['component'] for e in arch['floating_solids']} == {'float'}

    pavilion_parts = [
        *parts,
        rect('slab', 'pavilion', 450, 150, 520, 165),
        {'id': 'pavilion-post', 'kind': 'seen', 'paths': [[[480, 165], [480, 338]]]},
    ]
    _, pavilion_rep, _ = read_result(
        *execute(work, 'engineering-pavilion', pavilion_parts, links, levels=levels, ground_line=ground,
                 calibration=calibration, presentation={'cut_outline': True}),
        additional_types={'TEXT'}, expected_units=4,
    )
    assert pavilion_rep['architectural_audit'] == {'dangling_seen_endpoints': [], 'floating_solids': [], 'status': 'pass'}


def routes(work):
    drawing = Image.new('RGB', tuple(FRAME[2:]), 'white')
    draw = ImageDraw.Draw(drawing)
    draw.line([(20, 100), (180, 100)], fill='black', width=7)
    draw.line([(200, 100), (330, 100)], fill='black', width=7)
    draw.line([(250, 100), (250, 160)], fill='black', width=5)
    draw.rectangle((380, 160, 550, 330), outline='black', width=5)
    drawing.save(work / 'clean-line.png')
    dxf, report, layout = read_result(*execute(work, 'linework', source='clean-line.png',
                                                 extra=['--input-route', 'linework']))
    assert report['interpretation'] == 'automatic_linework'
    assert report['relationship']['status'] == 'not_assessed'
    assert report['cleanliness']['unclassified_linework']
    strokes = entities(dxf)['raster-linework']
    assert {layer for layer, _, _ in strokes} == {'S-LINEWORK'}
    assert any(closed for _, closed, _ in strokes), 'rectangle loop was lost'
    left = [pts for _, _, pts in strokes if max(x for x, _ in pts) < 190]
    assert len(left) == 1 and all(abs(y - 100) < 2 for _, y in left[0])
    assert all(not (min(x for x, _ in pts) < 190 < max(x for x, _ in pts)) for _, _, pts in strokes)
    assert layout['input_route'] == 'linework'
    part = [rect('wall', 'wall', 80, 70, 100, 300)]
    clean = work / 'clean-line.png'
    digest = hashlib.sha256(clean.read_bytes()).hexdigest()
    common = ['--input-route', 'simplified', '--simplified', str(clean)]
    result, denied = execute(work, 'unapproved', part, extra=common)
    assert denied.returncode and not result.exists()
    result, wrong_hash = execute(work, 'wrong-hash', part, extra=[*common, '--approved', '--approved-sha256', '0'*64])
    assert wrong_hash.returncode and not result.exists()
    _, report, _ = read_result(*execute(work, 'approved', part,
                                          extra=[*common, '--approved', '--approved-sha256', digest]),
                                 cleaned=True)
    assert report['approved_image_sha256'] == digest and report['simplified_frame_match']


def main():
    with TemporaryDirectory() as directory:
        work = Path(directory)
        image = Image.new('RGB', tuple(FRAME[2:]), 'white')
        ImageDraw.Draw(image).rectangle((50, 60, 500, 345), outline='black')
        image.save(work / 'source.png')
        for case in (simple, multi_level, circulation, drafting, engineering_drafting, routes):
            case(work)
            print(f'{case.__name__}: passed')


if __name__ == '__main__':
    main()

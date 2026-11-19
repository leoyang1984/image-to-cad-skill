"""Optional drawing conventions, calibration, and architectural audits for sections."""
from itertools import pairwise
from math import dist, isfinite

from ezdxf.enums import TextEntityAlignment
from ezdxf.tools.text_size import text_size
from shapely import LineString, Point, Polygon, STRtree, box, union_all
from shapely.ops import unary_union

# Label, RGB, DXF lineweight (hundredths of a millimetre).
LAYERS = {
    'S-CUT-FILL': ('剖切填充', (184, 190, 197), 0),
    'S-CUT-OUTLINE': ('连续剖切轮廓', (25, 30, 35), 50),
    'S-GROUND': ('剖切地坪线', (15, 18, 22), 80),
    'S-VOID': ('挑空虚线标识', (95, 110, 130), 18),
    'S-GRID': ('轴线与轴号', (150, 70, 63), 13),
    'S-LEVEL': ('标高', (118, 70, 150), 18),
    'S-ROOM': ('房间标注', (70, 82, 96), 13),
}
ENTITY_TYPES = {
    'S-CUT-FILL': {'HATCH'},
    'S-CUT-OUTLINE': {'LWPOLYLINE'},
    'S-GROUND': {'LINE', 'LWPOLYLINE'},
    'S-VOID': {'LINE', 'LWPOLYLINE'},
    'S-GRID': {'LINE', 'CIRCLE', 'TEXT'},
    'S-LEVEL': {'LINE', 'LWPOLYLINE', 'TEXT'},
    'S-ROOM': {'TEXT'},
}
DXF_UNITS = {'mm': 4, 'cm': 5, 'm': 6, 'in': 1, 'ft': 2}


def entries(raw, label):
    """Collect a named list of drafting annotations into an ID-indexed dictionary."""
    if not isinstance(raw, list):
        raise ValueError(f'{label} must be an array')
    result = {}
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError(f'Each {label} entry must be an object')
        name = item.get('id')
        if not isinstance(name, str) or not name.strip() or name in result:
            raise ValueError(f'{label} entries need unique, nonempty IDs')
        result[name] = item
    return result


def annotation_text(value):
    """Validate single-line CAD text values."""
    if not isinstance(value, str) or not value or any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValueError('Annotation text must be a nonempty single line')
    return value


def _validate_path(raw_path, frame, point, label):
    if not isinstance(raw_path, list) or len(raw_path) < 2:
        raise ValueError(f'{label} requires at least two points')
    path = [point(p, frame) for p in raw_path]
    if any(a == b for a, b in pairwise(path)):
        raise ValueError(f'{label} contains a zero-length segment')
    return path


def parse_calibration(raw, frame, point):
    """Validate optional 1:1 physical unit calibration metadata."""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError('calibration must be an object')
    units = raw.get('units')
    if not isinstance(units, str) or units not in DXF_UNITS:
        raise ValueError(f'calibration units must be one of {tuple(DXF_UNITS)}')
    scale = raw.get('scale_per_px')
    if type(scale) not in (int, float) or not isfinite(scale) or scale <= 0:
        raise ValueError('calibration scale_per_px must be a finite positive number')
    origin_raw = raw.get('origin_px', [0, frame[3] - 1])
    origin = point(origin_raw, frame)
    result = {
        'units': units,
        'dxf_units': DXF_UNITS[units],
        'scale_per_px': float(scale),
        'origin_px': [float(origin[0]), float(origin[1])],
    }
    if 'basis' in raw and raw['basis'] is not None:
        result['basis'] = annotation_text(raw['basis'])
    if 'cross_check_scale_per_px' in raw and raw['cross_check_scale_per_px'] is not None:
        check = raw['cross_check_scale_per_px']
        if type(check) not in (int, float) or not isfinite(check) or check <= 0:
            raise ValueError('calibration cross_check_scale_per_px must be a finite positive number')
        result['cross_check_scale_per_px'] = float(check)
    return result


def make_coord_transforms(frame, calibration=None):
    """Build (px_to_dxf, dxf_to_px, scale_per_px, dxf_units_code) functions."""
    height = frame[3]
    if not calibration:
        def px_to_dxf(p):
            return float(p[0]), float(height - 1 - p[1])

        def dxf_to_px(p):
            return float(p[0]), float(height - 1 - p[1])

        return px_to_dxf, dxf_to_px, 1.0, 0

    ox, oy = calibration.get('origin_px', [0.0, float(height - 1)])
    scale = float(calibration['scale_per_px'])
    units_code = DXF_UNITS[calibration['units']]

    def px_to_dxf(p):
        return (float(p[0]) - ox) * scale, (oy - float(p[1])) * scale

    def dxf_to_px(p):
        return float(p[0]) / scale + ox, oy - float(p[1]) / scale

    return px_to_dxf, dxf_to_px, scale, units_code


def _parse_ground_lines(raw_ground, frame, point):
    if raw_ground is None:
        return []
    if not isinstance(raw_ground, list):
        raise ValueError('ground_line must be an array of points or polylines')
    if not raw_ground:
        return []
    is_single = (
        isinstance(raw_ground[0], (list, tuple)) and len(raw_ground[0]) == 2
        and type(raw_ground[0][0]) in (int, float)
    )
    sequences = [raw_ground] if is_single else raw_ground
    return [_validate_path(seq, frame, point, 'ground_line') for seq in sequences]


def _parse_voids(raw_voids, frame, point):
    voids = entries(raw_voids, 'voids')
    parsed = {}
    for vid, entry in voids.items():
        paths = []
        if 'bounds' in entry:
            bounds = entry['bounds']
            if not isinstance(bounds, list) or len(bounds) != 4:
                raise ValueError(f'{vid}: void bounds must be [x1, y1, x2, y2]')
            a, b = point(bounds[:2], frame), point(bounds[2:], frame)
            if not (a[0] < b[0] and a[1] < b[1]):
                raise ValueError(f'{vid}: void bounds must have positive width and height')
            paths.extend([[a, b], [(b[0], a[1]), (a[0], b[1])]])
        if 'paths' in entry:
            raw_paths = entry['paths']
            if not isinstance(raw_paths, list) or not raw_paths:
                raise ValueError(f'{vid}: void paths must be a nonempty array')
            paths.extend(_validate_path(p, frame, point, vid) for p in raw_paths)
        if not paths:
            raise ValueError(f'{vid}: void requires bounds or paths')
        parsed[vid] = {**entry, 'paths': paths}
    return parsed


def _parse_rooms(raw_rooms, size, frame, point):
    rooms = entries(raw_rooms, 'rooms')
    parsed = {}
    for rid, entry in rooms.items():
        label = annotation_text(entry.get('label'))
        pos = point(entry.get('position'), frame)
        max_w = entry.get('max_width', 12.0 * size)
        if type(max_w) not in (int, float) or not isfinite(max_w) or max_w <= 0:
            raise ValueError(f'{rid}: room max_width must be positive')
        parsed[rid] = {**entry, 'label': label, 'position': list(pos), 'max_width': float(max_w)}
    return parsed


def parse_drafting(model, frame, point):
    """Parse optional section drafting, annotation, and scale calibration inputs."""
    options = model.get('presentation', {})
    if not isinstance(options, dict) or any(
        name not in {'cut_outline', 'poche'} or type(enabled) is not bool
        for name, enabled in options.items()
    ):
        raise ValueError('presentation accepts boolean cut_outline and poche options')
    if options.get('poche') and not options.get('cut_outline'):
        raise ValueError('poche requires cut_outline')
    levels = entries(model.get('levels', []), 'levels')
    grids = entries(model.get('grids', []), 'grids')
    size = min(frame[2:]) * .0125
    for level in levels.values():
        y = level.get('y')
        point([0, y], frame)
        for key in ('label', 'elevation'):
            if key in level:
                annotation_text(level[key])
        if 'marker_x' in level:
            span = level['marker_x']
            if not isinstance(span, list) or len(span) != 2:
                raise ValueError('marker_x must be [left, right]')
            x0, x1 = span
            point([x0, y - size], frame)
            point([x1, y], frame)
            if x1 - x0 <= 3 * size or not (level.get('label') or level.get('elevation')):
                raise ValueError('A level marker needs room and a label or elevation')
    for grid in grids.values():
        x = grid.get('x')
        span = grid.get('span')
        pos = grid.get('bubble_position', 'bottom')
        if pos not in ('bottom', 'top'):
            raise ValueError('grid bubble_position must be top or bottom')
        if not isinstance(span, list) or len(span) != 2 or not annotation_text(grid.get('label')):
            raise ValueError('A grid needs span [top, bottom] and a label')
        y0, y1 = span
        point([x, y0], frame)
        point([x, y1], frame)
        bubble = grid.get('bubble_x', x)
        jog = 2 * size if bubble != x else 0
        anchor_y = y0 if pos == 'top' else y1
        edge_y = anchor_y - 2 * size if pos == 'top' else anchor_y + 2 * size
        point([bubble, anchor_y], frame)
        point([bubble - size, edge_y], frame)
        point([bubble + size, edge_y], frame)
        if y1 - y0 <= jog:
            raise ValueError('A grid span must descend and leave room for its jog')
    ground_lines = _parse_ground_lines(model.get('ground_line'), frame, point)
    voids = _parse_voids(model.get('voids', []), frame, point)
    rooms = _parse_rooms(model.get('rooms', []), size, frame, point)
    calibration = parse_calibration(model.get('calibration'), frame, point)
    return options, levels, grids, size, ground_lines, voids, rooms, calibration


def projected_door(item, levels, frame, point):
    """Validate and place a projected door box resting on a level slab."""
    name = item['id']
    level = item.get('level')
    slab = item.get('slab')
    if not isinstance(level, str) or level not in levels or not isinstance(slab, str):
        raise ValueError(f'{name}: projected door needs a known level and slab ID')
    if any(key in item for key in ('axis', 'outline', 'paths', 'thickness', 'host')):
        raise ValueError(f'{name}: projected door geometry comes from its level and size')
    kind, hinge = item.get('door_type', 'plain'), item.get('hinge', 'unknown')
    swing_symbol = item.get('swing_symbol', 'hinge')
    if kind not in ('plain', 'swing', 'double', 'elevator', 'sliding') or hinge not in ('left', 'right', 'unknown'):
        raise ValueError(f'{name}: invalid projected door type or hinge')
    if swing_symbol not in ('hinge', 'none'):
        raise ValueError(f'{name}: invalid swing_symbol')
    x, w, h = (item.get(key) for key in ('x', 'width', 'height'))
    if any(type(value) not in (int, float) for value in (x, w, h)) or not (w > 0 and h > 0):
        raise ValueError(f'{name}: projected door needs x and positive width and height')
    base = levels[level]['y']
    point([x, base], frame)
    point([x + w, base - h], frame)
    return box(x, base - h, x + w, base)


def door_strokes(item, shape):
    """Generate editable stroke geometry for a projected door."""
    left, top, right, base = shape.bounds
    width, height = right - left, base - top
    paths = [[(left, base), (left, top), (right, top), (right, base)]]
    kind = item.get('door_type', 'plain')
    if kind == 'plain' or item['certainty'] == 'needs_confirmation':
        return paths
    inset = min(width, height) * .08
    a, b, head = left + inset, right - inset, top + inset
    middle = (a + b) / 2
    paths.append([(a, base), (a, head), (b, head), (b, base)])
    if kind in ('elevator', 'double'):
        paths.append([(middle, head), (middle, base)])
    if kind == 'double':
        paths.extend([[(middle, head), (a, (head + base) / 2), (middle, base)],
                      [(middle, head), (b, (head + base) / 2), (middle, base)]])
    elif kind == 'sliding':
        y = (head + base) / 2
        paths.append([(middle - (b - a) / 4, y), (middle + (b - a) / 4, y)])
    elif kind == 'swing' and item.get('hinge') in ('left', 'right'):
        near, far = (a, b) if item['hinge'] == 'left' else (b, a)
        if item.get('swing_symbol', 'hinge') == 'none':
            offset = inset * .8 * (-1 if item['hinge'] == 'left' else 1)
            mid_y, tick_h = (head + base) / 2, (base - head) * .08
            paths.append([(far + offset, mid_y - tick_h), (far + offset, mid_y + tick_h)])
        else:
            paths.append([(far, head), (near, (head + base) / 2), (far, base)])
    return paths


def cut_shapes(items, shapes, solid_kinds):
    return {name: shapes[name] for name, item in items.items()
            if item['kind'] in solid_kinds or (item['kind'] == 'ramp' and 'outline' in item)}


def check_projected_doors(items, shapes, cuts, tolerance):
    solids = list(cuts.values())
    index = STRtree(solids)
    checks = []
    for name, item in items.items():
        if item['kind'] != 'projected_door':
            continue
        slab = item['slab']
        if slab not in items or items[slab]['kind'] != 'slab':
            raise ValueError(f'{name}: unknown supporting slab {slab}')
        shape = shapes[name]
        x, y, right, base = shape.bounds
        w, h = right - x, base - y
        slack = min(tolerance, w * .05, h * .05)
        foot = LineString([(x + w * .25, base), (right - w * .25, base)])
        if not shapes[slab].buffer(slack).covers(foot):
            raise ValueError(f'{name}: projected door does not stand on slab {slab}')
        interior = box(x + slack, y + slack, right - slack, base - slack)
        if any(solids[i].intersection(interior).area > 1e-7 for i in index.query(interior)):
            raise ValueError(f'{name}: projected door overlaps cut structure')
        checks.append({'door': name, 'level': item['level'], 'slab': slab, 'status': 'pass'})
    return checks


def audit_architectural_logic(items, shapes, cuts, ground_lines, frame, tolerance):
    """Audit drafting logic: dangling S-SEEN endpoints and unsupported slabs/beams."""
    width, height = frame[2:]
    border_tol = max(1.0, tolerance)
    seen_segments = []
    structural_geoms = [LineString(path) for path in ground_lines]
    for name, item in items.items():
        kind = item['kind']
        if kind == 'seen':
            for path in item.get('paths', []):
                seen_segments.append((name, path))
            continue
        if shapes[name].geom_type in ('Polygon', 'MultiPolygon'):
            structural_geoms.append(shapes[name].boundary)
        else:
            structural_geoms.append(shapes[name])
        for path in item.get('paths', []):
            structural_geoms.append(LineString(path))

    base_union = unary_union(structural_geoms) if structural_geoms else None
    dangling = []
    for i, (name, path) in enumerate(seen_segments):
        if path[0] == path[-1]:
            continue
        other_seen = [LineString(p) for j, (_, p) in enumerate(seen_segments) if j != i]
        targets = [*([base_union] if base_union is not None else []), *other_seen]
        if not targets:
            continue
        target = unary_union(targets)
        for end_name, pt in (('start', path[0]), ('end', path[-1])):
            px, py = pt
            if min(px, width - 1 - px, py, height - 1 - py) <= border_tol:
                continue
            d = Point(pt).distance(target)
            if d > tolerance:
                dangling.append({
                    'component': name,
                    'end': end_name,
                    'point_px': [round(px, 2), round(py, 2)],
                    'distance_px': round(d, 3),
                })

    floating = []
    if len(cuts) >= 2:
        ground_geoms = [LineString(path) for path in ground_lines]
        seen_geoms = [LineString(path) for _, path in seen_segments]
        for name, shape in cuts.items():
            if items[name]['kind'] not in ('slab', 'beam'):
                continue
            others = [s for other, s in cuts.items() if other != name] + ground_geoms
            if not others or any(shape.distance(other) <= tolerance for other in others):
                continue
            # Support can also travel through connected off-plane S-SEEN walls/columns.
            visited = set()
            stack = [i for i, sg in enumerate(seen_geoms) if shape.distance(sg) <= tolerance]
            supported = False
            while stack and not supported:
                idx = stack.pop()
                if idx in visited:
                    continue
                visited.add(idx)
                sg = seen_geoms[idx]
                if any(sg.distance(other) <= tolerance for other in others):
                    supported = True
                    break
                for j, nxt in enumerate(seen_geoms):
                    if j not in visited and sg.distance(nxt) <= tolerance:
                        stack.append(j)
            if not supported:
                floating.append({'component': name, 'kind': items[name]['kind']})

    status = 'needs_review' if (dangling or floating) else 'pass'
    return {'dangling_seen_endpoints': dangling, 'floating_solids': floating, 'status': status}


def draw_drafting(doc, cuts, options, levels, grids, size, frame, rings,
                  *, ground_lines=(), voids=(), rooms=(), calibration=None):
    """Draw optional architectural drafting, presentation, and calibrated annotation layers."""
    width, height = frame[2:]
    px_to_dxf, _, scale, _ = make_coord_transforms(frame, calibration)
    size_u = size * scale
    msp = doc.modelspace()

    def xy(p):
        return px_to_dxf(p)

    active = set()

    def fit_label(text, available_width):
        measured = text_size(text).width
        if measured > available_width and measured > 0:
            text.dxf.height *= available_width / measured

    def add_layer(layer, **attrs):
        _, color, weight = LAYERS[layer]
        doc.layers.new(layer, dxfattribs={'lineweight': weight, **attrs}).rgb = color
        active.add(layer)

    if options.get('cut_outline') and cuts:
        mass = union_all(list(cuts.values())).intersection(
            box(-.5, -.5, width - .5, height - .5))
        parts = list(mass.geoms) if hasattr(mass, 'geoms') else [mass]
        parts = [part for part in parts if isinstance(part, Polygon) and not part.is_empty]
        if parts:
            layers = ['S-CUT-OUTLINE']
            if options.get('poche'):
                layers.insert(0, 'S-CUT-FILL')
            for layer in layers:
                add_layer(layer)
                for part in parts:
                    paths = [[xy(p) for p in ring] for ring in rings(part)]
                    if layer == 'S-CUT-FILL':
                        hatch = msp.add_hatch(dxfattribs={'layer': layer})
                        hatch.set_solid_fill(style=0, rgb=LAYERS[layer][1])
                        for i, path in enumerate(paths):
                            hatch.paths.add_polyline_path(path, is_closed=True, flags=1 if i == 0 else 0)
                    else:
                        for path in paths:
                            msp.add_lwpolyline(path, close=True, dxfattribs={'layer': layer})

    if ground_lines:
        add_layer('S-GROUND')
        for path in ground_lines:
            coords = [xy(p) for p in path]
            if len(coords) == 2:
                msp.add_line(*coords, dxfattribs={'layer': 'S-GROUND'})
            else:
                msp.add_lwpolyline(coords, close=False, dxfattribs={'layer': 'S-GROUND'})

    if voids:
        doc.linetypes.new(
            'SECTION_DASHED',
            dxfattribs={
                'description': 'Section dashed void',
                'pattern': [1.2 * size_u, .72 * size_u, -.48 * size_u],
            },
        )
        add_layer('S-VOID', linetype='SECTION_DASHED')
        for void in voids.values():
            for path in void['paths']:
                coords = [xy(p) for p in path]
                if len(coords) == 2:
                    msp.add_line(*coords, dxfattribs={'layer': 'S-VOID'})
                else:
                    msp.add_lwpolyline(coords, close=False, dxfattribs={'layer': 'S-VOID'})

    for level in levels.values():
        if 'marker_x' not in level:
            continue
        layer = 'S-LEVEL'
        if layer not in active:
            add_layer(layer)
        x, right = level['marker_x']
        y = level['y']
        msp.add_line(xy((x, y)), xy((right, y)), dxfattribs={'layer': layer})
        msp.add_lwpolyline([xy(p) for p in ((x, y - size), (x + 2 * size, y - size), (x + size, y))],
                           close=True, dxfattribs={'layer': layer})
        for key, offset in (('label', -.3), ('elevation', 1.1)):
            if level.get(key):
                label_x = x + 2.5 * size
                text = msp.add_text(level[key], height=size_u, dxfattribs={
                    'layer': layer, 'insert': xy((label_x, y + offset * size))})
                fit_label(text, .95 * (right - label_x) * scale)

    if grids:
        layer = 'S-GRID'
        doc.linetypes.new('SECTION_CENTER', dxfattribs={'description': 'Section grid',
                                                        'pattern': [3 * size_u, 1.8 * size_u, -.4 * size_u,
                                                                    .4 * size_u, -.4 * size_u]})
        add_layer(layer, linetype='SECTION_CENTER')
        for grid in grids.values():
            x, (top, bottom) = grid['x'], grid['span']
            bubble = grid.get('bubble_x', x)
            pos = grid.get('bubble_position', 'bottom')
            if pos == 'top':
                start_y = top if x == bubble else top + 2 * size
                msp.add_line(xy((x, start_y)), xy((x, bottom)), dxfattribs={'layer': layer})
                if x != bubble:
                    msp.add_line(xy((x, start_y)), xy((bubble, top)),
                                 dxfattribs={'layer': layer, 'linetype': 'CONTINUOUS'})
                center = xy((bubble, top - size))
            else:
                end = bottom if x == bubble else bottom - 2 * size
                msp.add_line(xy((x, top)), xy((x, end)), dxfattribs={'layer': layer})
                if x != bubble:
                    msp.add_line(xy((x, end)), xy((bubble, bottom)),
                                 dxfattribs={'layer': layer, 'linetype': 'CONTINUOUS'})
                center = xy((bubble, bottom + size))
            msp.add_circle(center, size_u, dxfattribs={'layer': layer, 'linetype': 'CONTINUOUS'})
            text = msp.add_text(grid['label'], height=.95 * size_u, dxfattribs={'layer': layer})
            fit_label(text, 1.65 * size_u)
            text.set_placement(center, align=TextEntityAlignment.MIDDLE_CENTER)

    if rooms:
        add_layer('S-ROOM')
        for room in rooms.values():
            text = msp.add_text(room['label'], height=.58 * size_u, dxfattribs={'layer': 'S-ROOM'})
            fit_label(text, .9 * room['max_width'] * scale)
            text.set_placement(xy(room['position']), align=TextEntityAlignment.MIDDLE_CENTER)

    return active

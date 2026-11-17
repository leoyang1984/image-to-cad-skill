"""Optional drawing conventions applied without changing section components."""
from ezdxf.enums import TextEntityAlignment
from ezdxf.tools.text_size import text_size
from shapely import LineString, Polygon, STRtree, box, union_all

# Label, RGB, DXF lineweight (hundredths of a millimetre).
LAYERS = {
    'S-CUT-FILL': ('剖切填充', (184, 190, 197), 0),
    'S-CUT-OUTLINE': ('连续剖切轮廓', (25, 30, 35), 50),
    'S-GRID': ('轴线与轴号', (150, 70, 63), 13),
    'S-LEVEL': ('标高', (118, 70, 150), 18),
}
ENTITY_TYPES = {
    'S-CUT-FILL': {'HATCH'},
    'S-CUT-OUTLINE': {'LWPOLYLINE'},
    'S-GRID': {'LINE', 'CIRCLE', 'TEXT'},
    'S-LEVEL': {'LINE', 'LWPOLYLINE', 'TEXT'},
}


def entries(raw, label):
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
    if not isinstance(value, str) or any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValueError('Annotation text must be a single line')
    return value


def parse_drafting(model, frame, point):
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
        if not isinstance(span, list) or len(span) != 2 or not annotation_text(grid.get('label')):
            raise ValueError('A grid needs span [top, bottom] and a label')
        y0, y1 = span
        point([x, y0], frame)
        point([x, y1], frame)
        bubble = grid.get('bubble_x', x)
        jog = 2 * size if bubble != x else 0
        point([bubble, y1], frame)
        point([bubble - size, y1 + 2 * size], frame)
        point([bubble + size, y1 + 2 * size], frame)
        if y1 - y0 <= jog:
            raise ValueError('A grid span must descend and leave room for its jog')
    return options, levels, grids, size


def projected_door(item, levels, frame, point):
    name = item['id']
    level = item.get('level')
    slab = item.get('slab')
    if not isinstance(level, str) or level not in levels or not isinstance(slab, str):
        raise ValueError(f'{name}: projected door needs a known level and slab ID')
    if any(key in item for key in ('axis', 'outline', 'paths', 'thickness', 'host')):
        raise ValueError(f'{name}: projected door geometry comes from its level and size')
    kind, hinge = item.get('door_type', 'plain'), item.get('hinge', 'unknown')
    if kind not in ('plain', 'swing', 'double', 'elevator', 'sliding') or hinge not in ('left', 'right', 'unknown'):
        raise ValueError(f'{name}: invalid projected door type or hinge')
    x, w, h = (item.get(key) for key in ('x', 'width', 'height'))
    if any(type(value) not in (int, float) for value in (x, w, h)) or not (w > 0 and h > 0):
        raise ValueError(f'{name}: projected door needs x and positive width and height')
    base = levels[level]['y']
    point([x, base], frame)
    point([x + w, base - h], frame)
    return box(x, base - h, x + w, base)


def door_strokes(item, shape):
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


def draw_drafting(doc, cuts, options, levels, grids, size, frame, rings):
    width, height = frame[2:]
    msp = doc.modelspace()

    def xy(p):
        return p[0], height - 1 - p[1]

    active = set()

    def fit_label(text, available_width):
        width = text_size(text).width
        if width > available_width:
            text.dxf.height *= available_width / width

    def add_layer(layer, **attrs):
        _, color, weight = LAYERS[layer]
        doc.layers.new(layer, dxfattribs={'lineweight': weight, **attrs}).rgb = color
        active.add(layer)
    if options.get('cut_outline') and cuts:
        mass = union_all(list(cuts.values())).intersection(
            box(-.5, -.5, width - .5, height - .5))
        # Extract the polygons if clipping also leaves a point or line on the frame edge.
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
                text = msp.add_text(level[key], height=size, dxfattribs={
                    'layer': layer, 'insert': xy((label_x, y + offset * size))})
                fit_label(text, .95 * (right - label_x))

    if grids:
        layer = 'S-GRID'
        doc.linetypes.new('SECTION_CENTER', dxfattribs={'description': 'Section grid',
                                                        'pattern': [3 * size, 1.8 * size, -.4 * size,
                                                                    .4 * size, -.4 * size]})
        add_layer(layer, linetype='SECTION_CENTER')
        for grid in grids.values():
            x, (top, bottom) = grid['x'], grid['span']
            bubble = grid.get('bubble_x', x)
            end = bottom if x == bubble else bottom - 2 * size
            msp.add_line(xy((x, top)), xy((x, end)), dxfattribs={'layer': layer})
            if x != bubble:
                msp.add_line(xy((x, end)), xy((bubble, bottom)),
                             dxfattribs={'layer': layer, 'linetype': 'CONTINUOUS'})
            center = xy((bubble, bottom + size))
            msp.add_circle(center, size, dxfattribs={'layer': layer, 'linetype': 'CONTINUOUS'})
            text = msp.add_text(grid['label'], height=.95 * size, dxfattribs={'layer': layer})
            fit_label(text, 1.65 * size)
            text.set_placement(center, align=TextEntityAlignment.MIDDLE_CENTER)
    return active

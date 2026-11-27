"""Compile visually interpreted walls and openings into editable CAD."""
from collections import Counter
import hashlib
import json
import math
from pathlib import Path

import cv2
import ezdxf
import numpy as np
from shapely import union_all
from shapely.geometry import LineString, Point, Polygon, box

from preview_primitives import render
from section_drafting import make_coord_transforms, parse_calibration


COMPONENT_STYLES = {
    'A-WALL': (7, None),
    'A-DOOR': (3, (25, 128, 91)),
    'A-WINDOW': (5, (23, 103, 167)),
    'A-GARAGE-DOOR': (6, (144, 65, 157)),
    'A-OPENING-REVIEW': (30, (181, 93, 28)),
}

def wall_frame(wall):
    a,b=np.array(wall['axis'],float);delta=b-a;length=float(np.linalg.norm(delta))
    if length<=0 or wall['width']<=0:raise ValueError('Invalid wall')
    u=delta/length;n=np.array([-u[1],u[0]])
    return a,u,n,length


def _line_intersection_2d(a0, a1, b0, b1):
    denom = (a0[0] - a1[0]) * (b0[1] - b1[1]) - (a0[1] - a1[1]) * (b0[0] - b1[0])
    if abs(denom) <= 1e-9:
        return None
    det1 = a0[0] * a1[1] - a0[1] * a1[0]
    det2 = b0[0] * b1[1] - b0[1] * b1[0]
    return (
        float((det1 * (b0[0] - b1[0]) - (a0[0] - a1[0]) * det2) / denom),
        float((det1 * (b0[1] - b1[1]) - (a0[1] - a1[1]) * det2) / denom),
    )


def _strip_intersection_patch(j_pt, n1, h1, n2, h2):
    """Exact miter/butt quadrilateral where two non-parallel wall strips meet."""
    det = float(n1[0] * n2[1] - n1[1] * n2[0])
    if abs(det) <= 0.12:
        return None
    jx, jy = j_pt
    corners = []
    for s1, s2 in ((-1.0, -1.0), (-1.0, 1.0), (1.0, 1.0), (1.0, -1.0)):
        dx = (s1 * h1 * n2[1] - s2 * h2 * n1[1]) / det
        dy = (n1[0] * s2 * h2 - n2[0] * s1 * h1) / det
        corners.append((jx + dx, jy + dy))
    poly = Polygon(corners)
    if not poly.is_valid:
        poly = poly.buffer(0)
    if poly.is_empty or poly.area <= 1e-6:
        return None
    return poly.intersection(Point(jx, jy).buffer(4.5 * max(h1, h2)))


def _miter_corner_patches(wall_list):
    """Fill missing corner notches at abutting L-corners, T-junctions, and oblique bends."""
    infos = []
    for wall in wall_list:
        a, u, n, length = wall_frame(wall)
        b = a + u * length
        infos.append(((float(a[0]), float(a[1])), (float(b[0]), float(b[1])), u, n, length, float(wall['width']) / 2.0))
    patches = []
    for i, wi in enumerate(infos):
        ai, bi, ui, ni, li, hi = wi
        for wj in infos[i + 1:]:
            aj, bj, uj, nj, lj, hj = wj
            if abs(float(ni[0] * nj[1] - ni[1] * nj[0])) <= 0.12:
                continue
            j_pt = _line_intersection_2d(ai, bi, aj, bj)
            if j_pt is None:
                continue
            max_h = max(hi, hj)
            l_matched = False
            for ep_i in (ai, bi):
                for ep_j in (aj, bj):
                    if math.dist(ep_i, ep_j) <= (hi + hj) * 1.15 and math.dist(j_pt, ep_i) <= 3.5 * max_h and math.dist(j_pt, ep_j) <= 3.5 * max_h:
                        patch = _strip_intersection_patch(j_pt, ni, hi, nj, hj)
                        if patch is not None:
                            patches.append(patch)
                        l_matched = True
                        break
                if l_matched:
                    break
            if l_matched:
                continue
            for term, host in ((wi, wj), (wj, wi)):
                ta, tb, _, tn, _, th = term
                ha, _, hu, hn, hl, hh = host
                for ep in (ta, tb):
                    vx, vy = ep[0] - ha[0], ep[1] - ha[1]
                    proj = vx * hu[0] + vy * hu[1]
                    perp = abs(vx * hn[0] + vy * hn[1])
                    if hh * 0.2 <= proj <= hl - hh * 0.2 and perp <= hh + min(1.5, 0.5 * th) and math.dist(j_pt, ep) <= 3.5 * max_h:
                        patch = _strip_intersection_patch(j_pt, tn, th, hn, hh)
                        if patch is not None:
                            patches.append(patch)
                        break
    return patches

def _pt_in_frame(value, frame):
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise ValueError('Point must have [x, y]')
    x, y = value
    if type(x) not in (int, float) or type(y) not in (int, float) or not (math.isfinite(x) and math.isfinite(y)):
        raise ValueError('Point must be finite')
    return float(x), float(y)


def read_native(path,origin,height,calibration=None):
    """Preview geometry comes from actual DXF, including native ARC sampling."""
    doc=ezdxf.readfile(path);objects=[]
    _, dxf_to_px, _, _ = make_coord_transforms([0, 0, 1, height], calibration)
    entities = (
        (entity, part)
        for entity in doc.modelspace()
        for part in (entity.virtual_entities() if entity.dxftype() == 'INSERT' else [entity])
    )
    for parent, ent in entities:
        kind=ent.dxftype()
        if kind=='LINE':points=[ent.dxf.start,ent.dxf.end];closed=False
        elif kind=='LWPOLYLINE':points=ent.get_points('xy');closed=bool(ent.closed)
        elif kind=='SPLINE':
            points=list(ent.flattening(0.25));closed=bool(ent.closed)
        elif kind=='ARC':
            start=ent.dxf.start_angle;angle=(ent.dxf.end_angle-start)%360
            theta=np.deg2rad(np.linspace(start,start+angle,max(3,int(angle)+1)))
            points=np.array([ent.dxf.center.x+ent.dxf.radius*np.cos(theta),ent.dxf.center.y+ent.dxf.radius*np.sin(theta)]).T;closed=False
        else:raise ValueError(f'Unexpected native entity {kind}')
        local = []
        for p in points:
            fx, fy = dxf_to_px((float(p[0]), float(p[1])))
            local.append([float(fx - origin[0]), float(fy - origin[1])])
        objects.append({'id':parent.dxf.handle,'coordinates':local,'closed':closed,'layer':parent.dxf.layer,'native_type':kind})
    return doc,objects

def compile_layout(model,out):
    source=Path(model['source']);image=cv2.imread(str(source))
    if image is None:raise ValueError('Source missing')
    left,top,right,bottom=model['crop_xyxy'];fh,fw=image.shape[:2];w,h=right-left,bottom-top
    if not 0<=left<right<=fw or not 0<=top<bottom<=fh:raise ValueError('Invalid crop')
    crop=image[top:bottom,left:right];clip=box(0,0,w,h)
    walls={x['id']:x for x in model['walls']}
    if len(walls)!=len(model['walls']):raise ValueError('Duplicate wall IDs')
    solids=[LineString(x['axis']).buffer(x['width']/2,cap_style='flat',join_style='mitre') for x in walls.values()]
    solids.extend(_miter_corner_patches(list(walls.values())))
    original=union_all(solids).intersection(clip);cuts=[];frames={}
    for opening in model['openings']:
        wall=walls[opening['wall']];a,u,n,length=wall_frame(wall)
        start=opening['offset'];span=opening['length']
        if start<0 or span<=0 or start+span>length:raise ValueError('Opening outside host wall')
        p=a+u*start;q=p+u*span;t=wall['width']/2
        cut=Polygon([p+n*t,q+n*t,q-n*t,p-n*t]);cuts.append(cut)
        frames[opening['id']]=(p,q,u,n,wall['width'],cut)
    if any(a.intersection(b).area>1e-8 for i,a in enumerate(cuts) for b in cuts[i+1:]):raise ValueError('Overlapping openings')
    mass=original.difference(union_all(cuts))
    if not mass.is_valid:raise ValueError('Invalid wall area')
    # Crop boundaries are cut ends, not new closing wall edges.
    boundary=mass.boundary.difference(clip.boundary.buffer(1e-7,cap_style='flat'))
    linework=list(boundary.geoms) if hasattr(boundary,'geoms') else [boundary]
    cal = parse_calibration(model.get('calibration'), [0, 0, fw, fh], _pt_in_frame) if model.get('calibration') is not None else None
    px_to_dxf, _, scale, dxf_units = make_coord_transforms([0, 0, fw, fh], cal)
    doc=ezdxf.new('R2010');doc.units=dxf_units;doc.appids.new('REDRAW_PILOT')
    colored_components = model.get('colored_components', False)
    styles = COMPONENT_STYLES if colored_components else {
        layer: (7, None) for layer in ('A-WALL', 'A-DOOR', 'A-WINDOW')
    }
    for layer, (aci, rgb) in styles.items():
        layer_record = doc.layers.new(layer, dxfattribs={'color': aci, 'lineweight': 0})
        if rgb is not None:
            layer_record.rgb = rgb
    if model.get('stairs'):
        stair_layer = doc.layers.new('A-STAIR', dxfattribs={'color': 8})
        stair_layer.rgb = (110, 110, 110)
    def xy(p):return px_to_dxf((float(p[0]+left),float(p[1]+top)))
    def tag(ent,oid):ent.set_xdata('REDRAW_PILOT',[(1000,oid)]);return ent
    for i,geom in enumerate(linework):
        if geom.is_empty:continue
        coords=list(geom.coords);closed=coords[0]==coords[-1]
        if closed:coords=coords[:-1]
        tag(doc.modelspace().add_lwpolyline([xy(p) for p in coords],close=closed,dxfattribs={'layer':'A-WALL'}),f'wall-boundary-{i}')
    for stair in model.get('stairs', []):
        x1,y1,x2,y2 = stair['rect']; direction = stair['direction']; count = int(stair['treads'])
        sid = stair['id']
        if direction not in ('north','south','east','west'):
            raise ValueError(f"Unsupported stair direction {direction}")
        if count < 2 or x2 <= x1 or y2 <= y1:
            raise ValueError(f"Invalid stair {sid}")
        space = doc.modelspace()
        if direction in ('north','south'):
            start,end = (y2,y1) if direction=='north' else (y1,y2)
            for i in range(1,count):
                y = start + (end-start)*i/count
                tag(space.add_line(xy((x1,y)), xy((x2,y)), dxfattribs={'layer':'A-STAIR'}), sid)
            cx = (x1+x2)/2
            tail = (cx, y2 if direction=='north' else y1)
            tip = (cx, y1 if direction=='north' else y2)
        else:
            start,end = (x2,x1) if direction=='west' else (x1,x2)
            for i in range(1,count):
                x = start + (end-start)*i/count
                tag(space.add_line(xy((x,y1)), xy((x,y2)), dxfattribs={'layer':'A-STAIR'}), sid)
            cy = (y1+y2)/2
            tail = (x2 if direction=='west' else x1, cy)
            tip = (x1 if direction=='west' else x2, cy)
        tag(space.add_line(xy(tail), xy(tip), dxfattribs={'layer':'A-STAIR'}), sid)
        ux,uy = tip[0]-tail[0], tip[1]-tail[1]; length=(ux*ux+uy*uy)**.5
        ux,uy = ux/length, uy/length; head=9
        for sign in (1,-1):
            barb = (tip[0]-ux*head - sign*uy*head*.45, tip[1]-uy*head + sign*ux*head*.45)
            tag(space.add_line(xy(tip), xy(barb), dxfattribs={'layer':'A-STAIR'}), sid)
    opening_checks=[]
    for opening in model['openings']:
        oid=opening['id'];p,q,u,n,thickness,cut=frames[oid]
        remaining=mass.intersection(cut.buffer(-1e-5)).area
        if remaining>1e-6:raise ValueError('Opening obstructed')
        opening_checks.append({'id':oid,'kind':opening['kind'],'remaining_wall_area_px2':float(remaining)})
        kind = opening['kind']
        layer = 'A-WINDOW' if kind == 'window' else 'A-DOOR'
        if colored_components:
            layer = {'garage': 'A-GARAGE-DOOR', 'unresolved': 'A-OPENING-REVIEW'}.get(kind, layer)
        space = doc.modelspace()
        anchor = np.zeros(2)
        has_symbol = kind in ('window', 'door', 'garage') or 'panel' in opening
        use_block = model.get('symbol_blocks') and has_symbol
        if use_block:
            anchor = np.array(xy(p))
            space = doc.blocks.new(f'{kind.upper()}-{oid}')
            tag(doc.modelspace().add_blockref(space.name, anchor.tolist(),
                dxfattribs={'layer':layer}), oid)
        symbol_layer = '0' if use_block else layer

        def symbol_xy(point):
            return tuple(np.array(xy(point)) - anchor)

        def symbol_line(a, b):
            return tag(space.add_line(symbol_xy(a), symbol_xy(b), dxfattribs={'layer':symbol_layer}), oid)

        if kind=='window':
            for d in (-thickness/3,0,thickness/3):symbol_line(p+n*d,q+n*d)
        elif kind=='door':
            hinge_end = opening.get('hinge')
            if hinge_end not in ('start', 'end') or opening.get('side') not in (-1,1):
                raise ValueError('Door requires a hinge end and swing side')
            side = opening['side']
            hinge = (q if hinge_end == 'end' else p) + n*side*thickness/2
            radius = opening['length']
            closed_end = hinge + u*radius*(1 if hinge_end == 'start' else -1)
            open_end = hinge + n*side*radius
            symbol_line(hinge, open_end)
            # Transform both endpoint directions into CAD angles, choose the
            # short CCW quarter arc; the requested swing side is preserved.
            angle=lambda end:math.degrees(math.atan2(-(end-hinge)[1],(end-hinge)[0]))%360
            a,b=angle(closed_end),angle(open_end)
            start,end=(a,b) if (b-a)%360<180 else (b,a)
            tag(space.add_arc(symbol_xy(hinge),radius * scale,start,end,dxfattribs={'layer':symbol_layer}),oid)
        elif kind=='garage':
            for d in (-thickness/5, thickness/5):symbol_line(p+n*d,q+n*d)
        elif kind=='unresolved':
            if 'panel' in opening:
                symbol_line(*opening['panel'])
        elif kind!='passage':
            raise ValueError('Unsupported opening kind')
    dxf=out/'redrawn.dxf';doc.saveas(dxf);saved,objects=read_native(dxf,(left,top),fh,calibration=cal)
    audit=saved.audit()
    if audit.errors or audit.fixes:raise ValueError('DXF audit requires repair')
    if any(saved.layers.get(e.dxf.layer).is_off() for e in saved.modelspace()):raise ValueError('Unexpected hidden geometry')
    # Exact readback of wall boundary segments and opening cuts. No per-pixel
    # fit requirement: this is an explicitly regularized visual reconstruction.
    actual_walls=[LineString(o['coordinates']+[o['coordinates'][0]] if o['closed'] else o['coordinates']) for o in objects if o['layer']=='A-WALL']
    delta=union_all(actual_walls).hausdorff_distance(boundary)
    if delta>1e-6:raise ValueError('Saved wall geometry changed')
    wall_segments=[]
    for obj in objects:
        if obj['layer']!='A-WALL':continue
        pts=obj['coordinates']+([obj['coordinates'][0]] if obj['closed'] else [])
        wall_segments.extend(LineString([a,b]) for a,b in zip(pts,pts[1:]) if np.linalg.norm(np.array(a)-b)>1e-6)
    rounded=[tuple(sorted((tuple(np.round(s.coords[0],6)),tuple(np.round(s.coords[1],6))))) for s in wall_segments]
    if len(set(rounded))!=len(rounded):raise ValueError('Duplicate wall segments')
    native_walls=union_all(actual_walls)
    for oid,(_,_,_,_,_,cut) in frames.items():
        if not native_walls.intersection(cut.buffer(-1e-5)).is_empty:raise ValueError(f'Saved wall crosses opening {oid}')
    cv2.imwrite(str(out/'source.png'),crop)
    cv2.imwrite(str(out/'new.png'),render(objects,[w,h],zoom=4))
    overlay=cv2.resize(crop,None,fx=4,fy=4,interpolation=cv2.INTER_NEAREST)
    ink=render(objects,[w,h],zoom=4);overlay[np.min(ink,axis=2)<150]=(50,140,20)
    cv2.imwrite(str(out/'overlay.png'),overlay)
    summary={'scope':'one visually interpreted local layout; not an automatic image-to-CAD recognizer',
        'source_sha256':hashlib.sha256(source.read_bytes()).hexdigest(),'crop_xyxy':model['crop_xyxy'],
        'units': (
            f"calibrated {cal['units']} (1 px = {cal['scale_per_px']} {cal['units']})"
            if cal
            else 'uncalibrated original-image pixels; x right, CAD y up'
        ),
        **({'calibration': cal} if cal else {}),
        'wall_objects':len(walls),'stairs':len(model.get('stairs',[])),'clear_swing_doors':sum(o['kind']=='door' for o in model['openings']),
        'clear_windows':sum(o['kind']=='window' for o in model['openings']),
        'unresolved_door_panels':sum(o['kind']=='unresolved' for o in model['openings']),
        'entity_types':dict(Counter(e.dxftype() for e in saved.modelspace())),
        'layers':dict(Counter(e.dxf.layer for e in saved.modelspace())),
        'native_audit_errors':len(audit.errors),'duplicate_wall_segments':0,
        'wall_readback_hausdorff_px':float(delta),'opening_checks':opening_checks,
        'needs_confirmation':[o for o in model['openings'] if o['certainty']=='needs_confirmation'],
        'assumptions':model['regularization'],'out_of_scope':model['omitted']}
    (out/'report.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2)+'\n')
    return objects,crop,summary

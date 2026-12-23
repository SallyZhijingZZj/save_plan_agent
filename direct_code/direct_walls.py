"""Validate LLM-authored FINAL polygons. This module never edits their vertices."""
import math

from shapely.geometry import LineString, Point, Polygon
from shapely.ops import unary_union

from .wall_geometry import closest_face, segments, shape, triangles_for
from .boundary_review import boundary_policy


def exterior_contact_length(geometry, boundary, precision):
    """Boundary frontage within coordinate-rounding tolerance, not exact overlap.

    Blender float32 vertices and the JSON's double-precision boundary can be
    fractions of a micrometre apart. Point/corner contact still has negligible
    frontage and cannot satisfy the opening-width check below.
    """
    return boundary.boundary.intersection(geometry.buffer(precision)).length


def interior_door_marker(geometry, spec, net, rules):
    """A raised marker on a shared room edge, not a physical wall opening."""
    tolerance = float(rules.get('wall_geometry_tolerance_m',0.005))
    edge_tolerance = float(rules.get('door_edge_tolerance_m',0.00001))
    pair = spec.get('connects',[])
    if len(pair)!=2 or pair[0]==pair[1] or any(key not in net for key in pair):
        raise ValueError('Interior door connects must name two different existing spaces')
    shared = net[pair[0]].boundary.intersection(net[pair[1]].boundary.buffer(edge_tolerance))
    choices = segments(shared)
    if not choices:
        raise ValueError('Interior door rooms do not share an edge; remove the internal gap')
    line = min(choices,key=lambda s:s.distance(geometry.centroid))
    coords = list(line.coords)
    tangent = ((coords[1][0]-coords[0][0])/line.length,(coords[1][1]-coords[0][1])/line.length)
    normal = (-tangent[1],tangent[0])
    origin = Point(line.coords[0])
    if geometry.geom_type!='Polygon' or geometry.interiors:
        raise ValueError('Interior door marker must be one rectangle')
    points = list(geometry.exterior.coords)
    along = [(x-origin.x)*tangent[0]+(y-origin.y)*tangent[1] for x,y in points]
    across = [(x-origin.x)*normal[0]+(y-origin.y)*normal[1] for x,y in points]
    width,depth = max(along)-min(along),max(across)-min(across)
    requested = float(spec['opening_width'])
    if not math.isfinite(requested) or requested<=0 or abs(width-requested)>2*tolerance:
        raise ValueError(f'Marker width {width:.4f}m does not match opening_width={requested}')
    minimum = float(rules.get('minimum_interior_door_depth_m',0.05))
    maximum = float(rules.get('maximum_interior_door_depth_m',0.10))
    if not minimum-tolerance <= depth <= maximum+tolerance:
        raise ValueError(f'Interior marker depth {depth:.4f}m must be {minimum}-{maximum}m for visibility')
    if abs((min(across)+max(across))/2)>tolerance:
        raise ValueError('Interior marker must be centred on the actual shared room edge')
    if min(along)<-tolerance or max(along)>line.length+tolerance:
        raise ValueError('Interior marker crosses an edge endpoint/corner')
    if abs(geometry.area-width*depth)>max(tolerance*tolerance,geometry.length*tolerance):
        raise ValueError('Interior marker is not a rectangle aligned with the shared edge')
    overlaps = {r:geometry.intersection(p).area for r,p in net.items()}
    contacts = [r for r,area in overlaps.items() if area>edge_tolerance**2]
    if set(contacts)!=set(pair):
        raise ValueError(f'Interior marker contacts {contacts}, intended {pair}')
    return {'status':'passed','type':'door','connects':pair,'actual_room_contacts':contacts,
            'opening_width_m':width,'marker_depth_m':depth,'wall_gap_m':0.0,
            'intentional_marker_overlap':True,'room_overlap_area_m2':overlaps}


def background_script(collection, boundary):
    """Only add a dark background; leave generated objects/data/transforms alone."""
    return "name="+repr(collection)+"\ntriangles="+repr(triangles_for(boundary))+"\n"+r'''
import bpy
collection = bpy.data.collections[name]
if any(o.get('element_id') == '__controller_wall_background__' for o in collection.all_objects):
    raise ValueError('Generated source used a controller-reserved background identity')
floors = [o for o in collection.all_objects if o.type == 'MESH' and o.get('element_type') in ('room','circulation')]
z = min((o.matrix_world @ v.co).z for o in floors for v in o.data.vertices)-0.03
vertices = [(x,y,z) for tri in triangles for x,y in tri]
mesh = bpy.data.meshes.new('__controller_wall_background__')
mesh.from_pydata(vertices,[],[(i,i+1,i+2) for i in range(0,len(vertices),3)])
mesh.update()
obj = bpy.data.objects.new('__controller_wall_background__',mesh)
collection.objects.link(obj)
obj['element_id'] = '__controller_wall_background__'
obj['element_type'] = 'wall_background'
obj.color = (0.055,0.065,0.075,1)
bpy.context.view_layer.update()
'''


def validate_direct_walls(snapshot, required_boundary, rules):
    """Measured rooms, explicit wall relations, and final opening polygons."""
    tolerance = float(rules.get('wall_geometry_tolerance_m',0.005))
    maximum = float(rules.get('maximum_wall_thickness_m',0.60))
    overlap = float(rules.get('window_overlap_m',rules.get('opening_overlap_m',0.01)))
    minimum_gap = float(rules.get('minimum_room_gap_m',0.05))
    edge_tolerance = float(rules.get('door_edge_tolerance_m',0.00001))
    contact_fraction = float(rules.get('minimum_door_edge_contact_fraction',0.90))
    outer_only = rules.get('interior_walls',True) is False
    minimum_outer = float(rules.get('minimum_exterior_wall_thickness_m',minimum_gap))
    if not math.isfinite(tolerance) or tolerance <= 0 or not math.isfinite(maximum) or maximum < 0:
        raise ValueError('Invalid metric wall-review settings')
    if not math.isfinite(minimum_gap) or minimum_gap <= 0 or not 0 < edge_tolerance < minimum_gap or not 0 < contact_fraction <= 1:
        raise ValueError('Positive room gap and valid door edge-contact settings are required')
    if outer_only and (not math.isfinite(minimum_outer) or not 0<minimum_outer<=maximum):
        raise ValueError('Exterior wall minimum must be positive and no greater than the maximum')
    issues, rooms, openings, walls = [], {}, {}, {}
    items = {e['element_id']:e for e in snapshot['elements']}
    if len(items) != len(snapshot['elements']):
        raise ValueError('Duplicate element identities')
    if any(key.startswith('__controller_') and e['element_type'] != 'wall_background' for key,e in items.items()):
        raise ValueError('Generated source used a controller-reserved identity')
    net = {key:shape(e) for key,e in items.items() if e['element_type'] in ('room','circulation')}
    buildings = [shape(e) for e in items.values() if e['element_type'] == 'building']
    if not net or not buildings:
        raise ValueError('Direct wall mode requires room/circulation meshes and a building outline')
    mode, minimum_iou = boundary_policy(rules)
    proposed_boundary = unary_union(buildings)
    reference = Polygon(required_boundary['vertices']) if required_boundary else None
    boundary_match = {'status':'not_evaluated','mode':mode}
    if mode == 'iou' and reference is not None:
        if not reference.is_valid or reference.is_empty:
            raise ValueError('Invalid required boundary')
        union_area = proposed_boundary.union(reference).area
        iou = proposed_boundary.intersection(reference).area / union_area if union_area else 0.0
        boundary_match.update(status='passed' if iou >= minimum_iou else 'failed',
                              iou=iou,minimum_iou=minimum_iou,
                              method='Actual building mesh footprint vs reference; fixed world coordinates')
        if iou < minimum_iou:
            issues.append(f'Required boundary mismatch (world building footprint): IoU={iou:.6f}; target >= {minimum_iou:.2f}')
    # In tolerant mode, wall positions, exterior doors, clearance and coverage
    # follow the generated footprint, not the original reference perimeter.
    boundary = proposed_boundary if mode == 'iou' or reference is None else reference
    if not boundary.is_valid or boundary.is_empty:
        raise ValueError('Invalid building boundary')
    floor = unary_union(list(net.values()))
    if not boundary.buffer(tolerance).covers(floor):
        issues.append('Room floors spill outside the generated building boundary; revise their final vertices' if mode == 'iou' else
                      'Room floors spill outside the required boundary; revise their final vertices')
    for key,geometry in net.items():
        rooms[key] = {'status':'passed','net_area_m2':geometry.area}
        if geometry.geom_type != 'Polygon':
            issues.append(f'Room {key}: disconnected floor pieces must be connected through actual openings')
            rooms[key]['status'] = 'failed'
        if any(k in items[key].get('wall_spec',{}) for k in ('wall_inset','exterior_wall_inset','wall_edges')):
            issues.append(f'Room {key}: direct mode requires final vertices, not wall_inset/wall_edges parameters')
            rooms[key]['status'] = 'failed'
        if not boundary.buffer(tolerance).covers(geometry):
            rooms[key]['status'] = 'failed'
        if outer_only and geometry.distance(boundary.boundary)<minimum_outer-edge_tolerance:
            issues.append(f'Room {key}: exterior clearance {geometry.distance(boundary.boundary):.6f}m must be >= {minimum_outer:.3f}m')
            rooms[key]['status'] = 'failed'
    keys = list(net)
    separations = []
    for i,a in enumerate(keys):
        for b in keys[i+1:]:
            area = net[a].intersection(net[b]).area
            distance = net[a].distance(net[b])
            separated = area<=tolerance*tolerance if outer_only else distance >= minimum_gap-edge_tolerance
            separations.append({'first':a,'second':b,'distance_m':distance,'status':'passed' if separated else 'failed'})
            if not separated and not outer_only:
                issues.append(f'Insufficient room separation: {a}/{b}, measured {distance:.6f}m; target >= {minimum_gap:.3f}m. Final floor geometries must not touch or overlap')
                rooms[a]['status'] = rooms[b]['status'] = 'failed'
            if area > tolerance*tolerance:
                issues.append(f'Room interiors overlap: {a}/{b}, {area:.6f}m2')
                rooms[a]['status'] = rooms[b]['status'] = 'failed'

    bands = []
    for spec in snapshot.get('walls',[]):
        key = str(spec.get('id',''))
        try:
            if not key or key in walls:
                raise ValueError('Wall id must be nonempty and unique')
            pair = spec['connects']
            if len(pair) != 2 or pair[0] not in net or pair[0] == pair[1] or (pair[1] not in net and pair[1] != 'outside'):
                raise ValueError('connects must name two rooms, or a room and outside')
            line = LineString(spec['centerline'])
            if len(line.coords) != 2 or line.length <= tolerance:
                raise ValueError('centerline must be one nonzero straight segment')
            thickness = float(spec['thickness'])
            exterior = pair[1] == 'outside'
            if outer_only and not exterior:
                if not math.isfinite(thickness) or abs(thickness)>edge_tolerance:
                    raise ValueError('Interior walls are disabled; rooms must share edges and internal thickness must be zero')
                shared = net[pair[0]].boundary.intersection(net[pair[1]].boundary.buffer(edge_tolerance))
                if not shared.buffer(edge_tolerance).covers(line):
                    raise ValueError('Interior relation must follow the actual shared room edge')
            elif not math.isfinite(thickness) or not (minimum_outer if outer_only else minimum_gap) <= thickness <= maximum:
                raise ValueError(f'thickness must be between {minimum_gap} and {maximum}m; zero-thickness walls are not allowed')
            if exterior and not boundary.boundary.buffer(tolerance).covers(line):
                raise ValueError('Exterior centerline must lie on the outside building boundary')
            if not exterior and not boundary.buffer(tolerance).covers(line):
                raise ValueError('Interior centerline lies outside the building')
            # Exterior centerlines name the OUTSIDE face. Interior lines name
            # the middle of the gap. This is reference geometry for checks only.
            band = line.buffer(thickness if exterior else thickness/2,cap_style=3).intersection(boundary) if thickness else Polygon()
            coords = list(line.coords)
            tangent = ((coords[1][0]-coords[0][0])/line.length,(coords[1][1]-coords[0][1])/line.length)
            normal = (-tangent[1],tangent[0])
            room_contacts = [r for r,p in net.items() if line.buffer(thickness+2*tolerance).intersection(p.boundary).length > tolerance]
            # Measure at several sections. Avoid wall junctions/corners where
            # another wall or room can legitimately meet the same strip.
            samples = []
            radius = max(boundary.bounds[2]-boundary.bounds[0],boundary.bounds[3]-boundary.bounds[1])*2
            margin = min(line.length*0.45,thickness+tolerance)
            for fraction in (0.25,0.5,0.75):
                center = line.interpolate(margin+(line.length-2*margin)*fraction)
                face_a = closest_face(net[pair[0]],center,normal,radius)
                face_b = 0 if exterior else closest_face(net[pair[1]],center,normal,radius)
                measured = abs(face_a-face_b)
                if outer_only and not exterior and measured>edge_tolerance:
                    raise ValueError('Rooms must attach directly; interior gap is not zero')
                if (exterior or not outer_only) and measured < (minimum_outer if outer_only else minimum_gap)-edge_tolerance:
                    raise ValueError(f'measured gap {measured:.6f}m must be >= {minimum_gap:.3f}m')
                if not exterior and face_a*face_b > tolerance*tolerance:
                    raise ValueError('Both named rooms lie on the same side of the wall')
                if abs(measured-thickness) > 2*tolerance:
                    raise ValueError(f'measured gap {measured:.4f}m, declared {thickness:.4f}m; revise final room vertices')
                samples.append(measured)
            # Check the central strip for wall/room intrusion. Square endcaps
            # are permitted to overlap junction regions at segment ends.
            trimmed = LineString([line.interpolate(min(line.length/4,max(thickness,tolerance))).coords[0],
                                  line.interpolate(max(3*line.length/4,line.length-max(thickness,tolerance))).coords[0]])
            core = (trimmed.buffer(max(0,thickness/2-tolerance),cap_style=2) if not exterior else
                    trimmed.buffer(thickness,cap_style=2).intersection(boundary).buffer(-tolerance))
            if not core.is_empty and core.intersection(floor).area > tolerance*tolerance:
                raise ValueError('Declared wall band intersects a room interior')
            bands.append(band)
            walls[key] = {'status':'passed','connects':pair,'declared_thickness_m':thickness,
                          'measured_thickness_m':samples,'room_contacts':room_contacts,
                          'line':line,'band':band,'tangent':tangent,'normal':normal}
        except (KeyError,ValueError,TypeError) as error:
            issues.append(f'Wall {key or "<missing id>"}: {error}')
            walls[key] = {'status':'failed','reason':str(error)}
    wall_union = unary_union(bands)
    coverage = floor.union(wall_union)
    missing = boundary.difference(coverage.buffer(tolerance))
    if missing.area > tolerance*tolerance:
        issues.append(f'Unexplained floor gap: {missing.area:.6f}m2 is not covered by rooms or validated wall bands; supply/correct WALLS and final room vertices')

    for key,item in items.items():
        if item['element_type'] not in ('door','window'):
            continue
        spec = item.get('wall_spec',{})
        measured_contacts = []
        entry = {'status':'failed','type':item['element_type']}
        try:
            geometry = shape(item)
            if outer_only and item['element_type']=='door' and 'outside' not in spec.get('connects',[]):
                entry = interior_door_marker(geometry,spec,net,rules)
                measured_contacts = entry['actual_room_contacts']
                openings[key] = entry
                continue
            if item['element_type']=='door':
                overlaps = {r:geometry.intersection(p).area for r,p in net.items()}
                penetrations = {r:geometry.intersection(p.buffer(-edge_tolerance)).area for r,p in net.items()}
                edge_contacts = {r:geometry.boundary.intersection(p.boundary.buffer(edge_tolerance)).length for r,p in net.items()}
                entry.update(room_overlap_area_m2=overlaps,edge_contact_length_m=edge_contacts)
                bad = [r for r,area in penetrations.items() if area > edge_tolerance**2]
                if bad:
                    raise ValueError(f'Door overlaps room interiors {bad}; target overlap area is zero (numerical edge tolerance {edge_tolerance}m)')
            wall = walls.get(spec.get('wall_id'))
            if wall is None or wall['status'] != 'passed':
                raise ValueError('wall_id must name a validated WALLS entry')
            pair = [spec.get('room_id'),'outside'] if item['element_type'] == 'window' else spec.get('connects',[])
            if set(pair) != set(wall['connects']) or len(pair) != 2:
                raise ValueError('Opening endpoints do not match its wall relation')
            if item['element_type'] == 'window' and 'outside' not in pair:
                raise ValueError('Window must cross an exterior wall')
            a = pair[0] if pair[0] != 'outside' else pair[1]
            b = pair[1] if pair[0] != 'outside' else 'outside'
            tangent,normal,line = wall['tangent'],wall['normal'],wall['line']
            origin = Point(line.coords[0])
            points = list(geometry.exterior.coords) if geometry.geom_type == 'Polygon' else []
            if not points or geometry.interiors:
                raise ValueError('Opening must be one filled rectangle')
            along = [(x-origin.x)*tangent[0]+(y-origin.y)*tangent[1] for x,y in points]
            across = [(x-origin.x)*normal[0]+(y-origin.y)*normal[1] for x,y in points]
            width,height = max(along)-min(along),max(across)-min(across)
            if width <= tolerance or height <= 0:
                raise ValueError('Opening has zero/insufficient visible size')
            if abs(geometry.area-width*height) > max(tolerance*tolerance,geometry.length*tolerance):
                raise ValueError('Opening rectangle is not aligned with its wall segment')
            requested = float(spec['opening_width'])
            if not math.isfinite(requested) or abs(requested-width) > 2*tolerance:
                raise ValueError(f'measured width {width:.4f}m, declared {requested:.4f}m')
            if min(along) < -tolerance or max(along) > line.length+tolerance:
                raise ValueError('Opening runs past its wall segment or crosses a corner')
            center = line.interpolate((min(along)+max(along))/2)
            radius = max(boundary.bounds[2]-boundary.bounds[0],boundary.bounds[3]-boundary.bounds[1])*2
            face_a = closest_face(net[a],center,normal,radius)
            face_b = 0 if b == 'outside' else closest_face(net[b],center,normal,radius)
            low,high = sorted((face_a,face_b))
            precision = edge_tolerance if item['element_type']=='door' else tolerance
            if min(across) > low+precision or max(across) < high-precision:
                raise ValueError('Opening does not span the full actual wall gap')
            allowance = edge_tolerance if item['element_type']=='door' else max(0.03,overlap)+tolerance
            if min(across) < low-allowance or max(across) > high+allowance:
                raise ValueError('Door must end flush at floor edges, with no room overlap' if item['element_type']=='door' else 'Opening extends too deeply into the room/outside; reduce its depth')
            if item['element_type']=='door':
                measured_contacts = [r for r,length in edge_contacts.items() if length >= 0.01]
                too_short = [r for r in pair if r!='outside' and edge_contacts.get(r,0)<max(0.01,requested*contact_fraction)]
                if too_short:
                    raise ValueError(f'Insufficient edge contact with {too_short}: target >= {contact_fraction:.0%} of {requested:.3f}m opening width')
            else:
                measured_contacts = [r for r,p in net.items() if geometry.buffer(tolerance).intersection(p).area > tolerance*tolerance]
            intended = [r for r in pair if r != 'outside']
            if set(measured_contacts) != set(intended):
                raise ValueError(f'actual room contacts {measured_contacts}, intended {intended}')
            if 'outside' in pair:
                frontage = exterior_contact_length(geometry,boundary,edge_tolerance)
                required_frontage = max(tolerance,requested*contact_fraction)
                entry.update(exterior_boundary_contact_m=frontage,
                             required_exterior_boundary_contact_m=required_frontage,
                             exterior_boundary_distance_m=geometry.distance(boundary.boundary))
                if frontage < required_frontage:
                    raise ValueError(f'Exterior opening boundary contact {frontage:.6f}m is below {required_frontage:.6f}m; '
                                     f'distance to boundary={geometry.distance(boundary.boundary):.9f}m, '
                                     f'coordinate tolerance={edge_tolerance}m')
            entry.update(status='passed',wall_id=spec['wall_id'],connects=pair,
                         opening_width_m=width,wall_gap_m=abs(face_a-face_b))
        except (KeyError,ValueError,TypeError) as error:
            issues.append(f'Opening {key}: {error}; revise its final polygon in generated code')
            entry['reason'] = str(error)
        entry['actual_room_contacts'] = measured_contacts
        openings[key] = entry
    serial_walls = {k:{name:value for name,value in v.items() if name not in ('line','band','tangent','normal')} for k,v in walls.items()}
    report = {'passed':not issues,'status':'passed' if not issues else 'failed','issues':issues,
              'method':'Read-only validation of LLM-generated final mesh vertices; no insetting or opening fitting',
              'rooms':rooms,'walls':serial_walls,'openings':openings,
              'room_separations':separations,'minimum_room_gap_m':0 if outer_only else minimum_gap,
              'interior_walls':not outer_only,'minimum_exterior_wall_thickness_m':minimum_outer,
              'door_edge_tolerance_m':edge_tolerance,
              'unexplained_gap_area_m2':missing.area,'wall_allowance_area_m2':boundary.difference(floor).area,
              'tolerance_m':tolerance,'geometry_modified_by_controller':False}
    report['boundary_match'] = boundary_match
    return report, {'net':net,'boundary':boundary}

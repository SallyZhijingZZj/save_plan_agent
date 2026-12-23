"""Controller-generated wall gaps/openings and independent actual-mesh checks.

Room meshes initially describe gross allocation cells. They must partition the
whole building. Insets remove wall bands; a dark controller background shows
through. No physical wall objects are required. Shapely runs in the controller,
never in Blender or generated code.
"""
import math

from shapely.geometry import LineString, Point, Polygon
from shapely.ops import triangulate, unary_union


def snapshot_script(collection):
    return "name=" + repr(collection) + "\n" + r'''
import bpy, json
elements = []
for obj in bpy.data.collections[name].all_objects:
    if obj.type != 'MESH' or 'element_id' not in obj: continue
    obj.data.calc_loop_triangles()
    triangles = []
    for tri in obj.data.loop_triangles:
        triangles.append([list((obj.matrix_world @ obj.data.vertices[i].co)[:2]) for i in tri.vertices])
    item = {k:obj.get(k) for k in ('element_id','element_type','parent_id')}
    item['triangles'] = triangles
    item['wall_spec'] = json.loads(obj.get('wall_spec', '{}'))
    elements.append(item)
walls = json.loads(bpy.data.collections[name].get('wall_relations', '[]'))
print('WALL_OBSERVATION=' + json.dumps({'elements': elements, 'walls': walls}))
'''


def shape(item):
    triangles = [Polygon(t) for t in item["triangles"]]
    if any(not p.is_valid or p.area <= 1e-12 for p in triangles):
        raise ValueError(f"Invalid mesh triangles: {item['element_id']}")
    geometry = unary_union(triangles).simplify(1e-9, preserve_topology=True)
    if geometry.is_empty or not geometry.is_valid:
        raise ValueError(f"Invalid or empty geometry: {item['element_id']}")
    return geometry


def polygons(geometry):
    if geometry.is_empty:
        return []
    if geometry.geom_type == "Polygon":
        return [geometry]
    return [p for part in getattr(geometry,"geoms",[]) for p in polygons(part)]


def triangles_for(geometry):
    """Clip tessellation to holes/concavities; never fill an absent corner."""
    output = []
    def visit(poly, depth=0):
        if poly.area < 1e-12:
            return
        if not poly.interiors and len(poly.exterior.coords) == 4:
            output.append([list(p) for p in list(poly.exterior.coords)[:3]])
            return
        if depth > 12:
            raise ValueError("Could not triangulate wall geometry safely")
        for triangle in triangulate(poly):
            for clipped in polygons(triangle.intersection(poly)):
                visit(clipped, depth+1)
    for poly in polygons(geometry):
        visit(poly)
    return output


def segments(geometry):
    if geometry.is_empty:
        return []
    if geometry.geom_type in ("LineString", "LinearRing"):
        coords = list(geometry.coords)
        return [LineString([a,b]) for a,b in zip(coords,coords[1:]) if Point(a).distance(Point(b)) > 1e-8]
    return [line for part in getattr(geometry, "geoms", []) for line in segments(part)]


def inset_room(gross, spec, boundary, rules):
    interior = float(spec.get("wall_inset", rules.get("default_wall_inset_m", 0.10)))
    exterior = float(spec.get("exterior_wall_inset", rules.get("default_exterior_wall_inset_m", 0.20)))
    maximum = float(rules.get("maximum_wall_thickness_m", 0.60))
    overrides = spec.get("wall_edges", [])
    widths, cuts = [], []
    all_edges = [edge for poly in polygons(gross) for ring in [poly.exterior,*poly.interiors] for edge in segments(ring)]
    used = set()
    for edge in all_edges:
        outside = boundary.boundary.buffer(float(rules.get("wall_geometry_tolerance_m",0.005))).covers(edge)
        width = exterior if outside else interior
        for index, override in enumerate(overrides):
            target = LineString(override["edge"])
            if target.hausdorff_distance(edge) <= 1e-5:
                if index in used:
                    raise ValueError("Wall edge override matches more than one edge")
                width = float(override["inset"])
                used.add(index)
        if not math.isfinite(width) or width < 0 or width > maximum:
            raise ValueError(f"Wall inset {width}m must be finite and between 0 and {maximum}m")
        widths.append({"edge": list(map(list,edge.coords)), "inset_m": width, "exterior": outside})
        if width:
            cuts.append(edge.buffer(width, cap_style=3, join_style=2))
    if len(used) != len(overrides):
        raise ValueError("Each wall_edges override must match a complete allocation-cell edge")
    net = gross.difference(unary_union(cuts)) if cuts else gross
    if net.is_empty or not net.is_valid or net.area < 1e-6:
        raise ValueError("Wall insets consume the entire room; enlarge the allocation or reduce insets")
    return net, widths


def closest_face(net, center, normal, radius):
    line = LineString([(center.x-normal[0]*radius,center.y-normal[1]*radius),
                       (center.x+normal[0]*radius,center.y+normal[1]*radius)])
    contact = net.intersection(line)
    points = [Point(p) for seg in segments(contact) for p in seg.coords]
    if not points:
        raise ValueError("Opening cross-section does not reach its room floor")
    nearest = min(points, key=center.distance)
    return (nearest.x-center.x)*normal[0]+(nearest.y-center.y)*normal[1]


def make_opening(item, gross, net, boundary, rules):
    spec = item.get("wall_spec", {})
    is_window = item["element_type"] == "window"
    connection = [spec.get("room_id"), "outside"] if is_window else spec.get("connects", [])
    if len(connection) != 2 or connection[0] not in gross or connection[0] == connection[1]:
        raise ValueError("Door needs connects=[space_id,space_id/'outside']; window needs room_id")
    a,b = connection
    if b != "outside" and b not in gross:
        raise ValueError(f"Unknown opening endpoint {b}")
    center = Point(spec["opening_center"])
    width = float(spec["opening_width"])
    if not math.isfinite(width) or width <= 0:
        raise ValueError("opening_width must be a positive metre value")
    other = boundary.boundary if b == "outside" else gross[b].boundary
    # Blender stores mesh vertices in float32; the trusted boundary JSON uses
    # doubles. Exact line intersection can lose an otherwise identical edge.
    metric_tolerance = float(rules.get("wall_geometry_tolerance_m",0.005))
    shared = gross[a].boundary.intersection(other.buffer(metric_tolerance))
    options = segments(shared)
    if not options:
        raise ValueError(f"Opening endpoints {a}, {b} have no shared allocation boundary")
    edge = min(options, key=lambda line: line.distance(center))
    tolerance = float(rules.get("opening_position_tolerance_m", 0.02))
    if center.distance(edge) > tolerance:
        raise ValueError(f"opening_center is {center.distance(edge):.3f}m from its shared edge; target <= {tolerance}m")
    position = edge.project(center)
    if position < width/2 or edge.length-position < width/2:
        raise ValueError("Opening width does not fit on its straight shared edge; move away from the corner")
    center = edge.interpolate(position)
    coords = list(edge.coords)
    tangent = ((coords[1][0]-coords[0][0])/edge.length,(coords[1][1]-coords[0][1])/edge.length)
    normal = (-tangent[1],tangent[0])
    radius = max(boundary.bounds[2]-boundary.bounds[0],boundary.bounds[3]-boundary.bounds[1])*2
    face_a = closest_face(net[a],center,normal,radius)
    face_b = 0 if b == "outside" else closest_face(net[b],center,normal,radius)
    overlap = float(rules.get("opening_overlap_m", 0.01))
    lower, upper = sorted((face_a,face_b))
    # Give a zero-thickness interface a visible marker too.
    if upper-lower < 0.04:
        lower,upper = (lower+upper)/2-0.02,(lower+upper)/2+0.02
    rectangle = Polygon([(center.x+tangent[0]*t+normal[0]*n,center.y+tangent[1]*t+normal[1]*n)
                         for t,n in [(-width/2,lower-overlap),(width/2,lower-overlap),
                                     (width/2,upper+overlap),(-width/2,upper+overlap)]])
    return rectangle, {"connects": connection, "opening_width_m": width,
                       "wall_gap_m": abs(face_a-face_b), "center": list(center.coords)[0],
                       "tangent": tangent, "normal": normal}


def prepare_wall_plan(snapshot, required_boundary, rules):
    items = snapshot["elements"]
    ids = [e["element_id"] for e in items]
    if len(ids) != len(set(ids)) or any(key.startswith("__controller_") for key in ids):
        raise ValueError("Duplicate or controller-reserved element identity")
    spaces = {e["element_id"]: e for e in items if e["element_type"] in ("room","circulation")}
    gross = {key:shape(e) for key,e in spaces.items()}
    if not gross:
        raise ValueError("No room/circulation allocation cells were generated")
    buildings = [shape(e) for e in items if e["element_type"] == "building"]
    if not buildings:
        raise ValueError("A building footprint is required in wall mode")
    boundary = Polygon(required_boundary["vertices"]) if required_boundary else unary_union(buildings)
    tolerance = float(rules.get("wall_geometry_tolerance_m", 0.005))
    allocated = unary_union(list(gross.values()))
    # Never convert arbitrary missing floor area to a wall.
    if not boundary.buffer(tolerance).covers(allocated) or not allocated.buffer(tolerance).covers(boundary):
        raise ValueError("Gross room allocation cells must tile the complete required boundary without gaps or spill; wall gaps are created by insets, not by unallocated space")
    entries = list(gross)
    for i,a in enumerate(entries):
        for b in entries[i+1:]:
            if gross[a].intersection(gross[b]).area > tolerance*tolerance:
                raise ValueError(f"Allocation interiors overlap: {a}, {b}")
    net, edges = {}, {}
    for key,item in spaces.items():
        try:
            net[key], edges[key] = inset_room(gross[key],item.get("wall_spec",{}),boundary,rules)
        except ValueError as error:
            raise ValueError(f"{key}: {error}") from error
    maximum = float(rules.get("maximum_wall_thickness_m",0.60))
    for i,a in enumerate(entries):
        for b in entries[i+1:]:
            for ea in edges[a]:
                for eb in edges[b]:
                    shared = LineString(ea["edge"]).intersection(LineString(eb["edge"]))
                    if shared.length > tolerance and ea["inset_m"]+eb["inset_m"] > maximum+tolerance:
                        raise ValueError(f"Wall {a}/{b}: {ea['inset_m']+eb['inset_m']:.3f}m exceeds {maximum}m")
    payload = [{"element_id": key, "triangles": triangles_for(poly), "label_point": list(poly.representative_point().coords)[0]}
               for key,poly in net.items()]
    openings = {}
    for item in items:
        if item["element_type"] not in ("door","window"):
            continue
        try:
            geometry, details = make_opening(item,gross,net,boundary,rules)
        except (KeyError,ValueError) as error:
            raise ValueError(f"{item['element_id']}: {error}") from error
        openings[item["element_id"]] = {"geometry": geometry,"details": details,"type":item["element_type"]}
        payload.append({"element_id":item["element_id"],"triangles":triangles_for(geometry)})
    background = triangles_for(boundary)
    return {"gross":gross,"net":net,"boundary":boundary,"edges":edges,"openings":openings,
            "payload":payload,"background":background}


def application_script(collection, plan):
    payload = {"meshes":plan["payload"],"background":plan["background"]}
    return "name="+repr(collection)+"\npayload="+repr(payload)+"\n"+r'''
import bpy
collection = bpy.data.collections[name]
def replace(obj, triangles, z):
    world = [tuple(p)+(z,) for tri in triangles for p in tri]
    mesh = bpy.data.meshes.new(obj.name+'_wall_fitted')
    mesh.from_pydata(world, [], [(i,i+1,i+2) for i in range(0,len(world),3)])
    mesh.update()
    old = obj.data
    obj.data = mesh
    obj.matrix_world.identity()
    if old.users == 0: bpy.data.meshes.remove(old)
objects = {obj.get('element_id'):obj for obj in collection.all_objects if obj.type == 'MESH'}
floors = [obj for obj in objects.values() if obj.get('element_type') in ('room','circulation')]
floor_z = min((obj.matrix_world @ v.co).z for obj in floors for v in obj.data.vertices)
for item in payload['meshes']:
    obj = objects[item['element_id']]
    kind = obj.get('element_type')
    z = floor_z + (0.02 if kind == 'window' else 0.01 if kind == 'door' else 0)
    replace(obj,item['triangles'],z)
    obj.display_type = 'SOLID'
    obj.hide_render = False
    if 'label_point' in item:
        label = bpy.data.objects.get(name+'_label_'+item['element_id'])
        if label:
            label.location.x,label.location.y = item['label_point']
            label.location.z = floor_z+0.03
background = bpy.data.objects.new('__controller_wall_background__',bpy.data.meshes.new('__controller_wall_background__'))
collection.objects.link(background)
replace(background,payload['background'],floor_z-0.03)
background['element_id'] = '__controller_wall_background__'
background['element_type'] = 'wall_background'
background.color = (0.055,0.065,0.075,1)
bpy.context.view_layer.update()
'''


def validate_wall_plan(plan, actual, rules):
    tolerance = float(rules.get("wall_geometry_tolerance_m",0.005))
    measured = {e["element_id"]:shape(e) for e in actual["elements"]}
    issues, rooms, opening_results = [], {}, {}
    for key, expected in plan["net"].items():
        observed = measured.get(key)
        valid = observed is not None and expected.buffer(tolerance).covers(observed) and observed.buffer(tolerance).covers(expected)
        rooms[key] = {"status":"passed" if valid else "failed", "gross_area_m2":plan["gross"][key].area,
                      "net_area_m2":observed.area if observed is not None else None, "edges":plan["edges"][key]}
        if not valid:
            issues.append(f"Wall geometry: {key} actual floor does not match its allocation and declared wall insets")
    floor = unary_union([measured[k] for k in plan["net"] if k in measured])
    if not plan["boundary"].buffer(tolerance).covers(floor):
        issues.append("Wall geometry: room floors spill outside the required boundary")
    for key, opening in plan["openings"].items():
        observed, expected = measured.get(key),opening["geometry"]
        valid = observed is not None and expected.buffer(tolerance).covers(observed) and observed.buffer(tolerance).covers(expected)
        contacts = []
        if observed is not None:
            contacts = [room for room in plan["net"] if room in measured and observed.intersection(measured[room]).area > 1e-8]
        intended = [k for k in opening["details"]["connects"] if k != "outside"]
        if set(contacts) != set(intended):
            valid = False
        exterior = "outside" in opening["details"]["connects"]
        if exterior and (observed is None or observed.intersection(plan["boundary"].boundary).length <= tolerance):
            valid = False
        opening_results[key] = {"status":"passed" if valid else "failed", "type":opening["type"],
                                "actual_room_contacts":contacts, **opening["details"]}
        if not valid:
            issues.append(f"Wall opening {key}: actual contacts={contacts}, target={intended}; marker must bridge the intended wall band and touch no other room")
    all_openings = unary_union([measured[k] for k in opening_results if k in measured])
    return {"passed":not issues,"status":"passed" if not issues else "failed","issues":issues,
            "method":"World XY polygons from actual Blender mesh triangles; allocation/inset checks plus opening contacts",
            "rooms":rooms,"openings":opening_results,
            "wall_allowance_area_m2":plan["boundary"].difference(floor).area,
            "visible_wall_area_m2":plan["boundary"].difference(floor.union(all_openings)).area,
            "tolerance_m":tolerance}


def save_wall_overlay(path, plan, actual, report):
    from PIL import Image, ImageDraw
    image = Image.new("RGB",(1100,850),"white")
    draw = ImageDraw.Draw(image)
    bounds = plan["boundary"].bounds
    scale = min(1000/(bounds[2]-bounds[0]),700/(bounds[3]-bounds[1]))
    def points(coords):
        return [(50+(x-bounds[0])*scale,770-(y-bounds[1])*scale) for x,y in coords]
    def paint(geometry,color):
        for poly in polygons(geometry):
            draw.polygon(points(poly.exterior.coords),fill=color)
            for hole in poly.interiors:
                draw.polygon(points(hole.coords),fill="#20252b")
    paint(plan["boundary"],"#20252b")
    palette = ["#bfd4df","#d6c3df","#dcd3ac","#c8d9bc"]
    for index,item in enumerate(actual["elements"]):
        key = item["element_id"]
        if key in plan["net"]:
            paint(shape(item),palette[index%len(palette)])
            center = points(shape(item).representative_point().coords)[0]
            draw.text(center,key,fill="black",anchor="mm")
        elif key in report["openings"]:
            entry = report["openings"][key]
            paint(shape(item),"#df3333" if entry["status"] == "failed" else "#378ed0" if entry["type"] == "window" else "#efab45")
    draw.text((50,20),"WALL REVIEW: "+report["status"]+" | dark = wall bands; red = invalid openings",fill="black")
    image.save(path)

"""Controller-owned reference and explicit boundary acceptance policy."""

import math

REFERENCE_ID = "__controller_required_boundary__"


def boundary_policy(rules):
    """Missing policy preserves strict behavior for saved experiment settings."""
    mode = rules.get("boundary_match_mode", "strict")
    if mode not in {"strict", "iou"}:
        raise ValueError("boundary_match_mode must be strict or iou")
    minimum = rules.get("boundary_minimum_iou", 0.90)
    if isinstance(minimum, bool) or not isinstance(minimum, (int, float)) or not math.isfinite(minimum) or not 0 < minimum <= 1:
        raise ValueError("boundary_minimum_iou must be finite and in (0, 1]")
    return mode, float(minimum)


def reference_script(collection, vertices):
    return "name=" + repr(collection) + "\npoints=" + repr(vertices) + "\n" + r'''
import bpy
from mathutils import Vector
from mathutils.geometry import tessellate_polygon
collection = bpy.data.collections[name]
if any(o.get('element_id') == '__controller_required_boundary__' or
       o.get('element_type') == 'reference_boundary' for o in collection.all_objects):
    raise ValueError('Generated code used a controller-reserved reference identity')
loop = [Vector((x,y,-0.1)) for x,y in points]
vertices, faces = [], []
for tri in tessellate_polygon([loop]):
    start = len(vertices)
    vertices.extend(tuple(loop[v] if isinstance(v,int) else v) for v in tri)
    faces.append((start,start+1,start+2))
if not faces: raise ValueError('Required boundary could not be triangulated')
mesh = bpy.data.meshes.new('__controller_required_boundary__')
mesh.from_pydata(vertices, [], faces)
mesh.update()
obj = bpy.data.objects.new('__controller_required_boundary__', mesh)
collection.objects.link(obj)
obj['element_id'] = '__controller_required_boundary__'
obj['element_type'] = 'reference_boundary'
obj.display_type = 'WIRE'
'''


def cleanup_script(collection):
    return "name=" + repr(collection) + "\n" + r'''
import bpy
for obj in list(bpy.data.collections[name].all_objects):
    if obj.get('element_id') == '__controller_required_boundary__':
        mesh = obj.data
        bpy.data.objects.remove(obj, do_unlink=True)
        if mesh.users == 0: bpy.data.meshes.remove(mesh)
'''

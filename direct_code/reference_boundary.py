"""Deterministic reference annotation, added after layout review without an LLM."""

import argparse
import asyncio
import json
import math
from pathlib import Path

from floorplan_agent.config.settings import Settings
from floorplan_agent.mcp.client import BlenderMCP

from .execution import verify_execution, wrapped_source
from .paths import CONFIG


def load_boundary(path):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    vertices = data["vertices"]
    if len(vertices) < 3:
        raise ValueError("Reference boundary needs at least three vertices")
    if any(len(p) != 2 or not all(math.isfinite(float(v)) for v in p) for p in vertices):
        raise ValueError("Reference boundary vertices must be finite [x, y] pairs")
    points = [[float(x), float(y)] for x, y in vertices]
    if points[0] == points[-1]:
        points.pop()
    area = sum(x * v - u * y for (x, y), (u, v) in zip(points, points[1:] + points[:1]))
    if len(points) < 3 or abs(area) < 1e-9:
        raise ValueError("Reference boundary must have nonzero area")
    offset = float(data.get("offset_below_floors", 0.05))
    if not math.isfinite(offset) or offset <= 0:
        raise ValueError("offset_below_floors must be positive")
    return {"vertices": points, "offset_below_floors": offset}


def boundary_script(collection, boundary):
    return "collection_name = " + repr(collection) + "\nboundary = " + repr(boundary) + "\n" + r'''
import bpy
from mathutils import Vector, Quaternion
from mathutils.geometry import tessellate_polygon

generated = bpy.data.collections.get(collection_name)
if generated is None:
    raise RuntimeError('Generated collection is not present; open the saved attempt first')
name = collection_name + '_ReferenceBoundary'
reference = bpy.data.collections.get(name)
if reference is None:
    reference = bpy.data.collections.new(name)
    bpy.context.scene.collection.children.link(reference)
else:
    for obj in list(reference.objects):
        data = obj.data
        bpy.data.objects.remove(obj, do_unlink=True)
        if data.users == 0:
            if isinstance(data, bpy.types.Mesh): bpy.data.meshes.remove(data)
            elif isinstance(data, bpy.types.Curve): bpy.data.curves.remove(data)
reference['visual_annotation_only'] = True
floors = [obj for obj in generated.all_objects if obj.type == 'MESH'
          and obj.get('element_type') in ('room', 'circulation')]
if not floors:
    raise RuntimeError('No generated room/circulation meshes found')
lowest = min((obj.matrix_world @ v.co).z for obj in floors for v in obj.data.vertices)
z = lowest - boundary['offset_below_floors']
loop = [Vector((x, y, z)) for x, y in boundary['vertices']]
triangles = tessellate_polygon([loop])
if not triangles:
    raise ValueError('Could not triangulate reference boundary')
vertices, faces = [], []
for tri in triangles:
    start = len(vertices)
    vertices.extend(tuple(loop[v] if isinstance(v, int) else v) for v in tri)
    faces.append((start, start + 1, start + 2))
mesh = bpy.data.meshes.new(name + '_fill_mesh')
mesh.from_pydata(vertices, [], faces)
mesh.update()
fill = bpy.data.objects.new(name + '_fill', mesh)
reference.objects.link(fill)
fill.color = (0.32, 0.36, 0.42, 1)
fill['visual_annotation_only'] = True
curve = bpy.data.curves.new(name + '_outline_curve', 'CURVE')
curve.dimensions = '3D'
curve.bevel_depth = 0.012
curve.bevel_resolution = 1
spline = curve.splines.new('POLY')
spline.points.add(len(loop) - 1)
for point, vertex in zip(spline.points, loop):
    point.co = (vertex.x, vertex.y, z + 0.003, 1)
spline.use_cyclic_u = True
outline = bpy.data.objects.new(name + '_outline', curve)
reference.objects.link(outline)
outline.color = (1.0, 0.3, 0.12, 1)
outline['visual_annotation_only'] = True
# Materials also show the annotation in material/rendered modes.
for obj in (fill, outline):
    mat_name = obj.name + '_material'
    mat = bpy.data.materials.get(mat_name) or bpy.data.materials.new(mat_name)
    mat.diffuse_color = obj.color
    obj.data.materials.append(mat)
selected = list(bpy.context.selected_objects)
active = bpy.context.view_layer.objects.active
smooth = bpy.context.preferences.view.smooth_view
try:
    bpy.context.preferences.view.smooth_view = 0
    for window in bpy.context.window_manager.windows:
        for area in window.screen.areas:
            if area.type != 'VIEW_3D': continue
            space = area.spaces.active
            region = next(r for r in area.regions if r.type == 'WINDOW')
            with bpy.context.temp_override(window=window, area=area, region=region):
                if space.local_view:
                    bpy.ops.view3d.localview(frame_selected=False)
                for obj in list(bpy.context.selected_objects): obj.select_set(False)
                for obj in list(generated.all_objects) + list(reference.objects):
                    if not obj.hide_get(): obj.select_set(True)
                bpy.context.view_layer.objects.active = fill
                space.region_3d.view_rotation = Quaternion((1, 0, 0, 0))
                space.region_3d.view_perspective = 'ORTHO'
                bpy.ops.view3d.view_selected(use_all_regions=False)
                space.region_3d.view_distance *= 1.08
                space.region_3d.update()
                area.tag_redraw()
finally:
    for obj in list(bpy.context.selected_objects): obj.select_set(False)
    for obj in selected:
        if obj.name in bpy.context.scene.objects: obj.select_set(True)
    bpy.context.view_layer.objects.active = active
    bpy.context.preferences.view.smooth_view = smooth
print('Reference boundary added below floors at z=' + str(z))
'''


async def add_reference(attempt_dir, boundary_path, load_blend=False):
    attempt_dir = Path(attempt_dir).resolve()
    boundary = load_boundary(boundary_path)
    meta = json.loads((attempt_dir / "generation.json").read_text(encoding="utf-8"))
    script = boundary_script(meta["collection"], boundary)
    (attempt_dir / "reference_boundary.json").write_text(json.dumps(boundary, indent=2), encoding="utf-8")
    (attempt_dir / "add_reference_boundary.py").write_text(script, encoding="utf-8")
    settings = Settings.load(CONFIG)
    async with BlenderMCP(settings, "Add the supplied reference boundary as a visual annotation") as blender:
        if load_blend:
            await blender.execute("import bpy\nbpy.ops.wm.open_mainfile(filepath=" + repr(str(attempt_dir / "floorplan.blend")) + ")")
        response = await blender.execute(wrapped_source(script))
        (attempt_dir / "reference_boundary_execution.txt").write_text(response, encoding="utf-8")
        verify_execution(response)
        image = attempt_dir / "viewport_with_reference.png"
        blend = attempt_dir / "floorplan_with_reference.blend"
        await blender.screenshot(image)
        await blender.execute("import bpy\nbpy.ops.wm.save_as_mainfile(filepath=" + repr(str(blend)) + ")")
    return {"status": "added", "image": str(image), "blend": str(blend)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--attempt", type=Path, required=True)
    parser.add_argument("--boundary", type=Path, required=True)
    parser.add_argument("--load-blend", action="store_true", help="Open this attempt's saved Blender file first")
    args = parser.parse_args()
    print(json.dumps(asyncio.run(add_reference(args.attempt, args.boundary, args.load_blend)), indent=2))


if __name__ == "__main__":
    main()

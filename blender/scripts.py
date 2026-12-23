"""Deterministic Blender scripts. The LLM supplies data, not executable code."""

import json

from floorplan_agent.domain.geometry import cells_bounds, footprint_cells


def rectangles(layout):
    result = {}
    for room in layout.rooms:
        result["room_" + room.id] = (
            cells_bounds(footprint_cells(room))
            if room.exclusions
            else [room.x, room.y, room.width, room.depth]
        )
    for overlay in layout.overlays:
        result["overlay_" + overlay.id] = (
            cells_bounds(footprint_cells(overlay))
            if overlay.exclusions
            else [overlay.x, overlay.y, overlay.width, overlay.depth]
        ) + [overlay.z]
    for wall in layout.walls:
        x, y = wall.start
        dx, dy = wall.end[0] - x, wall.end[1] - y
        length = abs(dx or dy)
        ux, uy = dx / length, dy / length
        cursor = 0.0
        spans = []
        for start, end in sorted(wall.openings):
            if start > cursor:
                spans.append((cursor, start))
            cursor = end
        if cursor < length:
            spans.append((cursor, length))
        for i, (a, b) in enumerate(spans):
            ax, ay, bx, by = x + ux * a, y + uy * a, x + ux * b, y + uy * b
            t = wall.thickness
            result[f"wall_{wall.id}_{i}"] = (
                [min(ax, bx), y - t / 2, b - a, t] if dx else [x - t / 2, min(ay, by), t, b - a]
            )
    return result


def geometry_cells(layout):
    result = {key: [bounds[:4]] for key, bounds in rectangles(layout).items()}
    for prefix, elements in (("room_", layout.rooms), ("overlay_", layout.overlays)):
        for element in elements:
            result[prefix + element.id] = footprint_cells(element)
    return result


def build_script(layout, collection):
    payload = json.dumps(
        {
            "rectangles": rectangles(layout),
            "rooms": [r.model_dump() for r in layout.rooms],
            "overlays": [o.model_dump() for o in layout.overlays],
            "cells": geometry_cells(layout),
        }
    )
    return (
        "import bpy, json, colorsys\nfrom mathutils import Quaternion\n"
        + f"data = json.loads({payload!r})\nname = {collection!r}\n"
        + BUILD_BODY
    )


BUILD_BODY = r"""
collection = bpy.data.collections.get(name)
if collection is None:
    collection = bpy.data.collections.new(name)
    bpy.context.scene.collection.children.link(collection)
for obj in list(collection.objects):
    bpy.data.objects.remove(obj, do_unlink=True)
items = sorted(data['rectangles'].items())
for index, (key, bounds) in enumerate(items):
    x,y,w,d = bounds[:4]
    z = bounds[4] if key.startswith('overlay_') else (0.01 if key.startswith('wall_') else 0)
    mesh = bpy.data.meshes.new(name + '_' + key)
    vertices, faces, vertex_indices = [], [], {}
    for cx,cy,cw,ch in data['cells'][key]:
        face = []
        for vertex in [(cx,cy,z),(cx+cw,cy,z),(cx+cw,cy+ch,z),(cx,cy+ch,z)]:
            if vertex not in vertex_indices:
                vertex_indices[vertex] = len(vertices)
                vertices.append(vertex)
            face.append(vertex_indices[vertex])
        faces.append(face)
    mesh.from_pydata(vertices, [], faces)
    mesh.update()
    obj = bpy.data.objects.new(name + '_' + key, mesh)
    obj['layout_key'] = key
    obj.color = (*colorsys.hsv_to_rgb(index/max(len(items),1), 0.55, 0.9), 1)
    if key.startswith('overlay_'):
        obj.color = (1.0,0.65,0.15,1)
    collection.objects.link(obj)
for room in data['rooms'] + data['overlays']:
    if not room['show_label']:
        continue
    curve = bpy.data.curves.new(name + '_label', type='FONT')
    curve.body = room['label']
    curve.align_x = 'CENTER'
    curve.align_y = 'CENTER'
    curve.size = min(room['width'], room['depth']) * 0.09
    if 'label_z' in room:
        curve.size = min(room['width'] * 0.8 / max(len(room['label']), 1), room['depth'] * 0.5)
    obj = bpy.data.objects.new(name + ('_overlay_label_' if 'label_z' in room else '_label_') + room['id'], curve)
    key = ('overlay_' if 'label_z' in room else 'room_') + room['id']
    lx,ly,lw,lh = max(data['cells'][key], key=lambda c: c[2]*c[3])
    obj.location = (lx+lw/2, ly+lh/2, room.get('label_z', 0.02))
    obj.color = (0.05,0.05,0.05,1)
    collection.objects.link(obj)
bpy.context.view_layer.update()
# Complete viewport changes synchronously so animations cannot overwrite the camera.
previous_smooth_view = bpy.context.preferences.view.smooth_view
bpy.context.preferences.view.smooth_view = 0
# Leave any previous local view before selecting the new run's objects.
for window in bpy.context.window_manager.windows:
    for area in window.screen.areas:
        if area.type == 'VIEW_3D' and area.spaces.active.local_view:
            region = next(r for r in area.regions if r.type == 'WINDOW')
            with bpy.context.temp_override(window=window, area=area, region=region):
                bpy.ops.view3d.localview(frame_selected=False)
for obj in bpy.context.selected_objects:
    obj.select_set(False)
for obj in collection.objects:
    obj.select_set(True)
bpy.context.view_layer.objects.active = next(iter(collection.objects))
for window in bpy.context.window_manager.windows:
    for area in window.screen.areas:
        if area.type == 'VIEW_3D':
            region = next(r for r in area.regions if r.type == 'WINDOW')
            area.spaces.active.region_3d.view_rotation = Quaternion((1,0,0,0))
            area.spaces.active.region_3d.view_perspective = 'ORTHO'
            area.spaces.active.shading.type = 'SOLID'
            area.spaces.active.shading.color_type = 'OBJECT'
            area.spaces.active.overlay.show_overlays = False
            with bpy.context.temp_override(window=window, area=area, region=region):
                # Isolate only the generated collection; preserve other scene objects.
                bpy.ops.view3d.localview(frame_selected=False)
                # Entering local view can restore a previous camera orientation.
                area.spaces.active.region_3d.view_rotation = Quaternion((1,0,0,0))
                area.spaces.active.region_3d.view_perspective = 'ORTHO'
                bpy.ops.view3d.view_selected(use_all_regions=False)
                area.spaces.active.region_3d.update()
                area.tag_redraw()
bpy.context.preferences.view.smooth_view = previous_smooth_view
print('Layout created')
"""


def observe_script(collection):
    return (
        f"name = {collection!r}\n"
        + r"""
import bpy, json
from mathutils import Vector
collection = bpy.data.collections.get(name)
if collection is None:
    raise RuntimeError('Generated collection missing')
observed = {'__faces__': {}}
for obj in collection.objects:
    if obj.type == 'MESH' and 'layout_key' in obj:
        corners = [obj.matrix_world @ Vector(corner) for corner in obj.bound_box]
        x, y = min(p.x for p in corners), min(p.y for p in corners)
        observed[obj['layout_key']] = [x, y, max(p.x for p in corners)-x, max(p.y for p in corners)-y]
        if obj['layout_key'].startswith('overlay_'):
            observed[obj['layout_key']].append(min(p.z for p in corners))
        observed['__faces__'][obj['layout_key']] = [
            [list(obj.matrix_world @ obj.data.vertices[index].co) for index in face.vertices]
            for face in obj.data.polygons
        ]
print('LAYOUT_OBSERVATION=' + json.dumps(observed))
"""
    )


def inspect_scene_script(collection):
    """Inventory all scene objects, including those outside the current run."""
    return (
        f"owned_collection = {collection!r}\n"
        + r"""
import bpy, json
from mathutils import Vector
objects = []
viewports = [(window, area) for window in bpy.context.window_manager.windows
             for area in window.screen.areas if area.type == 'VIEW_3D']
for obj in bpy.context.scene.objects:
    corners = [obj.matrix_world @ Vector(p) for p in obj.bound_box]
    collections = [c.name for c in obj.users_collection]
    objects.append({
        'name': obj.name, 'type': obj.type, 'collections': collections,
        'owned': owned_collection in collections,
        'location': list(obj.matrix_world.translation),
        'bounds': [[min(p[i] for p in corners) for i in range(3)],
                   [max(p[i] for p in corners) for i in range(3)]],
        'label': obj.data.body if obj.type == 'FONT' else None,
        'hidden': obj.hide_get(), 'hide_viewport': obj.hide_viewport,
        'visible_in_viewports': [obj.visible_get(view_layer=w.view_layer, viewport=a.spaces.active)
                                 for w,a in viewports],
    })
print('SCENE_OBSERVATION=' + json.dumps({'objects': objects, 'object_count': len(objects),
      'local_view': [bool(a.spaces.active.local_view) for w,a in viewports]}))
"""
    )

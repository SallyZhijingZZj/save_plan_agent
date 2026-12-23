"""Capture aligned isolated-object screenshots for image-only geometric review.

No mesh coordinates or declared connection endpoints are passed to the reviewer.
Isolation exposes overlaps which a single composite screenshot cannot reveal.
"""

import json
from pathlib import Path

from floorplan_agent.evaluation.checks import parse_observation


def preparation_script(collection: str) -> str:
    return (
        "name = "
        + repr(collection)
        + "\n"
        + r"""
import bpy, json
from mathutils import Quaternion
collection = bpy.data.collections[name]
objects = list(collection.all_objects)
key = '_floorplan_image_review_' + name
if key in bpy.app.driver_namespace:
    raise RuntimeError('A previous review capture has not restored its viewport state')
state = {'objects': [], 'views': [], 'selected': list(bpy.context.selected_objects),
         'active': bpy.context.view_layer.objects.active,
         'smooth': bpy.context.preferences.view.smooth_view}
bpy.app.driver_namespace[key] = state
for obj in objects:
    state['objects'].append((obj, obj.hide_get(), tuple(obj.color), obj.display_type))
for window in bpy.context.window_manager.windows:
    for area in window.screen.areas:
        if area.type != 'VIEW_3D': continue
        region = next(r for r in area.regions if r.type == 'WINDOW')
        space = area.spaces.active
        shade = space.shading
        props = ('type','light','color_type','background_type','background_color',
                 'show_shadows','show_cavity','show_specular_highlight')
        values = {p: (tuple(getattr(shade,p)) if p == 'background_color' else getattr(shade,p)) for p in props}
        state['views'].append((window, area, region, values, space.overlay.show_overlays,
            space.region_3d.view_rotation.copy(), space.region_3d.view_location.copy(),
            space.region_3d.view_distance, space.region_3d.view_perspective, bool(space.local_view),
            [o for o in bpy.context.scene.objects if space.local_view and o.local_view_get(space)]))
        if space.local_view:
            with bpy.context.temp_override(window=window, area=area, region=region):
                bpy.ops.view3d.localview(frame_selected=False)
bpy.context.preferences.view.smooth_view = 0
for obj in list(bpy.context.selected_objects): obj.select_set(False)
for obj in objects:
    obj.hide_set(False)
    obj.select_set(True)
if not objects: raise RuntimeError('Generated collection is empty')
bpy.context.view_layer.objects.active = objects[0]
for window,area,region,*_ in state['views']:
    space = area.spaces.active
    with bpy.context.temp_override(window=window, area=area, region=region):
        bpy.ops.view3d.localview(frame_selected=False)
        space.region_3d.view_rotation = Quaternion((1,0,0,0))
        space.region_3d.view_perspective = 'ORTHO'
        bpy.ops.view3d.view_selected(use_all_regions=False)
        space.shading.type = 'SOLID'
        space.shading.light = 'FLAT'
        space.shading.color_type = 'OBJECT'
        space.shading.background_type = 'VIEWPORT'
        space.shading.background_color = (0,0,0)
        space.shading.show_shadows = False
        space.shading.show_cavity = False
        space.shading.show_specular_highlight = False
        space.overlay.show_overlays = False
        space.region_3d.update()
        area.tag_redraw()
elements = []
for obj in objects:
    if obj.type != 'MESH' or 'element_id' not in obj: continue
    elements.append({p: obj.get(p) for p in ('element_id','element_type','parent_id','space_type','room_type')})
print('CAPTURE_OBSERVATION=' + json.dumps({'elements': elements}))
"""
    )


def isolation_script(collection: str, element_id: str) -> str:
    return (
        "name="
        + repr(collection)
        + "\ntarget="
        + repr(element_id)
        + "\n"
        + r"""
import bpy
for obj in bpy.data.collections[name].all_objects:
    visible = obj.type == 'MESH' and obj.get('element_id') == target
    obj.hide_set(not visible)
    if visible:
        obj.color = (1,1,1,1)
        obj.display_type = 'SOLID'
        obj.select_set(False)
bpy.context.view_layer.update()
for window in bpy.context.window_manager.windows:
    for area in window.screen.areas:
        if area.type == 'VIEW_3D': area.tag_redraw()
"""
    )


def restoration_script(collection: str) -> str:
    return (
        "key="
        + repr("_floorplan_image_review_" + collection)
        + "\n"
        + r"""
import bpy
state = bpy.app.driver_namespace.pop(key, None)
if state:
    for obj, hidden, color, display in state['objects']:
        obj.hide_set(hidden)
        obj.color = color
        obj.display_type = display
    for window,area,region,values,overlays,rotation,location,distance,perspective,was_local,members in state['views']:
        space = area.spaces.active
        if space.local_view:
            with bpy.context.temp_override(window=window, area=area, region=region):
                bpy.ops.view3d.localview(frame_selected=False)
        if was_local and members:
            for obj in list(bpy.context.selected_objects): obj.select_set(False)
            for obj in members: obj.select_set(True)
            bpy.context.view_layer.objects.active = members[0]
            with bpy.context.temp_override(window=window, area=area, region=region):
                bpy.ops.view3d.localview(frame_selected=False)
        for prop,value in values.items(): setattr(space.shading,prop,value)
        space.overlay.show_overlays = overlays
        space.region_3d.view_rotation = rotation
        space.region_3d.view_location = location
        space.region_3d.view_distance = distance
        space.region_3d.view_perspective = perspective
        space.region_3d.update()
        area.tag_redraw()
    for obj in list(bpy.context.selected_objects): obj.select_set(False)
    for obj in state['selected']: obj.select_set(True)
    bpy.context.view_layer.objects.active = state['active']
    bpy.context.preferences.view.smooth_view = state['smooth']
    bpy.context.view_layer.update()
"""
    )


async def capture_masks(blender, collection: str, output: Path) -> Path:
    output.mkdir(parents=True, exist_ok=True)
    try:
        manifest = parse_observation(
            await blender.execute(preparation_script(collection)), "CAPTURE_OBSERVATION="
        )
        identifiers = [e["element_id"] for e in manifest["elements"]]
        if len(set(identifiers)) != len(identifiers):
            raise ValueError("Duplicate element IDs prevent image review")
        for index, element in enumerate(manifest["elements"]):
            if element["element_type"] not in ("building", "room", "circulation", "door", "window", "reference_boundary"):
                continue
            filename = f"mask_{index:03d}.png"
            await blender.execute(isolation_script(collection, element["element_id"]))
            await blender.screenshot(output / filename)
            element["mask_image"] = filename
        manifest["method"] = "isolated_white_meshes_black_background_fixed_camera"
        manifest["geometry_source"] = "screenshots_only"
        path = output / "manifest.json"
        path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        return path
    finally:
        await blender.execute(restoration_script(collection))

"""Consistent display colors, applied independently of generated geometry."""

import colorsys
import hashlib


ROOM_COLORS = {
    "bedroom": (0.55, 0.73, 0.90, 1.0),
    "living_room": (0.96, 0.76, 0.43, 1.0),
    "living_dining": (0.94, 0.68, 0.40, 1.0),
    "dining": (0.98, 0.87, 0.57, 1.0),
    "kitchen": (0.65, 0.82, 0.48, 1.0),
    "bathroom": (0.71, 0.62, 0.85, 1.0),
    "toilet": (0.89, 0.62, 0.75, 1.0),
    "storage": (0.77, 0.62, 0.50, 1.0),
    "loggia": (0.48, 0.79, 0.71, 1.0),
    "corridor": (0.78, 0.80, 0.82, 1.0),
    "entrance": (0.88, 0.83, 0.70, 1.0),
}


def room_color(function):
    key = str(function).strip().lower().replace("/", "_").replace("-", "_")
    key = "_".join(key.split())
    while "__" in key:
        key = key.replace("__", "_")
    key = {"living": "living_room", "living_dining_room": "living_dining",
           "living_room_dining_room": "living_dining", "bath": "bathroom",
           "storeroom": "storage", "store_room": "storage", "hall": "corridor",
           "hallway": "corridor", "shared_corridor": "corridor",
           "entry": "entrance", "shared_entrance": "entrance"}.get(key, key)
    if key in ROOM_COLORS:
        return ROOM_COLORS[key]
    # Stable across processes; unfamiliar functions still receive a color.
    hue = int(hashlib.sha256(key.encode("utf-8")).hexdigest()[:8], 16) / 0x100000000
    return (*colorsys.hsv_to_rgb(hue, 0.35, 0.88), 1.0)


def color_script(collection):
    """Self-contained Blender script; touches colors/materials only."""
    import inspect

    return (
        "import bpy, colorsys, hashlib\n"
        + "ROOM_COLORS = " + repr(ROOM_COLORS) + "\n"
        + inspect.getsource(room_color)
        + "\ncollection = bpy.data.collections.get(" + repr(collection) + ")\n"
        + '''
if collection is None:
    raise ValueError('Room color assignment: missing run collection')
for obj in collection.all_objects:
    if obj.type != 'MESH' or obj.get('element_type') not in ('room', 'circulation'):
        continue
    function = obj.get('room_type') or obj.get('space_type') or obj.get('element_type')
    color = room_color(function)
    obj.color = color
    material = bpy.data.materials.get('FloorplanType_' + str(function))
    if material is None:
        material = bpy.data.materials.new('FloorplanType_' + str(function))
    material.diffuse_color = color
    material.use_nodes = True
    shader = material.node_tree.nodes.get('Principled BSDF')
    if shader:
        shader.inputs['Base Color'].default_value = color
    obj.data.materials.clear()
    obj.data.materials.append(material)
for window in bpy.context.window_manager.windows:
    for area in window.screen.areas:
        if area.type == 'VIEW_3D':
            area.spaces.active.shading.color_type = 'OBJECT'
            area.tag_redraw()
print('Room-type display colors applied')
'''
    )

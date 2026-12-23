"""Execute validated source and run the independent screenshot reviewer."""

import json
from pathlib import Path

from floorplan_agent.config.settings import Settings
from floorplan_agent.evaluation.checks import parse_observation
from floorplan_agent.mcp.client import BlenderMCP

from .boundary_review import cleanup_script, reference_script
from .capture import capture_masks
from .code_validation import validate_source
from .direct_walls import background_script, validate_direct_walls
from .errors import GeneratedCodeError
from .image_review import review_capture
from .paths import CONFIG, EXPERIMENT
from .room_colors import color_script
from .wall_geometry import (
    application_script,
    prepare_wall_plan,
    save_wall_overlay,
    snapshot_script,
    validate_wall_plan,
)


def clear_scene_script():
    """Controller-owned reset, independent of the generated cleanup code."""
    return r'''
import bpy
if bpy.context.object is not None and bpy.context.object.mode != 'OBJECT':
    bpy.ops.object.mode_set(mode='OBJECT')
for window in bpy.context.window_manager.windows:
    for area in window.screen.areas:
        if area.type == 'VIEW_3D' and area.spaces.active.local_view:
            region = next(r for r in area.regions if r.type == 'WINDOW')
            with bpy.context.temp_override(window=window, area=area, region=region):
                bpy.ops.view3d.localview(frame_selected=False)
objects_removed = len(bpy.data.objects)
collections_removed = len(bpy.data.collections)
for obj in list(bpy.data.objects):
    bpy.data.objects.remove(obj, do_unlink=True)
for collection in list(bpy.data.collections):
    bpy.data.collections.remove(collection)
# Discard only stale controller capture state, after removing its old objects.
for key in list(bpy.app.driver_namespace):
    if key.startswith('_floorplan_image_review_'):
        del bpy.app.driver_namespace[key]
bpy.context.view_layer.update()
print('SCENE_CLEARED: objects=%d collections=%d' % (objects_removed, collections_removed))
'''


def wrapped_source(code):
    # Capture the actual Blender traceback without treating transport failures
    # as source errors. Only this explicit marker permits a code repair.
    return (
        "try:\n    exec(compile("
        + repr(code)
        + ", '<generated_floorplan>', 'exec'), globals())\nexcept Exception:\n    import json as _repair_json, traceback as _repair_traceback\n    print('DIRECT_CODE_ERROR=' + _repair_json.dumps({'traceback': _repair_traceback.format_exc()}))\nelse:\n    print('DIRECT_CODE_SUCCESS')\n"
    )


def verify_execution(text):
    if "DIRECT_CODE_ERROR=" in text:
        error = parse_observation(text, "DIRECT_CODE_ERROR=")
        raise GeneratedCodeError(error["traceback"])
    if "DIRECT_CODE_SUCCESS" not in text:
        raise RuntimeError(
            "No execution completion marker; execution state is unknown, stopping without replay"
        )


async def main(run_dir=EXPERIMENT):
    attempt_dir = Path(run_dir)
    meta = json.loads((attempt_dir / "generation.json").read_text())
    if meta.get("response_status") != "completed":
        raise GeneratedCodeError("Generation did not complete; refusing to execute partial source")
    collection = meta["collection"]
    brief = (attempt_dir / "brief.txt").read_text()
    settings = Settings.load(CONFIG)
    code = (attempt_dir / "generated.py").read_text(encoding="utf-8")
    validate_source(code)
    rules_path = attempt_dir / "reviewer_rules.json"
    if not rules_path.is_file():
        rules_path.write_text((EXPERIMENT / "reviewer_rules.json").read_text(encoding="utf-8"), encoding="utf-8")
    rules = json.loads(rules_path.read_text(encoding="utf-8"))
    # Every repair has its own folder; never replay an already-started attempt.
    marker = attempt_dir / "execution_started.txt"
    if marker.exists():
        raise RuntimeError("This attempt already started; refusing to replay it")
    async with BlenderMCP(settings, brief) as blender:
        marker.write_text("Execution started for this attempt\n")
        print("Clearing Blender objects and collections before this attempt...", flush=True)
        cleared = await blender.execute(wrapped_source(clear_scene_script()))
        (attempt_dir / "scene_clear.txt").write_text(cleared, encoding="utf-8")
        try:
            verify_execution(cleared)
        except GeneratedCodeError as error:
            raise RuntimeError("Controller could not clear Blender before the attempt") from error
        print("Executing generated source...", flush=True)
        execution = await blender.execute(wrapped_source(code))
        (attempt_dir / "execution.txt").write_text(execution, encoding="utf-8")
        verify_execution(execution)
        if rules.get("wall_mode") and rules.get("wall_geometry_mode") == "direct":
            print("Validating final room/wall/opening geometry without changing generated vertices...", flush=True)
            before = parse_observation(await blender.execute(snapshot_script(collection)), "WALL_OBSERVATION=")
            (attempt_dir / "generated_geometry.json").write_text(json.dumps(before,indent=2),encoding="utf-8")
            boundary_path = attempt_dir / "required_boundary.json"
            required = json.loads(boundary_path.read_text(encoding="utf-8")) if boundary_path.is_file() else None
            try:
                wall_report, plan = validate_direct_walls(before,required,rules)
            except (KeyError,ValueError,TypeError) as error:
                wall_report = {"passed":False,"status":"failed","issues":["Direct wall geometry: "+str(error)],"geometry_modified_by_controller":False}
            else:
                result = await blender.execute(wrapped_source(background_script(collection,plan['boundary'])))
                try:
                    verify_execution(result)
                except GeneratedCodeError as error:
                    raise RuntimeError("Controller could not add the wall background") from error
                after = parse_observation(await blender.execute(snapshot_script(collection)), "WALL_OBSERVATION=")
                generated = {e['element_id']:e['triangles'] for e in before['elements']}
                changed = [e['element_id'] for e in after['elements'] if e['element_id'] in generated and e['triangles'] != generated[e['element_id']]]
                if changed:
                    raise RuntimeError(f"Controller unexpectedly changed generated geometry: {changed}")
                (attempt_dir / "wall_geometry.json").write_text(json.dumps(after,indent=2),encoding="utf-8")
                save_wall_overlay(attempt_dir / "wall_review_overlay.png",plan,after,wall_report)
            (attempt_dir / "wall_review.json").write_text(json.dumps(wall_report,indent=2),encoding="utf-8")
        elif rules.get("wall_mode", False):
            print("Creating wall gaps and fitting openings from allocation geometry...", flush=True)
            observation = parse_observation(await blender.execute(snapshot_script(collection)), "WALL_OBSERVATION=")
            (attempt_dir / "gross_geometry.json").write_text(json.dumps(observation,indent=2),encoding="utf-8")
            boundary_path = attempt_dir / "required_boundary.json"
            required = json.loads(boundary_path.read_text(encoding="utf-8")) if boundary_path.is_file() else None
            try:
                plan = prepare_wall_plan(observation, required, rules)
            except (ValueError,KeyError,TypeError) as error:
                wall_report = {"passed":False,"status":"failed","issues":["Wall geometry: "+str(error)]}
            else:
                fitted = await blender.execute(wrapped_source(application_script(collection,plan)))
                try:
                    verify_execution(fitted)
                except GeneratedCodeError as error:
                    raise RuntimeError("Controller wall fitting failed; generated source was already executed") from error
                actual = parse_observation(await blender.execute(snapshot_script(collection)), "WALL_OBSERVATION=")
                (attempt_dir / "wall_geometry.json").write_text(json.dumps(actual,indent=2),encoding="utf-8")
                wall_report = validate_wall_plan(plan,actual,rules)
                save_wall_overlay(attempt_dir / "wall_review_overlay.png",plan,actual,wall_report)
            (attempt_dir / "wall_review.json").write_text(json.dumps(wall_report,indent=2),encoding="utf-8")
        if rules.get('maximum_room_vertices') is not None and not (
                rules.get('wall_mode') and rules.get('wall_geometry_mode') == 'direct'):
            final_snapshot = parse_observation(await blender.execute(snapshot_script(collection)), 'WALL_OBSERVATION=')
            (attempt_dir / 'generated_geometry.json').write_text(json.dumps(final_snapshot, indent=2), encoding='utf-8')
        colors = color_script(collection)
        (attempt_dir / "apply_room_colors.py").write_text(colors, encoding="utf-8")
        colored = await blender.execute(wrapped_source(colors))
        verify_execution(colored)
        (attempt_dir / "room_colors.txt").write_text(colored, encoding="utf-8")
        await blender.screenshot(attempt_dir / "viewport.png")
        await blender.execute(
            "import bpy\nbpy.ops.wm.save_as_mainfile(filepath="
            + repr(str(attempt_dir / "floorplan.blend"))
            + ")"
        )
        print("Capturing aligned room and door screenshots for Python review...", flush=True)
        boundary_file = attempt_dir / "required_boundary.json"
        if boundary_file.is_file():
            boundary = json.loads(boundary_file.read_text(encoding="utf-8"))
            setup = await blender.execute(wrapped_source(reference_script(collection, boundary["vertices"])))
            verify_execution(setup)
        try:
            manifest = await capture_masks(blender, collection, attempt_dir / "review_capture")
        finally:
            if boundary_file.is_file():
                await blender.execute(cleanup_script(collection))
    review = review_capture(manifest, rules_path, attempt_dir / "review.json")
    print(
        json.dumps({"passed": review["passed"], "issues": review["issues"]}, indent=2), flush=True
    )

"""Bounded generate → execute → observe → evaluate → repair workflow."""

import asyncio
import json

from floorplan_agent.blender.scripts import build_script, inspect_scene_script, observe_script
from floorplan_agent.domain.models import Layout, Review
from floorplan_agent.evaluation.checks import check_geometry, parse_observation
from floorplan_agent.llm.client import ModelOutputValidationError
from floorplan_agent.llm.prompts import BUILD, REVIEW


async def run(
    description,
    settings,
    builder,
    reviewer,
    blender,
    store,
    reference=None,
    truth=None,
    blend_path=None,
):
    store.write(
        "input.json",
        {
            "description": description,
            "ground_truth": truth.model_dump() if truth else None,
            "reference": str(reference) if reference else None,
        },
    )
    collection = "FloorPlan_" + store.id
    feedback, previous = [], None
    last_image = None
    for attempt in range(1, settings.max_attempts + 1):
        model_phase = "generation"
        folder = f"attempt_{attempt:02d}"
        print(f"Attempt {attempt}/{settings.max_attempts}", flush=True)
        try:
            scene_before = parse_observation(
                await blender.execute(inspect_scene_script(collection)), "SCENE_OBSERVATION="
            )
            store.write(f"{folder}/scene_before.json", scene_before)
            layout = await builder.ask(
                BUILD,
                {
                    "description": description,
                    "previous_layout": previous,
                    "feedback": feedback,
                    "scene": scene_before,
                    "ground_truth": truth.model_dump() if truth else None,
                },
                Layout,
                images=[reference] if reference else [],
            )
            previous = layout.model_dump()
            store.write(f"{folder}/layout.json", previous)
            if layout.ambiguities:
                raise ValueError("Unresolved interpretation: " + "; ".join(layout.ambiguities))
            code = build_script(layout, collection)
            store.text(f"{folder}/build.py", code)
            execution = await blender.execute(code)
            store.text(f"{folder}/execution.txt", execution)
            actual = parse_observation(await blender.execute(observe_script(collection)))
            store.write(f"{folder}/geometry.json", actual)
            issues = check_geometry(layout, actual, settings.tolerance_m)
            if truth:
                issues += [
                    "Ground truth: " + item
                    for item in check_geometry(truth, actual, settings.tolerance_m)
                ]
            scene_after = parse_observation(
                await blender.execute(inspect_scene_script(collection)), "SCENE_OBSERVATION="
            )
            store.write(f"{folder}/scene_after.json", scene_after)
            image_path = store.path / folder / "viewport.png"
            await blender.screenshot(image_path)
            last_image = image_path
            model_phase = "review"
            review = await reviewer.ask(
                REVIEW,
                {
                    "description": description,
                    "layout": previous,
                    "actual_geometry": actual,
                    "numeric_issues": issues,
                    "scene": scene_after,
                    "ground_truth": truth.model_dump() if truth else None,
                    "tolerance_m": settings.tolerance_m,
                },
                Review,
                images=[image_path] + ([reference] if reference else []),
            )
            feedback = issues + review.issues
            passed = not issues and review.passed
            store.write(
                f"{folder}/evaluation.json",
                {"passed": passed, "numeric_issues": issues, "visual": review.model_dump()},
            )
            if passed:
                if blend_path:
                    # Path is interpreted by Blender, which may run on Windows.
                    await blender.execute(
                        "import bpy\nbpy.ops.wm.save_as_mainfile(filepath=" + repr(blend_path) + ")"
                    )
                result = {
                    "status": "passed",
                    "attempts": attempt,
                    "collection": collection,
                    "image": str(image_path),
                    "blend_path": blend_path,
                }
                store.write("result.json", result)
                return result
        except (TimeoutError, asyncio.TimeoutError) as error:
            # A timed-out mutation may still be running. Never blindly replay it.
            store.write(
                "result.json", {"status": "timeout", "attempts": attempt, "error": str(error)}
            )
            raise
        except Exception as error:
            if isinstance(error, ModelOutputValidationError):
                store.text(f"{folder}/invalid_{model_phase}_response.txt", error.output_text)
                if model_phase == "generation":
                    try:
                        previous = json.loads(error.output_text)
                    except json.JSONDecodeError:
                        previous = {"invalid_response_text": error.output_text}
            feedback = [f"{type(error).__name__}: {error}"]
            store.write(f"{folder}/error.json", {"errors": feedback})
            # The upstream MCP tool can encode a socket timeout as ordinary error text.
            if "timeout" in str(error).lower() or "timed out" in str(error).lower():
                store.write(
                    "result.json", {"status": "timeout", "attempts": attempt, "errors": feedback}
                )
                raise
    result = {
        "status": "needs_review",
        "attempts": settings.max_attempts,
        "issues": feedback,
        "collection": collection,
        "image": str(last_image) if last_image else None,
    }
    store.write("result.json", result)
    return result

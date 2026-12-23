"""Direct-code agent with bounded code and screenshot-review repair."""

import json
import shutil
import traceback
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from . import execution as execute_and_evaluate
from . import generation as generate
from .attempt_report import save_attempt_report
from .paths import EXPERIMENT
from .prompts import load_builder_prompt
from .reference_boundary import add_reference, load_boundary
from .references import image_paths, save_layout_references, saved_layout_references
from .run_report import save_run_report
from .boundary_review import boundary_policy
from .version import write_run_version

HERE = EXPERIMENT


def save_result(folder, result):
    (folder / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    print(json.dumps(result, indent=2), flush=True)


async def run(
    use_generated=False,
    max_attempts=3,
    reviewer_rules=None,
    description=None,
    from_attempt=None,
    feedback_file=None,
    reference_boundary=None,
    boundary_image=None,
    layout_image=None,
    builder_prompt=None,
):
    if max_attempts < 1:
        raise ValueError("max_attempts must be positive")
    if from_attempt is not None and use_generated:
        raise ValueError("--from-attempt and --use-generated cannot be combined")
    if feedback_file is not None and from_attempt is None:
        raise ValueError("--feedback requires --from-attempt")
    baseline = from_attempt
    baseline_code = (baseline / "generated.py").read_text(encoding="utf-8") if baseline else None
    initial_feedback = (
        feedback_file.read_text(encoding="utf-8")
        if feedback_file
        else ((baseline / "review.json").read_text(encoding="utf-8") if baseline else None)
    )
    brief_path = description if description is not None else (baseline or HERE) / "brief.txt"
    brief = brief_path.read_text(encoding="utf-8")
    rules_path = reviewer_rules or ((baseline or HERE) / "reviewer_rules.json")
    rules = json.loads(rules_path.read_text(encoding="utf-8"))
    boundary_mode, minimum_iou = boundary_policy(rules)
    if rules.get("wall_mode") and rules.get("wall_geometry_mode") == "direct":
        brief += ("\n\nDIRECT FINAL-GEOMETRY CONTRACT: generate executable Blender Python containing final "
                  "room, door and window polygons with the wall clearances already calculated. Choose and declare "
                  "wall thicknesses in WALLS. Python does not inset rooms or resize/reposition openings; it only "
                  "adds the dark background and validates your geometry. Replace any earlier allocation/insetting "
                  "instructions with this contract. All final opening polygons must be present in parts. ")
        if rules.get('interior_walls',True) is False:
            brief += ("EXTERIOR WALLS ONLY: neighbouring room/circulation polygons must attach along shared edges; "
                      "No internal wall gaps are allowed. "
                      "Interior doors are raised markers centred on shared edges, 0.05-0.10m deep; their small overlap with "
                      "the two intended floors is intentional. No interior wall bands are needed. "
                      f"Keep room floors at least {rules.get('minimum_exterior_wall_thickness_m',0.05)}m inside the outer boundary "
                      "and declare exterior wall bands in WALLS. Exterior doors span that band and end flush at the floor and boundary.")
        else:
            brief += (f"Every pair of separate room/circulation floors must be >= {rules.get('minimum_room_gap_m',0.05)}m apart. "
                      "Door rectangles must touch room edges without overlapping any room interior; do not add overlap padding.")
    elif rules.get("wall_mode"):
        brief += ("\n\nWALL REPRESENTATION FOR THIS RUN: supply gross room/circulation allocation polygons "
                  "that partition the complete boundary. The controller creates visible wall gaps by insetting them "
                  "and adds a dark background below the floors; no physical wall objects are needed. "
                  "Use the template's wall_spec fields for insets and opening locations. "
                  "This replaces any earlier instruction requiring the final coloured floors alone to fill the boundary.")
    image_path = Path(boundary_image) if boundary_image is not None else None
    if image_path is None:
        candidate = brief_path.with_suffix(".boundary.png")
        if candidate.is_file():
            image_path = candidate
        elif baseline:
            image_path = next(iter(sorted(baseline.glob("boundary_input.*"))), None)
            if image_path is None:
                image_path = next(iter(sorted(baseline.parent.glob("boundary_input.*"))), None)
    if image_path is not None:
        # Validate the attachment before generation or Blender mutations.
        generate.build_api_input("", image_path)
    layout_paths = image_paths(layout_image)
    if layout_image is None:
        candidate = brief_path.with_suffix(".layout.png")
        if candidate.is_file():
            layout_paths = [candidate]
        elif baseline:
            layout_paths = saved_layout_references(baseline)
            if not layout_paths:
                layout_paths = saved_layout_references(baseline.parent)
    if layout_paths:
        generate.build_api_input("", layout_image=layout_paths)
    # The controller owns the target; the builder receives its vertices as requirements.
    boundary_path = reference_boundary
    if boundary_path is None:
        candidate = brief_path.with_suffix(".boundary.json")
        if candidate.is_file():
            boundary_path = candidate
        elif baseline and (baseline.parent / "reference_boundary.json").is_file():
            boundary_path = baseline.parent / "reference_boundary.json"
    boundary_data = load_boundary(boundary_path) if boundary_path is not None else None
    if boundary_data is not None:
        if boundary_mode == "iou":
            brief += ("\n\nBOUNDARY ACCEPTANCE FOR THIS RUN (overrides any earlier exact-boundary instruction): "
                      f"Use the following polygon as a reference footprint. Your generated building footprint must achieve IoU >= {minimum_iou:.2f} "
                      "against it in the same world XY coordinates; no evaluation-time alignment, rotation or rescaling is performed. "
                      "IoU is intersection area divided by union area, not just percentage of the reference covered. "
                      "You may simplify or adjust the perimeter within this allowance; retain its general position, scale and orientation. "
                      "Supply your chosen footprint as the building geometry. Fit all floors, exterior walls and exterior openings to that chosen footprint, "
                      "with no unexplained gaps or spill outside it. Exterior wall clearance and all other geometry/access requirements remain active. "
                      "Reference vertices (metres, +X right/east, +Y up/north):\n" + json.dumps(boundary_data["vertices"]))
        else:
            brief += "\n\nAUTHORITATIVE REQUIRED BOUNDARY: world XY metres, image-up +Y, image-right +X. Partition this exact polygon; no rotation, translation, scaling or simplification:\n" + json.dumps(boundary_data["vertices"])
    if use_generated:
        for name in ("generated.py", "generation.json"):
            if not (HERE / name).is_file():
                raise FileNotFoundError(f"Missing {name}; run without --use-generated first")
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S") + "_" + uuid4().hex[:8]
    folder = HERE / "runs" / stamp
    folder.mkdir(parents=True)
    if image_path is not None:
        saved_image = folder / ("boundary_input" + image_path.suffix.lower())
        shutil.copy2(image_path, saved_image)
        image_path = saved_image
    if boundary_data is not None:
        boundary_path = folder / "reference_boundary.json"
        boundary_path.write_text(json.dumps(boundary_data, indent=2), encoding="utf-8")
    layout_paths = save_layout_references(layout_paths, folder)
    collection = "DirectCode_" + stamp
    if use_generated:
        # Preserve the collection name embedded in the existing source so it
        # can clean up its own prior partial objects. Originals stay untouched.
        meta = json.loads((HERE / "generation.json").read_text())
        collection = meta["collection"]
    instructions = Path(builder_prompt).read_text(encoding="utf-8") if builder_prompt is not None else (
        (baseline / "build_prompt.txt").read_text(encoding="utf-8")
        if baseline
        else load_builder_prompt(HERE)
    )
    (folder / "brief.txt").write_text(brief, encoding="utf-8")
    (folder / "build_prompt.txt").write_text(instructions, encoding="utf-8")
    rules["boundary_match_required"] = boundary_data is not None
    (folder / "reviewer_rules.json").write_text(json.dumps(rules, indent=2), encoding="utf-8")
    write_run_version(folder, rules, instructions)
    print(f"Artifacts: {folder}", flush=True)
    previous = baseline_code
    feedback = initial_feedback
    if baseline:
        shutil.copytree(baseline, folder / "baseline")
        (folder / "baseline_source.txt").write_text(str(baseline.resolve()), encoding="utf-8")
        # Bind the previous source to the new run's owned collection only.
        old_collection = json.loads((baseline / "generation.json").read_text())["collection"]
        previous = previous.replace(old_collection, collection)
    for attempt in range(1, max_attempts + 1):
        current = folder / f"attempt_{attempt:02d}"
        current.mkdir()
        (current / "reviewer_rules.json").write_text(json.dumps(rules, indent=2), encoding="utf-8")
        if boundary_data is not None:
            (current / "required_boundary.json").write_text(json.dumps(boundary_data, indent=2), encoding="utf-8")
        phase = "generation"
        attempt_error = None
        repairable = False
        save_attempt_report(current, attempt, phase)
        print(f"Attempt {attempt}/{max_attempts}", flush=True)
        try:
            if use_generated and attempt == 1:
                for name in ("generated.py", "generation.json"):
                    shutil.copy2(HERE / name, current / name)
                (current / "brief.txt").write_text(brief, encoding="utf-8")
                (current / "build_prompt.txt").write_text(instructions, encoding="utf-8")
                print("Using existing source; no initial builder call.", flush=True)
            else:
                image_arguments = {"boundary_image": image_path} if image_path is not None else {}
                if layout_paths:
                    image_arguments["layout_image"] = layout_paths[0] if len(layout_paths) == 1 else layout_paths
                await generate.main(
                    current,
                    collection,
                    previous_code=previous,
                    feedback=feedback,
                    brief=brief,
                    instructions=instructions,
                    **image_arguments,
                )
            phase = "execution_and_evaluation"
            await execute_and_evaluate.main(current)
            review = json.loads((current / "review.json").read_text())
            result = {
                "status": "passed" if review["passed"] else "needs_review",
                "attempts": attempt,
                "max_attempts": max_attempts,
                "image": str(current / "viewport.png"),
                "capture_manifest": str(current / "review_capture" / "manifest.json"),
                "review": str(current / "review.json"),
                "blend": str(current / "floorplan.blend"),
            }
            if review["passed"] or attempt == max_attempts:
                if boundary_data is not None:
                    print("Adding reference boundary after layout review...", flush=True)
                    try:
                        result["reference_boundary"] = await add_reference(current, boundary_path)
                    except Exception as error:
                        # Annotation failures must not trigger a design/code repair.
                        result["reference_boundary"] = {"status": "error", "error": str(error)}
                        (current / "reference_boundary_error.txt").write_text(
                            traceback.format_exc(), encoding="utf-8"
                        )
                        print(f"Reference boundary could not be added: {error}", flush=True)
                save_result(folder, result)
                return 0 if review["passed"] else 2
            previous = (current / "generated.py").read_text(encoding="utf-8")
            feedback = (
                "The script executed successfully, but the Python screenshot review failed. "
                "Correct the layout geometry and door placement/connectivity to resolve "
                "the reported issues. Use the measurements and connections below as evidence.\n\n"
                + json.dumps(review, indent=2)
            )
            print(
                "Review failed; sending source and findings to the builder for repair.", flush=True
            )
        except generate.GeneratedCodeError as error:
            attempt_error = error
            repairable = True
            feedback = traceback.format_exc()
            previous = (current / "generated.py").read_text(encoding="utf-8")
            (current / "error.json").write_text(
                json.dumps(
                    {
                        "phase": phase,
                        "error": str(error),
                        "traceback": feedback,
                        "repairable": True,
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            if attempt == max_attempts:
                save_result(
                    folder,
                    {
                        "status": "execution_failed",
                        "attempts": attempt,
                        "max_attempts": max_attempts,
                        "error": str(error),
                        "last_attempt": str(current),
                    },
                )
                return 2
            print("Code failed; sending source and error to the builder for repair.", flush=True)
        except Exception as error:
            attempt_error = error
            # Do not replay unknown Blender mutation state after a transport
            # timeout, or regenerate code for API/screenshot/reviewer failures.
            (current / "error.json").write_text(
                json.dumps(
                    {
                        "phase": phase,
                        "error": str(error),
                        "traceback": traceback.format_exc(),
                        "repairable": False,
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            save_result(
                folder,
                {
                    "status": "error",
                    "phase": phase,
                    "error": f"{type(error).__name__}: {error}",
                    "attempts": attempt,
                    "last_attempt": str(current),
                },
            )
            raise
        finally:
            save_attempt_report(current, attempt, phase, attempt_error, repairable)
            if (folder / "result.json").exists():
                save_run_report(folder)

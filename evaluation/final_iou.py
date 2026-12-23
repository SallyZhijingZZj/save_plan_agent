"""Optional final screenshot evaluation; its target never enters model prompts."""

import re
from pathlib import Path


def resolve_iou_truth(args):
    explicit = getattr(args, "iou_ground_truth", None)
    if explicit:
        return Path(explicit), getattr(args, "iou_truth_kind", "auto"), "explicit"
    if args.ground_truth:
        return Path(args.ground_truth), "json", "layout_ground_truth"
    # Only known full-plan prompt filenames qualify, never isolated-room tests.
    match = re.fullmatch(
        r"rplan_(\d+)_(?:relative(?:_scales)?|universal_scale)", args.description.stem
    )
    if match:
        root = Path(__file__).resolve().parents[2]
        candidate = root / "data process" / "output" / (match.group(1) + ".json")
        if candidate.is_file():
            return candidate, "json", "matching_rplan_sample"
    return None, None, None


def final_iou(result, args, store):
    """Record final scores or an explicit skip/error without altering generation verdict."""
    info = {}
    try:
        if getattr(args, "skip_iou", False):
            info = {"status": "skipped", "reason": "Disabled by --skip-iou"}
        elif args.mock:
            info = {
                "status": "skipped",
                "reason": "Mock screenshots do not represent generated geometry",
            }
        elif not result.get("image"):
            info = {"status": "skipped", "reason": "No Blender screenshot was produced"}
        else:
            truth_path, kind, source = resolve_iou_truth(args)
            if truth_path is None:
                info = {
                    "status": "skipped",
                    "reason": "No image-evaluation ground truth found; supply --iou-ground-truth",
                }
            else:
                info = {
                    "ground_truth": str(truth_path),
                    "ground_truth_source": source,
                    "prediction": result["image"],
                }
                if not truth_path.is_file():
                    raise FileNotFoundError(f"IoU ground truth does not exist: {truth_path}")
                # Import lazily so old/no-target workflows do not require image packages.
                from image_based_evaluation.evaluate import evaluate, parser

                options = parser().parse_args(
                    [
                        "--prediction",
                        result["image"],
                        "--ground-truth",
                        str(truth_path),
                        "--truth-kind",
                        kind,
                        "--output",
                        str(store.path / "image_evaluation"),
                        "--resolution",
                        str(getattr(args, "iou_resolution", 512)),
                    ]
                )
                print("Evaluating final screenshot IoU...", flush=True)
                report = evaluate(options)
                info.update(
                    status="completed",
                    whole_plan_iou=report["whole_plan_iou"],
                    room_mean_iou=report["rooms"]["mean_iou_penalizing_missing_and_extra"],
                    door_mean_iou=report["doors"]["mean_iou_penalizing_missing_and_extra"],
                    per_room=report["rooms"]["per_instance"],
                    report=str(store.path / "image_evaluation" / "report.json"),
                )
    except ImportError as error:
        info.update(
            status="error",
            error=str(error),
            remedy="Install image dependencies: python -m pip install -r image_based_evaluation/requirements.txt",
        )
    except Exception as error:
        info.update(status="error", error=f"{type(error).__name__}: {error}")
    result["iou_evaluation"] = info
    store.write("result.json", result)
    return info

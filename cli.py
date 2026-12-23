import argparse
import asyncio
import json
from pathlib import Path

from floorplan_agent.artifacts.store import RunStore
from floorplan_agent.config.settings import Settings
from floorplan_agent.domain.models import Layout
from floorplan_agent.evaluation.final_iou import final_iou
from floorplan_agent.orchestration.agent import run


async def launch(args):
    description = args.description.read_text(encoding="utf-8")
    truth = (
        Layout.model_validate_json(args.ground_truth.read_text(encoding="utf-8"))
        if args.ground_truth
        else None
    )
    if args.reference and not args.reference.is_file():
        raise ValueError("Reference image does not exist")
    if getattr(args, "iou_ground_truth", None) and not args.iou_ground_truth.is_file():
        raise ValueError("IoU ground-truth file does not exist")
    settings = Settings.load(args.config)
    store = RunStore(args.output)
    print(f"Artifacts: {store.path}")
    if args.mock:
        from floorplan_agent.testing.fakes import FakeBlender, FakeModel

        model, blender = FakeModel(), FakeBlender()
        result = await run(description, settings, model, model, blender, store, truth=truth)
        result["simulation"] = True
        store.write("result.json", result)
    else:
        from floorplan_agent.llm.client import ModelClient
        from floorplan_agent.mcp.client import BlenderMCP

        builder = ModelClient(settings.model, settings.timeout_seconds)
        reviewer = ModelClient(settings.evaluator_model or settings.model, settings.timeout_seconds)
        try:
            async with BlenderMCP(settings, description) as blender:
                result = await run(
                    description,
                    settings,
                    builder,
                    reviewer,
                    blender,
                    store,
                    args.reference,
                    truth,
                    args.blend_path,
                )
        finally:
            store.write("usage.json", {"builder": builder.usage, "reviewer": reviewer.usage})
            await builder.close()
            await reviewer.close()
    iou_result = await asyncio.to_thread(final_iou, result, args, store)
    print(json.dumps(result, indent=2))
    if iou_result["status"] == "error" and result["status"] == "passed":
        return 3
    return 0 if result["status"] == "passed" else 2


def main():
    parser = argparse.ArgumentParser(
        description="Generate, review, and evaluate a 2D Blender floor plan"
    )
    parser.add_argument("--description", type=Path, required=True, help="UTF-8 text file")
    parser.add_argument("--config", type=Path, default=Path("examples/config.json"))
    parser.add_argument("--reference", type=Path, help="Optional reference PNG/JPEG image")
    parser.add_argument(
        "--ground-truth", type=Path, help="Optional Layout JSON with matching semantic IDs"
    )
    parser.add_argument(
        "--iou-ground-truth",
        type=Path,
        help="Final image scoring only: relative JSON, Layout JSON, or image; never sent to the LLM",
    )
    parser.add_argument(
        "--iou-truth-kind", choices=["auto", "json", "rplan", "image"], default="auto"
    )
    parser.add_argument("--iou-resolution", type=int, default=512)
    parser.add_argument(
        "--skip-iou", action="store_true", help="Disable final screenshot IoU evaluation"
    )
    parser.add_argument("--output", type=Path, default=Path("runs"))
    parser.add_argument("--blend-path", help="Optional absolute output path on the Blender machine")
    parser.add_argument(
        "--mock",
        action="store_true",
        help="Simulate a failed build followed by repair, without Blender or API calls",
    )
    args = parser.parse_args()
    if args.iou_resolution < 64:
        parser.error("--iou-resolution must be at least 64")
    if args.mock and (args.reference or args.blend_path):
        parser.error("--reference and --blend-path require live mode")
    try:
        raise SystemExit(asyncio.run(launch(args)))
    except KeyboardInterrupt:
        raise SystemExit(130)


if __name__ == "__main__":
    main()

"""Generate or repair complete executable Blender source."""

import base64
import json
import mimetypes
import shutil
from pathlib import Path

from openai import AsyncOpenAI

from floorplan_agent.config.settings import Settings

from .code_validation import validate_source
from .errors import GeneratedCodeError as GeneratedCodeError
from .paths import CONFIG, EXPERIMENT
from .prompts import load_builder_prompt
from .references import image_paths, save_layout_references

COLLECTION = "DirectCode_LShape_500m2_OneAttempt"


def build_api_input(request, boundary_image=None, layout_image=None):
    layouts = image_paths(layout_image)
    if boundary_image is None and not layouts:
        return request
    content = [{"type": "input_text", "text": request}]
    attachments = [(boundary_image, "REQUIRED BOUNDARY")]
    attachments.extend((path, "LAYOUT REFERENCE (arrangement only; not the required boundary or room counts)"
                        if len(layouts) == 1 else f"LAYOUT REFERENCE {number} — Reference {number}")
                       for number, path in enumerate(layouts, 1))
    for filename, role in attachments:
        if filename is None:
            continue
        path = Path(filename)
        mime = mimetypes.guess_type(path.name)[0]
        if mime not in {"image/png", "image/jpeg", "image/webp"}:
            raise ValueError("Reference image must be PNG, JPEG or WebP")
        encoded = base64.b64encode(path.read_bytes()).decode("ascii")
        content.extend([
            {"type": "input_text", "text": role},
            {"type": "input_image", "image_url": f"data:{mime};base64,{encoded}", "detail": "high"},
        ])
    return [{"role": "user", "content": content}]


async def main(
    run_dir=EXPERIMENT,
    collection=COLLECTION,
    previous_code=None,
    feedback=None,
    brief=None,
    instructions=None,
    boundary_image=None,
    layout_image=None,
):
    run_dir = Path(run_dir)
    run_dir.mkdir(parents=True, exist_ok=True)
    settings = Settings.load(CONFIG)
    instructions = instructions if instructions is not None else load_builder_prompt(EXPERIMENT)
    brief = brief if brief is not None else (EXPERIMENT / "brief.txt").read_text(encoding="utf-8")
    (run_dir / "brief.txt").write_text(brief, encoding="utf-8")
    prompt_name = (
        "generation_instructions.txt"
        if run_dir.resolve() == EXPERIMENT.resolve()
        else "build_prompt.txt"
    )
    (run_dir / prompt_name).write_text(instructions, encoding="utf-8")
    request = brief + "\nRun collection name: " + collection
    if previous_code is not None:
        request += (
            "\n\nRepair this previous script using the feedback below, which may describe code errors or failed geometry/connectivity checks. Return a COMPLETE corrected executable script. Modify the geometry and doors when needed to resolve review findings while retaining the original brief's requirements. Clear and rebuild only the owned run collection, including objects from previous attempts. Do not hide failures or alter the reviewer.\n\nPREVIOUS CODE:\n"
            + previous_code
            + "\n\nREPAIR FEEDBACK:\n"
            + feedback
        )
        (run_dir / "repair_feedback.txt").write_text(feedback, encoding="utf-8")
    if boundary_image is not None:
        source_image = Path(boundary_image)
        saved_image = run_dir / ("boundary_input" + source_image.suffix.lower())
        if source_image.resolve() != saved_image.resolve():
            shutil.copy2(source_image, saved_image)
        boundary_image = saved_image
    layouts = save_layout_references(layout_image, run_dir)
    if layouts:
        request += "\n\n" + "\n".join(
            f"Reference {number}: {path.name}" for number, path in enumerate(layouts, 1))
    api_input = build_api_input(request, boundary_image, layouts)
    (run_dir / "request.txt").write_text(request, encoding="utf-8")
    async with AsyncOpenAI(timeout=600, max_retries=0) as client:
        result = await client.responses.create(
            model=settings.model,
            instructions=instructions,
            input=api_input,
            reasoning={"summary": "auto"},
            max_output_tokens=32000,
            store=False,
        )
    summary = "\n\n".join(
        part.text
        for item in result.output
        if item.type == "reasoning"
        for part in item.summary
        if part.type == "summary_text"
    )
    (run_dir / "reasoning_summary.txt").write_text(summary, encoding="utf-8")
    if summary:
        print("Model reasoning summary:\n", summary)
    (run_dir / "generated.py").write_text(result.output_text, encoding="utf-8")
    (run_dir / "generation.json").write_text(
        json.dumps(
            {
                "model": settings.model,
                "collection": collection,
                "attempts": 1,
                "response_status": result.status,
                "boundary_image": Path(boundary_image).name if boundary_image else None,
                "layout_image": layouts[0].name if layouts else None,
                "layout_images": [path.name for path in layouts],
                "usage": result.usage.model_dump() if result.usage else None,
            },
            indent=2,
        )
    )
    print("Saved generated.py; response status:", result.status)
    if result.status != "completed":
        raise GeneratedCodeError(
            "Generation did not complete; return a complete executable script, reducing unnecessary output if needed"
        )
    validate_source(result.output_text)
    print("Python syntax valid")

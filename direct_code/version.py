"""Record implementation and effective policy for every new run."""
import hashlib
import json
from pathlib import Path

IMPLEMENTATION_VERSION = "v003_room_vertices_10"


def write_run_version(folder, rules, instructions):
    package = Path(__file__).resolve().parent
    data = {
        "implementation_version": IMPLEMENTATION_VERSION,
        "boundary_match_mode": rules.get("boundary_match_mode", "strict"),
        "boundary_minimum_iou": rules.get("boundary_minimum_iou", 0.90),
        "boundary_match_required": rules.get("boundary_match_required", False),
        "maximum_room_vertices": rules.get("maximum_room_vertices"),
        "builder_prompt_sha256": hashlib.sha256(instructions.encode("utf-8")).hexdigest(),
        "source_sha256": {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                          for p in sorted(package.glob("*.py"))},
        "note": "Version identifies runtime code. Saved legacy rules without an explicit mode retain strict boundary validation.",
    }
    (folder / "version.json").write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")

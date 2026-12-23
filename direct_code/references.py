"""Ordered layout-image references and reproducible run attachments."""

import json
import shutil
from pathlib import Path

def image_paths(value):
    if value is None:
        return []
    if isinstance(value, (str, Path)):
        return [Path(value)]
    return [Path(p) for p in value]


def save_layout_references(paths, directory):
    directory = Path(directory)
    saved, records = [], []
    for number, source in enumerate(image_paths(paths), 1):
        # Keep the old single-reference filename for backward compatibility.
        stem = "layout_input" if number == 1 else f"layout_input_{number:03d}"
        target = directory / (stem + source.suffix.lower())
        if source.resolve() != target.resolve():
            shutil.copy2(source, target)
        saved.append(target)
        records.append(
            {
                "reference": number,
                "label": f"Reference {number}",
                "file": target.name,
                "source": str(source.resolve()),
            }
        )
    if records:
        (directory / "layout_references.json").write_text(
            json.dumps(records, indent=2), encoding="utf-8"
        )
    return saved


def saved_layout_references(directory):
    directory = Path(directory)
    manifest = directory / "layout_references.json"
    if manifest.is_file():
        records = json.loads(manifest.read_text(encoding="utf-8"))
        return [directory / record["file"] for record in records]
    # Older runs saved one layout image without a manifest.
    return sorted(directory.glob("layout_input.*"))[:1]

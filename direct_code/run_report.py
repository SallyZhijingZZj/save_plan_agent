"""User-facing run exports; never used as reviewer or builder input."""

import json
import shutil

import numpy as np

from .image_review import read_masks


def layout_metrics(manifest):
    elements, masks = read_masks(manifest)
    rooms = {}
    for element in elements:
        if element["element_type"] != "room":
            continue
        key = element["element_id"]
        mask = masks.get(key)
        if mask is None or not mask.any():
            rooms[key] = {"status": "unavailable"}
            continue
        ys, xs = np.nonzero(mask)
        width, height = int(xs.max() - xs.min() + 1), int(ys.max() - ys.min() + 1)
        rooms[key] = {
            "unit_id": element.get("parent_id"),
            "width_pixels": width,
            "height_pixels": height,
            "height_over_width": height / width,
            "width_over_height": width / height,
        }

    def union(kind):
        selected = [
            masks[e["element_id"]]
            for e in elements
            if e["element_type"] == kind and e["element_id"] in masks
        ]
        return np.logical_or.reduce(selected) if selected else None

    building, circulation = union("building"), union("circulation")
    missing = [
        e["element_id"]
        for e in elements
        if e["element_type"] in ("building", "circulation")
        and (e["element_id"] not in masks or not masks[e["element_id"]].any())
    ]
    area = int(building.sum()) if building is not None else 0
    circulation_result = {"status": "unavailable", "missing_masks": missing}
    if area and circulation is not None and not missing:
        inside = int((circulation & building).sum())
        circulation_result = {
            "status": "measured",
            "building_area_pixels": area,
            "circulation_inside_building_pixels": inside,
            "circulation_outside_building_pixels": int((circulation & ~building).sum()),
            "percentage": 100 * inside / area,
        }
    return {
        "used_for_review": False,
        "method": "Aligned top-down screenshot masks; approximate pixel measurements.",
        "bounding_box_definition": "Outer axis-aligned box enclosing the entire room; width along X, height along Y. Not an inscribed usable rectangle.",
        "circulation_definition": "Union of elements tagged circulation inside the building footprint divided by union of building footprints. Includes shared and apartment circulation; depends on correct tags.",
        "rooms": rooms,
        "circulation": circulation_result,
    }


def save_run_report(folder):
    rounds = []
    previous_issues = None
    attempts = sorted(folder.glob("attempt_*"))
    for attempt in attempts:
        checks_path = attempt / "checks.json"
        if not checks_path.exists():
            continue
        checks = json.loads(checks_path.read_text(encoding="utf-8"))
        review_path = attempt / "review.json"
        review = (
            json.loads(review_path.read_text(encoding="utf-8")) if review_path.exists() else None
        )
        issues = review.get("issues", []) if review is not None else None
        rounds.append(
            {
                "attempt": checks["attempt"],
                "status": checks["status"],
                "checks": checks["checks"],
                "error": checks["error"],
                "issues": issues,
                "compared_with_review_attempt": previous_issues[0]
                if previous_issues and issues is not None
                else None,
                "fixed_issues": sorted(set(previous_issues[1]) - set(issues))
                if previous_issues and issues is not None
                else [],
                "new_issues": sorted(set(issues) - set(previous_issues[1]))
                if previous_issues and issues is not None
                else [],
                "screenshot": str((attempt / "viewport.png").relative_to(folder))
                if (attempt / "viewport.png").exists()
                else None,
            }
        )
        if issues is not None:
            previous_issues = (checks["attempt"], issues)
    screenshots = [a for a in attempts if (a / "viewport.png").exists()]
    report = {
        "rounds": rounds,
        "attempts_used": len(rounds),
        "issue_comparison": "Exact issue-text differences between consecutive completed reviews; changed measurements can appear as a removed and a new issue.",
        "screenshots": {},
    }
    if screenshots:
        initial = (
            folder / "baseline" if (folder / "baseline/viewport.png").exists() else screenshots[0]
        )
        for name, attempt in (("initial", initial), ("final", screenshots[-1])):
            shutil.copy2(attempt / "viewport.png", folder / f"{name}.png")
            report["screenshots"][name] = {"file": f"{name}.png", "source_attempt": attempt.name}
        report["screenshot_note"] = (
            "Initial/final mean first/last available screenshots, not necessarily first/last attempted code. See source_attempt."
        )
        manifest = screenshots[-1] / "review_capture" / "manifest.json"
        try:
            metrics = (
                layout_metrics(manifest)
                if manifest.exists()
                else {
                    "status": "unavailable",
                    "reason": "Last screenshot has no completed capture manifest.",
                }
            )
        except Exception as error:
            metrics = {"status": "unavailable", "reason": str(error)}
        metrics["source_attempt"] = screenshots[-1].name
        report["final_metrics"] = metrics
    else:
        report["final_metrics"] = {"status": "unavailable", "reason": "No screenshot was captured."}
    (folder / "summary.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    lines = [
        "# Run results",
        "",
        f"Attempts used: {len(rounds)}",
        "",
        "| Attempt | Status | Screenshot |",
        "|---|---|---|",
    ]
    for row in rounds:
        screenshot = f"[View]({row['screenshot']})" if row["screenshot"] else "Unavailable"
        lines.append(f"| {row['attempt']} | {row['status']} | {screenshot} |")
    for name, info in report["screenshots"].items():
        lines.extend(
            ["", f"## {name.title()} ({info['source_attempt']})", "", f"![{name}]({info['file']})"]
        )
    lines.extend(
        [
            "",
            "## Final measurements (informational only)",
            "",
            "```json",
            json.dumps(report["final_metrics"], indent=2),
            "```",
            "",
            "## Per-round issues",
            "",
            report["issue_comparison"],
        ]
    )
    for row in rounds:
        lines.extend(
            [
                "",
                f"### Attempt {row['attempt']}",
                "",
                f"[All six checks](attempt_{row['attempt']:02d}/checks.md)",
                "",
                "```json",
                json.dumps(
                    {
                        k: row[k]
                        for k in (
                            "error",
                            "issues",
                            "compared_with_review_attempt",
                            "fixed_issues",
                            "new_issues",
                        )
                    },
                    indent=2,
                ),
                "```",
            ]
        )
    (folder / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return report

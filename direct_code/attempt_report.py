"""Persist per-attempt check outcomes without rerunning Blender or the reviewer."""

import json
from datetime import datetime, timezone

DESCRIPTIONS = {
    "wall_geometry": "Allocation coverage, variable wall insets, actual floor geometry and opening contacts in metres.",
    "window_alignment": "Window markers follow the actual generated floor exterior in position and direction.",
    "boundary_match": "Actual floor union and building outline match the fixed required boundary without registration.",
    "code_validity": "Nonempty source, Python syntax, generation completion, and Blender execution.",
    "overlap": "Intersecting room/circulation interiors in isolated image masks.",
    "door_connections": "Each door connects two spaces, or one space and outside.",
    "reachability": "Every room component and apartment is accessible from the configured source.",
    "door_distance": "Shortest route door count, including the exterior entrance.",
    "capture_identity": "Missing masks and rooms without known apartment membership.",
}


def save_attempt_report(folder, attempt, phase, error=None, repairable=False):
    def read(name):
        path = folder / name
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None

    checks = {
        key: {"description": description, "status": "not_evaluated", "evidence": {}}
        for key, description in DESCRIPTIONS.items()
    }
    code = checks["code_validity"]
    source_path = folder / "generated.py"
    evidence = code["evidence"]
    if source_path.exists():
        source = source_path.read_text(encoding="utf-8")
        evidence["nonempty"] = bool(source.strip())
        try:
            compile(source, "generated.py", "exec")
            evidence["syntax"] = "passed" if source.strip() else "not_evaluated"
        except SyntaxError as syntax_error:
            evidence["syntax"] = "failed"
            evidence["syntax_error"] = str(syntax_error)
    generation = read("generation.json")
    if generation:
        evidence["generation_status"] = generation.get("response_status")
    execution_path = folder / "execution.txt"
    execution = execution_path.read_text(encoding="utf-8") if execution_path.exists() else ""
    review = read("review.json")
    if "DIRECT_CODE_ERROR=" in execution:
        evidence["execution"] = "failed"
    elif "DIRECT_CODE_SUCCESS" in execution or review is not None:
        evidence["execution"] = "passed"
    elif (folder / "execution_started.txt").exists():
        evidence["execution"] = "unknown"
    else:
        evidence["execution"] = "not_evaluated"
    if (
        repairable
        or evidence.get("nonempty") is False
        or evidence.get("syntax") == "failed"
        or evidence.get("generation_status") not in (None, "completed")
        or evidence["execution"] == "failed"
    ):
        code["status"] = "failed"
    elif evidence["execution"] == "passed":
        code["status"] = "passed"
    elif evidence["execution"] == "unknown":
        code["status"] = "unknown"
    if error:
        evidence["attempt_error"] = str(error)

    def record(key, failed, details):
        checks[key].update(status="failed" if failed else "passed", evidence=details)

    if review is not None:
        walls = review.get("wall_geometry", {})
        if walls.get("status") in ("passed", "failed"):
            record("wall_geometry", walls["status"] == "failed", walls)
        windows = review.get("window_alignment", {})
        if windows.get("status") in ("passed", "failed"):
            record("window_alignment", windows["status"] == "failed", windows)
        boundary = review.get("boundary_match", {})
        if boundary.get("status") in ("passed", "failed"):
            record("boundary_match", boundary["status"] == "failed", boundary)
        overlaps = review.get("overlaps", [])
        record("overlap", bool(overlaps), {"pairs": overlaps, "pair_count": len(overlaps)})
        connections = [c for c in review.get("connections", []) if c.get("door") is not None]
        invalid = [c for c in connections if not c.get("valid")]
        missing = [
            i
            for i in review.get("issues", [])
            if i.startswith(
                (
                    "Missing or empty screenshot mask:",
                    "No unit identities",
                    "No room/circulation",
                    "Building mask is required",
                    "Room has no known unit membership:",
                )
            )
        ]
        record("capture_identity", bool(missing), {"issues": missing})
        record(
            "door_connections",
            bool(invalid),
            {"connections": connections, "invalid_count": len(invalid)},
        )
        spaces, units = review.get("spaces", {}), review.get("units", {})
        unreachable = [k for k, v in {**spaces, **units}.items() if not v["reachable"]]
        record(
            "reachability",
            bool(unreachable),
            {"spaces": spaces, "units": units, "unreachable": unreachable},
        )
        distance = review.get("walking_distance", {})
        record(
            "door_distance",
            bool(distance.get("violations")),
            {
                **distance,
                "space_distances": {k: v.get("door_distance") for k, v in spaces.items()},
                "unit_distances": {k: v.get("door_distance") for k, v in units.items()},
            },
        )
        if distance.get("status") != "evaluated":
            checks["door_distance"]["status"] = "not_evaluated"
        elif unreachable and not distance.get("violations"):
            checks["door_distance"]["status"] = "incomplete"
        # Missing capture evidence cannot establish a clean geometry verdict.
        if missing:
            for key in ("overlap", "door_connections", "reachability", "door_distance"):
                if checks[key]["status"] == "passed":
                    checks[key]["status"] = "incomplete"

    report = {
        "attempt": attempt,
        "phase": phase,
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "status": (
            "error"
            if error
            else "passed"
            if review and review.get("passed")
            else "needs_review"
            if review is not None
            else "in_progress"
        ),
        "error": str(error) if error else None,
        "checks": checks,
        "rules": read("reviewer_rules.json"),
        "artifacts": {
            name: name
            for name in (
                "generated.py",
                "generation.json",
                "execution.txt",
                "error.json",
                "review.json",
                "viewport.png",
                "review_capture/manifest.json",
                "floorplan.blend",
            )
            if (folder / name).exists()
        },
    }
    (folder / "checks.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    lines = [
        f"# Attempt {attempt}: {report['status']}",
        "",
        "| Check | Status | What it evaluates |",
        "|---|---|---|",
    ]
    for key, check in checks.items():
        lines.append(f"| {key} | {check['status']} | {check['description']} |")
    for key, check in checks.items():
        lines.extend(
            ["", f"## {key}", "", "```json", json.dumps(check["evidence"], indent=2), "```"]
        )
    (folder / "checks.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return report

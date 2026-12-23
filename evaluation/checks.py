import json
import math

from floorplan_agent.blender.scripts import geometry_cells, rectangles
from floorplan_agent.domain.geometry import cells_overlap, footprint_cells, same_coverage


def measured_cells(faces, expected_z, tolerance):
    """Read the actual world-space rectangular mesh faces, not their declared bounds."""
    cells = []
    if not isinstance(faces, list) or not faces:
        raise ValueError("Missing mesh faces")
    for face in faces:
        if (
            not isinstance(face, list)
            or len(face) != 4
            or any(
                not isinstance(p, list)
                or len(p) != 3
                or any(not isinstance(v, (int, float)) or not math.isfinite(v) for v in p)
                for p in face
            )
        ):
            raise ValueError("Expected finite rectangular quad faces")
        if any(abs(p[2] - expected_z) > tolerance for p in face):
            raise ValueError("Face height mismatch")
        xs, ys = [p[0] for p in face], [p[1] for p in face]
        left, right, bottom, top = min(xs), max(xs), min(ys), max(ys)
        if right <= left or top <= bottom:
            raise ValueError("Degenerate face")
        # Require all four corners, with perimeter ordering (no bow-ties).
        corners = [(left, bottom), (right, bottom), (right, top), (left, top)]
        if any(
            not any(abs(p[0] - x) <= 1e-7 and abs(p[1] - y) <= 1e-7 for p in face)
            for x, y in corners
        ):
            raise ValueError("Nonrectangular face")
        area = (
            abs(
                sum(
                    face[i][0] * face[(i + 1) % 4][1] - face[(i + 1) % 4][0] * face[i][1]
                    for i in range(4)
                )
            )
            / 2
        )
        if not math.isclose(area, (right - left) * (top - bottom), rel_tol=1e-6, abs_tol=1e-12):
            raise ValueError("Invalid face perimeter")
        cell = [left, bottom, right - left, top - bottom]
        if cells_overlap(cells, [cell], tolerance):
            raise ValueError("Overlapping mesh faces")
        cells.append(cell)
    return cells


def parse_observation(text, marker="LAYOUT_OBSERVATION="):
    # execute_blender_code prefixes captured stdout with a status sentence.
    if marker not in text:
        raise ValueError("Missing geometry observation marker")
    value, _ = json.JSONDecoder().raw_decode(text.split(marker, 1)[1].lstrip())
    if not isinstance(value, dict):
        raise ValueError("Observation must be an object")
    return value


def check_geometry(layout, actual, tolerance):
    issues = []
    expected = rectangles(layout)
    expected_cells = geometry_cells(layout)
    face_map = actual.get("__faces__", {})
    if not isinstance(face_map, dict):
        issues.append("Invalid mesh face observations")
        face_map = {}
    required_shapes = {
        prefix + e.id
        for prefix, elements in (("room_", layout.rooms), ("overlay_", layout.overlays))
        for e in elements
        if e.exclusions
    }
    for key, bounds in expected.items():
        measured = actual.get(key)
        if measured is None:
            issues.append(f"Missing geometry: {key}")
        elif len(measured) != len(bounds) or any(not isinstance(v, (int, float)) for v in measured):
            issues.append(f"Invalid measurements: {key}")
        elif key.startswith("overlay_") and measured[4] <= 0:
            issues.append(f"Overlay must be above room surfaces: {key}")
        elif any(not abs(a - b) <= tolerance for a, b in zip(measured, bounds)):
            issues.append(f"Bounds mismatch {key}: expected {bounds}, actual {measured}")
        if key in face_map:
            z = (
                bounds[4]
                if key.startswith("overlay_")
                else (0.01 if key.startswith("wall_") else 0)
            )
            try:
                cells = measured_cells(face_map[key], z, tolerance)
                if not same_coverage(expected_cells[key], cells, tolerance):
                    issues.append(f"Footprint mismatch (filled area or cutouts): {key}")
            except ValueError as error:
                issues.append(f"Invalid footprint {key}: {error}")
        elif key in required_shapes or "__faces__" in actual:
            issues.append(f"Missing mesh face observations: {key}")
    for key in actual.keys() - expected.keys() - {"__faces__"}:
        issues.append(f"Unexpected geometry: {key}")
    for key in face_map.keys() - expected.keys():
        issues.append(f"Unexpected mesh face observations: {key}")
    for index, a in enumerate(layout.rooms):
        for b in layout.rooms[index + 1 :]:
            if cells_overlap(footprint_cells(a), footprint_cells(b), tolerance):
                issues.append(f"Room interiors overlap: {a.id}, {b.id}")
    return issues

"""Connectivity and overlap review from aligned isolated-object screenshots.

Object metadata supplies identity and unit membership only. Connections are
inferred from pixels, never from connects_from/connects_to or mesh coordinates.
"""

import argparse
import json
from collections import defaultdict, deque
from pathlib import Path

import numpy as np
from PIL import Image
from scipy import ndimage

from .boundary_review import REFERENCE_ID, boundary_policy
from .window_review import review_windows
from .vertex_review import review_vertices


def boundary_metrics(elements, masks, rules):
    """Compare fixed-camera masks without alignment, rotation or rescaling."""
    if not rules.get("boundary_match_required", False):
        return {"status": "not_evaluated"}, []
    mode, minimum_iou = boundary_policy(rules)
    expected = masks.get(REFERENCE_ID)
    if expected is None or not expected.any():
        return {"status": "failed"}, ["Required boundary: missing controller reference mask"]
    tolerance = rules.get("boundary_tolerance_pixels", 1)
    if not isinstance(tolerance, int) or tolerance < 0:
        raise ValueError("boundary_tolerance_pixels must be a nonnegative integer")
    def expand(mask):
        return ndimage.binary_dilation(mask, iterations=tolerance) if tolerance else mask
    results, issues = {}, []
    for label, types in (("floor_union", {"room", "circulation"}), ("building_outline", {"building"})):
        selected = [masks[e["element_id"]] for e in elements
                    if e["element_type"] in types and e["element_id"] in masks]
        actual = np.logical_or.reduce(selected) if selected else np.zeros_like(expected)
        missing = int(np.count_nonzero(expected & ~expand(actual)))
        if rules.get("wall_mode") and label == "floor_union":
            # Insets intentionally leave walls; world-coordinate allocation and
            # actual-mesh checks account for these gaps separately.
            missing = 0
        outside = int(np.count_nonzero(actual & ~expand(expected)))
        union = int(np.count_nonzero(actual | expected))
        iou = float(np.count_nonzero(actual & expected) / union) if union else 0.0
        results[label] = {"iou": iou, "missing_pixels_beyond_tolerance": missing,
                          "outside_pixels_beyond_tolerance": outside}
        # Exterior wall bands are not floor area: in wall mode the proposed
        # building footprint is the reference-IoU target. Actual floors and
        # walls must still cover that proposed footprint in metric checks.
        evaluated = not (mode == "iou" and rules.get("wall_mode") and label == "floor_union")
        if mode == "iou":
            results[label]["used_for_acceptance"] = evaluated
            if evaluated and iou < minimum_iou:
                issues.append(f"Required boundary mismatch ({label}): IoU={iou:.6f}; "
                              f"target >= {minimum_iou:.2f} without alignment, rotation or rescaling.")
        elif missing or outside:
            issues.append(f"Required boundary mismatch ({label}): IoU={iou:.6f}, "
                          f"missing={missing} pixels, outside={outside} pixels; target: "
                          f"zero missing/outside pixels beyond {tolerance}-pixel raster tolerance. "
                          "Preserve the authoritative coordinates and fill the complete boundary.")
    return {"status": "failed" if issues else "passed", "tolerance_pixels": tolerance,
            "mode": mode, "minimum_iou": minimum_iou if mode == "iou" else None,
            "comparison": "fixed world orientation; no registration",
            "wall_allowances_checked_separately": bool(rules.get("wall_mode")), **results}, issues


def read_masks(manifest_path):
    manifest_path = Path(manifest_path)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    elements = manifest["elements"]
    ids = [e["element_id"] for e in elements]
    if len(set(ids)) != len(ids):
        raise ValueError("Duplicate element IDs in capture manifest")
    masks = {}
    shape = None
    for e in elements:
        if "mask_image" not in e:
            continue
        filename = Path(e["mask_image"])
        if filename.is_absolute() or ".." in filename.parts:
            raise ValueError("Mask filenames must be relative to the capture directory")
        rgb = np.asarray(Image.open(manifest_path.parent / filename).convert("RGB"))
        if shape is None:
            shape = rgb.shape[:2]
        if rgb.shape[:2] != shape:
            raise ValueError("All captures must have the same image dimensions and camera")
        masks[e["element_id"]] = rgb.min(axis=2) >= 180
    if not masks:
        raise ValueError("No captured masks available")
    return elements, masks


def shortest_distances(graph, source):
    """0-1 shortest paths: doors cost one, open circulation costs zero."""
    distance = {source: 0}
    queue = deque([source])
    while queue:
        node = queue.popleft()
        for target, cost in graph[node].items():
            candidate = distance[node] + cost
            if candidate < distance.get(target, float("inf")):
                distance[target] = candidate
                if cost == 0:
                    queue.appendleft(target)
                else:
                    queue.append(target)
    return distance


def review_masks(elements, masks, rules):
    by_id = {e["element_id"]: e for e in elements}
    units = [e["element_id"] for e in elements if e["element_type"] == "unit"]
    spaces = [e["element_id"] for e in elements if e["element_type"] in ("room", "circulation")]
    doors = [e["element_id"] for e in elements if e["element_type"] == "door"]
    buildings = [e["element_id"] for e in elements if e["element_type"] == "building"]
    issues = []
    tolerance = rules.get("contact_tolerance_pixels", 2)
    minimum = rules.get("minimum_contact_pixels", 4)
    if not isinstance(tolerance, int) or tolerance < 1 or minimum < 1:
        raise ValueError("Invalid pixel contact settings")
    if not units:
        issues.append("No unit identities were captured")
    if not spaces:
        issues.append("No room/circulation footprints were captured")
    for key in spaces + doors + buildings:
        if key not in masks or not masks[key].any():
            issues.append(f"Missing or empty screenshot mask: {key}")
    available = [key for key in spaces if key in masks and masks[key].any()]
    # Isolated images expose fully occluded overlaps. Ignore a one-pixel rim
    # to avoid reporting ordinary rasterized shared boundaries as intersections.
    interiors = {key: ndimage.binary_erosion(masks[key]) for key in available}
    overlaps = []
    for i, a in enumerate(available):
        for b in available[i + 1 :]:
            pixels = int(np.count_nonzero(interiors[a] & interiors[b]))
            if pixels > rules.get("overlap_tolerance_pixels", 0):
                overlaps.append({"first": a, "second": b, "interior_overlap_pixels": pixels})
                issues.append(f"Room/shared-space interiors overlap: {a}, {b} ({pixels} pixels)")
    # A disconnected part of a room must be reached independently. It cannot
    # borrow reachability from another disconnected part with the same ID.
    parts = {}
    owner = {}
    member_nodes = defaultdict(list)
    for key in available:
        labels, count = ndimage.label(masks[key])
        for number in range(1, count + 1):
            node = f"{key}#{number}"
            parts[node] = labels == number
            owner[node] = key
            member_nodes[key].append(node)
    rims = {key: mask & ~ndimage.binary_erosion(mask) for key, mask in parts.items()}
    graph = defaultdict(dict)
    graph["outside"]
    for node in parts:
        graph[node]
    building_masks = [masks[k] for k in buildings if k in masks and masks[k].any()]
    if building_masks:
        building = ndimage.binary_fill_holes(np.logical_or.reduce(building_masks))
        exterior_boundary = building & ~ndimage.binary_erosion(building)
    else:
        exterior_boundary = None
        issues.append("Building mask is required to identify exterior entrance doors")
    connections = []
    for door in doors:
        if door not in masks or not masks[door].any():
            continue
        nearby = ndimage.binary_dilation(masks[door], iterations=tolerance)
        candidates = [
            node for node, rim in rims.items() if np.count_nonzero(nearby & rim) >= minimum
        ]
        touches_outside = (
            exterior_boundary is not None
            and np.count_nonzero(nearby & exterior_boundary) >= minimum
        )
        if len(candidates) == 1 and touches_outside:
            candidates.append("outside")
        if len(candidates) != 2:
            issues.append(
                f"Door {door} has ambiguous or missing image-derived endpoints: {candidates}"
            )
            connections.append({"door": door, "candidates": candidates, "valid": False})
            continue
        a, b = candidates
        graph[a][b] = min(graph[a].get(b, 1), 1)
        graph[b][a] = min(graph[b].get(a, 1), 1)
        connections.append(
            {
                "door": door,
                "from": owner.get(a, a),
                "to": owner.get(b, b),
                "from_component": a,
                "to_component": b,
                "valid": True,
            }
        )
    # Shared entrance and corridor pieces can connect openly without a marker.
    circulation_nodes = [n for n in parts if by_id[owner[n]]["element_type"] == "circulation"]
    if rules.get("wall_geometry_mode") == "direct" and rules.get("interior_walls",True):
        # Positive gaps are walls, not open passages. Pixel dilation must not
        # create a free route between separated circulation geometries.
        circulation_nodes = []
    for i, a in enumerate(circulation_nodes):
        nearby = ndimage.binary_dilation(parts[a], iterations=tolerance)
        for b in circulation_nodes[i + 1 :]:
            if b in graph[a]:
                # An actual door marker at this interface must still count.
                continue
            if np.count_nonzero(nearby & rims[b]) >= minimum:
                graph[a][b] = 0
                graph[b][a] = 0
                connections.append(
                    {
                        "door": None,
                        "from": owner[a],
                        "to": owner[b],
                        "from_component": a,
                        "to_component": b,
                        "valid": True,
                        "kind": "open_circulation_contact",
                    }
                )
    source = rules.get("distance_source", "outside")
    if source == "outside":
        source_node = source
    elif source in member_nodes and len(member_nodes[source]) == 1:
        source_node = member_nodes[source][0]
    else:
        raise ValueError("distance_source must be outside or a single connected captured space ID")
    distances = shortest_distances(graph, source_node)
    rooms = {}
    for key in spaces:
        nodes = member_nodes[key]
        reached = bool(nodes) and all(n in distances for n in nodes)
        rooms[key] = {
            "type": by_id[key]["element_type"],
            "unit_id": by_id[key].get("parent_id"),
            "reachable": reached,
            "component_count": len(nodes),
            "door_distance": max(distances[n] for n in nodes) if reached else None,
        }
        if not reached:
            issues.append(f"Space is not fully reachable from {source}: {key}")
    unit_results = {}
    for unit in units:
        members = [key for key in spaces if by_id[key].get("parent_id") == unit]
        reachable = [key for key in members if rooms[key]["reachable"]]
        unit_results[unit] = {
            "reachable": bool(reachable),
            "members": members,
            "door_distance": min(rooms[key]["door_distance"] for key in reachable)
            if reachable
            else None,
        }
        if not reachable:
            issues.append(f"Unit is not reachable from {source}: {unit}")
    for key, e in by_id.items():
        if e["element_type"] == "room" and e.get("parent_id") not in units:
            issues.append(f"Room has no known unit membership: {key}")
    # Reviewer-only threshold. This is a door count, never a metric distance.
    mode = rules.get("walking_distance_units")
    limit = rules.get("maximum_walking_distance", 7)
    violations = []
    if mode == "doors":
        if not isinstance(limit, (int, float)) or limit < 0:
            raise ValueError("Walking-distance limit must be nonnegative")
        for kind, entries in (("space", rooms), ("unit", unit_results)):
            for key, entry in entries.items():
                value = entry["door_distance"]
                if value is not None and value > limit:
                    violations.append({"id": key, "kind": kind, "distance": value})
                    issues.append(f"{key}: {value} doors exceeds limit {limit}")
        distance_status = "evaluated"
    elif mode is None:
        distance_status = "needs_configuration"
        issues.append(f"Walking-distance units are unspecified; confirm what the limit of {limit} means")
    else:
        raise ValueError("Supported walking-distance units: doors")
    return {
        "passed": not issues,
        "issues": issues,
        "reviewer": "python_screenshot_review",
        "geometry_source": "aligned_isolated_screenshots",
        "connections": connections,
        "spaces": rooms,
        "units": unit_results,
        "overlaps": overlaps,
        "walking_distance": {
            "status": distance_status,
            "units": mode,
            "limit": limit,
            "source": source,
            "violations": violations,
        },
        "rules": rules,
        "limitations": [
            "Pixel tolerances can miss subpixel gaps/overlaps and merge very narrow contacts.",
            "Connections are inferred from door-mask contact; door metadata is not used.",
            "Distance counts door crossings; open circulation costs zero. The exterior entrance door counts as one.",
            "A composite screenshot alone cannot prove absence of hidden overlaps; isolated captures are required.",
        ],
    }


def review_capture(manifest_path, rules_path, output):
    elements, masks = read_masks(manifest_path)
    rules = json.loads(Path(rules_path).read_text(encoding="utf-8"))
    result = review_masks(elements, masks, rules)
    if rules.get('maximum_room_vertices') is not None:
        geometry_path = Path(manifest_path).parent.parent / 'generated_geometry.json'
        snapshot = json.loads(geometry_path.read_text(encoding='utf-8')) if geometry_path.is_file() else None
        result['room_vertices'], vertex_issues = review_vertices(snapshot, rules)
        result['issues'].extend(vertex_issues)
        result['passed'] = result['passed'] and not vertex_issues
    result["boundary_match"], boundary_issues = boundary_metrics(elements, masks, rules)
    result["issues"].extend(boundary_issues)
    result["passed"] = result["passed"] and not boundary_issues
    if rules.get("wall_mode"):
        wall_path = Path(manifest_path).parent.parent / "wall_review.json"
        wall = json.loads(wall_path.read_text(encoding="utf-8")) if wall_path.is_file() else {
            "passed":False,"status":"failed","issues":["Missing wall geometry review"]}
        result["wall_geometry"] = wall
        result["reviewer"] = "python_screenshot_and_world_geometry_review"
        result["geometry_source"] = "aligned_isolated_screenshots_and_actual_world_mesh_triangles"
        result["issues"].extend(wall["issues"])
        result["passed"] = result["passed"] and wall["passed"]
        windows = {k:v for k,v in wall.get("openings",{}).items() if v["type"] == "window"}
        result["window_alignment"] = {"status": "not_evaluated" if not windows else
                                      "passed" if all(v["status"] == "passed" for v in windows.values()) else "failed",
                                      "windows":windows,"method":"Actual world-coordinate opening geometry across exterior wall band"}
        window_issues = []
        result["limitations"].append("Wall mode: room coverage excludes intentional wall bands. World-coordinate wall/opening checks are combined with independent screenshot connectivity. See wall_geometry.method for the active geometry contract.")
    else:
        result["window_alignment"], window_issues = review_windows(elements, masks, rules)
    result["issues"].extend(window_issues)
    result["passed"] = result["passed"] and not window_issues
    if rules.get("boundary_match_required"):
        mode, minimum_iou = boundary_policy(rules)
        result["limitations"].append(
            f"Boundary IoU must be >= {minimum_iou:.2f} at fixed screenshot coordinates; wall mode scores the building footprint, with floor/wall consistency checked separately."
            if mode == "iou" else
            "Boundary equality is checked at screenshot resolution with the recorded pixel tolerance, not mathematical exactness.")
    result["capture_manifest"] = str(manifest_path)
    Path(output).write_text(json.dumps(result, indent=2), encoding="utf-8")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--rules", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report = review_capture(args.manifest, args.rules, args.output)
    print(json.dumps(report, indent=2))
    raise SystemExit(0 if report["passed"] else 2)


if __name__ == "__main__":
    main()

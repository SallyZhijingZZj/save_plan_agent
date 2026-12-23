"""Window position and direction checks from aligned isolated screenshots."""

import math

import numpy as np
from scipy import ndimage


def review_windows(elements, masks, rules):
    windows = [e["element_id"] for e in elements if e["element_type"] == "window"]
    tolerance = float(rules.get("window_boundary_tolerance_pixels", 2))
    minimum_coverage = float(rules.get("window_minimum_boundary_coverage", 0.90))
    maximum_angle = float(rules.get("window_maximum_angle_degrees", 5))
    if (not math.isfinite(tolerance) or tolerance < 0 or
            not 0 < minimum_coverage <= 1 or not 0 <= maximum_angle <= 90):
        raise ValueError("Invalid window alignment settings")
    report = {"status": "passed", "windows": {}, "rules": {
        "boundary_tolerance_pixels": tolerance,
        "minimum_boundary_coverage": minimum_coverage,
        "maximum_angle_degrees": maximum_angle,
    }, "boundary_source": "Union of generated room/circulation masks; exterior-connected background only"}
    if not windows:
        report["status"] = "not_evaluated"
        return report, []
    floors = [masks[e["element_id"]] for e in elements
              if e["element_type"] in ("room", "circulation") and e["element_id"] in masks]
    if not floors or not np.logical_or.reduce(floors).any():
        report["status"] = "failed"
        return report, ["Window alignment: missing generated floor masks"]
    # Internal room edges and enclosed gaps must not count as exterior frontage.
    floor = ndimage.binary_fill_holes(np.logical_or.reduce(floors))
    rim = floor & ~ndimage.binary_erosion(floor, border_value=0)
    distance = ndimage.distance_transform_edt(~rim)
    boundary_points = np.column_stack(np.nonzero(rim)).astype(float)
    issues = []
    for key in windows:
        mask = masks.get(key)
        if mask is None or not mask.any():
            issues.append(f"Window {key}: missing or empty screenshot mask")
            report["windows"][key] = {"status": "failed", "components": []}
            continue
        labels, count = ndimage.label(mask)
        components = []
        for component in range(1, count + 1):
            points = np.column_stack(np.nonzero(labels == component)).astype(float)
            if len(points) < 4:
                components.append({"status": "failed", "component": component,
                                   "reason": "Too few pixels to measure alignment"})
                issues.append(f"Window {key} component {component}: too few pixels to measure alignment")
                continue
            center = points.mean(axis=0)
            values, vectors = np.linalg.eigh(np.cov(points.T))
            tangent = vectors[:, -1]
            normal = np.array([-tangent[1], tangent[0]])
            along = (points-center) @ tangent
            across = (points-center) @ normal
            start, end = float(along.min()), float(along.max())
            half_thickness = float(np.quantile(np.abs(across), 0.98))
            samples = center + np.linspace(start, end, max(5, math.ceil(end-start)+1))[:, None] * tangent
            # Distance of the marker centreline from the exterior; allow its half
            # thickness so a marker touching the edge from inside also counts.
            distances = ndimage.map_coordinates(distance, samples.T, order=1, mode="constant", cval=float(max(mask.shape)))
            allowed = half_thickness + tolerance
            coverage = float(np.mean(distances <= allowed))
            relative = boundary_points-center
            local_along, local_across = relative @ tangent, relative @ normal
            local = boundary_points[(local_along >= start-tolerance) &
                                    (local_along <= end+tolerance) &
                                    (np.abs(local_across) <= allowed+1)]
            angle = None
            if len(local) >= 3:
                _, directions = np.linalg.eigh(np.cov(local.T))
                dot = abs(float(np.dot(tangent, directions[:, -1])))
                angle = math.degrees(math.acos(min(1.0, dot)))
            passed = (end-start >= 4 and values[-1] > 2*values[0] and
                      coverage >= minimum_coverage and angle is not None and angle <= maximum_angle)
            metrics = {"component": component, "status": "passed" if passed else "failed",
                       "boundary_coverage": coverage, "angle_degrees": angle,
                       "mean_centerline_distance_pixels": float(distances.mean()),
                       "maximum_centerline_distance_pixels": float(distances.max()),
                       "allowed_centerline_distance_pixels": allowed}
            components.append(metrics)
            if not passed:
                angle_text = "unmeasurable" if angle is None else f"{angle:.1f} degrees"
                issues.append(f"Window {key} component {component} is not aligned with the generated floor exterior: "
                              f"boundary coverage={coverage:.1%} (target >= {minimum_coverage:.0%}), "
                              f"angle={angle_text} (target <= {maximum_angle:g} degrees), "
                              f"mean centreline distance={distances.mean():.1f}px (allowance {allowed:.1f}px). "
                              "Move the window onto an actual exterior floor edge and align its long edge with that edge; "
                              "do not use an interior room boundary or a horizontal approximation of a sloped edge.")
        report["windows"][key] = {"status": "failed" if any(c["status"] == "failed" for c in components) else "passed",
                                  "components": components}
    report["status"] = "failed" if issues else "passed"
    return report, issues

"""Relative geometry encoding. Pixel boxes use exclusive right/bottom edges."""

import colorsys

import numpy as np
from PIL import Image


def exclusion_rectangles(mask):
    """Exact, disjoint row-run decomposition of the complement of a mask."""
    active, result = {}, []
    for y in range(mask.shape[0] + 1):
        runs = []
        if y < mask.shape[0]:
            padded = np.pad((~mask[y]).astype(np.int8), (1, 1))
            changes = np.diff(padded)
            runs = list(zip(np.where(changes == 1)[0], np.where(changes == -1)[0]))
        current = set(runs)
        for run in list(active):
            if run not in current:
                start = active.pop(run)
                result.append((int(run[0]), start, int(run[1]), y))
        for run in runs:
            active.setdefault(run, y)
    return result


def encode_shape(mask, image_size):
    ys, xs = np.where(mask)
    x, y, right, bottom = int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1
    w, h = right - x, bottom - y
    exclusions = [
        dict(top_left=[a / w, b / h], size=[(c - a) / w, (d - b) / h])
        for a, b, c, d in exclusion_rectangles(mask[y:bottom, x:right])
    ]
    return {"bbox_size": [w / image_size[0], h / image_size[1]], "exclusions": exclusions}, (
        x,
        y,
        w,
        h,
    )


def recover_positions(data):
    """Recover normalized positions up to translation; reject inconsistent cycles."""
    elements = data["rooms"] + data["doors"]
    by_id = {e["id"]: e for e in elements}
    if len(by_id) != len(elements) or not elements:
        raise ValueError("Elements must be nonempty and have unique IDs")
    anchor = data["anchor_element"]
    if anchor not in by_id:
        raise ValueError("Unknown anchor")
    positions, pending = {anchor: np.zeros(2)}, [anchor]
    while pending:
        source = pending.pop()
        element = by_id[source]
        size = np.asarray(element["bbox_size"], dtype=float)
        if (
            size.shape != (2,)
            or not np.isfinite(size).all()
            or (size <= 0).any()
            or (size > 1).any()
        ):
            raise ValueError("Invalid bbox_size: " + source)
        for rel in element["relations"]:
            target = rel["target"]
            if target not in by_id:
                raise ValueError("Unknown relation target: " + target)
            offset = np.asarray(rel["target_top_left"], dtype=float)
            if offset.shape != (2,) or not np.isfinite(offset).all():
                raise ValueError("Invalid relative offset")
            point = positions[source] + offset * size
            if target in positions:
                if not np.allclose(positions[target], point, atol=1e-9, rtol=0):
                    raise ValueError("Inconsistent relative-position cycle: " + target)
            else:
                positions[target] = point
                pending.append(target)
    if len(positions) != len(elements):
        raise ValueError("Disconnected placement graph")
    shift = np.min(list(positions.values()), axis=0)
    return {key: value - shift for key, value in positions.items()}


def rasterize(data, image_size=None, placement="center"):
    """Return per-element masks; global source margins are intentionally absent."""
    width, height = image_size or data["source"]["image_size"]
    width, height = int(width), int(height)
    if width <= 0 or height <= 0:
        raise ValueError("Image size must be positive")
    scale = np.array([width, height])
    elements = data["rooms"] + data["doors"]
    positions = recover_positions(data)
    bounds = {}
    for e in elements:
        xy = np.rint(positions[e["id"]] * scale).astype(int)
        wh = np.rint(np.asarray(e["bbox_size"]) * scale).astype(int)
        if (wh <= 0).any():
            raise ValueError("Output resolution is too small")
        bounds[e["id"]] = (xy, wh)
    extent = np.max([xy + wh for xy, wh in bounds.values()], axis=0)
    if (extent > scale).any():
        raise ValueError("Layout does not fit the requested canvas")
    shift = (scale - extent) // 2 if placement == "center" else np.zeros(2, dtype=int)
    masks = {}
    for e in elements:
        xy, wh = bounds[e["id"]]
        x, y = xy + shift
        w, h = wh
        local = np.ones((h, w), dtype=bool)
        for cut in e["exclusions"]:
            p, s = np.asarray(cut["top_left"]), np.asarray(cut["size"])
            if (
                p.shape != (2,)
                or s.shape != (2,)
                or not np.isfinite([p, s]).all()
                or (p < 0).any()
                or (s <= 0).any()
                or (p + s > 1 + 1e-9).any()
            ):
                raise ValueError("Invalid exclusion rectangle")
            a, b = np.rint(p * wh).astype(int)
            c, d = np.rint((p + s) * wh).astype(int)
            local[b:d, a:c] = False
        mask = np.zeros((height, width), dtype=bool)
        mask[y : y + h, x : x + w] = local
        masks[e["id"]] = mask
    return masks


def render(data, output, image_size=None, placement="center"):
    masks = rasterize(data, image_size, placement)
    shape = next(iter(masks.values())).shape
    rgba = np.zeros((*shape, 4), dtype=np.uint8)
    for index, element in enumerate(data["rooms"]):
        rgb = colorsys.hsv_to_rgb((index * 0.61803398875) % 1, 0.45, 0.95)
        rgba[masks[element["id"]]] = [int(c * 255) for c in rgb] + [255]
    for element in data["doors"]:
        rgba[masks[element["id"]]] = [235, 100, 30, 255]
    Image.fromarray(rgba).save(output)

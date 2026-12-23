"""Exact rectangular subdivision of orthogonal footprints with cutouts."""


def footprint_cells(shape):
    xs = sorted(
        {
            0.0,
            shape.width,
            *[min(shape.width, v) for c in shape.exclusions for v in (c.x, c.x + c.width)],
        }
    )
    ys = sorted(
        {
            0.0,
            shape.depth,
            *[min(shape.depth, v) for c in shape.exclusions for v in (c.y, c.y + c.depth)],
        }
    )
    cells = []
    for left, right in zip(xs, xs[1:]):
        for bottom, top in zip(ys, ys[1:]):
            if right - left <= 1e-12 or top - bottom <= 1e-12:
                continue
            mx, my = (left + right) / 2, (bottom + top) / 2
            if not any(
                c.x <= mx <= c.x + c.width and c.y <= my <= c.y + c.depth for c in shape.exclusions
            ):
                cells.append([shape.x + left, shape.y + bottom, right - left, top - bottom])
    return cells


def cells_bounds(cells):
    left = min(c[0] for c in cells)
    bottom = min(c[1] for c in cells)
    return [
        left,
        bottom,
        max(c[0] + c[2] for c in cells) - left,
        max(c[1] + c[3] for c in cells) - bottom,
    ]


def cells_overlap(first, second, tolerance):
    return any(
        min(a[0] + a[2], b[0] + b[2]) - max(a[0], b[0]) > tolerance
        and min(a[1] + a[3], b[1] + b[3]) - max(a[1], b[1]) > tolerance
        for a in first
        for b in second
    )


def same_coverage(first, second, tolerance):
    """Compare rectangle unions independently of their subdivisions.

    Ignore coordinate strips no wider than the configured length tolerance.
    """
    all_cells = first + second
    xs = sorted({v for c in all_cells for v in (c[0], c[0] + c[2])})
    ys = sorted({v for c in all_cells for v in (c[1], c[1] + c[3])})

    def inside(x, y, cells):
        return any(a < x < a + w and b < y < b + h for a, b, w, h in cells)

    for left, right in zip(xs, xs[1:]):
        if right - left <= tolerance:
            continue
        for bottom, top in zip(ys, ys[1:]):
            if top - bottom <= tolerance:
                continue
            x, y = (left + right) / 2, (bottom + top) / 2
            if inside(x, y, first) != inside(x, y, second):
                return False
    return True

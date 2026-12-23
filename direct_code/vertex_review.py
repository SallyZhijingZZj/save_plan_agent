"""Count actual floor outline corners, independent of mesh triangulation."""
from shapely import set_precision
from shapely.errors import GEOSException
from shapely.geometry import Polygon
from shapely.ops import unary_union


def review_vertices(snapshot, rules):
    limit = rules.get('maximum_room_vertices')
    if limit is None:
        return {'status': 'not_evaluated', 'rooms': {}}, []
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 3:
        raise ValueError('maximum_room_vertices must be an integer >= 3')
    issues, rooms = [], {}
    if snapshot is None:
        return {'status': 'failed', 'limit': limit, 'rooms': {}}, ['Room vertex check: missing actual generated mesh snapshot']
    for item in snapshot['elements']:
        if item['element_type'] not in ('room', 'circulation'):
            continue
        key = item['element_id']
        try:
            triangles = [Polygon([v[:2] for v in t]) for t in item['triangles']]
            if not triangles or any(not t.is_valid or t.area <= 0 for t in triangles):
                raise ValueError('invalid or empty mesh triangles')
            # Only remove floating-point/collinear noise. Do not smooth steps.
            shape = unary_union([set_precision(t, 1e-5) for t in triangles]).simplify(2e-5, preserve_topology=True)
            parts = [shape] if shape.geom_type == 'Polygon' else list(shape.geoms)
            if not parts or any(p.geom_type != 'Polygon' or p.is_empty for p in parts):
                raise ValueError('no polygonal floor outline')
            outer = sum(len(p.exterior.coords) - 1 for p in parts)
            holes = sum(len(r.coords) - 1 for p in parts for r in p.interiors)
            count = outer + holes
            rooms[key] = {'vertices': count, 'outer_vertices': outer, 'hole_vertices': holes,
                          'components': len(parts), 'limit': limit, 'passed': count <= limit}
            if count > limit:
                issues.append(f'Room {key}: outline has {count} vertices; maximum {limit}. '
                              'Revise the final floor polygons to remove excessive steps/notches while preserving required geometry and access.')
        except (ValueError, TypeError, KeyError, ArithmeticError, GEOSException) as error:
            rooms[key] = {'passed': False, 'error': str(error)}
            issues.append(f'Room {key}: cannot evaluate outline vertices: {error}')
    if not rooms:
        issues.append('Room vertex check: no room/circulation mesh geometry')
    return {'status': 'failed' if issues else 'passed', 'limit': limit, 'rooms': rooms,
            'method': 'Union actual world mesh triangles; count outer and hole corners across all components. '
                      'Exclude closing duplicates and internal triangulation edges; precision snap 0.00001m, simplification 0.00002m.'}, issues

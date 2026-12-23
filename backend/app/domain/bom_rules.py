"""Pure domain rules for BOM validation, cycle detection, and recursive expansion."""

import uuid


def detect_bom_cycle(
    output_item_id: uuid.UUID,
    candidate_child_ids: list[uuid.UUID],
    active_edges: dict[uuid.UUID, list[uuid.UUID]],
) -> list[uuid.UUID] | None:
    """Return a cycle path if adding output -> candidate_child_ids introduces a cycle."""
    graph: dict[uuid.UUID, list[uuid.UUID]] = {
        k: list(v) for k, v in active_edges.items()
    }
    graph[output_item_id] = list(candidate_child_ids)

    for child_id in candidate_child_ids:
        if child_id == output_item_id:
            return [output_item_id, child_id]

        # DFS from child_id searching for output_item_id
        stack: list[tuple[uuid.UUID, list[uuid.UUID]]] = [
            (child_id, [output_item_id, child_id])
        ]
        visited: set[uuid.UUID] = set()
        while stack:
            current, path = stack.pop()
            if current == output_item_id:
                return path
            if current in visited:
                continue
            visited.add(current)
            for nxt in graph.get(current, []):
                if nxt == output_item_id:
                    return [*path, nxt]
                if nxt not in visited:
                    stack.append((nxt, [*path, nxt]))

    return None

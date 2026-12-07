"""HRP-1281: the business functions a division or a process step belongs to.

A fixed list, so the breakdown model picks from known keys and matching
compares keys. A division without an area takes its nearest parent's: one
"Sales" at the top covers the branch.
"""

import uuid
from collections.abc import Iterable
from typing import Literal, get_args

SubjectArea = Literal[
    "sales",
    "business_development",
    "marketing",
    "customer_support",
    "consulting",
    "software_development",
    "it_infrastructure",
    "information_security",
    "data_analytics",
    "product_management",
    "project_management",
    "design",
    "finance",
    "legal",
    "hr",
    "procurement",
    "logistics",
    "manufacturing",
    "operations",
    "engineering_rnd",
    "quality",
    "education",
    "healthcare",
    "administration",
    "management",
]

SUBJECT_AREAS: tuple[str, ...] = get_args(SubjectArea)
SUBJECT_AREA_MAX = 40


def effective_areas(
    rows: Iterable[tuple[uuid.UUID, uuid.UUID | None, str | None]],
) -> dict[uuid.UUID, str | None]:
    """Each division's own area, else its nearest ancestor's.

    ``rows`` are ``(division_id, parent_id, subject_area)``. A parent cycle
    or a parent outside the rows ends the walk without an area.
    """
    rows = list(rows)
    parent = {d: p for d, p, _ in rows}
    own = {d: a for d, _, a in rows}
    out: dict[uuid.UUID, str | None] = {}
    for d in own:
        seen: set[uuid.UUID] = set()
        node: uuid.UUID | None = d
        while node in own and node not in seen and own[node] is None:
            seen.add(node)
            node = parent[node]
        out[d] = None if node is None or node in seen else own.get(node)
    return out

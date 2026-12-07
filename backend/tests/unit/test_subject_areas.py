"""HRP-1281: the list of subject areas and a division's effective area."""

import uuid
from typing import get_args

from app.modules.company.subject_areas import (
    SUBJECT_AREA_MAX,
    SUBJECT_AREAS,
    SubjectArea,
    effective_areas,
)


def test_the_literal_lists_the_keys_in_order():
    assert get_args(SubjectArea) == SUBJECT_AREAS
    assert len(SUBJECT_AREAS) == 25
    assert all(len(k) <= SUBJECT_AREA_MAX for k in SUBJECT_AREAS)


def test_a_division_without_an_area_takes_its_nearest_parents():
    root, mid, leaf, other = (uuid.uuid4() for _ in range(4))
    rows = [
        (root, None, "sales"),
        (mid, root, None),
        (leaf, mid, None),
        (other, None, None),
    ]
    assert effective_areas(rows) == {
        root: "sales",
        mid: "sales",
        leaf: "sales",
        other: None,
    }


def test_an_own_area_outranks_the_parents():
    root, child = uuid.uuid4(), uuid.uuid4()
    assert (
        effective_areas([(root, None, "sales"), (child, root, "legal")])[child]
        == "legal"
    )


def test_a_parent_cycle_ends_without_an_area():
    a, b = uuid.uuid4(), uuid.uuid4()
    assert effective_areas([(a, b, None), (b, a, None)]) == {a: None, b: None}


def test_a_parent_outside_the_rows_is_no_area():
    a = uuid.uuid4()
    assert effective_areas([(a, uuid.uuid4(), None)]) == {a: None}

"""Unit tests for `compute_duration` (HRP-151).

Locks down the spec branches: days (<1 month), months+days (<1 year),
and years+months (≥1 year, days dropped). The reference `today` is
pinned per case so the "open-ended" path is deterministic.
"""

from datetime import date

import pytest
from app.modules.employee.duration import compute_duration


def _d(years: int, months: int, days: int) -> dict[str, int]:
    """HRP-1132: numbers, worded by the page in the reader's language."""
    return {"years": years, "months": months, "days": days}


@pytest.mark.parametrize(
    "start, end, today, expected",
    [
        # Days bucket (< 1 month)
        (date(2024, 3, 1), date(2024, 3, 6), date(2024, 3, 10), _d(0, 0, 5)),
        # Months + days bucket
        (date(2024, 1, 1), date(2024, 2, 3), date(2024, 4, 1), _d(0, 1, 2)),
        (date(2024, 1, 1), date(2024, 4, 6), date(2024, 5, 1), _d(0, 3, 5)),
        # 11 months — under a year, still months+days
        (date(2024, 1, 15), date(2024, 12, 15), date(2025, 1, 1), _d(0, 11, 0)),
        # Exactly one year — days dropped, months zero → _d(1, 0, 0)
        (date(2024, 1, 15), date(2025, 1, 15), date(2025, 1, 16), _d(1, 0, 0)),
        # 1 year 15 days → _d(1, 0, 0) (Jira example)
        (date(2024, 1, 1), date(2025, 1, 17), date(2025, 1, 18), _d(1, 0, 0)),
        # 3 years 6 months — years + months, no days
        (date(2021, 1, 1), date(2024, 7, 1), date(2024, 8, 1), _d(3, 6, 0)),
    ],
)
def test_compute_duration_buckets(start, end, today, expected):
    assert compute_duration(start, end, today=today) == expected


def test_open_ended_uses_today():
    # end_date None → measure against `today`
    assert compute_duration(date(2024, 1, 1), None, today=date(2024, 3, 15)) == _d(
        0, 2, 14
    )


def test_future_end_clamps_to_today():
    # end in the future → measure to today, not to end
    assert compute_duration(
        date(2024, 1, 1), date(2026, 1, 1), today=date(2024, 6, 1)
    ) == _d(0, 5, 0)


def test_same_day_returns_none():
    # No tenure accrued yet → don't render "0 days"
    assert compute_duration(date(2024, 1, 1), None, today=date(2024, 1, 1)) is None


def test_future_start_returns_none():
    assert compute_duration(date(2025, 1, 1), None, today=date(2024, 1, 1)) is None


def test_singular_units():
    assert compute_duration(
        date(2024, 1, 1), date(2024, 1, 2), today=date(2024, 5, 1)
    ) == _d(0, 0, 1)

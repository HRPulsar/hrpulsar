"""HRP-1025: the first inline edit of a parsed resume keeps the model's parse."""

from __future__ import annotations

import pytest
from app.modules.recruitment import service
from app.modules.recruitment.models import CandidateFile

pytestmark = pytest.mark.asyncio

PARSED = {"first_name": "Ada", "skills": ["Python"]}


async def _resume(db, tenant, *, parse_status="completed", parsed=PARSED):
    row = CandidateFile(
        tenant_id=tenant.id,
        file_type="resume",
        original_filename="cv.pdf",
        mime_type="application/pdf",
        file_size=10,
        parsed_data=parsed,
        parse_status=parse_status,
    )
    db.add(row)
    await db.commit()
    return row


async def test_the_first_edit_keeps_the_parse_and_later_ones_keep_it(db, tenant):
    row = await _resume(db, tenant)
    # Saved unchanged: nothing to keep yet.
    await service.update_resume_parsed_data(db, tenant.id, row.id, dict(PARSED))
    await db.refresh(row)
    assert row.parsed_data_original is None

    first = {"first_name": "Ada", "skills": ["Python", "SQL"]}
    await service.update_resume_parsed_data(db, tenant.id, row.id, first)
    second = {"first_name": "Adah", "skills": ["Python", "SQL"]}
    await service.update_resume_parsed_data(db, tenant.id, row.id, second)
    await db.refresh(row)
    assert row.parsed_data_original == PARSED
    assert row.parsed_data == second


async def test_no_copy_of_a_failed_parse(db, tenant):
    row = await _resume(db, tenant, parse_status="failed", parsed={"error": "x"})
    await service.update_resume_parsed_data(db, tenant.id, row.id, {"first_name": "A"})
    await db.refresh(row)
    assert row.parsed_data_original is None

"""HRP-1133: Resend mails the consent text in force now.

QA steps 6-7: a new template is made active after the first send, and
Resend still mailed the first one. Every Resend branch - a live link, an
expired one, a corrected address - must carry the active template, and the
page behind the link and the signed record must show that same text.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from app.core import email as email_mod
from app.modules.recruitment import consent_service, service
from app.modules.recruitment.models import (
    Candidate,
    ConsentRequest,
    ConsentTemplate,
    Interview,
)
from app.modules.recruitment.schemas import (
    CandidateCreate,
    CandidateVacancyCreate,
    ConsentSendRequest,
    ConsentTemplateCreate,
    ConsentTemplateUpdate,
    VacancyCreate,
)
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

FIRST = "First consent text."
NEW = "New consent text."

pytestmark = pytest.mark.asyncio


@pytest.fixture
def letters(monkeypatch) -> list[tuple[str, str]]:
    """(recipient, html) of every consent letter enqueued."""
    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(
        email_mod,
        "enqueue_email",
        lambda to, subject, body, **kwargs: sent.append((to, body)),
    )
    return sent


async def _setup(db: AsyncSession, tenant, user) -> dict:
    first = ConsentTemplate(
        tenant_id=tenant.id,
        name="Consent v1",
        body=FIRST,
        language="en",
        is_active=True,
        version=1,
    )
    db.add(first)
    candidate = await service.create_candidate(
        db,
        tenant.id,
        user.id,
        CandidateCreate(
            first_name="Ada",
            last_name="Lovelace",
            email=f"{uuid.uuid4().hex[:8]}@example.com",
        ),
    )
    vacancy = await service.create_vacancy(
        db, tenant.id, user.id, VacancyCreate(title=f"QA {uuid.uuid4().hex[:4]}")
    )
    cv = await service.attach_candidate(
        db,
        tenant.id,
        user.id,
        CandidateVacancyCreate(candidate_id=candidate["id"], vacancy_id=vacancy["id"]),
    )
    interview = Interview(tenant_id=tenant.id, candidate_vacancy_id=cv["id"])
    db.add(interview)
    await db.commit()
    sent = await consent_service.send_consent_request(
        db,
        tenant.id,
        user.id,
        uuid.UUID(str(candidate["id"])),
        ConsentSendRequest(email=candidate["email"]),
    )
    return {
        "candidate_id": uuid.UUID(str(candidate["id"])),
        "sent": sent,
        "first": first,
        "interview_id": interview.id,
    }


async def _new_active_template(db: AsyncSession, tenant) -> uuid.UUID:
    """QA step 6: Settings -> Consent templates, a new active template."""
    created = await consent_service.create_consent_template(
        db, tenant.id, ConsentTemplateCreate(name="Consent v2", body=NEW)
    )
    return created["id"]


async def _row(db: AsyncSession, request_id) -> ConsentRequest:
    return (
        await db.execute(
            select(ConsentRequest)
            .where(ConsentRequest.id == request_id)
            .execution_options(populate_existing=True)
        )
    ).scalar_one()


async def _signed_template(db: AsyncSession, setup: dict, token: str) -> uuid.UUID:
    await consent_service.sign_consent(db, token)
    interview = (
        await db.execute(
            select(Interview)
            .where(Interview.id == setup["interview_id"])
            .execution_options(populate_existing=True)
        )
    ).scalar_one()
    return interview.consent_template_id


async def test_live_link_resend_carries_the_new_template_end_to_end(
    db, tenant, user, letters
):
    """Review 26.11: the candidate may have read the first text behind the
    live link; repointing that link would record the new text for a
    signature given to the old one. The changed text goes out on a new
    token, as for a corrected address, and the old link stops signing."""
    from fastapi import HTTPException

    setup = await _setup(db, tenant, user)
    assert FIRST in letters[-1][1]
    old = await _row(db, setup["sent"]["id"])
    assert (await consent_service.get_consent_by_token(db, old.token))[
        "template_body"
    ] == FIRST
    new_id = await _new_active_template(db, tenant)

    resent = await consent_service.resend_consent_request(
        db, tenant.id, user.id, setup["candidate_id"]
    )

    assert NEW in letters[-1][1] and FIRST not in letters[-1][1]
    assert resent["id"] != setup["sent"]["id"]
    old = await _row(db, setup["sent"]["id"])
    fresh = await _row(db, resent["id"])
    assert old.status == "superseded"
    # Same lifetime as the link it replaces: a re-send, not a new issuance.
    assert fresh.expires_at == old.expires_at
    with pytest.raises(HTTPException) as exc:
        await consent_service.sign_consent(db, old.token)
    assert exc.value.status_code == 410
    page = await consent_service.get_consent_by_token(db, fresh.token)
    assert page["template_body"] == NEW
    assert await _signed_template(db, setup, fresh.token) == new_id


async def test_live_link_with_the_same_text_keeps_its_token(db, tenant, user, letters):
    setup = await _setup(db, tenant, user)

    resent = await consent_service.resend_consent_request(
        db, tenant.id, user.id, setup["candidate_id"]
    )

    assert resent["id"] == setup["sent"]["id"]
    assert FIRST in letters[-1][1]


async def test_expired_link_reissue_carries_the_new_template(db, tenant, user, letters):
    setup = await _setup(db, tenant, user)
    row = await _row(db, setup["sent"]["id"])
    row.expires_at = datetime.now(UTC) - timedelta(days=1)
    await db.commit()
    new_id = await _new_active_template(db, tenant)

    resent = await consent_service.resend_consent_request(
        db, tenant.id, user.id, setup["candidate_id"]
    )

    assert resent["id"] != setup["sent"]["id"]
    assert NEW in letters[-1][1] and FIRST not in letters[-1][1]
    fresh = await _row(db, resent["id"])
    assert fresh.template_id == new_id
    page = await consent_service.get_consent_by_token(db, fresh.token)
    assert page["template_body"] == NEW
    assert await _signed_template(db, setup, fresh.token) == new_id


async def test_corrected_address_reissue_carries_the_new_template(
    db, tenant, user, letters
):
    setup = await _setup(db, tenant, user)
    candidate = await db.get(Candidate, setup["candidate_id"])
    candidate.email = f"corrected-{uuid.uuid4().hex[:6]}@example.com"
    await db.commit()
    new_id = await _new_active_template(db, tenant)

    resent = await consent_service.resend_consent_request(
        db, tenant.id, user.id, setup["candidate_id"]
    )

    assert letters[-1][0] == candidate.email
    assert NEW in letters[-1][1] and FIRST not in letters[-1][1]
    fresh = await _row(db, resent["id"])
    assert fresh.template_id == new_id
    page = await consent_service.get_consent_by_token(db, fresh.token)
    assert page["template_body"] == NEW
    assert await _signed_template(db, setup, fresh.token) == new_id


async def test_edited_active_template_is_resent_as_edited(db, tenant, user, letters):
    """QA steps 4-5 (already right, kept that way)."""
    setup = await _setup(db, tenant, user)
    await consent_service.update_consent_template(
        db, tenant.id, setup["first"].id, ConsentTemplateUpdate(body=NEW)
    )

    await consent_service.resend_consent_request(
        db, tenant.id, user.id, setup["candidate_id"]
    )

    assert NEW in letters[-1][1]


async def test_with_no_active_template_the_link_keeps_its_own_text(
    db, tenant, user, letters
):
    setup = await _setup(db, tenant, user)
    await consent_service.update_consent_template(
        db, tenant.id, setup["first"].id, ConsentTemplateUpdate(is_active=False)
    )

    resent = await consent_service.resend_consent_request(
        db, tenant.id, user.id, setup["candidate_id"]
    )

    assert FIRST in letters[-1][1]
    assert (await _row(db, resent["id"])).template_id == setup["first"].id

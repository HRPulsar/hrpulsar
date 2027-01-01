"""HRP-1431: the first evaluator API is gone, whatever the invite's state.

It accepted the same tokens as ``/api/v1/public/assessments/{token}`` but
checked nothing except the expiry date. What the present address answers in
each of these states is pinned by ``test_hrp1415_audit_decisions.py``.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from app.modules.recruitment.manager_assessment_models import PublicAssessmentIPBlock
from app.modules.recruitment.models import AssessmentInvite, HumanAssessment
from sqlalchemy import func, select

from tests.unit.test_hrp186_manager_assessment import _invite_with_token

NOW = datetime.now(UTC)

#: What the invite's row holds in each state of the ticket's table.
STATES = {
    "pending": {},
    "consented": {"status": "opened", "consent_accepted_at": NOW},
    "submitted": {"status": "submitted", "submitted_at": NOW},
    "submitted, locked": {"status": "submitted", "allow_reediting": False},
    "revoked": {"status": "revoked", "revoked_at": NOW},
    "declined": {"status": "declined"},
    "expired": {"expires_at": NOW - timedelta(days=1)},
    "purged": {"purged_at": NOW},
    "vacancy restored": {"status": "inactive"},
    "no round": {"round_id": None},
    "legacy status": {"status": "completed"},
}


async def _answers(client, token: str) -> list[int]:
    base = f"/api/recruitment/invite/{token}"
    score = {"competence_id": str(uuid.uuid4()), "score": 3}
    return [
        (await client.get(base)).status_code,
        (await client.get(f"{base}/canvas")).status_code,
        (await client.get(f"{base}/context")).status_code,
        (await client.post(f"{base}/assessments", json=score)).status_code,
    ]


@pytest.mark.parametrize("state", STATES)
async def test_the_old_api_opens_no_invite(client, db, tenant, user, state):
    _, _, invite = await _invite_with_token(db, tenant, user)
    for field, value in STATES[state].items():
        setattr(invite, field, value)
    await db.commit()
    status = invite.status

    assert await _answers(client, invite.token) == [404] * 4

    await db.refresh(invite)
    assert invite.status == status
    written = select(func.count()).where(HumanAssessment.tenant_id == tenant.id)
    assert await db.scalar(written) == 0


async def test_an_unknown_token_does_not_count_against_the_ip(client, db):
    blocks = select(func.coalesce(func.sum(PublicAssessmentIPBlock.failures), 0))
    before = await db.scalar(blocks)
    assert await _answers(client, "no-such-token") == [404] * 4
    assert await db.scalar(blocks) == before


async def test_the_recruiter_side_neither_sends_nor_lists(
    auth_client, db, tenant, user, monkeypatch
):
    _, _, invite = await _invite_with_token(db, tenant, user)
    mailed = []
    monkeypatch.setattr(
        "app.core.email.enqueue_email", lambda *a, **kw: mailed.append(a)
    )
    path = f"/api/recruitment/candidate-vacancies/{invite.candidate_vacancy_id}/invites"

    sent = await auth_client.post(path, json={"email": "ext@example.com"})
    listed = await auth_client.get(path)

    assert (sent.status_code, listed.status_code) == (404, 404)
    assert invite.token not in listed.text
    invites = select(func.count()).where(AssessmentInvite.tenant_id == tenant.id)
    assert await db.scalar(invites) == 1
    assert mailed == []

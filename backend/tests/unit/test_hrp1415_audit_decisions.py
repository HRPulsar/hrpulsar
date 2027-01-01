"""HRP-1415: question-set edits, evaluator notes and refused links are audited.

One test per event of the decision: what writes an audit row, what only
leaves a line in the service log, and what leaves neither. Neither place
ever carries the token, its hash or the text of the notes.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from app.modules.recruitment import (
    assessment_service,
    audit_service,
    question_service,
)
from app.modules.recruitment import manager_assessment_public as public_service
from app.modules.recruitment import manager_assessment_service as service
from app.modules.recruitment.manager_assessment_models import (
    AssessmentScale,
    PublicAssessmentIPBlock,
)
from app.modules.recruitment.models import (
    AssessmentInvite,
    Candidate,
    CandidateVacancy,
    Question,
    QuestionSet,
    RecruitmentAuditLog,
    Vacancy,
)
from app.modules.recruitment.schemas import QuestionCreate2, QuestionUpdate2
from fastapi import HTTPException
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from tests.unit.test_hrp186_manager_assessment import _invite_with_token
from tests.unit.test_hrp487_question_inline_edit import _question

IP = "203.0.113.77"
NOTES = "Strong on systems design, evasive about the outage"


async def _rows(
    session: AsyncSession, tenant, prefix: str
) -> list[RecruitmentAuditLog]:
    """The tenant's audit rows of one action family, oldest first."""
    result = await session.execute(
        select(RecruitmentAuditLog)
        .where(
            RecruitmentAuditLog.tenant_id == tenant.id,
            RecruitmentAuditLog.action.startswith(prefix),
        )
        .order_by(RecruitmentAuditLog.created_at)
        .execution_options(populate_existing=True)
    )
    return list(result.scalars().all())


# ---------------------------------------------------------------------------
# Questions of a set
# ---------------------------------------------------------------------------


@pytest.fixture
async def question(db: AsyncSession, tenant, user) -> Question:
    created = await _question(db, tenant, user)
    return await db.get(Question, uuid.UUID(str(created["id"])))


class TestQuestionEdits:
    async def test_adding(self, db: AsyncSession, tenant, user, question):
        added = await question_service.add_question_to_set(
            db,
            tenant.id,
            question.question_set_id,
            QuestionCreate2(text="Why did you leave?"),
            current_user_id=user.id,
        )
        (row,) = await _rows(db, tenant, "question.")
        assert row.action == "question.create"
        assert (row.entity_type, row.entity_id) == ("question", added["id"])
        assert row.user_id == user.id

    async def test_editing_the_text(self, db: AsyncSession, tenant, user, question):
        await question_service.update_question_v2(
            db,
            tenant.id,
            question.id,
            QuestionUpdate2(text="Rewritten?"),
            current_user_id=user.id,
        )
        (row,) = await _rows(db, tenant, "question.")
        assert row.action == "question.update"
        assert (row.entity_id, row.user_id) == (question.id, user.id)

    @pytest.mark.parametrize("change", ["covered", "moved"])
    async def test_covering_and_moving_are_edits(
        self, db: AsyncSession, tenant, user, question, change
    ):
        if change == "covered":
            data = QuestionUpdate2(covered=True)
        else:
            source = await db.get(QuestionSet, question.question_set_id)
            target = QuestionSet(
                tenant_id=tenant.id,
                candidate_vacancy_id=source.candidate_vacancy_id,
                name="Final",
                set_type="final",
            )
            db.add(target)
            await db.commit()
            data = QuestionUpdate2(move_to_set_id=target.id)
        await question_service.update_question_v2(
            db, tenant.id, question.id, data, current_user_id=user.id
        )
        (row,) = await _rows(db, tenant, "question.")
        assert row.action == "question.update"
        assert (row.entity_id, row.user_id) == (question.id, user.id)

    async def test_deleting_through_the_api(
        self, db: AsyncSession, tenant, user, question, auth_client
    ):
        response = await auth_client.delete(f"/api/v1/questions/{question.id}")
        assert response.status_code == 204, response.text
        (row,) = await _rows(db, tenant, "question.")
        assert row.action == "question.delete"
        assert (row.entity_id, row.user_id) == (question.id, user.id)

    @pytest.mark.parametrize("why", ["missing", "locked"])
    @pytest.mark.parametrize("act", ["create", "update", "delete"])
    async def test_a_refused_act_is_marked_as_raised(
        self,
        db: AsyncSession,
        tenant,
        user,
        question,
        session_factory,
        monkeypatch,
        why,
        act,
    ):
        monkeypatch.setattr("app.database.async_session", session_factory)
        question_id, set_id = question.id, question.question_set_id
        if why == "missing":
            question_id = set_id = uuid.uuid4()
        else:
            await db.execute(
                update(Vacancy)
                .where(Vacancy.tenant_id == tenant.id)
                .values(status="closed")
            )
            await db.commit()
        call = {
            "create": lambda: question_service.add_question_to_set(
                db,
                tenant.id,
                set_id,
                QuestionCreate2(text="Late?"),
                current_user_id=user.id,
            ),
            "update": lambda: question_service.update_question_v2(
                db,
                tenant.id,
                question_id,
                QuestionUpdate2(text="Late?"),
                current_user_id=user.id,
            ),
            "delete": lambda: question_service.soft_delete_question(
                db, tenant.id, question_id, current_user_id=user.id
            ),
        }[act]
        with pytest.raises(HTTPException) as refused:
            await call()
        assert refused.value.status_code == (404 if why == "missing" else 409)

        async with session_factory() as other:
            (row,) = await _rows(other, tenant, "question.")
        assert row.action == f"question.{act}"
        assert row.payload_diff == {"outcome": "raised"}
        assert row.user_id == user.id
        # Nothing names the question of a refused "add": there is none.
        assert row.entity_id == (None if act == "create" else question_id)

    async def test_the_older_question_edit_names_the_question_too(
        self, db: AsyncSession, tenant, session_factory, monkeypatch
    ):
        monkeypatch.setattr("app.database.async_session", session_factory)
        missing = uuid.uuid4()
        with pytest.raises(HTTPException):
            await assessment_service.delete_question(db, tenant.id, missing)
        async with session_factory() as other:
            (row,) = await _rows(other, tenant, "question.")
        assert (row.action, row.entity_id) == ("question.delete", missing)


# ---------------------------------------------------------------------------
# The evaluator's notes
# ---------------------------------------------------------------------------


@pytest.fixture
async def invite(db: AsyncSession, tenant, user) -> AssessmentInvite:
    _, _, row = await _invite_with_token(db, tenant, user)
    return row


class TestNotes:
    async def test_every_change_writes_its_length_and_nothing_else(
        self, db: AsyncSession, tenant, invite, caplog
    ):
        caplog.set_level(logging.DEBUG, logger="app")
        first, second = NOTES, NOTES + "."
        for text in (first, second):
            saved = await public_service.public_save_final_notes(
                db, invite.token, text, ip=IP
            )
            assert saved["final_notes"] == text

        rows = await _rows(db, tenant, "assessment_invite.notes")
        assert [r.action for r in rows] == ["assessment_invite.notes_saved"] * 2
        assert [r.payload_diff for r in rows] == [
            {"notes_length": len(first)},
            {"notes_length": len(second)},
        ]
        for row in rows:
            assert (row.entity_type, row.entity_id) == ("assessment_invite", invite.id)
            assert row.user_id is None
            assert row.ip == IP
        assert NOTES not in caplog.text
        assert invite.token not in caplog.text

    async def test_unchanged_text_writes_nothing(
        self, db: AsyncSession, tenant, invite
    ):
        # A sheet that never had notes, autosaved empty.
        await public_service.public_save_final_notes(db, invite.token, "", ip=IP)
        assert await _rows(db, tenant, "assessment_invite.notes") == []

        for _ in range(2):
            await public_service.public_save_final_notes(db, invite.token, NOTES, ip=IP)
        assert len(await _rows(db, tenant, "assessment_invite.notes")) == 1

    async def test_a_failed_audit_write_does_not_lose_the_save(
        self, db: AsyncSession, invite, monkeypatch
    ):
        token = invite.token

        def _down(**_kwargs):
            raise RuntimeError("audit log is down")

        # ``record_event`` swallows it and rolls the session back, which
        # expires everything loaded: the answer must already be built.
        monkeypatch.setattr(audit_service, "RecruitmentAuditLog", _down)
        saved = await public_service.public_save_final_notes(db, token, NOTES, ip=IP)
        assert saved["final_notes"] == NOTES

    async def test_clearing_writes_a_zero(self, db: AsyncSession, tenant, invite):
        await public_service.public_save_final_notes(db, invite.token, NOTES, ip=IP)
        await public_service.public_save_final_notes(db, invite.token, "", ip=IP)
        rows = await _rows(db, tenant, "assessment_invite.notes")
        assert rows[-1].payload_diff == {"notes_length": 0}

    async def test_notes_sent_with_the_submit_are_one_row(
        self, db: AsyncSession, tenant, invite
    ):
        await public_service.public_submit(db, invite.token, ip=IP, final_notes=NOTES)
        assert await _rows(db, tenant, "assessment_invite.notes") == []
        assert len(await _rows(db, tenant, "assessment_invite.submitted")) == 1

    async def test_a_closed_round_writes_nothing(self, db: AsyncSession, tenant, user):
        # A submitted sheet still open to edits is the link that outlives its
        # round; a live one is revoked with it.
        _, round_id, row = await _invite_with_token(db, tenant, user)
        await public_service.public_submit(db, row.token, ip=IP)
        await service.apply_round_action(db, tenant.id, user.id, round_id, "archive")
        with pytest.raises(HTTPException) as refused:
            await public_service.public_save_final_notes(db, row.token, NOTES, ip=IP)
        assert refused.value.status_code == 409
        assert await _rows(db, tenant, "assessment_invite.notes") == []

    async def test_a_sheet_past_editing_writes_nothing(
        self, db: AsyncSession, tenant, user
    ):
        _, _, row = await _invite_with_token(db, tenant, user, allow_reediting=False)
        await public_service.public_submit(db, row.token, ip=IP)
        with pytest.raises(HTTPException) as refused:
            await public_service.public_save_final_notes(db, row.token, NOTES, ip=IP)
        assert refused.value.status_code == 409
        assert await _rows(db, tenant, "assessment_invite.notes") == []


# ---------------------------------------------------------------------------
# Refused links
# ---------------------------------------------------------------------------


async def _kill(db: AsyncSession, invite: AssessmentInvite, reason: str) -> None:
    now = datetime.now(UTC)
    if reason == "revoked":
        invite.revoked_at = now
    elif reason == "purged":
        invite.purged_at = now
    elif reason == "declined":
        invite.status = "declined"
    elif reason == "expired":
        invite.expires_at = now - timedelta(days=1)
    elif reason == "fenced_off":
        # Its addressee is now a candidate on that very vacancy (HRP-971).
        cv = await db.get(CandidateVacancy, invite.candidate_vacancy_id)
        candidate = await db.get(Candidate, cv.candidate_id)
        candidate.email = invite.email
    await db.commit()


async def _refused(db: AsyncSession, token: str, ip: str | None = IP) -> HTTPException:
    with pytest.raises(HTTPException) as refused:
        await public_service.resolve_invite_by_token(db, token, ip=ip)
    return refused.value


DENIED = "assessment_invite.access_denied"


class TestRefusedLinks:
    @pytest.mark.parametrize(
        ("reason", "code"),
        [
            ("revoked", "invitation_revoked"),
            ("purged", "invitation_expired"),
            ("declined", "invitation_declined"),
            ("expired", "invitation_expired"),
            ("fenced_off", "invitation_revoked"),
        ],
    )
    async def test_a_known_dead_link(
        self, db: AsyncSession, tenant, invite, caplog, reason, code
    ):
        caplog.set_level(logging.DEBUG, logger="app")
        await _kill(db, invite, reason)
        error = await _refused(db, invite.token)
        assert (error.status_code, error.code) == (410, code)

        (row,) = await _rows(db, tenant, DENIED)
        assert (row.entity_type, row.entity_id) == ("assessment_invite", invite.id)
        assert row.user_id is None
        assert row.ip == IP
        # The reason alone: no token, no hash.
        assert row.payload_diff == {"reason": reason}
        assert invite.token not in caplog.text
        assert service.hash_token(invite.token) not in caplog.text

    @pytest.mark.parametrize("page", ["context", "resume"])
    @pytest.mark.parametrize(
        ("reason", "code"),
        [
            ("candidate_gone", "candidate_no_longer_available"),
            ("vacancy_gone", "vacancy_no_longer_available"),
        ],
    )
    async def test_a_live_link_to_something_archived(
        self, db: AsyncSession, tenant, invite, reason, code, page
    ):
        now = datetime.now(UTC)
        invite.consent_accepted_at = now
        cv = await db.get(CandidateVacancy, invite.candidate_vacancy_id)
        if reason == "candidate_gone":
            (await db.get(Candidate, cv.candidate_id)).archived_at = now
        else:
            (await db.get(Vacancy, cv.vacancy_id)).archived_at = now
        await db.commit()
        read = (
            public_service.public_get_context
            if page == "context"
            else public_service.public_resume_preview
        )
        for _ in range(2):
            with pytest.raises(HTTPException) as refused:
                await read(db, invite.token, ip=IP)
            assert (refused.value.status_code, refused.value.code) == (410, code)

        # The repeat is within ten minutes: one row for the two visits.
        (row,) = await _rows(db, tenant, DENIED)
        assert (row.entity_type, row.entity_id) == ("assessment_invite", invite.id)
        assert (row.user_id, row.ip) == (None, IP)
        assert row.payload_diff == {"reason": reason}

    async def test_a_repeat_within_ten_minutes_is_not_written(
        self, db: AsyncSession, tenant, invite
    ):
        await _kill(db, invite, "revoked")
        for _ in range(2):
            assert (await _refused(db, invite.token)).status_code == 410
        assert len(await _rows(db, tenant, DENIED)) == 1

    async def test_another_reason_is_written(self, db: AsyncSession, tenant, invite):
        await _kill(db, invite, "expired")
        await _refused(db, invite.token)
        await _kill(db, invite, "revoked")
        await _refused(db, invite.token)
        rows = await _rows(db, tenant, DENIED)
        assert [r.payload_diff["reason"] for r in rows] == ["expired", "revoked"]

    async def test_ten_minutes_later_it_is_written_again(
        self, db: AsyncSession, tenant, invite
    ):
        await _kill(db, invite, "revoked")
        await _refused(db, invite.token)
        await db.execute(
            update(RecruitmentAuditLog)
            .where(RecruitmentAuditLog.action == DENIED)
            .values(created_at=datetime.now(UTC) - timedelta(minutes=11))
        )
        await db.commit()
        await _refused(db, invite.token)
        assert len(await _rows(db, tenant, DENIED)) == 2

    async def test_another_invite_is_written(self, db: AsyncSession, tenant, user):
        for _ in range(2):
            _, _, row = await _invite_with_token(db, tenant, user)
            await _kill(db, row, "revoked")
            await _refused(db, row.token)
        assert len(await _rows(db, tenant, DENIED)) == 2

    @pytest.mark.parametrize("ip", [IP, ""])
    async def test_an_unknown_token_is_only_logged(self, db: AsyncSession, caplog, ip):
        caplog.set_level(logging.DEBUG, logger="app")
        before = await db.scalar(select(func.count(RecruitmentAuditLog.id)))
        token = f"forged-{uuid.uuid4().hex}"
        assert (await _refused(db, token, ip)).status_code == 410
        assert await db.scalar(select(func.count(RecruitmentAuditLog.id))) == before
        (line,) = [r for r in caplog.records if r.levelno == logging.WARNING]
        assert "unknown token" in line.getMessage()
        assert token not in caplog.text
        assert service.hash_token(token) not in caplog.text

    async def test_a_blocked_ip_and_an_empty_token_write_nothing(
        self, db: AsyncSession, tenant, invite, caplog
    ):
        caplog.set_level(logging.DEBUG, logger="app")
        await _kill(db, invite, "revoked")
        blocked = "203.0.113.78"
        db.add(
            PublicAssessmentIPBlock(
                ip=blocked,
                reason="invalid_token_threshold",
                failures=5,
                blocked_until=datetime.now(UTC) + timedelta(hours=1),
            )
        )
        await db.commit()
        assert (await _refused(db, invite.token, blocked)).status_code == 429
        assert (await _refused(db, "")).status_code == 410
        assert await _rows(db, tenant, DENIED) == []
        assert caplog.records == []

    async def test_a_live_link_writes_nothing(self, db: AsyncSession, tenant, invite):
        found = await public_service.resolve_invite_by_token(db, invite.token, ip=IP)
        assert found.id == invite.id
        assert await _rows(db, tenant, DENIED) == []

    @pytest.mark.parametrize("broken", ["read", "write", "commit"])
    async def test_the_refusal_stands_when_the_log_fails(
        self, db: AsyncSession, invite, monkeypatch, broken
    ):
        await _kill(db, invite, "revoked")
        token = invite.token

        async def _down(*_args, **_kwargs):
            raise RuntimeError("audit log is down")

        if broken == "read":
            # A revoked link asks ``scalar`` for nothing but the repeat check.
            monkeypatch.setattr(db, "scalar", _down)
        elif broken == "write":
            monkeypatch.setattr(audit_service, "record_event", _down)
        else:
            monkeypatch.setattr(db, "commit", _down)
        error = await _refused(db, token)
        assert (error.status_code, error.code) == (410, "invitation_revoked")


class TestRecordEventIp:
    @pytest.mark.parametrize(
        ("ip", "expected"), [(IP, IP), ("", "10.0.0.9"), (None, "10.0.0.9")]
    )
    async def test_an_explicit_ip_wins_over_the_request(
        self, db: AsyncSession, tenant, ip, expected
    ):
        request = SimpleNamespace(client=SimpleNamespace(host="10.0.0.9"), headers={})
        row = await audit_service.record_event(
            db,
            tenant_id=tenant.id,
            user_id=None,
            action="probe.ip",
            entity_type="probe",
            request=request,
            ip=ip,
        )
        assert row.ip == expected

    async def test_an_empty_ip_is_stored_as_null(self, db: AsyncSession, tenant):
        row = await audit_service.record_event(
            db,
            tenant_id=tenant.id,
            user_id=None,
            action="probe.ip",
            entity_type="probe",
            ip="",
        )
        assert row.ip is None


# ---------------------------------------------------------------------------
# Housekeeping: the service log only
# ---------------------------------------------------------------------------


class TestHousekeeping:
    async def test_default_scale(self, db: AsyncSession, tenant, caplog):
        caplog.set_level(logging.INFO, logger=service.__name__)

        scale = await service.ensure_default_scale(db, tenant.id)
        (created,) = caplog.records
        assert created.levelno == logging.INFO
        assert "default scale created" in created.getMessage()
        assert str(scale.id) in created.getMessage()

        caplog.clear()
        assert (await service.ensure_default_scale(db, tenant.id)).id == scale.id
        assert caplog.records == []

        await db.execute(
            update(AssessmentScale)
            .where(AssessmentScale.id == scale.id)
            .values(is_default=False)
        )
        await db.commit()
        await db.refresh(scale)
        assert (await service.ensure_default_scale(db, tenant.id)).id == scale.id
        (promoted,) = caplog.records
        assert promoted.levelno == logging.INFO
        assert "made the default" in promoted.getMessage()
        assert await _rows(db, tenant, "") == []

    async def test_manager_score(self, db: AsyncSession, tenant, user, caplog):
        cv, _, row = await _invite_with_token(db, tenant, user)
        await public_service.public_set_competence_score(
            db, row.token, uuid.uuid4(), score_value=3, comment=None, ip=IP
        )
        await public_service.public_submit(db, row.token, ip=IP)
        caplog.clear()
        before = len(await _rows(db, tenant, ""))
        caplog.set_level(logging.INFO, logger=service.__name__)

        await service.recompute_manager_score(db, tenant.id, cv.id)
        await db.refresh(cv)
        assert cv.manager_score == 3.0
        (line,) = caplog.records
        assert line.levelno == logging.INFO
        assert "manager score recomputed" in line.getMessage()
        assert str(cv.id) in line.getMessage()
        assert len(await _rows(db, tenant, "")) == before

    async def test_manager_score_reset_to_empty(
        self, db: AsyncSession, tenant, user, caplog
    ):
        cv, _, _ = await _invite_with_token(db, tenant, user)
        caplog.set_level(logging.INFO, logger=service.__name__)
        await service.recompute_manager_score(db, tenant.id, cv.id)
        (line,) = caplog.records
        assert "manager score cleared" in line.getMessage()

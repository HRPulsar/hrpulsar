"""Shared infrastructure for the recruitment sub-routers."""

from __future__ import annotations

import uuid
from collections.abc import Callable

from fastapi import Depends, Request, status
from slowapi.util import get_remote_address
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.core.rate_limit import make_limiter
from app.core.sections import matrix_levels, require_section
from app.database import get_db
from app.modules.auth.dependencies import get_current_user
from app.modules.auth.models import User
from app.modules.recruitment.manager_assessment_models import RecruitmentAssessment
from app.modules.recruitment.scope import (
    RecruitmentScope,
    assert_path_in_scope,
    recruitment_scope,
)


def resolve_page_params(
    skip: int,
    limit: int,
    page: int | None,
    page_size: int | None,
) -> tuple[int, int]:
    """Resolve the two pagination dialects into (skip, limit).

    The frontend list pages send ``page``/``page_size`` while the original
    API contract (and scripted clients) speak ``skip``/``limit``. When both
    are given, ``page``/``page_size`` win (HRP-363).
    """
    if page_size is not None:
        limit = page_size
    if page is not None:
        skip = (page - 1) * limit
    return skip, limit


# Per-IP rate limiter for public token-based endpoints (R4d security audit).
# Magic-link consent, the invited evaluator's form, and shared-report views all
# accept opaque 256-bit tokens — high entropy by themselves, but without a
# rate limit an attacker could grind through tokens or replay a stale link
# at high QPS. 60/minute is generous for a real recruiter clicking
# through their inbox, tight for a botnet.
# key_style="endpoint" is load-bearing: slowapi's default ("url") buckets by
# the FULL request path, so every distinct {token} value would get its own
# fresh bucket and token grinding would never be throttled (review [26]).
recruitment_public_limiter = make_limiter(get_remote_address)


# HRP-830: who may do what in recruitment is the section access matrix.
# Reading needs ``view`` - the global gate answers that, and
# ``recruitment.scope`` narrows it to the caller's vacancies. The section
# is self-guarded, so each write asks for itself with one of these (or
# keeps its admin / hr role for the tenant settings and GDPR):
#
# * ``runs_hiring`` - ``manage``, on the vacancies in the caller's scope:
#   the whole workspace for the admin level and the recruiter, their
#   divisions for a manager, their named vacancies for a hiring manager
#   (HRP-830 REDO). Used to be the admin/recruiter role list.
# * ``evaluates`` - ``manage`` or the ``hiring_manager`` role: human
#   scores, the candidate's stage and the question PDF exports on a vacancy
#   in scope. The role keeps it at ``view`` (Maxim, 25.09), in its own
#   column of the scores: another evaluator's cell is ``manage``'s. Writing
#   the interview questions is ``manage``'s (HRP-630): at ``view`` the
#   hiring manager reads and exports them.
# * ``runs_rounds`` - ``manage`` or the ``manager`` role: hiring rounds,
#   their evaluators, scores and invites. ``manager`` sits on hiring
#   rounds (``ELIGIBLE_EVALUATOR_ROLES``) and keeps them at ``view``.
#   One's own sheet on a round is ``sheet_owner_checker``'s.
_manages_hiring = require_section("recruitment", "manage")


async def runs_hiring(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(_manages_hiring),
    scope: RecruitmentScope = Depends(recruitment_scope),
) -> User:
    # Every hiring resource the path names, back to a vacancy in scope -
    # the same 403 the read guards answer (``PATH_SCOPE_KEYS``).
    await assert_path_in_scope(db, current_user, scope, request.path_params)
    return current_user


async def runs_all_hiring(
    current_user: User = Depends(runs_hiring),
    scope: RecruitmentScope = Depends(recruitment_scope),
) -> User:
    """``manage`` over the whole workspace: the writes that land outside
    every vacancy - a candidate added on their own, the section's
    onboarding and its demo data (HRP-830 REDO)."""
    if not scope.unrestricted:
        raise AppError(
            "outside_recruitment_scope",
            status.HTTP_403_FORBIDDEN,
            detail_extra={},
            detail_code_key="error_code",
        )
    return current_user


async def runs_hiring_level(db: AsyncSession, user: User) -> bool:
    return (await matrix_levels(db, user))["recruitment"] == "manage"


def _manage_or_role(role: str) -> Callable:
    async def section_or_role_checker(
        db: AsyncSession = Depends(get_db),
        current_user: User = Depends(get_current_user),
    ) -> User:
        if role in {r.code for r in current_user.roles}:
            return current_user
        if await runs_hiring_level(db, current_user):
            return current_user
        raise AppError("auth_insufficient_permissions", status.HTTP_403_FORBIDDEN)

    return section_or_role_checker


evaluates = _manage_or_role("hiring_manager")
runs_rounds = _manage_or_role("manager")


async def sheet_owner_checker(
    assessment_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
) -> User:
    """HRP-630: a round's internal evaluator fills in their own sheet at any
    level the section is open to them - a hiring manager at ``view`` named
    on the round included. Any other sheet stays ``runs_rounds``'s; the
    service still refuses a colleague's user sheet to everyone."""
    if "manager" in {r.code for r in current_user.roles} or await runs_hiring_level(
        db, current_user
    ):
        return current_user
    owner = await db.scalar(
        select(RecruitmentAssessment.evaluator_user_id).where(
            RecruitmentAssessment.id == assessment_id,
            RecruitmentAssessment.tenant_id == current_user.tenant_id,
        )
    )
    if owner is None or owner != current_user.id:
        raise AppError("auth_insufficient_permissions", status.HTTP_403_FORBIDDEN)
    return current_user


# The two reads behind the admin's own settings pages that the section
# also runs on (the consent templates, the branding): the admin role keeps
# its page at any level, ``manage`` keeps what it read before.
reads_hiring_settings = _manage_or_role("admin")

"""Run reports (HRP-1295, design part 8): a bot tells the platform how its
runs of a step ended, with its own key - the plan of a step meets its fact.

The report is counts only - a step, a status, how many and when - so the
fact is about the work, never about a person. The key opens this and
nothing else: it lives in ``ai_agent_keys``, which the public API's own
endpoints do not read, and the public API's keys are not looked for here.

English only: this file reaches the public tree.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import uuid
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

from sqlalchemy import and_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.email_templates import frontend_url
from app.core.errors import AppError
from app.core.i18n import translate
from app.modules.ai_settings import service as ai_settings_service
from app.modules.ai_workforce.models import AIAgent, AIAgentKey
from app.modules.ai_workforce.service import RUN_KEY_PREFIX, run_key_hash
from app.modules.public_api.service import LAST_USED_RESOLUTION
from app.modules.work import coverage
from app.modules.work.models import WorkStep, WorkStepRun, WorkStepSkill
from app.modules.work.schemas import RunReport

# When a run may say it finished: a runner that queued its reports for up
# to a week, and a clock a few minutes fast.
FINISHED_BEFORE = timedelta(days=7)
FINISHED_AHEAD = timedelta(minutes=5)
# The route, under the public API's ``/api`` prefix.
RUNS_PATH = "/v1/runs"
# Where the instruction tells the runner to keep the key: the file never
# holds it - a zip is downloaded and forwarded.
RUN_KEY_VARIABLE = "HRPULSAR_RUN_KEY"
# What a run reports by the construction of its instruction: a pipeline's
# result goes out, an acceptance draft goes to the person who accepts it.
_STATUSES = {
    "pipeline": ("done", "escalated", "failed"),
    "acceptance": ("handed_over", "escalated", "failed"),
}
# The frontmatter ``skills.render`` writes.
_CONSTRUCTION = re.compile(r"^construction: (\w+)$", re.MULTILINE)


def runs_url() -> str:
    return f"{frontend_url()}/api{RUNS_PATH}"


def _statuses(content: str) -> tuple[str, ...]:
    found = _CONSTRUCTION.search(content)
    return _STATUSES["pipeline" if found and found[1] == "pipeline" else "acceptance"]


def _example(step_id: uuid.UUID, status: str) -> str:
    # No ``ref``: a runner copying the example word for word would send the
    # same one every time, and every run after the first would be dropped
    # as a duplicate.
    return json.dumps(
        {"runs": [{"step_id": str(step_id), "status": status, "count": 1}]}
    )


def report_section(step_id: uuid.UUID, content: str, locale: str) -> str:
    """ "Report each run" for the end of a step's ``SKILL.md`` - added as the
    file is handed out, never stored, so an instruction made before the key
    asks for reports without a regeneration. The texts are the content
    language's; the address, the field names and the JSON are not
    translated. The key is named by its variable only."""
    statuses = _statuses(content)

    def t(key: str, **params: str) -> str:
        return translate(f"work_runs.{key}", locale, **params)

    return "\n".join(
        [
            "",
            "## " + t("heading"),
            "",
            t("intro", brand=settings.brand_name),
            "",
            f"- `POST {runs_url()}`",
            "- " + t("key", variable=RUN_KEY_VARIABLE),
            f"- `step_id`: `{step_id}`",
            "- `status`:",
            *(f"  - `{s}` - " + t(f"status_{s}") for s in statuses),
            "- " + t("fields"),
            "",
            "```json",
            _example(step_id, statuses[0]),
            "```",
            "",
            t("batches"),
            "",
            t("privacy"),
            "",
        ]
    )


def readme_section(step_id: uuid.UUID, content: str, locale: str) -> str:
    """The bundle README's part on run reports: where the key goes, one
    report with ``curl``, an HTTP node of n8n or Make, a Custom GPT
    Action - with one step of the bundle as the example."""

    def t(key: str, **params: str) -> str:
        return translate(f"work_bundle.{key}", locale, **params)

    return "\n".join(
        [
            "",
            "## " + t("runs_heading"),
            "",
            t("runs_key", variable=RUN_KEY_VARIABLE),
            "",
            t("runs_curl"),
            "",
            "```sh",
            f"curl -X POST {runs_url()} \\",
            f'  -H "X-API-Key: ${RUN_KEY_VARIABLE}" \\',
            '  -H "Content-Type: application/json" \\',
            f"  -d '{_example(step_id, _statuses(content)[0])}'",
            "```",
            "",
            translate("work_runs.batches", locale),
            "",
            t("runs_nocode", variable=RUN_KEY_VARIABLE),
            "",
            t("runs_gpt"),
            "",
            "```sh",
            f'curl -H "X-API-Key: ${RUN_KEY_VARIABLE}" '
            f"{frontend_url()}/api/v1/openapi.json",
            "```",
            "",
        ]
    )


async def delivered(
    db: AsyncSession, tenant_id: uuid.UUID, skill: WorkStepSkill
) -> str | None:
    """The step's ``SKILL.md`` as it is handed out: the stored file, plus
    "Report each run" while AI works on the step and its bot has a run key
    (``coverage.ai_step_bot``, the bundle's rule) - a step moved to people
    is not the bot's to run. The row is only read - its ``content`` stays
    as generated."""
    if skill.content is None:
        return None
    step = (
        await db.execute(
            select(WorkStep).where(
                WorkStep.id == skill.step_id, WorkStep.tenant_id == tenant_id
            )
        )
    ).scalar_one()
    agent = await coverage.ai_step_bot(db, tenant_id, step)
    if agent is None or not agent["reporting"]:
        return skill.content
    language = (
        await ai_settings_service.get_or_default(db, tenant_id)
    ).content_language
    return skill.content + report_section(step.id, skill.content, language)


def _ref_hash(ref: str | None) -> str | None:
    """The stored form of a runner's id of a run: an HMAC-SHA256 under the
    signing secret (``jwt_secret``, as the public check's unsubscribe
    token) - the text is the runner's to choose and could name anyone, and
    a plain digest would let a dump of the table confirm a guessed one.
    Trimmed first, so a stray space or newline is the same run; a blank
    one - a variable that came out empty - is none, not one id every run
    shares. Any string hashes, a NUL included (pydantic refuses a lone
    surrogate). Rotating the secret only lets an old ref count once more."""
    ref = (ref or "").strip()
    if not ref:
        return None
    return hmac.new(
        settings.jwt_secret.encode(), f"run-ref:{ref}".encode(), hashlib.sha256
    ).hexdigest()


async def authenticate_run_key(db: AsyncSession, raw: str) -> AIAgentKey | None:
    """The active key of an active bot with this value, or None. Found by
    the hash the table stores - the value itself is never kept."""
    if not raw.startswith(RUN_KEY_PREFIX):
        return None
    key = (
        await db.execute(
            select(AIAgentKey)
            .join(
                AIAgent,
                and_(
                    AIAgent.id == AIAgentKey.agent_id,
                    AIAgent.tenant_id == AIAgentKey.tenant_id,
                ),
            )
            .where(
                AIAgentKey.key_hash == run_key_hash(raw),
                AIAgentKey.revoked_at.is_(None),
                AIAgent.is_active.is_(True),
            )
        )
    ).scalar_one_or_none()
    if key is None:
        return None
    now = datetime.now(UTC)
    if key.last_used_at is None or now - key.last_used_at >= LAST_USED_RESOLUTION:
        key.last_used_at = now
        await db.commit()
    return key


async def record_runs(
    db: AsyncSession, key: AIAgentKey, runs: Sequence[RunReport]
) -> dict[str, int]:
    """Store the batch under the key's bot, all or nothing. A step outside
    the key's tenant reads as missing - another tenant's ids are not
    confirmed to exist. A run whose ``ref`` the bot already reported for
    the step is counted as a duplicate, in the batch or before it."""
    now = datetime.now(UTC)
    finished = []
    for index, run in enumerate(runs):
        at = run.finished_at or now
        if at.tzinfo is None:
            at = at.replace(tzinfo=UTC)
        if not now - FINISHED_BEFORE <= at <= now + FINISHED_AHEAD:
            raise AppError(
                "run_finished_at_out_of_range", 422, detail_extra={"index": index}
            )
        finished.append(at)
    container_of = dict(
        (
            await db.execute(
                select(WorkStep.id, WorkStep.container_id).where(
                    WorkStep.id.in_({run.step_id for run in runs}),
                    WorkStep.tenant_id == key.tenant_id,
                )
            )
        )
        .tuples()
        .all()
    )
    for index, run in enumerate(runs):
        if run.step_id not in container_of:
            raise AppError("step_not_found", 404, detail_extra={"index": index})
    stored = await db.execute(
        insert(WorkStepRun)
        .values(
            [
                {
                    "tenant_id": key.tenant_id,
                    "container_id": container_of[run.step_id],
                    "step_id": run.step_id,
                    "agent_id": key.agent_id,
                    "status": run.status,
                    "count": run.count,
                    "finished_at": at,
                    "ref_hash": _ref_hash(run.ref),
                }
                for run, at in zip(runs, finished, strict=True)
            ]
        )
        .on_conflict_do_nothing(
            index_elements=["agent_id", "step_id", "ref_hash"],
            index_where=WorkStepRun.ref_hash.is_not(None),
        )
        .returning(WorkStepRun.id)
    )
    accepted = len(stored.all())
    await db.commit()
    return {"accepted": accepted, "duplicates": len(runs) - accepted}

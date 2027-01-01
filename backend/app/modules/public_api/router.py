import hashlib
import ipaddress
import logging
import time
import uuid
from typing import Literal

from fastapi import APIRouter, Depends, Header, Query, Request, Response, status
from fastapi.security.utils import get_authorization_scheme_param
from limits import parse
from pydantic import BaseModel, Field
from slowapi.util import get_remote_address
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.client_ip import client_ip
from app.core.email_templates import frontend_url
from app.core.errors import AppError
from app.core.rate_limit import make_limiter
from app.database import get_db
from app.modules.ai_workforce.service import RUN_KEY_PREFIX
from app.modules.auth.dependencies import require_role
from app.modules.auth.models import User
from app.modules.bot_skills import access as skills_access
from app.modules.bot_skills import service as skills_service
from app.modules.bot_skills.router import (
    SearchText,
    SkipRows,
    VersionNumber,
    skill_file,
)
from app.modules.bot_skills.schemas import SkillSource
from app.modules.company.models import Division
from app.modules.dictionary.models import DictionaryItem
from app.modules.dictionary.schemas import VALID_TYPES
from app.modules.dictionary.service import effective_is_active_expr, validate_item_type
from app.modules.employee.models import Employee
from app.modules.public_api import service
from app.modules.public_api.models import APIKey
from app.modules.public_api.schemas import (
    AssessmentBatchCreate,
    DivisionBatchCreate,
    EmployeeBatchCreate,
    EmployeeBatchUpdate,
    ExamBatchAssign,
    GradeBatchCreate,
    KeyCreate,
    KeyCreated,
    KeyList,
    KeyRead,
    LibrarySkill,
    LibrarySkillList,
    LibrarySkillVersion,
    LibrarySkillVersionText,
    SpecializationBatchCreate,
)
from app.modules.work import runs_service
from app.modules.work.runs_service import RUNS_PATH
from app.modules.work.schemas import RunReportBatch, RunReportResult


def presented_key(request: Request) -> str | None:
    """The key the request carries: ``X-API-Key``, or ``Authorization:
    Bearer`` - the one header an MCP client may let its user set."""
    raw = request.headers.get("X-API-Key")
    if raw:
        return raw
    scheme, token = get_authorization_scheme_param(request.headers.get("Authorization"))
    return token if scheme.lower() == "bearer" and token else None


def _get_api_key_for_rate_limit(request: Request) -> str:
    """The limiter's bucket: a digest of the key, not the key - the counters
    live in Redis under this name (HRP-1295: a bot's run key included)."""
    raw = presented_key(request)
    if not raw:
        return get_remote_address(request)
    return "key:" + hashlib.sha256(raw.encode()).hexdigest()[:32]


limiter = make_limiter(_get_api_key_for_rate_limit)
logger = logging.getLogger(__name__)

router = APIRouter(tags=["public-api"])


# --- API Key management (admin) ---


class APIKeyCreate(BaseModel):
    name: str = Field(max_length=255)


class APIKeyRead(BaseModel):
    id: uuid.UUID
    name: str
    prefix: str
    is_active: bool | None = None
    last_used_at: str | None = None
    created_at: str | None = None
    key: str | None = None  # Only on creation


@router.post("/api-keys", status_code=201)
async def create_api_key(
    data: APIKeyCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_role("admin")),
):
    return await service.create_api_key(
        db, current_user.tenant_id, current_user.id, data.name
    )


@router.get("/api-keys")
async def list_api_keys(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_role("admin")),
):
    return await service.list_api_keys(db, current_user.tenant_id)


@router.delete("/api-keys/{key_id}", status_code=204)
async def revoke_api_key(
    key_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_role("admin")),
):
    await service.revoke_api_key(db, current_user.tenant_id, key_id)


# --- The keys page (HRP-1364) ---


def mcp_url() -> str:
    """Where an assistant connects to the skill library.

    The short ``/mcp`` is a route of the proxy. Ours has it on SaaS; a
    self-hosted installation may run its own, where only ``/api/mcp`` is sure.
    """
    path = "/mcp" if settings.deployment_mode == "saas" else "/api/mcp"
    return f"{frontend_url()}{path}"


@router.get("/settings/api-keys", response_model=KeyList)
async def list_keys(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_role("admin")),
):
    """Every key of the company, the full ones included."""
    tenant_id = current_user.tenant_id
    # The count of ``GET /v1/skills`` itself, without its rows.
    _, visible_skills = await skills_service.list_skills(
        db,
        tenant_id,
        visible_to=skills_access.visible_to_key(),
        process_visible_to=skills_access.process_visible_to_key(),
        limit=0,
    )
    return {
        "items": await service.list_keys(db, tenant_id),
        "api_url": f"{frontend_url()}/api/v1",
        "mcp_url": mcp_url(),
        "visible_skills": visible_skills,
    }


@router.post("/settings/api-keys", response_model=KeyCreated, status_code=201)
async def create_library_key(
    data: KeyCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_role("admin")),
):
    """A key of the skill library, read only. The value is shown once."""
    key, raw = await service.create_library_key(
        db, current_user.tenant_id, current_user.id, data.name
    )
    return KeyCreated(**KeyRead.model_validate(key).model_dump(), key=raw)


@router.post("/settings/api-keys/{key_id}/revoke", status_code=204)
async def revoke_key(
    key_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(require_role("admin")),
) -> None:
    await service.revoke_key(db, current_user.tenant_id, key_id)


# --- Public API endpoints (API key auth) ---


async def _get_tenant_from_api_key(
    x_api_key: str = Header(...),
    db: AsyncSession = Depends(get_db),
):
    key = await service.authenticate_api_key(db, x_api_key)
    if not key:
        raise AppError("invalid_api_key", status.HTTP_401_UNAUTHORIZED)
    return key


# --- Read endpoints ---


@router.get("/v1/employees")
@limiter.limit(settings.public_api_rate_limit)
async def public_list_employees(
    request: Request,
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
    division_id: uuid.UUID | None = None,
    status_filter: str | None = Query(None, alias="status"),
    api_key=Depends(_get_tenant_from_api_key),
    db: AsyncSession = Depends(get_db),
):
    tenant_id = api_key.tenant_id
    base = select(Employee).where(Employee.tenant_id == tenant_id)
    count_q = select(func.count(Employee.id)).where(Employee.tenant_id == tenant_id)

    if division_id:
        base = base.where(Employee.division_id == division_id)
        count_q = count_q.where(Employee.division_id == division_id)
    if status_filter:
        base = base.where(Employee.status == status_filter)
        count_q = count_q.where(Employee.status == status_filter)

    result = await db.execute(base.offset(skip).limit(limit))
    total_r = await db.execute(count_q)
    employees = result.scalars().all()
    return {
        "items": [
            {
                "id": str(e.id),
                "user_id": str(e.user_id),
                "position": e.position,
                "hire_date": str(e.hire_date),
                "status": e.status,
                "division_id": str(e.division_id) if e.division_id else None,
                "user_email": e.user.email if e.user else None,
                "user_name": (
                    f"{e.user.first_name} {e.user.last_name}" if e.user else None
                ),
            }
            for e in employees
        ],
        "total": total_r.scalar() or 0,
    }


@router.get("/v1/divisions")
@limiter.limit(settings.public_api_rate_limit)
async def public_list_divisions(
    request: Request,
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
    api_key=Depends(_get_tenant_from_api_key),
    db: AsyncSession = Depends(get_db),
):
    tenant_id = api_key.tenant_id
    result = await db.execute(
        select(Division)
        .where(Division.tenant_id == tenant_id)
        .offset(skip)
        .limit(limit)
    )
    total_r = await db.execute(
        select(func.count(Division.id)).where(Division.tenant_id == tenant_id)
    )
    return {
        "items": [
            {
                "id": str(d.id),
                "name": d.name,
                "description": d.description,
                "parent_id": str(d.parent_id) if d.parent_id else None,
            }
            for d in result.scalars().all()
        ],
        "total": total_r.scalar() or 0,
    }


async def _dictionary_items_page(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    item_type: str,
    skip: int,
    limit: int,
) -> tuple[list[tuple[DictionaryItem, bool]], int]:
    """Page of dictionary items with the tenant-effective ``is_active`` (HRP-380).

    System (origin) items can be deactivated per tenant; the raw column
    would report them as active to integrations.
    """
    tenant_scope = or_(
        DictionaryItem.tenant_id == tenant_id,
        DictionaryItem.tenant_id.is_(None),
    )
    result = await db.execute(
        select(DictionaryItem, effective_is_active_expr(tenant_id))
        .where(DictionaryItem.type == item_type, tenant_scope)
        # id tiebreaker: sort_index ties would otherwise reorder between
        # OFFSET pages, letting integrations skip or duplicate rows.
        .order_by(DictionaryItem.sort_index, DictionaryItem.id)
        .offset(skip)
        .limit(limit)
    )
    total_r = await db.execute(
        select(func.count(DictionaryItem.id)).where(
            DictionaryItem.type == item_type, tenant_scope
        )
    )
    return list(result.tuples().all()), total_r.scalar() or 0


@router.get("/v1/specializations")
@limiter.limit(settings.public_api_rate_limit)
async def public_list_specializations(
    request: Request,
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
    api_key=Depends(_get_tenant_from_api_key),
    db: AsyncSession = Depends(get_db),
):
    rows, total = await _dictionary_items_page(
        db, api_key.tenant_id, "specialization", skip, limit
    )
    return {
        "items": [
            {
                "id": str(i.id),
                "title": i.title,
                "description": i.description,
                "is_active": is_active,
            }
            for i, is_active in rows
        ],
        "total": total,
    }


@router.get("/v1/grades")
@limiter.limit(settings.public_api_rate_limit)
async def public_list_grades(
    request: Request,
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
    api_key=Depends(_get_tenant_from_api_key),
    db: AsyncSession = Depends(get_db),
):
    rows, total = await _dictionary_items_page(
        db, api_key.tenant_id, "grade", skip, limit
    )
    return {
        "items": [
            {
                "id": str(i.id),
                "title": i.title,
                "description": i.description,
                "is_active": is_active,
                "sort_index": i.sort_index,
            }
            for i, is_active in rows
        ],
        "total": total,
    }


@router.get(
    "/v1/dictionaries/{item_type}",
    summary="List dictionary items of one type",
    description=(
        "Returns the tenant's dictionary items for `item_type`.\n\n"
        "Valid `item_type` values: "
        + ", ".join(f"`{t}`" for t in sorted(VALID_TYPES))
        + ".\n\nAn unknown `item_type` is rejected with `400` and an "
        "`invalid_dictionary_type` error whose `detail.valid_types` lists "
        "the accepted values."
    ),
    responses={
        400: {
            "description": "Unknown item_type.",
            "content": {
                "application/json": {
                    "example": {
                        "detail": {
                            "code": "invalid_dictionary_type",
                            "message": (
                                "Invalid dictionary type: speciality. Valid: "
                                + ", ".join(sorted(VALID_TYPES))
                            ),
                            "valid_types": sorted(VALID_TYPES),
                        },
                        "code": "invalid_dictionary_type",
                    }
                }
            },
        }
    },
)
@limiter.limit(settings.public_api_rate_limit)
async def public_list_dictionaries(
    request: Request,
    item_type: str,
    skip: int = Query(0, ge=0),
    limit: int = Query(50, ge=1, le=100),
    api_key=Depends(_get_tenant_from_api_key),
    db: AsyncSession = Depends(get_db),
):
    # HRP-382: without this an integration with a typo in item_type got a
    # 200 and an empty page, indistinguishable from "the tenant has none".
    validate_item_type(item_type)
    rows, total = await _dictionary_items_page(
        db, api_key.tenant_id, item_type, skip, limit
    )
    return {
        "items": [
            {
                "id": str(i.id),
                "title": i.title,
                "description": i.description,
                "is_active": is_active,
            }
            for i, is_active in rows
        ],
        "total": total,
    }


# --- Batch write endpoints ---


@router.post("/v1/employees:batch", status_code=200)
@limiter.limit(settings.public_api_rate_limit)
async def public_batch_create_employees(
    request: Request,
    data: EmployeeBatchCreate,
    api_key=Depends(_get_tenant_from_api_key),
    db: AsyncSession = Depends(get_db),
):
    return await service.batch_create_employees(db, api_key.tenant_id, data.items)


@router.patch("/v1/employees:batch", status_code=200)
@limiter.limit(settings.public_api_rate_limit)
async def public_batch_update_employees(
    request: Request,
    data: EmployeeBatchUpdate,
    api_key=Depends(_get_tenant_from_api_key),
    db: AsyncSession = Depends(get_db),
):
    return await service.batch_update_employees(db, api_key.tenant_id, data.items)


@router.post("/v1/divisions:batch", status_code=200)
@limiter.limit(settings.public_api_rate_limit)
async def public_batch_create_divisions(
    request: Request,
    data: DivisionBatchCreate,
    api_key=Depends(_get_tenant_from_api_key),
    db: AsyncSession = Depends(get_db),
):
    return await service.batch_create_divisions(db, api_key.tenant_id, data.items)


@router.post("/v1/specializations:batch", status_code=200)
@limiter.limit(settings.public_api_rate_limit)
async def public_batch_create_specializations(
    request: Request,
    data: SpecializationBatchCreate,
    api_key=Depends(_get_tenant_from_api_key),
    db: AsyncSession = Depends(get_db),
):
    return await service.batch_create_specializations(db, api_key.tenant_id, data.items)


@router.post("/v1/grades:batch", status_code=200)
@limiter.limit(settings.public_api_rate_limit)
async def public_batch_create_grades(
    request: Request,
    data: GradeBatchCreate,
    api_key=Depends(_get_tenant_from_api_key),
    db: AsyncSession = Depends(get_db),
):
    return await service.batch_create_grades(db, api_key.tenant_id, data.items)


@router.post("/v1/assessments:batch", status_code=200)
@limiter.limit(settings.public_api_rate_limit)
async def public_batch_create_assessments(
    request: Request,
    data: AssessmentBatchCreate,
    api_key=Depends(_get_tenant_from_api_key),
    db: AsyncSession = Depends(get_db),
):
    return await service.batch_create_assessments(
        db, api_key.tenant_id, api_key.created_by, data
    )


@router.post("/v1/exams:batch", status_code=200)
@limiter.limit(settings.public_api_rate_limit)
async def public_batch_assign_exams(
    request: Request,
    data: ExamBatchAssign,
    api_key=Depends(_get_tenant_from_api_key),
    db: AsyncSession = Depends(get_db),
):
    return await service.batch_assign_exams(db, api_key.tenant_id, data)


# --- Run reports (HRP-1295) ---


# Failed run keys per client address. slowapi's per-key limit counts only
# a request whose key passed, so guessing is counted here. Decided after
# the lookup: a key that authenticates always passes - automation
# platforms send every tenant's bots from shared addresses, and one
# tenant's typo must not lock the others out.
RUN_KEY_FAILURES = parse("30/minute")
_FAILURES_SCOPE = "run-key-failures"
# While the counter's storage is away, said once per this many seconds.
_COUNTER_WARN_EVERY = 600.0
_counter_warned_at: float | None = None


def _address_bucket(ip: str | None) -> str:
    """The failure bucket of a client address: an IPv4 address as is, an
    IPv6 one by its /64 - one host picks any address inside it."""
    if not ip:
        return "unknown"
    try:
        address = ipaddress.ip_address(ip)
    except ValueError:
        return ip
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None:
            return str(address.ipv4_mapped)
        return str(ipaddress.ip_network(f"{address}/64", strict=False))
    return str(address)


def _failure_allowed(bucket: str) -> bool:
    """Count a failed key against the address; False once it is past the
    limit. The limiter's switch and storage hold for this count too: Redis
    away, nothing is refused - the per-key limit's fallback posture - and
    the log says so once in a while, not once per failed key."""
    global _counter_warned_at
    if not limiter.enabled:
        return True
    try:
        return limiter.limiter.hit(RUN_KEY_FAILURES, _FAILURES_SCOPE, bucket)
    except Exception:  # noqa: BLE001 - any storage failure, as slowapi itself
        now = time.monotonic()
        if _counter_warned_at is None or now - _counter_warned_at > _COUNTER_WARN_EVERY:
            _counter_warned_at = now
            logger.warning("run key failure counter unavailable; not counting")
        return True


def _count_failure(request: Request) -> None:
    """A key failed: past the address's limit the answer is 429."""
    if not _failure_allowed(_address_bucket(client_ip(request))):
        raise AppError("too_many_failed_attempts", status.HTTP_429_TOO_MANY_REQUESTS)


async def _authenticated_run_key(request: Request, raw: str, db: AsyncSession):
    """The run key, or None; a failure past the address's limit is 429."""
    key = await runs_service.authenticate_run_key(db, raw)
    if key is None:
        _count_failure(request)
    return key


async def _run_key(
    request: Request,
    x_api_key: str = Header(...),
    db: AsyncSession = Depends(get_db),
):
    """A bot's run key - never a public API key, which opens the rest of
    ``/v1`` and not this."""
    key = await _authenticated_run_key(request, x_api_key, db)
    if key is None:
        raise AppError("invalid_run_key", status.HTTP_401_UNAUTHORIZED)
    return key


def _runs_limit() -> str:
    """Read per request, like the setting is meant to be tuned."""
    return settings.public_api_runs_rate_limit


@router.post(
    RUNS_PATH,
    response_model=RunReportResult,
    summary="Report runs of a step",
    description=(
        "A bot reports how its runs of a process step ended. Authenticate "
        "with the bot's run key (`X-API-Key: hrpr_...`), issued on the "
        "Coverage page; a public API key is refused here.\n\n"
        "Counts only: `step_id`, `status` (`done` - the result went out, "
        "`handed_over` - a draft went to the person who accepts it, "
        "`escalated` - the input went to a person, `failed` - the run "
        "broke), `count` (1-10000, default 1), `finished_at` (default now; "
        "within the last 7 days) and your own `ref` of the run - a `ref` "
        "already reported by this bot for the step is counted under "
        "`duplicates`. Any other field is refused: never send the content "
        "you processed or any personal data.\n\n"
        "A batch is stored whole or not at all: `404 step_not_found` and "
        "`422 run_finished_at_out_of_range` name the element in "
        "`detail.index`.\n\n"
        "Rate-limited per bot key (`PUBLIC_API_RUNS_RATE_LIMIT`, "
        "60/minute and 5000/day by default) - a busy bot sends its runs in "
        "batches of up to 100 and, on `429`, waits and retries. Repeated "
        "failed keys from one "
        "address answer `429 too_many_failed_attempts` for a while."
    ),
)
@limiter.limit(_runs_limit)
async def public_report_runs(
    request: Request,
    data: RunReportBatch,
    key=Depends(_run_key),
    db: AsyncSession = Depends(get_db),
):
    return await runs_service.record_runs(db, key, data.runs)


# --- Skill library (HRP-1364) ---


SKILLS_PATH = "/v1/skills"


async def authenticated_library_key(
    request: Request, raw: str, db: AsyncSession
) -> APIKey:
    """The library key with this value; 401 for any other, 429 past the
    address's limit of failures."""
    key = await service.authenticate_library_key(db, raw)
    if key is None:
        _count_failure(request)
        raise AppError("invalid_api_key", status.HTTP_401_UNAUTHORIZED)
    return key


async def library_key(
    request: Request,
    # Optional in the schema: without it the answer is our 401, not a 422.
    x_api_key: str | None = Header(None),
    db: AsyncSession = Depends(get_db),
) -> APIKey:
    if not x_api_key:
        raise AppError("invalid_api_key", status.HTTP_401_UNAUTHORIZED)
    return await authenticated_library_key(request, x_api_key, db)


# One count per key for all six and the MCP server: reading a library is many
# short calls.
library_limit = limiter.shared_limit(
    settings.public_api_rate_limit, scope="skill-library"
)


def _library_skill(card: skills_service.SkillCard) -> dict:
    return {
        "id": card.skill.id,
        "name": card.skill.name,
        "title": card.skill.title,
        "source": card.skill.source,
        "process_id": card.process_id,
        "process_title": card.process_title,
        "step_id": card.step_id,
        "step_title": card.step_title,
        "step_position": card.step_position,
        "current_version": card.skill.current_version,
        "current_version_at": card.current_version_at,
    }


async def library_text(
    db: AsyncSession, key: APIKey, skill_id: uuid.UUID, number: int | None = None
) -> LibrarySkillVersionText:
    """A version, the current one without a number, as it is handed out."""
    visible_to = skills_access.visible_to_key()
    skill = await skills_service.get_skill(
        db, key.tenant_id, skill_id, visible_to=visible_to
    )
    version = await skills_service.get_version(
        db,
        key.tenant_id,
        skill_id,
        skill.current_version if number is None else number,
        visible_to=visible_to,
    )
    body = await skills_service.handed_out(
        db, key.tenant_id, skill.step_id, version.body
    )
    read = LibrarySkillVersion.model_validate(version)
    return LibrarySkillVersionText(**read.model_dump(), body=body)


@router.get(
    SKILLS_PATH,
    response_model=LibrarySkillList,
    summary="List the skills of the library",
    description=(
        "The skills whose Access is the whole company, without their texts, "
        "the latest changed first. `q` searches the title, the name, the "
        "process and the step; a process that is not open to the whole "
        "company is neither shown nor found."
    ),
)
@library_limit
async def public_list_skills(
    request: Request,
    q: SearchText = None,
    source: SkillSource | None = None,
    process_id: uuid.UUID | None = None,
    skip: SkipRows = 0,
    limit: int = Query(50, ge=1, le=100),
    key: APIKey = Depends(library_key),
    db: AsyncSession = Depends(get_db),
):
    cards, total = await skills_service.list_skills(
        db,
        key.tenant_id,
        visible_to=skills_access.visible_to_key(),
        process_visible_to=skills_access.process_visible_to_key(),
        q=q,
        source=source,
        process_id=process_id,
        skip=skip,
        limit=limit,
    )
    return {"items": [_library_skill(card) for card in cards], "total": total}


@router.get(
    SKILLS_PATH + "/{skill_id}",
    response_model=LibrarySkill,
    summary="One skill, without its text",
)
@library_limit
async def public_get_skill(
    request: Request,
    skill_id: uuid.UUID,
    key: APIKey = Depends(library_key),
    db: AsyncSession = Depends(get_db),
):
    return _library_skill(
        await skills_service.get_card(
            db,
            key.tenant_id,
            skill_id,
            visible_to=skills_access.visible_to_key(),
            process_visible_to=skills_access.process_visible_to_key(),
        )
    )


@router.get(
    SKILLS_PATH + "/{skill_id}/skill.md",
    response_class=Response,
    summary="The current SKILL.md",
)
@library_limit
async def public_download_skill(
    request: Request,
    skill_id: uuid.UUID,
    key: APIKey = Depends(library_key),
    db: AsyncSession = Depends(get_db),
):
    return skill_file((await library_text(db, key, skill_id)).body)


@router.get(
    SKILLS_PATH + "/{skill_id}/versions",
    response_model=list[LibrarySkillVersion],
    summary="The versions of a skill, the current one first, without their texts",
)
@library_limit
async def public_list_skill_versions(
    request: Request,
    skill_id: uuid.UUID,
    key: APIKey = Depends(library_key),
    db: AsyncSession = Depends(get_db),
):
    return await skills_service.list_versions(
        db, key.tenant_id, skill_id, visible_to=skills_access.visible_to_key()
    )


@router.get(
    SKILLS_PATH + "/{skill_id}/versions/{version}",
    response_model=LibrarySkillVersionText,
    summary="One version with its text",
)
@library_limit
async def public_get_skill_version(
    request: Request,
    skill_id: uuid.UUID,
    version: VersionNumber,
    key: APIKey = Depends(library_key),
    db: AsyncSession = Depends(get_db),
):
    return await library_text(db, key, skill_id, version)


@router.get(
    SKILLS_PATH + "/{skill_id}/versions/{version}/skill.md",
    response_class=Response,
    summary="The SKILL.md of one version",
)
@library_limit
async def public_download_skill_version(
    request: Request,
    skill_id: uuid.UUID,
    version: VersionNumber,
    key: APIKey = Depends(library_key),
    db: AsyncSession = Depends(get_db),
):
    return skill_file((await library_text(db, key, skill_id, version)).body)


# --- OpenAPI spec ---


SpecReader = Literal["run", "library", "full"]


async def _spec_reader(
    request: Request,
    x_api_key: str = Header(...),
    db: AsyncSession = Depends(get_db),
) -> SpecReader:
    """Whose key reads the spec: a bot's run key - a bot imports it as a
    Custom GPT Action -, a skill library key or a public API key."""
    if x_api_key.startswith(RUN_KEY_PREFIX):
        if await _authenticated_run_key(request, x_api_key, db) is None:
            raise AppError("invalid_api_key", status.HTTP_401_UNAUTHORIZED)
        return "run"
    if x_api_key.startswith(service.LIBRARY_KEY_PREFIX):
        await authenticated_library_key(request, x_api_key, db)
        return "library"
    if await service.authenticate_api_key(db, x_api_key) is not None:
        return "full"
    raise AppError("invalid_api_key", status.HTTP_401_UNAUTHORIZED)


@router.get("/v1/openapi.json")
@limiter.limit(settings.public_api_rate_limit)
async def public_openapi_spec(
    request: Request,
    reader: SpecReader = Depends(_spec_reader),
):
    """Return OpenAPI spec filtered to Public API v1 endpoints only - and of
    those, to the ones the key opens: the run report for a bot's run key, the
    skill library for its key, the rest for a public API key."""
    from fastapi.openapi.utils import get_openapi

    # Built from the kept routes alone, so ``components`` holds exactly the
    # schemas their paths use - a bot's spec carries nothing of the rest.
    def opens(path: str) -> bool:
        if reader == "run":
            return path.endswith(RUNS_PATH)
        in_library = f"{path}/".startswith(f"/api{SKILLS_PATH}/")
        return in_library if reader == "library" else not in_library

    kept = [
        route
        for route in request.app.routes
        if "/v1/" in (path := getattr(route, "path", "")) and opens(path)
    ]
    full_schema = get_openapi(
        title=f"{settings.brand_name} Public API",
        version="1.0.0",
        description=f"{settings.brand_name} Public API for external integrations. Authenticate with X-API-Key header.",
        routes=kept,
    )
    # The paths carry ``/api``; an Action importer needs the host too.
    full_schema["servers"] = [{"url": frontend_url()}]
    if reader == "library":
        full_schema["info"]["description"] = (
            "Read-only access to the company's library of bot skills "
            "(`SKILL.md` files).\n\n"
            "## Authentication\n"
            "Pass a library key (`hrps_...`) via the `X-API-Key` header. An "
            "admin creates it on the API keys page. It reads the skills whose "
            "Access is the whole company and opens nothing else of the API.\n\n"
            "## Rate Limiting\n"
            f"{settings.public_api_rate_limit} per key, the `/v1/skills` "
            'endpoints together with the MCP server; past it, `429` with `{"error": "Rate limit exceeded: '
            '..."}`.\n\n'
            "## Errors\n"
            "An error carries a stable top-level `code` and a human-readable "
            "`detail`: `401 invalid_api_key` for a missing, unknown or revoked "
            "key; `404 bot_skill_not_found` for a skill or a version that does "
            "not exist, was deleted or is not open to the whole company; `429 "
            "too_many_failed_attempts` for repeated failed keys from one "
            "address. A parameter that fails validation answers `422` with no "
            "`code`; its `detail` is a list of objects with `loc`, `msg` and "
            "`type`."
        )
        # Optional in the route only, for a missing key to answer 401: a
        # client generated from here must ask for it.
        for path in full_schema["paths"].values():
            for param in path["get"]["parameters"]:
                if param["name"].lower() == "x-api-key":
                    param["required"] = True
                    param["schema"] = {"type": "string"}
        return full_schema
    full_schema["info"]["title"] = f"{settings.brand_name} Public API"
    full_schema["info"]["description"] = (
        f"{settings.brand_name} Public API for external integrations.\n\n"
        "## Authentication\n"
        "All endpoints require an API key passed via the `X-API-Key` header.\n"
        f"API keys can be created by tenant admins via the {settings.brand_name} dashboard.\n"
        "The skill library (`/v1/skills`) opens with a key of its own, which "
        "gets its own specification here.\n\n"
        "## Rate Limiting\n"
        f"All endpoints are rate-limited to {settings.public_api_rate_limit} per API key; "
        f"bot run reports (`/v1/runs`) to {settings.public_api_runs_rate_limit} "
        "per bot key.\n\n"
        "## Batch Operations\n"
        f"Batch endpoints accept up to {settings.public_api_batch_max_items} items per request.\n"
        "Responses include per-item results with partial success support.\n\n"
        # HRP-583 (c): the one object-shaped detail is documented, not
        # unified - integrations already read ``detail.valid_types``.
        "## Errors\n"
        "An error the API itself raises carries a stable top-level `code` to "
        "branch on and a `detail` with a human-readable message, which may be "
        "localised and must not be parsed. `detail` is a string, except for "
        "`invalid_dictionary_type`: there it is an object with `code`, "
        "`message` and `valid_types`, the accepted dictionary types; and "
        "on `/v1/runs`, `step_not_found` (404) and "
        "`run_finished_at_out_of_range` (422): an object with `code`, "
        "`message` and `index`, the element of the batch at fault. Repeated "
        "failed run keys from one address answer `429` "
        "`too_many_failed_attempts`, with a `code`.\n\n"
        "Two responses come from the framework and have no `code`:\n"
        "- `422` - a parameter or body that fails validation (pagination out "
        "of range, a malformed batch, a missing `X-API-Key` header): `detail` "
        "is a list of objects with `loc`, `msg` and `type`.\n"
        "- `429` - the rate limit is exceeded: the body is "
        '`{"error": "Rate limit exceeded: ..."}`.'
    )

    return full_schema

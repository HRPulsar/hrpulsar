"""HRP-1357: a default stage nobody renamed reads in the reader's language.

The seed writes default stage names once, in the tenant's locale (HRP-781),
but one workspace has readers in several languages. ``stage_display_name``
is the one rule every reader goes through: a default code still named as
some catalog names it is translated, anything else is the company's own
wording and stays as stored. The API takes the language from the request,
emails from the recipient, the XLSX report from whoever asked for it.
"""

from __future__ import annotations

import io
import json
import uuid
from pathlib import Path
from unittest.mock import patch

import pytest
from app.config import settings
from app.core import events
from app.core.i18n import request_locale
from app.modules.notification.models import Notification, NotificationTemplate
from app.modules.recruitment import notifications as recruitment_notifications
from app.modules.recruitment import service, vacancy_service
from app.modules.recruitment.common import (
    DEFAULT_RECRUITMENT_STAGES,
    stage_display_name,
)
from app.modules.recruitment.models import VacancyStage
from app.modules.recruitment.schemas import (
    CandidateCreate,
    CandidateVacancyCreate,
    VacancyCreate,
    VacancyProfileUpdate,
)
from httpx import AsyncClient
from openpyxl import load_workbook
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession


@pytest.fixture
def locales_de_en(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "available_locales", "de,en")
    monkeypatch.setattr(settings, "default_locale", "en")


# ---------------------------------------------------------------------------
# The rule
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("code", "stored", "locale", "shown"),
    [
        # Untouched, seeded in en: reads in the reader's language.
        ("screening", "Screening", "de", "Vorauswahl"),
        ("screening", "Screening", "en", "Screening"),
        # Untouched, seeded in de: the same stage for an en reader.
        ("screening", "Vorauswahl", "en", "Screening"),
        ("offer_accepted", "Angebot angenommen", "en", "Offer accepted"),
        # Renamed: the company's word, in every language.
        ("screening", "Phone screen", "de", "Phone screen"),
        ("screening", "screening", "de", "screening"),
        # Another default's name on this code is a rename too.
        ("screening", "Offer", "de", "Offer"),
        # A stage of the company's own code, even under a default name.
        ("culture_fit", "Screening", "de", "Screening"),
        (None, "Screening", "de", "Screening"),
    ],
)
def test_rule(code: str | None, stored: str, locale: str, shown: str) -> None:
    assert stage_display_name(code, stored, locale) == shown


def test_rule_defaults_to_the_request_locale(locales_de_en: None) -> None:
    token = request_locale.set("de")
    try:
        assert stage_display_name("hired", "Hired") == "Eingestellt"
    finally:
        request_locale.reset(token)
    # Outside a request: the deployment default.
    assert stage_display_name("hired", "Eingestellt") == "Hired"


def test_every_core_catalog_is_recognised() -> None:
    """A tenant seeded in any shipped language reads its stages in another:
    a catalog added to app/i18n later is picked up without a code change
    (the ee catalogs: tests/unit/ee/test_hrp1357_stage_names_ru.py)."""
    catalogs = sorted((Path(__file__).resolve().parents[2] / "app/i18n").glob("*.json"))
    assert {"en", "de"} <= {path.stem for path in catalogs}
    for path in catalogs:
        names = json.loads(path.read_text(encoding="utf-8"))["recruitment"]["stage"]
        for code, en_name, *_ in DEFAULT_RECRUITMENT_STAGES:
            assert stage_display_name(code, names[code], "en") == en_name, path.stem


# ---------------------------------------------------------------------------
# API: the request's language
# ---------------------------------------------------------------------------


async def _vacancy_with_candidate(db: AsyncSession, tenant, user) -> uuid.UUID:
    """A vacancy on the tenant default funnel (seeded in en) with one
    candidate, who lands on "New"."""
    await vacancy_service.seed_default_recruitment_stages(db, tenant.id)
    # The tenant's own "New" by id: a system stage (tenant_id NULL) another
    # test leaves in the shared DB would otherwise be the first stage.
    new_stage_id = await db.scalar(
        select(VacancyStage.id).where(
            VacancyStage.tenant_id == tenant.id,
            VacancyStage.vacancy_id.is_(None),
            VacancyStage.code == "new",
        )
    )
    vacancy = await service.create_vacancy(
        db, tenant.id, user.id, VacancyCreate(title=f"V {uuid.uuid4().hex[:5]}")
    )
    vacancy_id = uuid.UUID(str(vacancy["id"]))
    candidate = await service.create_candidate(
        db,
        tenant.id,
        user.id,
        CandidateCreate(
            first_name="Ada",
            last_name=f"L{uuid.uuid4().hex[:4]}",
            email=f"{uuid.uuid4().hex[:6]}@example.com",
        ),
    )
    await service.attach_candidate(
        db,
        tenant.id,
        user.id,
        CandidateVacancyCreate(
            candidate_id=uuid.UUID(str(candidate["id"])),
            vacancy_id=vacancy_id,
            stage_id=new_stage_id,
        ),
    )
    return vacancy_id


async def _funnel(client: AsyncClient, vacancy_id: uuid.UUID, lang: str) -> dict:
    resp = await client.get(
        f"/api/recruitment/vacancies/{vacancy_id}/funnel-stages",
        headers={"Accept-Language": lang},
    )
    assert resp.status_code == 200, resp.text
    return {s["code"]: s for s in resp.json()}


async def test_api_names_untouched_stages_in_the_request_language(
    auth_client: AsyncClient, db: AsyncSession, tenant, user, locales_de_en
) -> None:
    vacancy_id = await _vacancy_with_candidate(db, tenant, user)

    en = await _funnel(auth_client, vacancy_id, "en")
    de = await _funnel(auth_client, vacancy_id, "de")
    assert en["screening"]["name"] == "Screening"
    assert de["screening"]["name"] == "Vorauswahl"
    assert de["withdrew"]["name"] == "Zurückgezogen"

    # The candidates table (Decisions / Funnel) and the plain list.
    rows = await auth_client.get(
        f"/api/recruitment/vacancies/{vacancy_id}/candidates/enriched",
        headers={"Accept-Language": "de"},
    )
    assert rows.status_code == 200, rows.text
    assert [r["stage"]["name"] for r in rows.json()] == ["Neu"]
    rows = await auth_client.get(
        f"/api/recruitment/vacancies/{vacancy_id}/candidates",
        headers={"Accept-Language": "de"},
    )
    assert rows.status_code == 200, rows.text
    items = rows.json()["items"]
    assert [r["stage_name"] for r in items] == ["Neu"]

    # The candidate card's applications.
    card = await auth_client.get(
        f"/api/recruitment/candidates/{items[0]['candidate_id']}/card",
        headers={"Accept-Language": "de"},
    )
    assert card.status_code == 200, card.text
    assert [a["stage_name"] for a in card.json()["vacancy_applications"]] == ["Neu"]

    analytics = await auth_client.get(
        f"/api/recruitment/vacancies/{vacancy_id}/analytics",
        headers={"Accept-Language": "de"},
    )
    assert analytics.status_code == 200, analytics.text
    body = analytics.json()
    # The stage the candidate is on (a leftover system stage may sort first).
    assert [f["stage_name"] for f in body["funnel"] if f["candidate_count"]] == ["Neu"]
    assert body["positive_stage_names"] == ["Eingestellt", "Probezeit bestanden"]

    # The Assessments tab (and its canvas) - the matrix candidates; the
    # matrix needs the vacancy's competences.
    await service.save_profile(
        db,
        tenant.id,
        vacancy_id,
        VacancyProfileUpdate(
            profile_data={
                "competences": [{"id": "python", "name": "Python", "group": "Hard"}]
            }
        ),
    )
    matrix = await auth_client.get(
        f"/api/recruitment/vacancies/{vacancy_id}/assessment-matrix",
        headers={"Accept-Language": "de"},
    )
    assert matrix.status_code == 200, matrix.text
    assert [c["stage_name"] for c in matrix.json()["candidates"]] == ["Neu"]


async def test_stage_lists_and_new_stages_in_the_request_language(
    auth_client: AsyncClient, db: AsyncSession, tenant, user, locales_de_en
) -> None:
    """Every stage endpoint: create (tenant and vacancy level) and both
    lists. The tenant starts with no stages, so the codes are free."""
    de = {"Accept-Language": "de"}
    resp = await auth_client.post(
        "/api/recruitment/stages",
        json={"name": "Offer accepted", "code": "offer_accepted", "sort_order": 65},
        headers=de,
    )
    assert resp.status_code == 201, resp.text
    assert resp.json()["name"] == "Angebot angenommen"

    vacancy = await service.create_vacancy(
        db, tenant.id, user.id, VacancyCreate(title=f"V {uuid.uuid4().hex[:5]}")
    )
    resp = await auth_client.post(
        f"/api/recruitment/vacancies/{vacancy['id']}/stages",
        json={"name": "Hired", "code": "hired", "is_terminal": True},
        headers=de,
    )
    assert resp.status_code == 201, resp.text
    assert resp.json()["name"] == "Eingestellt"

    for path in ("/api/recruitment/stages", "/api/recruitment/recruitment-stages"):
        resp = await auth_client.get(path, headers=de)
        assert resp.status_code == 200, resp.text
        # Only this tenant's stages: system stages (tenant_id NULL) other
        # tests commit stay in the shared test DB.
        own = [s["name"] for s in resp.json() if s["tenant_id"] == str(tenant.id)]
        assert own == ["Angebot angenommen"], path
    resp = await auth_client.get(
        "/api/recruitment/stages", params={"vacancy_id": vacancy["id"]}, headers=de
    )
    assert "Eingestellt" in [s["name"] for s in resp.json()]


async def test_saving_the_shown_name_keeps_the_stage_untouched(
    auth_client: AsyncClient, db: AsyncSession, tenant, user, locales_de_en
) -> None:
    """Management shows the translated name; saving it unchanged is not a
    rename, and a real rename reads as typed in every language."""
    vacancy_id = await _vacancy_with_candidate(db, tenant, user)
    screening = (await _funnel(auth_client, vacancy_id, "de"))["screening"]

    resp = await auth_client.put(
        f"/api/recruitment/stages/{screening['id']}",
        json={"name": screening["name"]},
        headers={"Accept-Language": "de"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["name"] == "Vorauswahl"
    assert (await _funnel(auth_client, vacancy_id, "en"))["screening"]["name"] == (
        "Screening"
    )

    resp = await auth_client.put(
        f"/api/recruitment/stages/{screening['id']}",
        json={"name": "Phone screen"},
        headers={"Accept-Language": "de"},
    )
    assert resp.json()["name"] == "Phone screen"
    for lang in ("en", "de"):
        funnel = await _funnel(auth_client, vacancy_id, lang)
        assert funnel["screening"]["name"] == "Phone screen"


async def test_vacancy_funnel_saved_from_the_drawer_stays_untouched(
    auth_client: AsyncClient, db: AsyncSession, tenant, user, locales_de_en
) -> None:
    """The stage drawer copies the shown (de) names into a per-vacancy
    funnel; an en reader still gets them in English."""
    vacancy_id = await _vacancy_with_candidate(db, tenant, user)
    shown = await _funnel(auth_client, vacancy_id, "de")
    stages = [
        {
            "id": None,
            "name": s["name"],
            "code": s["code"],
            "sort_order": i,
            "stage_type": s["stage_type"],
            "color": s["color"],
        }
        for i, s in enumerate(sorted(shown.values(), key=lambda s: s["sort_order"]))
    ]
    resp = await auth_client.put(
        f"/api/recruitment/vacancies/{vacancy_id}/funnel-stages",
        json={"stages": stages},
        headers={"Accept-Language": "de"},
    )
    assert resp.status_code == 200, resp.text
    en = await _funnel(auth_client, vacancy_id, "en")
    assert all(s["vacancy_id"] for s in en.values())
    assert en["tech_interview"]["name"] == "Tech interview"


# ---------------------------------------------------------------------------
# Email: the recipient's language
# ---------------------------------------------------------------------------


async def test_stage_change_mail_names_the_stage_in_each_recipients_language(
    db: AsyncSession, tenant, user, locales_de_en, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.modules.auth.models import User

    class _Session:
        async def __aenter__(self) -> AsyncSession:
            return db

        async def __aexit__(self, *exc: object) -> None:
            return None

    monkeypatch.setattr("app.database.async_session", lambda: _Session())
    code = "recruitment.candidate_stage_changed"
    if (
        await db.execute(
            select(NotificationTemplate).where(
                NotificationTemplate.code == code, NotificationTemplate.locale == "en"
            )
        )
    ).scalar_one_or_none() is None:
        db.add(
            NotificationTemplate(
                code=code,
                subject_template="Stage change",
                body_template="x",
                notification_type="email",
            )
        )
    colleague = User(
        email=f"en-{uuid.uuid4().hex[:8]}@test.com",
        password_hash="x",
        first_name="En",
        last_name="Reader",
        tenant_id=tenant.id,
        language="en",
    )
    db.add(colleague)
    user.language = "de"
    await db.commit()

    original = events._handlers.copy()
    events._handlers.clear()
    recruitment_notifications.register()
    sent: list[tuple[str, str]] = []
    try:
        with (
            patch(
                "app.modules.notification.service.render_db_template",
                side_effect=lambda tpl, ctx: (ctx["stage_name"], "x"),
            ),
            patch(
                "app.modules.notification.service.enqueue_email",
                side_effect=lambda to, subject, *a, **k: sent.append((to, subject)),
            ),
        ):
            await events.publish(
                "recruitment.candidate.stage_changed",
                {
                    "tenant_id": str(tenant.id),
                    "cv_id": str(uuid.uuid4()),
                    "stage_name": "Screening",
                    "stage_code": "screening",
                    "owner_id": str(user.id),
                    "attached_by_id": str(colleague.id),
                    "actor_id": None,
                },
            )
    finally:
        events._handlers.clear()
        events._handlers.update(original)

    assert sorted(sent) == sorted(
        [(user.email, "Vorauswahl"), (colleague.email, "Screening")]
    )
    rows = (
        (
            await db.execute(
                select(Notification).where(
                    Notification.recipient_id.in_([user.id, colleague.id])
                )
            )
        )
        .scalars()
        .all()
    )
    assert {r.recipient_id: r.context["stage_name"] for r in rows} == {
        user.id: "Vorauswahl",
        colleague.id: "Screening",
    }


# ---------------------------------------------------------------------------
# XLSX report: the language the requester saw the screen in
# ---------------------------------------------------------------------------


async def _render_report(
    client: AsyncClient,
    db: AsyncSession,
    tenant,
    vacancy_id: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
    *,
    lang: str,
    keep_locale: bool = True,
) -> str:
    """Ask for the report through the API in ``lang``, render it, return the
    Detail sheet's subtitle (position | stage | date)."""
    from app.modules.recruitment.models import ConsolidatedReport
    from app.modules.recruitment.tasks import generate_report_task

    from tests.conftest import TEST_DB_URL

    monkeypatch.setattr(settings, "database_url", TEST_DB_URL)
    with patch(
        "app.modules.recruitment.tasks.generate_report_task.delay"
    ) as mock_delay:
        mock_delay.return_value.id = "tid"
        resp = await client.post(
            f"/api/recruitment/vacancies/{vacancy_id}/reports",
            json={"sections": ["detailed_analysis"]},
            headers={"Accept-Language": lang},
        )
    assert resp.status_code == 202, resp.text
    export_id = resp.json()["export_id"]
    if not keep_locale:
        # A row queued before HRP-1357 carries no locale.
        export = await db.get(ConsolidatedReport, uuid.UUID(export_id))
        export.report_data = {"audience": "recruiter"}
        await db.commit()

    captured: dict[str, bytes] = {}

    def _fake_upload(data: bytes, path: str, content_type: str) -> str:
        captured["bytes"] = data
        return f"http://example/{path}"

    monkeypatch.setattr("app.core.s3.upload_file", _fake_upload, raising=True)
    monkeypatch.setattr("app.core.s3.get_s3_client", lambda: None, raising=True)

    result = generate_report_task.run(str(export_id), str(tenant.id))
    assert result["status"] == "completed", result
    ws = load_workbook(io.BytesIO(captured["bytes"])).worksheets[0]
    return ws.cell(row=3, column=1).value


async def test_report_names_the_stage_in_the_language_of_the_screen(
    auth_client: AsyncClient,
    db: AsyncSession,
    tenant,
    user,
    locales_de_en,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An invited colleague has no account language and the tenant no
    default: the report follows the language the request came in."""
    assert user.language is None and tenant.default_locale is None
    vacancy_id = await _vacancy_with_candidate(db, tenant, user)
    subtitle = await _render_report(
        auth_client, db, tenant, vacancy_id, monkeypatch, lang="de"
    )
    assert "Neu" in subtitle.split(" | "), subtitle


async def test_report_without_a_stored_locale_takes_the_account_language(
    auth_client: AsyncClient,
    db: AsyncSession,
    tenant,
    user,
    locales_de_en,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    vacancy_id = await _vacancy_with_candidate(db, tenant, user)
    user.language = "de"
    await db.commit()
    subtitle = await _render_report(
        auth_client, db, tenant, vacancy_id, monkeypatch, lang="en", keep_locale=False
    )
    assert "Neu" in subtitle.split(" | "), subtitle

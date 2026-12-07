"""HRP-1290: catalog v1.2 - P14 "Generating images, video or audio from a
brief" and the AI role Media generation over P1 + P14.

P14 is a draft capability in scope, so a media step lands in "AI drafts, a
person checks" with its own role instead of in Nobody yet or under the P13
taste rounds. The catalog version moves to v1.2; what was made against v1.1
keeps working. The competence mapping prompt moves to ``v2map.v9`` (Maxim,
05.12), so AI-suggested competences are re-mapped once and people get P14.
"""

from __future__ import annotations

import importlib.util
import uuid
from pathlib import Path

import pytest
import sqlalchemy as sa
from app.modules.ai_workforce import pack_data, skill_templates
from app.modules.ai_workforce import service as agents_service
from app.modules.primitives import catalog_data, conventions, mapping_service
from app.modules.work import _examples, coverage, prompts, skills
from app.modules.work.models import WorkContainer, WorkStepSkill

from tests.unit.test_coverage_matching import _container, _step
from tests.unit.test_coverage_matching import no_mapping_enqueue as _quiet
from tests.unit.test_coverage_matching import seeded as _seeded
from tests.unit.test_schema_drift import migrated_engine as _migrated_engine

no_mapping_enqueue = _quiet
seeded = _seeded
migrated_engine = _migrated_engine

ROWS = {r["code"]: r for r in catalog_data.PRIMITIVES}
MIGRATION = (
    Path(__file__).resolve().parents[2]
    / "migrations"
    / "versions"
    / "hrp1290media_media_generation.py"
)


def test_p14_is_a_draft_capability_in_scope_added_in_v1_2():
    assert catalog_data.CATALOG_VERSION == "v1.2"
    p14 = ROWS["P14"]
    assert p14["title_en"] == "Generating images, video or audio from a brief"
    assert p14["kind"] == "cognitive"
    assert p14["ai_verdict"] == "draft"
    assert p14["introduced_in"] == "v1.2"
    # After P13, before the boundary codes - the order a reader sees.
    assert ROWS["P13"]["sort_index"] < p14["sort_index"] < ROWS["B1"]["sort_index"]


def test_media_role_is_an_acceptance_role_over_p1_and_p14():
    pack = next(p for p in pack_data.PACKS if p["code"] == "media_generation")
    assert pack["title_en"] == "Media generation"
    assert set(pack["primitives"]) == {"P1", "P14"}
    assert "media_generation" in skill_templates.ACCEPTANCE_PACKS
    text = skill_templates.skeleton_for("media_generation")
    assert "## Acceptance by a human" in text
    focus = text.split("## Focus\n", 1)[1].split("\n## ", 1)[0]
    for word in ("brief", "format", "brand", "rights", "published"):
        assert word in focus, word


async def test_pack_for_a_media_step(db, seeded):
    packs = await agents_service.list_packs(db, uuid.uuid4())
    for codes in ({"P14"}, {"P1", "P14"}):
        assert skills.pack_for_step(codes, packs)["code"] == "media_generation"
    # The taste rounds stay without a role: P13 is not in the media role.
    assert skills.pack_for_step({"P13"}, packs) is None


async def test_a_media_step_takes_the_media_role_in_the_review_lane(
    db, tenant, user, seeded
):
    c = await _container(db, tenant, user, title="Launch campaign")
    step = await _step(db, tenant, c, ["P1", "P14"], title="Key visuals")
    result = await coverage.compute(db, tenant.id, c.id)
    row = next(s for s in result["steps"] if s["step_id"] == step["id"])
    assert row["in_scope"] is True
    assert row["verdict"] == "agent"
    assert row["mode"] == "draft_then_review"
    assert row["agent"]["pack_code"] == "media_generation"


async def test_a_v1_1_step_with_a_ready_skill_still_reads_and_downloads(
    db, tenant, user, seeded, auth_client
):
    """A breakdown accepted and an instruction written against v1.1 are not
    re-pinned by the catalog bump: the screen, the dialog and the download
    keep serving them as they are."""
    c = await _container(db, tenant, user, title="Month-end close")
    step = await _step(db, tenant, c, ["P1", "P5"], title="Write the summary")
    container = await db.get(WorkContainer, c.id)
    container.catalog_version = "v1.1"
    content = "---\nname: write-the-summary\n---\n\n# Write the summary\n"
    db.add(
        WorkStepSkill(
            tenant_id=tenant.id,
            step_id=step["id"],
            catalog_version="v1.1",
            status="ready",
            skill_name="write-the-summary",
            content=content,
        )
    )
    await db.commit()

    res = await auth_client.get(f"/api/work/steps/{step['id']}/skill")
    assert res.status_code == 200, res.text
    assert res.json()["content"] == content
    res = await auth_client.get(f"/api/work/steps/{step['id']}/skill/download")
    assert res.status_code == 200
    assert res.text == content
    result = await coverage.compute(db, tenant.id, c.id)
    assert result["steps"][0]["skill_status"] == "ready"
    await db.refresh(container)
    assert container.catalog_version == "v1.1"


def test_both_prompts_know_p14_and_their_versions_moved():
    system = prompts.build_system_prompt(catalog_data.PRIMITIVES)
    assert "- P14 - Generating images, video or audio from a brief." in system
    rules = conventions.render_rules()
    assert "- P14: assign if " in rules
    assert any("P14" in codes for codes, _q in conventions.BOUNDARIES)
    # One few-shot step shows the code.
    assert any(
        "P14" in step["primitives"]
        for _q, answer in _examples.EXAMPLES
        for step in answer["steps"]
    )
    assert prompts.PROMPT_VERSION == "v2work.v15"
    # Decision of 05.12: re-map AI-suggested competences once for P14.
    assert mapping_service.PROMPT_VERSION == "v2map.v9"


def test_the_neighbours_of_p14_point_back_to_it():
    """The not-when of a code names the neighbour that takes the case, so
    media made from a brief is sent to P14 from text, artifact and taste."""
    for code in ("P5", "P9", "P13"):
        assert "(P14)" in conventions.CONVENTIONS[code].not_when, code
    # "Draw the illustrations for the catalog" is P14: the drawing P9 means
    # is a technical one, in every text the model and the client read.
    p9 = conventions.CONVENTIONS["P9"]
    assert p9.definition.startswith("A technical drawing, ")
    assert "a technical drawing" in p9.assign_if
    assert "a drawing" not in conventions.render_rules().replace(
        "a technical drawing", ""
    )


def _migration():
    spec = importlib.util.spec_from_file_location(MIGRATION.stem, MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _catalog_state(conn) -> tuple:
    p14 = conn.execute(
        sa.text("SELECT count(*) FROM primitives WHERE code = 'P14'")
    ).scalar_one()
    pack = conn.execute(
        sa.text(
            "SELECT array_agg(pr.code ORDER BY pr.code) FROM ai_agent_packs p "
            "JOIN ai_agent_pack_primitives pp ON pp.pack_id = p.id "
            "JOIN primitives pr ON pr.id = pp.primitive_id "
            "WHERE p.code = 'media_generation' AND p.tenant_id IS NULL"
        )
    ).scalar_one()
    order = conn.execute(
        sa.text("SELECT code FROM primitives ORDER BY sort_index, code")
    ).scalars()
    p9 = conn.execute(
        sa.text("SELECT scope_en FROM primitives WHERE code = 'P9'")
    ).scalar_one()
    return p14, pack, list(order), p9.split(",")[0]


@pytest.mark.migrations
def test_migration_removes_p14_and_the_role_and_brings_them_back(migrated_engine):
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    mig = _migration()
    v12 = [r["code"] for r in catalog_data.PRIMITIVES]
    v11 = [c for c in v12 if c != "P14"]
    with migrated_engine.connect() as conn:
        tx = conn.begin()
        try:
            # A fresh install seeds v1.2 through v2prim01 and v2agnt01.
            assert _catalog_state(conn) == (
                1,
                ["P1", "P14"],
                v12,
                "A technical drawing",
            )
            # A step that carries P14 and is put on the media role by hand:
            # both links must not stop the downgrade.
            tenant = conn.execute(
                sa.text(
                    "INSERT INTO tenants (name, slug) VALUES ('M', 'm-hrp1290') "
                    "RETURNING id"
                )
            ).scalar_one()
            container = conn.execute(
                sa.text(
                    "INSERT INTO work_containers (tenant_id, type, title, "
                    "catalog_version) VALUES (:t, 'process', 'Launch', 'v1.2') "
                    "RETURNING id"
                ),
                {"t": tenant},
            ).scalar_one()
            step = conn.execute(
                sa.text(
                    "INSERT INTO work_steps (tenant_id, container_id, position, "
                    "title, manual_pack_id) SELECT :t, :c, 0, 'Key visuals', id "
                    "FROM ai_agent_packs WHERE code = 'media_generation' "
                    "AND tenant_id IS NULL RETURNING id"
                ),
                {"t": tenant, "c": container},
            ).scalar_one()
            conn.execute(
                sa.text(
                    "INSERT INTO work_step_primitives (tenant_id, step_id, "
                    "primitive_id, source) SELECT :t, :s, id, 'tenant_edited' "
                    "FROM primitives WHERE code = 'P14'"
                ),
                {"t": tenant, "s": step},
            )
            with Operations.context(MigrationContext.configure(conn)):
                mig.downgrade()
                assert _catalog_state(conn) == (0, None, v11, "A drawing")
                assert (
                    conn.execute(
                        sa.text("SELECT manual_pack_id FROM work_steps WHERE id = :s"),
                        {"s": step},
                    ).scalar_one()
                    is None
                )
                mig.upgrade()
            # An upgraded install gets what a fresh one seeds.
            assert _catalog_state(conn) == (
                1,
                ["P1", "P14"],
                v12,
                "A technical drawing",
            )
        finally:
            tx.rollback()

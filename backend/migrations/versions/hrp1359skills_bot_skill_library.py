"""HRP-1359: the library of ``SKILL.md`` files - ``bot_skills``,
``bot_skill_versions``, ``bot_skill_access_rules`` - and every bot
instruction that exists today as version 1 of a skill.

A step's instruction with a text becomes a skill whatever its status: a
failed or a running regeneration leaves the last working file in place, but
the row then names whoever started that run, so the version has no author.
The skill keeps its links to the process and the step and copies the owner,
the visibility and the access rules of the process. Two instructions of a
tenant with one name: the first generated keeps it, the others get ``-2``,
``-3``..., and the ``name:`` line of their file follows - in quotes where
YAML would read the bare name as a number, a date or a boolean. Running the
copy again adds nothing: a step that has or had a skill is passed by.
``work_step_skills`` is only read.

Until now the texts were read through Coverage alone, so whoever the tenant's
matrix closes that section to stays without them: its ``none`` cells and its
hidden flag are copied to the new ``bot-skills`` section. The levels above
``none`` are not: they would add nothing there. From then on the two sections
are set apart from each other.

Downgrade takes the ``bot-skills`` rows of the matrix away and drops the three tables with everything in them - uploaded skills
and the versions written after the upgrade included; the next upgrade starts
again from the text that lies on the step.

Revision ID: hrp1359skills
Revises: hrp1324code
Create Date: 2026-12-29

"""

import json
import re
import uuid
from collections.abc import Sequence

import sqlalchemy as sa
import yaml
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "hrp1359skills"
down_revision: str | Sequence[str] | None = "hrp1324code"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NAME_MAX = 100
# The Agent Skills format's limit on ``name``: a numbered name keeps it, as
# ``_free_name`` of ``bot_skills.service`` does.
FILE_NAME_MAX = 64
# A row with no name; ``slugify`` of Coverage falls back to the same.
NO_NAME = "step-skill"

FRONTMATTER = re.compile(r"\A---\r?\n(?:.*?\n)??---\r?(?:\n|\Z)", re.DOTALL)
NAME_LINE = re.compile(r"^name:[^\r\n]*", re.MULTILINE)

INSTRUCTIONS = """
SELECT k.tenant_id, k.step_id, k.skill_name, k.content,
       CASE WHEN k.status = 'ready' THEN k.generated_by_id END AS author_id,
       COALESCE(k.generated_at, k.updated_at) AS made_at,
       s.title, s.container_id, c.owner_id, c.visibility
  FROM work_step_skills k
  JOIN work_steps s ON s.id = k.step_id
  JOIN work_containers c ON c.id = s.container_id
 WHERE k.content IS NOT NULL
   AND NOT EXISTS (SELECT 1 FROM bot_skills b WHERE b.step_id = k.step_id)
 ORDER BY k.generated_at NULLS LAST, k.id
"""

SKILL = """
INSERT INTO bot_skills (id, tenant_id, name, title, source, process_id, step_id,
                        owner_id, visibility, current_version, created_at, updated_at)
VALUES (:id, :tenant_id, :name, :title, 'coverage', :container_id, :step_id,
        :owner_id, :visibility, 1, :made_at, :made_at)
"""

VERSION = """
INSERT INTO bot_skill_versions (tenant_id, skill_id, version, body, source,
                                created_by_id, created_at, updated_at)
VALUES (:tenant_id, :id, 1, :body, 'coverage', :author_id, :made_at, :made_at)
"""

RULES = """
INSERT INTO bot_skill_access_rules (tenant_id, skill_id, role_code, position_id,
                                    employee_id)
SELECT b.tenant_id, b.id, r.role_code, r.position_id, r.employee_id
  FROM bot_skills b
  JOIN work_container_access_rules r ON r.container_id = b.process_id
 WHERE b.id = :id
"""

# ``coverage`` and ``bot-skills`` are the codes of ``app.core.sections``.
CLOSED_ROLES = """
INSERT INTO tenant_section_access (tenant_id, section, role_code, level)
SELECT tenant_id, 'bot-skills', role_code, 'none'
  FROM tenant_section_access
 WHERE section = 'coverage' AND level = 'none'
ON CONFLICT DO NOTHING
"""

HIDDEN = """
INSERT INTO tenant_section_settings (tenant_id, section, hidden)
SELECT tenant_id, 'bot-skills', true
  FROM tenant_section_settings
 WHERE section = 'coverage' AND hidden
ON CONFLICT DO NOTHING
"""


def _uuid(name: str, *, nullable: bool = False) -> sa.Column:
    return sa.Column(name, postgresql.UUID(as_uuid=True), nullable=nullable)


def _common() -> list[sa.Column]:
    """The columns of ``BaseModel`` and ``TenantMixin``."""
    return [
        sa.Column(
            "id",
            postgresql.UUID(as_uuid=True),
            server_default=sa.text("gen_random_uuid()"),
            nullable=False,
        ),
        _uuid("tenant_id"),
        *(
            sa.Column(
                name,
                sa.DateTime(timezone=True),
                server_default=sa.text("now()"),
                nullable=False,
            )
            for name in ("created_at", "updated_at")
        ),
    ]


def _references(column: str, table: str, ondelete: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint([column], [f"{table}.id"], ondelete=ondelete)


def _yaml_name(name: str) -> str:
    """The same rule as ``_yaml_name`` of ``bot_skills.service``."""
    try:
        plain = yaml.safe_load(name) == name
    except yaml.YAMLError, ValueError:
        plain = False
    return name if plain else json.dumps(name, ensure_ascii=False)


def _with_name(body: str, name: str) -> str:
    """The text with the ``name:`` line of its frontmatter saying ``name``."""
    block = FRONTMATTER.match(body)
    if block is None:
        return body
    line = f"name: {_yaml_name(name)}"
    head = NAME_LINE.sub(lambda _: line, block.group(), count=1)
    return head + body[block.end() :]


def _numbered(name: str, taken: set[str]) -> str:
    number = 2
    while True:
        suffix = f"-{number}"
        # The format takes no "--" either.
        candidate = name[: FILE_NAME_MAX - len(suffix)].rstrip("-") + suffix
        if candidate not in taken:
            return candidate
        number += 1


def copy_instructions() -> None:
    """Version 1 of every instruction that has a text and never had a skill."""
    conn = op.get_bind()
    rows = [
        dict(row)
        for row in conn.execute(sa.text(INSTRUCTIONS)).mappings()
        if row["content"].strip()
    ]
    if not rows:
        return
    taken: dict[uuid.UUID, set[str]] = {}
    for tenant_id, name in conn.execute(
        sa.text("SELECT tenant_id, name FROM bot_skills WHERE deleted_at IS NULL")
    ):
        taken.setdefault(tenant_id, set()).add(name)
    # Each name goes to its first holder before any number is given out: a
    # numbered one must not take the name another instruction already has.
    repeated = []
    for row in rows:
        row["id"] = uuid.uuid4()
        row["name"] = (row["skill_name"] or "").strip() or NO_NAME
        names = taken.setdefault(row["tenant_id"], set())
        if row["name"] in names:
            repeated.append(row)
        names.add(row["name"])
    for row in repeated:
        names = taken[row["tenant_id"]]
        row["name"] = _numbered(row["name"], names)
        names.add(row["name"])
    for row in rows:
        row["body"] = _with_name(row["content"], row["name"])
    for statement in (SKILL, VERSION, RULES):
        conn.execute(sa.text(statement), rows)


def close_where_coverage_is_closed() -> None:
    for statement in (CLOSED_ROLES, HIDDEN):
        op.execute(statement)


def upgrade() -> None:
    op.create_table(
        "bot_skills",
        *_common(),
        sa.Column("name", sa.String(NAME_MAX), nullable=False),
        sa.Column("title", sa.String(300), nullable=False),
        sa.Column("source", sa.String(20), nullable=False),
        _uuid("process_id", nullable=True),
        _uuid("step_id", nullable=True),
        _uuid("owner_id", nullable=True),
        sa.Column(
            "visibility", sa.String(20), nullable=False, server_default="restricted"
        ),
        sa.Column("current_version", sa.Integer(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        _references("tenant_id", "tenants", "CASCADE"),
        _references("process_id", "work_containers", "SET NULL"),
        _references("step_id", "work_steps", "SET NULL"),
        _references("owner_id", "users", "SET NULL"),
        sa.CheckConstraint(
            "source IN ('coverage', 'upload')", name="ck_bot_skills_source"
        ),
        sa.CheckConstraint(
            "visibility IN ('company', 'restricted')", name="ck_bot_skills_visibility"
        ),
    )
    op.create_index("ix_bot_skills_tenant_id", "bot_skills", ["tenant_id"])
    op.create_index("ix_bot_skills_process_id", "bot_skills", ["process_id"])
    op.create_index(
        "ux_bot_skills_tenant_name",
        "bot_skills",
        ["tenant_id", "name"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    op.create_index(
        "ux_bot_skills_step",
        "bot_skills",
        ["step_id"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL AND step_id IS NOT NULL"),
    )

    op.create_table(
        "bot_skill_versions",
        *_common(),
        _uuid("skill_id"),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("source", sa.String(20), nullable=False),
        _uuid("created_by_id", nullable=True),
        sa.PrimaryKeyConstraint("id"),
        _references("tenant_id", "tenants", "CASCADE"),
        _references("skill_id", "bot_skills", "CASCADE"),
        _references("created_by_id", "users", "SET NULL"),
        sa.UniqueConstraint("skill_id", "version", name="uq_bot_skill_versions_number"),
        sa.CheckConstraint("version >= 1", name="ck_bot_skill_versions_number"),
        sa.CheckConstraint(
            "source IN ('coverage', 'upload', 'edit', 'restore')",
            name="ck_bot_skill_versions_source",
        ),
    )
    op.create_index(
        "ix_bot_skill_versions_tenant_id", "bot_skill_versions", ["tenant_id"]
    )

    op.create_table(
        "bot_skill_access_rules",
        *_common(),
        _uuid("skill_id"),
        sa.Column("role_code", sa.String(50), nullable=True),
        _uuid("position_id", nullable=True),
        _uuid("employee_id", nullable=True),
        sa.PrimaryKeyConstraint("id"),
        _references("tenant_id", "tenants", "CASCADE"),
        _references("skill_id", "bot_skills", "CASCADE"),
        _references("position_id", "positions", "CASCADE"),
        _references("employee_id", "employees", "CASCADE"),
        sa.CheckConstraint(
            "num_nonnulls(role_code, position_id, employee_id) = 1",
            name="ck_bot_skill_access_rules_one_target",
        ),
        sa.CheckConstraint(
            "role_code IS NULL OR role_code IN ('manager', 'recruiter', "
            "'hiring_manager', 'employee', 'hr')",
            name="ck_bot_skill_access_rules_role_code",
        ),
    )
    op.create_index(
        "ix_bot_skill_access_rules_tenant_id", "bot_skill_access_rules", ["tenant_id"]
    )
    for target, column in (
        ("role", "role_code"),
        ("position", "position_id"),
        ("employee", "employee_id"),
    ):
        op.create_index(
            f"ux_bot_skill_access_rules_{target}",
            "bot_skill_access_rules",
            ["skill_id", column],
            unique=True,
            postgresql_where=sa.text(f"{column} IS NOT NULL"),
        )

    copy_instructions()
    close_where_coverage_is_closed()


def downgrade() -> None:
    for table in ("tenant_section_access", "tenant_section_settings"):
        op.execute(f"DELETE FROM {table} WHERE section = 'bot-skills'")
    op.drop_table("bot_skill_access_rules")
    op.drop_table("bot_skill_versions")
    op.drop_table("bot_skills")

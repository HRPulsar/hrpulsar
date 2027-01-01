"""Registry: a function that creates a ``User`` grants the baseline role, or says why not.

HRP-1403 (HRP-619, HRP-832). Every account holds the ``employee`` role -
``app/core/sections.py`` relies on it. Nothing enforces that: each place that
creates an account calls ``ensure_baseline_employee_role`` (or its ``_sync``
twin) by hand. The call was added to four writers, a month later to six more,
each time with a backfill migration for the accounts created meanwhile.

The scan counts, per function of each file under ``backend/app``:

- writers - ``User(...)`` constructor calls and ``insert(User)`` statements;
- grants - calls of ``ensure_baseline_employee_role`` / ``..._sync``.

A function with more writers than grants is short by the difference; the sum
over the file must stand in ``WRITERS_WITHOUT_HELPER`` with the reason. Two-way: a
new writer without the call is red, and so is an entry whose file caught up
or lost its writer. ``backend/ee`` is scanned by
``tests/unit/ee/test_account_baseline_role_registry_ee.py`` with this scan.

Known limits:

- the count is per function, not per branch: it does not show that the call
  is made for the user just created, nor on every path. A nested function is
  counted on its own;
- ``from ... import User as X`` is followed, but a class reached through a
  variable or a factory (``model = User``, ``cls(**values)``),
  ``User.__table__.insert()`` and raw SQL are not seen (none today);
- any class named ``User`` counts (only ``auth.models.User`` exists today).
"""

from __future__ import annotations

import ast
from collections import Counter
from collections.abc import Mapping
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2]
MODEL = "User"
GRANTS = frozenset(
    {"ensure_baseline_employee_role", "ensure_baseline_employee_role_sync"}
)

# File -> (writers it leaves without the helper call, why).
WRITERS_WITHOUT_HELPER: dict[str, tuple[int, str]] = {
    "app/core/seed/org.py": (
        1,
        "seed_people grants the role itself: a user_roles insert for every "
        "seeded user - employee, or manager with employee next to it. "
        "role_map['employee'] raises when the role is not seeded.",
    ),
    "app/modules/public_api/service.py": (
        1,
        "batch_create_employees grants the role itself: a user_roles insert "
        "right after the flush, under `if employee_role:` - like the helper, "
        "it adds nothing when the role is not seeded.",
    ),
    "app/modules/public_check/service.py": (
        1,
        "ensure_sandbox inserts the service user of the public-check sandbox "
        "with is_active=False in an inactive tenant - login refuses it. It "
        "gets no role today.",
    ),
}


def _name(node: ast.AST) -> str | None:
    """``User`` for both the bare name and ``models.User``."""
    return getattr(node, "attr", getattr(node, "id", None))


def writers_short_of_grants(base: str) -> dict[str, int]:
    """``path -> writers its functions leave without a grant`` for each file
    under ``backend/<base>`` that has a writer."""
    found = {}
    for path in sorted((BACKEND / base).rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        if MODEL not in source:  # a writer has to name the model
            continue
        tree = ast.parse(source)
        model = {MODEL} | {
            alias.asname
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom)
            for alias in node.names
            if alias.name == MODEL and alias.asname
        }
        writers: Counter[ast.AST] = Counter()
        grants: Counter[ast.AST] = Counter()
        todo: list[tuple[ast.AST, ast.AST]] = [(tree, tree)]
        while todo:
            node, function = todo.pop()
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                function = node
            todo += [(child, function) for child in ast.iter_child_nodes(node)]
            if not isinstance(node, ast.Call):
                continue
            callee = _name(node.func) or ""
            inserted = callee.endswith("insert") and node.args
            if callee in model or (inserted and _name(node.args[0]) in model):
                writers[function] += 1
            elif callee in GRANTS:
                grants[function] += 1
        if writers:  # Counter subtraction drops what is not positive
            short = (writers - grants).total()
            found[path.relative_to(BACKEND).as_posix()] = short
    return found


def assert_pinned(
    found: Mapping[str, int],
    pinned: Mapping[str, tuple[int, str]],
    name: str,
) -> None:
    """Fail when a file is short of grants by anything but its pinned number."""
    short = {path: count for path, count in found.items() if count}
    allowed = {path: count for path, (count, _reason) in pinned.items()}
    drift = {
        path: f"{allowed.get(path, 0)} -> {short.get(path, 0)}"
        for path in sorted(short.keys() | allowed.keys())
        if short.get(path, 0) != allowed.get(path, 0)
    }
    assert not drift, (
        f"User writers without a baseline-role call in the same function, "
        f"allowed -> found: {drift}. More than allowed: call "
        "ensure_baseline_employee_role(db, user.id) "
        "(ensure_baseline_employee_role_sync in a sync session) after the "
        "flush that gives the user its id - an account without the employee "
        "role shows no role at all (HRP-619, HRP-832). If the role is granted "
        f"elsewhere, pin the file in {name} with the reason: 'the caller "
        "grants the role: <file and function>'. Fewer: the writer is gone or "
        "grants the role now - lower the number, delete the entry at zero."
    )
    assert all(reason.strip() for _count, reason in pinned.values())


def test_every_account_writer_grants_the_baseline_role():
    found = writers_short_of_grants("app")
    assert found, "no User writer found under backend/app - the scan is broken"
    assert_pinned(found, WRITERS_WITHOUT_HELPER, "WRITERS_WITHOUT_HELPER")

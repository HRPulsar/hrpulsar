"""Registry: every recruitment Celery task is in the status map or says why not.

HRP-1403 (the class of HRP-492: a progress row nobody closes).
``_RECRUITMENT_STATUS_MAP`` in ``app/modules/recruitment/tasks/maintenance.py``
names, per task, the row a task leaves in ``processing`` when it raises; the
``task_failure`` handler in the same file resets that row, so the user is not
held by ``409 already in progress``. A task added without a thought for its
row is the gap: nothing fails until a worker dies in production.

So each task found under ``app/modules/recruitment`` stands in exactly one of
three places, the last two with a reason:

- ``_RECRUITMENT_STATUS_MAP`` - the handler closes its row;
- ``ROW_CLOSED_ELSEWHERE`` - it has an in-flight row the map does not name;
  the reason says who closes it and what is left open today;
- ``NO_PROGRESS_ROW`` - it writes no in-flight row at all.

Both lists are two-way: a task in none of the three is red, and so is an
entry whose task is gone or has since been put into the map. A map entry is
also checked for being real - the handler knows its model and the model has
the columns - because an entry the handler skips closes nothing.

``test_architecture_guards.py`` counts direct ``.delay()`` calls; this file
does not look at how a task is queued.

Known limits:

- a task is a function under a ``@<x>.task`` / ``@shared_task`` decorator:
  one registered by a call (``celery.task(...)(fn)``) or through a decorator
  bound to another name (``job = celery.task``) is not seen (none today);
- a reason is prose: nothing checks that the row it names is really closed
  where it says. The map and the two lists hold the ``task_failure`` path
  only - whether the periodic sweep also covers a row is not checked.
"""

from __future__ import annotations

import ast
from pathlib import Path

from app.modules.recruitment import models
from app.modules.recruitment.tasks.maintenance import _RECRUITMENT_STATUS_MAP
from sqlalchemy import inspect

BACKEND = Path(__file__).resolve().parents[2]
RECRUITMENT = BACKEND / "app/modules/recruitment"
MAINTENANCE = RECRUITMENT / "tasks/maintenance.py"
TASK_DECORATORS = frozenset({"task", "shared_task"})
PREFIX = "app.modules.recruitment.tasks."

# Task -> the in-flight row it has and who closes it. Each of the three
# catches what its work raises, so ``task_failure`` - the path the map
# serves - does not fire for those failures.
ROW_CLOSED_ELSEWHERE: dict[str, str] = {
    PREFIX + "generate_question_set_task": (
        "QuestionSet.status (generating / regenerating), set by "
        "question_service.enqueue_question_set_generation before the dispatch. "
        "question_service._run_generation_job settles the row on any exception "
        "and the task catches the rest; cleanup_stuck_recruitment_tasks_task "
        "sweeps the row of a killed worker."
    ),
    PREFIX + "run_gdpr_export_task": (
        "GDPRExportRequest.status (processing), set by gdpr_service.gdpr_export "
        "before the dispatch. gdpr_service._perform_gdpr_export ends the row "
        "completed / failed once it has read the candidate. Open today: no "
        "sweep - a killed worker, or a database error on that first read, "
        "leaves the row in processing."
    ),
    PREFIX + "scan_interview_media_task": (
        "Interview.av_status (pending), set by interview_service before the "
        "dispatch (and by the deletion of the media, with no task). The task "
        "writes the verdict, 'error' when the scanner fails. Open today: no "
        "sweep - an error of the task itself or a killed worker leaves "
        "av_status pending."
    ),
}

# Task -> why it has no in-flight row.
NO_PROGRESS_ROW: dict[str, str] = {
    PREFIX + "generate_questions_task": (
        "v1 candidate questions: the route (routers/assessments.py "
        "generate_questions) queues it and returns the Celery task id; "
        "nothing is written until the questions are saved."
    ),
    PREFIX + "cleanup_stuck_recruitment_tasks_task": (
        "Beat sweep: resets other tasks' stuck rows, has none of its own."
    ),
    PREFIX + "purge_archived_interviews_task": (
        "Beat sweep over archived interviews, no row of its own."
    ),
    PREFIX + "cleanup_detached_resume_files_task": (
        "Beat sweep over detached resume files, no row of its own."
    ),
    PREFIX + "apply_recruitment_retention_task": (
        "Beat sweep applying the tenants' retention settings, no row of its own."
    ),
    PREFIX + "cleanup_orphan_upload_sessions_task": (
        "Beat sweep of expired upload sessions, no row of its own."
    ),
}


def _name(node: ast.AST) -> str | None:
    """``task`` for both ``task`` and ``celery.task``."""
    return getattr(node, "attr", getattr(node, "id", None))


def _celery_name(
    func: ast.FunctionDef | ast.AsyncFunctionDef, module: str
) -> str | None:
    """The name Celery registers a decorated function under; None if no task."""
    for decorator in func.decorator_list:
        call = decorator if isinstance(decorator, ast.Call) else None
        if _name(call.func if call else decorator) not in TASK_DECORATORS:
            continue
        pinned = next(
            (kw.value for kw in (call.keywords if call else []) if kw.arg == "name"),
            None,
        )
        if pinned is None:
            return f"{module}.{func.name}"  # Celery's default
        # A name built at run time cannot be compared with the map: its
        # source text is returned and shows up below as an unknown task.
        return pinned.value if isinstance(pinned, ast.Constant) else ast.unparse(pinned)
    return None


def recruitment_tasks() -> dict[str, str]:
    """Celery task name -> ``file:line`` for every task in the module."""
    found: dict[str, str] = {}
    for path in sorted(RECRUITMENT.rglob("*.py")):
        rel = path.relative_to(BACKEND)
        module = ".".join(rel.with_suffix("").parts)
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                name = _celery_name(node, module)
                if name is not None:
                    found[name] = f"{rel.as_posix()}:{node.lineno}"
    return found


def _handler_models() -> set[str]:
    """Model names the ``task_failure`` handler can resolve."""
    for node in ast.walk(ast.parse(MAINTENANCE.read_text(encoding="utf-8"))):
        if (
            isinstance(node, ast.Assign)
            and _name(node.targets[0]) == "model_lookup"
            and isinstance(node.value, ast.Dict)
        ):
            return {ast.literal_eval(key) for key in node.value.keys if key}
    raise AssertionError(
        "the task_failure handler in tasks/maintenance.py no longer builds "
        "model_lookup as a dict literal - teach this test where it resolves "
        "the models of _RECRUITMENT_STATUS_MAP now"
    )


def test_every_recruitment_task_is_in_the_status_map_or_says_why_not():
    tasks = recruitment_tasks()
    assert tasks, f"no Celery task found under {RECRUITMENT} - the scan is broken"

    places = {
        "_RECRUITMENT_STATUS_MAP": set(_RECRUITMENT_STATUS_MAP),
        "ROW_CLOSED_ELSEWHERE": set(ROW_CLOSED_ELSEWHERE),
        "NO_PROGRESS_ROW": set(NO_PROGRESS_ROW),
    }
    listed = set().union(*places.values())

    unlisted = {name: where for name, where in tasks.items() if name not in listed}
    assert not unlisted, (
        f"recruitment tasks with no word on their progress row: {unlisted}. "
        "A task that leaves a row in 'processing' goes into "
        "_RECRUITMENT_STATUS_MAP (and its model into model_lookup of the "
        "task_failure handler), so a failed run frees the row. Otherwise add "
        "it here with a reason: ROW_CLOSED_ELSEWHERE if it has an in-flight "
        "row somebody else closes, NO_PROGRESS_ROW if it has none."
    )

    gone = {
        place: sorted(names - tasks.keys())
        for place, names in places.items()
        if names - tasks.keys()
    }
    assert not gone, (
        f"entries naming a task that no longer exists: {gone}. A renamed task "
        "keeps its Celery name= (queued messages carry it); a removed one "
        "leaves the list - and the map - with it."
    )

    twice = sorted(
        name for name in listed if sum(name in names for names in places.values()) > 1
    )
    assert not twice, (
        f"tasks listed in more than one place: {twice}. A task the status map "
        "covers is no longer an exception - delete its entry in this file."
    )

    for reasons in (ROW_CLOSED_ELSEWHERE, NO_PROGRESS_ROW):
        assert all(reason.strip() for reason in reasons.values())


def test_every_status_map_entry_names_a_row_the_failure_handler_can_reset():
    assert _RECRUITMENT_STATUS_MAP, "the status map is empty - nothing to check"
    handler_models = _handler_models()
    broken = {}
    for task, entry in _RECRUITMENT_STATUS_MAP.items():
        model_name, status_field, error_field = entry
        model = getattr(models, model_name, None)
        if model is None or model_name not in handler_models:
            broken[task] = f"{model_name} is not in the handler's model_lookup"
            continue
        columns = set(inspect(model).column_attrs.keys())
        missing = {status_field, error_field} - columns - {None}
        if missing:
            broken[task] = f"{model_name} has no column {sorted(missing)}"
    assert not broken, (
        f"_RECRUITMENT_STATUS_MAP entries the task_failure handler cannot act "
        f"on: {broken}. The handler returns without a word when it cannot "
        "resolve the model, and the row stays in 'processing': add the model "
        "to model_lookup in _on_recruitment_task_failure and name real columns."
    )

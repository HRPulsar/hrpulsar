"""Registry: every table hanging off a candidate is erased, exported or exempt.

HRP-1403. ``recruitment/gdpr_service.py`` walks the candidate's tables by
name, in two places: ``gdpr_erase`` and ``_gather_candidate_payload`` (the
export). A model added later is in neither until somebody remembers - the
export missed five kinds of rows (bf01728a), the erasure the analysis cache
(b0d806b6), each found by review.

The rule. The subject is ``candidates``. A table is the candidate's when a
chain of foreign keys leads from it to ``candidates`` - at any depth, and
through nullable or ``SET NULL`` links too. Every model of such a table (and
``Candidate`` itself) stands in ``ERASED``, in ``EXPORTED``, in both, or in
``EXEMPT`` with a reason. A new model in none of them is red.

The lists are compared with the service, so they cannot drift from it:
``ERASED`` must equal the models named in ``gdpr_erase`` and the functions of
the module it calls; ``EXPORTED`` the models named in
``_gather_candidate_payload``. Both ways - a model the service stops naming,
or starts naming, moves in the lists.

Known limits:

- "named in the function" is not "its rows change": a model that is only
  read there still counts (``READS_ONLY`` does not). What the
  erasure leaves behind and what the export holds is tested on a seeded
  candidate in ``test_recruitment_privacy.py`` - but not for
  ``AssessmentIndicatorScore`` and ``UploadSession``, which no GDPR test
  seeds: for these two the name is all that is checked;
- a model the service reaches without naming it (a relationship loaded
  through its parent, a class kept in a variable) is not seen as named;
- candidate data in a table with no foreign-key chain to ``candidates`` is
  outside the rule: ``ConsolidatedReport`` (ids inside JSON),
  ``GDPRExportRequest.subject_id``, ``RecruitmentAuditLog.entity_id``, the
  text of ``Notification`` / ``EmailLog``, ``Person`` and ``File`` (the
  candidate's rows point at them). ``gdpr_erase`` handles these today; a new
  table of that kind would not be noticed here;
- the retention sweep (``apply_retention``) is not compared with anything.

Enterprise models are checked in ``tests/unit/ee/``: this file syncs to the
public repo and never imports ``ee``.
"""

from __future__ import annotations

import ast
from collections import defaultdict
from pathlib import Path

from app.database import Base, import_all_models
from app.modules.recruitment import gdpr_service

SUBJECT = "candidates"
ERASE = "gdpr_erase"
EXPORT = "_gather_candidate_payload"
# Called on the way, but only asks whether a worker is busy: a model named
# there alone is not handled.
READS_ONLY = "_refuse_while_processing"

# What ``gdpr_erase`` redacts or deletes.
ERASED = {
    "AIAnalysisRun",
    "AIAssessment",
    "AssessmentCompetenceScore",
    "AssessmentIndicatorScore",
    "AssessmentInvite",
    "AssessmentRound",
    "Candidate",
    "CandidateFile",
    "CandidateQuestion",
    "CandidateVacancy",
    "ConsentRequest",
    "HumanAssessment",
    "Interview",
    "InterviewAnalysisCache",
    "InterviewSegment",
    "Question",
    "QuestionSet",
    "RecruitmentAssessment",
    "UploadSession",
}

# What the export hands to the subject. Erased but not exported today:
# InterviewAnalysisCache, UploadSession.
EXPORTED = {
    "AIAnalysisRun",
    "AIAssessment",
    "AssessmentCompetenceScore",
    "AssessmentIndicatorScore",
    "AssessmentInvite",
    "AssessmentRound",
    "Candidate",
    "CandidateFile",
    "CandidateQuestion",
    "CandidateVacancy",
    "ConsentRequest",
    "HumanAssessment",
    "Interview",
    "InterviewSegment",
    "Question",
    "QuestionSet",
    "RecruitmentAssessment",
}

# Model -> why neither the erasure nor the export touches it.
EXEMPT: dict[str, str] = {
    "AssessmentRoundEvaluator": (
        "Not handled by the GDPR service today. Which staff users evaluate "
        "in a round (round_id, user_id, invited_at, accepted_at) - nothing "
        "the candidate gave or anyone wrote about them."
    ),
    "InterviewInterviewer": (
        "Not handled by the GDPR service today. Which staff users sat in an "
        "interview (interview_id, user_id, created_at) - nothing the "
        "candidate gave or anyone wrote about them."
    ),
    "QuestionSetJob": (
        "Not handled by the GDPR service today. Job bookkeeping of a "
        "question-set generation (celery_task_id, status, error, timestamps); "
        "nothing in app/ writes the table."
    ),
}


def candidate_models(owner: str = "app.") -> dict[str, str]:
    """Model name -> table, for ``candidates`` and every table reaching it.

    ``owner`` picks the models by the module that defines them. A table with
    no mapped class goes under its table name and belongs to ``app.``.
    """
    import_all_models()
    referrers: defaultdict[str, set[str]] = defaultdict(set)
    for table in Base.metadata.tables.values():
        for foreign_key in table.foreign_keys:
            referrers[foreign_key.column.table.name].add(table.name)
    reached, todo = {SUBJECT}, [SUBJECT]
    while todo:
        for table_name in referrers[todo.pop()] - reached:
            reached.add(table_name)
            todo.append(table_name)

    classes = {
        mapper.local_table.name: mapper.class_ for mapper in Base.registry.mappers
    }
    found = {}
    for table_name in reached:
        model = classes.get(table_name)
        module = model.__module__ if model else "app."
        if module.startswith(owner):
            found[model.__name__ if model else table_name] = table_name
    return found


def _named_from(root: str) -> set[str]:
    """Names read in ``root`` and in the module-level functions it calls, bar
    ``READS_ONLY``. Annotations count: the export knows the candidate and the
    segments only as the types of its helpers' arguments."""
    source = Path(gdpr_service.__file__).read_text(encoding="utf-8")
    functions = {
        node.name: node
        for node in ast.parse(source).body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    assert root in functions, (
        f"gdpr_service.{root} is gone - point this test at the function that "
        "does its work now"
    )
    assert READS_ONLY in functions, f"gdpr_service.{READS_ONLY} is gone - drop it here"
    names = {READS_ONLY}
    todo = [root]
    while todo:
        for node in ast.walk(functions[todo.pop()]):
            if isinstance(node, ast.Name) and node.id not in names:
                names.add(node.id)
                if node.id in functions:
                    todo.append(node.id)
    return names


def test_every_candidate_table_is_erased_exported_or_exempt():
    models = candidate_models()
    assert len(models) > 1, (
        f"only {sorted(models)} reaches '{SUBJECT}' - the foreign-key walk is broken"
    )

    unlisted = {
        name: table
        for name, table in models.items()
        if name not in ERASED | EXPORTED | EXEMPT.keys()
    }
    assert not unlisted, (
        f"models with a foreign-key chain to '{SUBJECT}' that the GDPR "
        f"registry does not know: {unlisted}. Erase their rows in "
        f"gdpr_service.{ERASE} and hand them out in gdpr_service.{EXPORT}, "
        "then add the model to ERASED / EXPORTED here. EXEMPT is for a table "
        "that holds nothing about the candidate - say why in the entry."
    )

    stale = sorted((ERASED | EXPORTED | EXEMPT.keys()) - models.keys())
    assert not stale, (
        f"GDPR registry entries that no longer reach '{SUBJECT}': {stale}. "
        "The model was removed or renamed, or lost its foreign key - delete "
        "or rename the entry."
    )

    for listed, name, function in (
        (ERASED, "ERASED", ERASE),
        (EXPORTED, "EXPORTED", EXPORT),
    ):
        named = models.keys() & _named_from(function)
        assert named, f"gdpr_service.{function} names no candidate model - scan broken"
        dropped, added = sorted(listed - named), sorted(named - listed)
        assert not dropped, (
            f"{name} lists {dropped}, but gdpr_service.{function} does not "
            "name them: the service stopped handling the table. Restore it "
            "there, or move the model to EXEMPT with a reason."
        )
        assert not added, (
            f"gdpr_service.{function} names {added}, which {name} does not "
            f"list - add them to {name} (and delete their EXEMPT entries)."
        )

    twice = sorted(EXEMPT.keys() & (ERASED | EXPORTED))
    assert not twice, (
        f"{twice} are exempt and handled at once - the service handles them "
        "now, delete their EXEMPT entries."
    )
    assert all(reason.strip() for reason in EXEMPT.values())

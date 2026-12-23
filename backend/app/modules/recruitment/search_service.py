"""Recruitment search (HRP-1322): vacancies by what they are called, people
by who they are and by what their resume and interviews say.

Read-only. Every statement carries the tenant and, for a scoped caller,
``scope.list_scope_filter`` - the condition the lists use, with the
HRP-971 fence inside it - so nothing is found here that the caller could
not open from a list.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterator
from typing import Any

from fastapi import status
from sqlalchemy import (
    ColumnElement,
    Select,
    and_,
    cast,
    func,
    literal_column,
    or_,
    select,
    text,
)
from sqlalchemy.dialects.postgresql import JSONPATH
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.core.pii_filter import TAG_LABELS, redact_pii
from app.models import Person
from app.modules.company.models import Division
from app.modules.position.models import Position
from app.modules.recruitment.common import candidate_display_name
from app.modules.recruitment.gdpr_service import REDACTED_TEXT, not_redacted
from app.modules.recruitment.models import (
    Candidate,
    CandidateFile,
    CandidateVacancy,
    Interview,
    InterviewSegment,
    Vacancy,
)

MIN_QUERY_LENGTH = 2
MAX_QUERY_LENGTH = 200
# People and vacancies shown per group; one more is read to know whether
# the group was cut.
SEARCH_LIMIT = 20
# ponytail: ILIKE '%q%' is a sequential scan over the tenant's resumes and
# transcript segments - a few statements, each reading every such row once.
# Fine for thousands of rows, slow for hundreds of thousands. The ceiling is
# the timeout below: past it the search is refused rather than left to hold
# a connection, and the answer says to narrow the query. Upgrade path:
# pg_trgm GIN indexes on ``candidate_files.raw_text``, ``interviews.transcript``
# and ``interview_segments.text`` (a migration), tsvector if results ever
# need ranking.
# ponytail: the timeout is per statement and a search runs up to seven of
# them, so a refusal can take about 35 s, not 5. Upgrade path: one deadline
# for the whole search - the time left passed to each statement's timeout.
STATEMENT_TIMEOUT_MS = 5000

_SNIPPET_BEFORE = 60
_SNIPPET_AFTER = 100
# What a redaction leaves in a text. A reader looking for "inn" or "ssn"
# is not looking for the label on someone's removed number.
_MARKER = re.compile(r"\[REDACTED:[a-z_]+\]|" + re.escape(REDACTED_TEXT))
_LABELS = tuple(label.lower() for label in (*TAG_LABELS, REDACTED_TEXT))
# A run of what ``str.split`` - and so ``normalize_query`` - takes for a
# space. Postgres' ``\s`` knows the ASCII ones only, and a PDF's no-break
# or thin space between two words would keep a phrase from matching.
_SPACE_RUN = "[\\s\x1c-\x1f\x85\xa0\u1680\u2000-\u200a\u2028\u2029\u202f\u205f\u3000]+"
_QUERY_CANCELED = "57014"


def normalize_query(raw: str) -> str:
    """The query as it is matched: no NUL (Postgres refuses the byte), one
    space between words. The length rule applies to this, so `` a`` and
    ``a`` get the same answer."""
    return " ".join(raw.replace("\x00", "").split())


def _has(column: Any, query: str) -> ColumnElement[bool]:
    """Case-insensitive "contains", with ``%`` and ``_`` of the query escaped."""
    return column.icontains(query, autoescape=True)


def _meets_a_label(query: str) -> bool:
    """Whether a match of ``query`` could overlap a redaction label: the
    query is a piece of one, or holds a bracket that opens or closes one."""
    low = query.lower()
    return "[" in low or "]" in low or any(low in label for label in _LABELS)


def _has_text(column: Any, query: str) -> ColumnElement[bool]:
    """``_has`` for a free text: a phrase matches across a line break or a
    run of spaces - text taken out of a PDF is full of both - and nothing
    matches inside a redaction label, the way ``_snippet`` reads the text:
    a row that matched only there would take a place among the results
    and then show nothing. Each rewrite is paid only by a query that needs
    it - a phrase, a query that could meet a label."""
    if " " in query:
        column = func.regexp_replace(column, _SPACE_RUN, " ", "g")
    if _meets_a_label(query):
        # A newline where the label was: a normalized query holds none, so
        # no match runs through it.
        column = func.regexp_replace(column, _MARKER.pattern, "\n", "g")
    return _has(column, query)


def _resume_text() -> Any:
    """The string values of a candidate's parsed resume as one plain text.

    Values only, so "experience" does not match every payload by its keys,
    and as text rather than JSON, so a quote or a backslash in the query
    meets the character itself and not its escape. An erased payload is
    ``{"redacted": true}`` - no string in it.
    """
    value = func.jsonb_path_query(
        Candidate.parsed_resume_jsonb,
        cast('strict $.** ? (@.type() == "string")', JSONPATH),
    ).column_valued("value")
    return select(
        func.string_agg(value.op("#>>")(literal_column("'{}'")), " ")
    ).scalar_subquery()


def _strings(value: Any) -> Iterator[str]:
    """Every string value of a parsed-resume payload, keys left out."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def _snippet(source: str | None, query: str) -> str | None:
    """A short window around the first match, cut from the text as a reader
    gets it: PII is redacted first, so a snippet never carries what the
    transcript view would not. A match inside a redaction label is not a
    match - nothing is built around ``[REDACTED:inn]`` for the query "inn".
    """
    clean = " ".join(redact_pii(source).split())
    labels = [m.span() for m in _MARKER.finditer(clean)]
    for match in re.finditer(re.escape(query), clean, re.IGNORECASE):
        if any(start < match.end() and match.start() < end for start, end in labels):
            continue
        start = max(0, match.start() - _SNIPPET_BEFORE)
        end = min(len(clean), match.end() + _SNIPPET_AFTER)
        return (
            ("…" if start else "")
            + clean[start:end]
            + ("…" if end < len(clean) else "")
        )
    return None


async def search_recruitment(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    query: str,
    *,
    scope_filter: ColumnElement[bool] | None = None,
) -> dict:
    """Vacancies and people matching ``query``, two capped groups.

    ``scope_filter`` is ``scope.list_scope_filter``: ``None`` for a caller
    who sees all of hiring, otherwise a condition on ``Vacancy``. Archived
    vacancies are not searched and nothing is found through a candidacy on
    one; archived or erased candidates, archived interviews and texts
    erased under GDPR are not searched either. Each group says whether it
    was cut at the limit.
    """
    q = normalize_query(query)
    if len(q) < MIN_QUERY_LENGTH:
        raise AppError(
            "search_query_too_short",
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            min=MIN_QUERY_LENGTH,
        )
    try:
        # A savepoint, so that a cancelled statement costs the request only
        # the search: rolling back to it clears the aborted state and the
        # timeout, and leaves what the request already loaded alone.
        async with db.begin_nested():
            await db.execute(
                text(f"SET LOCAL statement_timeout = {STATEMENT_TIMEOUT_MS}")
            )
            found = await _search(db, tenant_id, q, scope_filter)
            # The request may go on in this transaction with its own timeout.
            await db.execute(text("SET LOCAL statement_timeout TO DEFAULT"))
        return found
    except DBAPIError as exc:
        if getattr(exc.orig, "sqlstate", None) != _QUERY_CANCELED:
            raise
        raise AppError("search_timed_out", status.HTTP_503_SERVICE_UNAVAILABLE) from exc


async def _search(
    db: AsyncSession,
    tenant_id: uuid.UUID,
    q: str,
    scope_filter: ColumnElement[bool] | None,
) -> dict:
    # A vacancy the caller may open from the list: theirs, and not archived.
    live: list[ColumnElement[bool]] = [
        Vacancy.tenant_id == tenant_id,
        Vacancy.archived_at.is_(None),
    ]
    if scope_filter is not None:
        live.append(scope_filter)

    vacancies = (
        await db.execute(
            select(
                Vacancy.id,
                Vacancy.title,
                Vacancy.status,
                Position.title.label("position_title"),
                Division.name.label("division_name"),
            )
            .outerjoin(
                Position,
                and_(
                    Position.id == Vacancy.position_id,
                    Position.tenant_id == tenant_id,
                ),
            )
            .outerjoin(
                Division,
                and_(
                    Division.id == Vacancy.division_id,
                    Division.tenant_id == tenant_id,
                ),
            )
            .where(
                *live,
                or_(
                    _has(Vacancy.title, q),
                    _has(Position.title, q),
                    _has(Division.name, q),
                ),
            )
            .order_by(Vacancy.created_at.desc(), Vacancy.id.desc())
            .limit(SEARCH_LIMIT + 1)
        )
    ).all()

    # Interviews of one candidate on live vacancies in scope - the base of
    # both the "said it in an interview" test and the lookup of what was said.
    def interview_texts(*columns: Any) -> Select:
        return (
            select(*columns)
            .select_from(CandidateVacancy)
            .join(Vacancy, Vacancy.id == CandidateVacancy.vacancy_id)
            .join(Interview, Interview.candidate_vacancy_id == CandidateVacancy.id)
            .where(
                *live,
                Interview.tenant_id == tenant_id,
                Interview.archived_at.is_(None),
            )
        )

    in_transcript = and_(
        Interview.transcript != REDACTED_TEXT, _has_text(Interview.transcript, q)
    )
    in_segment = and_(
        InterviewSegment.tenant_id == tenant_id,
        InterviewSegment.text != REDACTED_TEXT,
        _has_text(InterviewSegment.text, q),
    )
    resume_file = and_(
        CandidateFile.tenant_id == tenant_id,
        CandidateFile.file_type == "resume",
        _has_text(CandidateFile.raw_text, q),
    )

    by_name = or_(
        _has(Person.first_name, q),
        _has(Person.last_name, q),
        _has(Person.email, q),
        _has(Candidate.full_name, q),
        _has(Candidate.email, q),
    )
    by_file = (
        select(1)
        .select_from(CandidateFile)
        .where(CandidateFile.candidate_id == Candidate.id, resume_file)
        .exists()
    )
    by_parsed = func.coalesce(_has_text(_resume_text(), q), False)
    by_transcript = (
        interview_texts(1)
        .where(
            CandidateVacancy.candidate_id == Candidate.id,
            or_(
                in_transcript,
                select(1)
                .select_from(InterviewSegment)
                .where(InterviewSegment.interview_id == Interview.id, in_segment)
                .exists(),
            ),
        )
        .exists()
    )
    by_text = or_(by_file, by_parsed, by_transcript)

    # A person the caller may read: of this tenant, not archived, not
    # erased and, for a scoped caller, on a live vacancy in scope.
    visible: list[ColumnElement[bool]] = [
        Candidate.tenant_id == tenant_id,
        Candidate.archived_at.is_(None),
        not_redacted(Candidate.parsed_resume_jsonb),
    ]
    if scope_filter is not None:
        visible.append(
            select(1)
            .select_from(CandidateVacancy)
            .join(Vacancy, Vacancy.id == CandidateVacancy.vacancy_id)
            .where(CandidateVacancy.candidate_id == Candidate.id, *live)
            .exists()
        )

    # One row a person, so a transcript of twenty matching segments is one
    # result; what the texts say comes before a namesake, so a page of
    # name matches cannot push the text matches out.
    rows = (
        await db.execute(
            select(
                Candidate,
                func.coalesce(by_name, False),
                by_file,
                by_parsed,
                by_transcript,
            )
            .outerjoin(Person, Candidate.person_id == Person.id)
            .where(*visible, or_(by_name, by_text))
            .order_by(by_text.desc(), Candidate.created_at.desc(), Candidate.id.desc())
            .limit(SEARCH_LIMIT + 1)
        )
    ).all()
    shown = rows[:SEARCH_LIMIT]

    async def first_per_candidate(stmt: Select) -> dict[uuid.UUID, Any]:
        return {row[0]: row for row in await db.execute(stmt)}

    files: dict[uuid.UUID, Any] = {}
    if ids := [c.id for c, _, in_file, _, _ in shown if in_file]:
        files = await first_per_candidate(
            select(CandidateFile.candidate_id, CandidateFile.raw_text)
            .where(CandidateFile.candidate_id.in_(ids), resume_file)
            .distinct(CandidateFile.candidate_id)
            .order_by(
                CandidateFile.candidate_id,
                CandidateFile.created_at.desc(),
                CandidateFile.id.desc(),
            )
        )
    transcripts: dict[uuid.UUID, Any] = {}
    segments: dict[uuid.UUID, Any] = {}
    if ids := [c.id for c, _, _, _, in_interview in shown if in_interview]:
        newest = (Interview.created_at.desc(), Interview.id.desc())
        said = interview_texts(
            CandidateVacancy.candidate_id, CandidateVacancy.vacancy_id
        ).where(CandidateVacancy.candidate_id.in_(ids))
        transcripts = await first_per_candidate(
            said.add_columns(Interview.transcript)
            .where(in_transcript)
            .distinct(CandidateVacancy.candidate_id)
            .order_by(CandidateVacancy.candidate_id, *newest)
        )
        segments = await first_per_candidate(
            said.add_columns(InterviewSegment.text)
            .join(InterviewSegment, InterviewSegment.interview_id == Interview.id)
            .where(in_segment)
            .distinct(CandidateVacancy.candidate_id)
            .order_by(
                CandidateVacancy.candidate_id,
                *newest,
                InterviewSegment.start_sec,
                InterviewSegment.id,
            )
        )

    people: list[dict] = []
    for candidate, named, in_file, in_parsed, in_interview in shown:
        source, snippet, vacancy_id = None, None, None
        if in_file and candidate.id in files:
            snippet = _snippet(files[candidate.id].raw_text, q)
        if snippet is None and in_parsed:
            snippet = _snippet(" ".join(_strings(candidate.parsed_resume_jsonb)), q)
        if snippet is not None:
            source = "resume"
        elif in_interview:
            for said_in in (transcripts.get(candidate.id), segments.get(candidate.id)):
                if said_in is not None and (snippet := _snippet(said_in[2], q)):
                    source, vacancy_id = "transcript", said_in.vacancy_id
                    break
        if source is None:
            if not named:
                # The text matched only where the reader sees a redaction -
                # a number stored raw that the filter hides: not a result.
                # ponytail: a query of digits that matched a number stored
                # raw in an unredacted resume still took a place in the
                # group's SQL limit, so the group can come back shorter than
                # 20 with the truncation flag set. Upgrade: redact resume
                # text on write, as transcripts are, or read 2 * LIMIT + 1
                # and cut by what is left.
                continue
            source = "name"
        people.append(
            {
                "candidate_id": candidate.id,
                "candidate_name": candidate_display_name(candidate, fallback=""),
                "source": source,
                "snippet": snippet,
                "vacancy_id": vacancy_id,
                "vacancy_title": None,
            }
        )

    if people:
        # Where each person opens: the vacancy the match came from, else
        # their latest application on a live vacancy the caller may read.
        applications = await db.execute(
            select(CandidateVacancy.candidate_id, Vacancy.id, Vacancy.title)
            .join(Vacancy, Vacancy.id == CandidateVacancy.vacancy_id)
            .where(
                CandidateVacancy.candidate_id.in_([p["candidate_id"] for p in people]),
                *live,
            )
            .order_by(CandidateVacancy.added_at.desc(), CandidateVacancy.id.desc())
        )
        titles: dict[uuid.UUID, str] = {}
        latest: dict[uuid.UUID, uuid.UUID] = {}
        for candidate_id, vacancy_id, title in applications:
            titles[vacancy_id] = title
            latest.setdefault(candidate_id, vacancy_id)
        for hit in people:
            hit["vacancy_id"] = hit["vacancy_id"] or latest.get(hit["candidate_id"])
            hit["vacancy_title"] = titles.get(hit["vacancy_id"])

    return {
        "vacancies": [
            {
                "id": row.id,
                "title": row.title,
                "status": row.status,
                "position_title": row.position_title,
                "division_name": row.division_name,
            }
            for row in vacancies[:SEARCH_LIMIT]
        ],
        "vacancies_truncated": len(vacancies) > SEARCH_LIMIT,
        "people": people,
        "people_truncated": len(rows) > SEARCH_LIMIT,
    }

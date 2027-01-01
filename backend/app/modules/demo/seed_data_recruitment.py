"""The recruitment fixtures as one list per entity (HRP-1405).

The demo lays its recruitment data down in two layers: the base funnel of
``seed_data`` (HRP-250 - three vacancies, six candidates, the headline
interviews) and the extras of ``seed_data_recruitment_extras`` (HRP-281) on
top of it. ``seed`` writes both through one function
(``_create_recruitment_layer``); what a layer does its own way is a field of
the spec, set here and read there:

``layer``
    ``"base"`` or ``"extras"`` - which of the two passes of
    ``_create_recruitment_layer`` writes the row (the base funnel runs
    before the headline interviews, the extras after them).
``idempotent``
    The extras can be laid on a tenant that already holds some of them: a
    vacancy is found by its title and reused, a candidate whose live row is
    there is left alone, and so is a candidate of a vacancy the caller does
    not hold. The base funnel is written unconditionally - the seed returns
    before it on a tenant that has one - and a candidate of a vacancy that
    is not there is an error.
``has_transcript`` (candidates)
    Whether a transcript stands behind the candidacy once the interviews
    are seeded; ``ai_readiness`` says so. A base spec names it
    (``interview``); an extra has one when its analysis is a full one or
    its interview shape is transcribed and not archived.
``verdict_needs_interview`` (candidates)
    Seeded without the interviews, a base candidate who has one is written
    un-analysed - no verdict, no score. An extra is written with both, and
    ``seed._seed_spec_analysis`` clears them afterwards where the analysis
    is a full one.
``resume`` (candidates)
    The parsed resume the candidate card reads; ``None`` for none.

The fixtures stay where they are: a spec here is the fixture's own dict plus
the fields above. None of their names is in ``seed_i18n.TRANSLATABLE_KEYS``;
the ``resume`` payload is display text all the same, and ``localize``
translates it through its nested walk like any fixture dict.
"""

from __future__ import annotations

from app.modules.demo.seed_data import PARSED_RESUMES, VACANCIES, candidates
from app.modules.demo.seed_data_recruitment_extras import (
    EXTRA_CANDIDATES,
    EXTRA_PARSED_RESUMES,
    EXTRA_VACANCIES,
    INTERVIEW_SHAPES,
)


def vacancy_specs() -> list[dict]:
    """Every vacancy fixture, the base funnel's first."""
    return [
        *({**spec, "layer": "base", "idempotent": False} for spec in VACANCIES),
        *({**spec, "layer": "extras", "idempotent": True} for spec in EXTRA_VACANCIES),
    ]


def _extra_has_transcript(spec: dict) -> bool:
    # HRP-726: a *scheduled* or still-uploading interview is not a
    # transcript, and an archived one does not count either: both product
    # derivations filter ``archived_at IS NULL`` (``apply_ai_analysis_state``,
    # the reporting task), so a mirror claiming more than the data supports
    # is a value the list overwrites on the next read.
    shape = INTERVIEW_SHAPES.get(spec["interview_kind"] or "") or {}
    return spec.get("analysis_mode") == "full" or (
        shape.get("transcription_status") == "completed"
        and shape.get("status") != "archived"
    )


def candidate_specs() -> list[dict]:
    """Every candidate fixture, the base funnel's first - the order
    ``seed._seeded_candidacies`` ranks the candidacies in."""
    return [
        *(
            {
                **spec,
                "layer": "base",
                "idempotent": False,
                "has_transcript": spec["interview"],
                "verdict_needs_interview": spec["interview"],
                "resume": PARSED_RESUMES.get(spec["email"]),
            }
            for spec in candidates()
        ),
        *(
            {
                **spec,
                "layer": "extras",
                "idempotent": True,
                "has_transcript": _extra_has_transcript(spec),
                "verdict_needs_interview": False,
                "resume": EXTRA_PARSED_RESUMES.get(spec["email"]),
            }
            for spec in EXTRA_CANDIDATES
        ),
    ]


def of_layer(specs: list[dict], layer: str) -> list[dict]:
    """The specs one pass of the seed writes."""
    return [spec for spec in specs if spec["layer"] == layer]

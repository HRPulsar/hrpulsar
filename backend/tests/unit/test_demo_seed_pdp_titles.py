"""HRP-1076 (2): a demo plan's title names the plan, the period and the
person — ``{Development plan | Growth path} {quarter} — {full name}`` — and
nothing else: no status, no call to action, in every locale."""

from __future__ import annotations

import re

import pytest
from app.modules.demo.seed_data_assessments import PDPS
from app.modules.demo.seed_data_employees import NAME_POOL
from app.modules.demo.seed_i18n import localize, translate

PREFIXES = {
    "en": ("Development plan", "Growth path"),
    "de": ("Entwicklungsplan", "Entwicklungspfad"),
}  # ru lives in its ee twin: no Cyrillic in the public tree
QUARTER = r"Q[1-4](–Q[1-4])?"


def assert_titles_follow_the_format(
    locale: str, plan_words: tuple[str, ...] | None = None
) -> None:
    prefixes = "|".join(re.escape(p) for p in plan_words or PREFIXES[locale])
    for spec, localized in zip(PDPS, localize(PDPS, locale), strict=True):
        first, last = NAME_POOL[spec["employee_index"]]
        name = translate(f"{first} {last}", locale)
        pattern = rf"^({prefixes}) {QUARTER} — {re.escape(name)}$"
        assert re.match(pattern, localized["title"]), (
            f"{locale}: {localized['title']!r} is not '{{plan}} {{quarter}} — {name}'"
        )


@pytest.mark.parametrize("locale", ["en", "de"])
def test_plan_titles_follow_the_format(locale: str):
    assert_titles_follow_the_format(locale)


def test_the_demo_seeds_no_draft_plans():
    assert all(spec["status"] != "draft" for spec in PDPS)

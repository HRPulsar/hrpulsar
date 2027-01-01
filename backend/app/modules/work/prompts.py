"""Decomposition prompts (HRP-755, HRP-775): the catalog with its scopes,
the step attributes S1-S4 and the four rules of the process library, then
the few-shot examples. Templates stay English; the tenant's content
language is a directive the worker appends (HRP-480).

Since ``v2work.v5`` a breakdown is two calls (decision 2026-09-10): the
first splits the description into steps with the v4 prompt as it was, the
second classifies the fixed list in one call with the whole description as
context - the split-then-classify separation is what lifts recall, not
attention to one step at a time. The same second-pass prompt, narrowed to
one step and given the company's comment, reclassifies a step on request.

Since ``v2work.v7`` (W6, decision 2026-09-11) the first call also estimates
the step's ``hours_per_run`` and ``runs_per_year`` - the ordinal frequency
and effort scales are gone. ``_RULES`` is shared by both calls, so the
estimate directive rides in the second prompt too; its schema simply does
not ask for the numbers.

Since ``v2work.v8`` the second call says so itself: its answer drops the
numbers and must carry ``evidence`` - the schema requires the key, so an
answer shaped like the examples fails validation instead of landing with
every confidence empty.

Since ``v2work.v9`` (HRP-961) the rules that decide which code a step gets
are not written here: both calls embed ``conventions.render_rules()`` after
the catalog, the same block the competence mapping prompt embeds, so a step
and a person are judged by one text. What stays here is what only a
breakdown needs - how to cut steps, responsibility, hours, the schema. The
few-shot examples are printed as compact JSON.

Since ``v2work.v10`` (HRP-961, product answers of 2026-09-29) the P6 rule
also covers a check whose point is to pull or let the material through and
a negotiation that chooses the concession; the contract example carries it.

Since ``v2work.v11`` (HRP-1239) the first call is told, after the language
directive, that the language of the inputs does not decide the language of
the steps. The rules asked for the steps "as the source describes them" and
for a title "as in the source", and nothing said that this stops at the
wording: Russian leaked into the steps of companies whose content language
is another. Both phrases are gone; a title names the work the source
describes. The worker checks the answer all the same (``tasks.split_steps``).

Since ``v2work.v13`` (HRP-1280) the first call also names each step's
``phase``, the stage of the process it belongs to, in the same answer - the
process screen groups the steps by it. The examples carry phases; the
second call's schema does not ask for them.

Since ``v2work.v14`` (HRP-1281) the second call names each step's
``subject_area``, the business function whose department does it, from the
fixed list of ``company.subject_areas``; null when any department could.
Matching offers a step only people whose division has that area. The
examples carry the areas; the first call's schema does not ask for them.

Since ``v2work.v15`` (HRP-1290) the catalog is v1.2: P14, images, video or
audio generated from a brief, with its convention and boundary in the shared
block and one example step in the rebranding. A stored breakdown keeps its
codes until a step is reclassified or the breakdown is regenerated.

Since ``v2work.v16`` (HRP-1328) a reclassification's request says what the
company's comment may do: it counts as part of the step's description, so a
comment that describes work done in the step, or says a script or a bot does
it, gives codes to a step whose title alone reads as no capability, a comment
that says the step is only a signature or an outside party's approval takes
the codes away, a comment that says where the result goes decides the output
type, and any of them may be quoted as evidence.
A comment about anything else changes nothing - the conventions' empty list
included: every reclassification carries a comment. The rules ride in the
request, next to the comment: a breakdown's own classification carries none,
and its two prompts are byte for byte what v15 sent.

Since ``v2work.v17`` (HRP-1383) the first call marks a step the description
says code does - a script, a macro, a scheduled job, a software robot, an
n8n scenario, whoever starts it - with ``by_code``, and gives the code's
name in ``code_name`` where the source names it. Only what the source says
outright: a person with a tool, a ready-made system, a chat bot or an AI
assistant, a step that writes code and a plan to automate are not code. Such
a step gets the code of its operation rather than an empty list, or it would
be out of scope and the mark would do nothing. Its hours are those of the
work done by hand: asked for person-hours alone, the model answered 0 and
the step had none. The A/B test example carries one; the second call's
schema does not ask for the two fields.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

from app.modules.company.subject_areas import SUBJECT_AREAS
from app.modules.primitives.conventions import render_rules
from app.modules.work._examples import EXAMPLES
from app.modules.work.models import OUTPUT_TYPES, RESPONSIBILITIES

# Bumped on every change of this text; stamped on each session row.
# v12 (HRP-913): requirements and specifications are a document (P5), not
# the artifact built from them (P9) - the shared conventions block.
# v13 (HRP-1280): a phase per step.
# v14 (HRP-1281): a subject area per step, from the classify call.
# v15 (HRP-1290): catalog v1.2 - P14, media generated from a brief.
# v16 (HRP-1328): a reclassification's comment gives codes and an output type.
# v17 (HRP-1383): by_code and code_name of a step code does, from the first call.
PROMPT_VERSION = "v2work.v17"

# HRP-1239: follows the tenant's language directive on the first call - the
# one that writes prose - so "the language named above" is the directive's.
LANGUAGE_RULE = (
    "The inputs may be written in another language. Write each step's `title`, "
    "and its `description` when it has one, in the language named above all the "
    "same: translate the wording of the source, and keep only the name of a "
    "company, a product or a system as the source writes it."
)
# What the one retry adds when the answer came back in the wrong language.
LANGUAGE_CORRECTION = (
    "Your previous answer to this request was rejected: its steps were not "
    "written in the language named above. Answer again, with the steps' titles "
    "and descriptions in that language."
)

_RULES = """You break a described process or initiative into the ordered list of steps it consists of, and tag every step with the capability primitives it requires, from a fixed catalog.

Rules of decomposition:
- Reproduce the steps the source describes; do not improve, merge, reorder or complete the process. One step per unit of work that has its own output. Ten steps is typical; twenty is a lot.
- A sign-off, approval or hand-over that concludes a step stays inside that step. Split it into a step of its own only when the source names it as its own step.
- Tag every step by the conventions that follow the catalog: every capability the step exercises, only codes from the catalog, an empty list where the conventions say so. Usually one to three codes. A step whose work is done by code - a script, a software robot or an automation scenario, whoever starts it - is an operation run by rules: unless it is a signature or an approval, it gets the code of that operation by the conventions, not an empty list.
- Responsibility is a property of the step, not of the capability: `responsibility` names who answers for the outcome, whatever the capabilities are. `formal` when someone other than the doer signs the step off - a review, an acceptance, a mobilisation, a booking that the books depend on; `regulatory` for a step the law or a regulator can audit - a statutory deadline, a filing, a permit, a decision the regulator may review; `reputational` when the company's face is at stake with an outside party - a dispute, a negotiation, a public status; `none` for internal work nobody signs off, including analyses, postmortems and reviews of history.

Step attributes:
- `primitives`: every capability the step exercises; only codes from the catalog.
- `output_type`: `draft` when the step produces something a person or the next step reviews; `external_change` when it changes the world outside the process - a system record, a shipment, a signed document, a decision communicated.
- `reversibility` (`reversible`, `costly`, `irreversible`): only when the description states it, otherwise null. The company knows it; you do not.
- `hours_per_run` and `runs_per_year`: always give both, as numbers - your estimate of the person-hours one execution of the step takes and of how many times a year the step runs, for a typical company of this kind. Take what the description states (a monthly close runs 12 times a year; a step that happens only on a discrepancy runs less often than the rest) and estimate the remainder from the kind of work. For a step code does (`by_code`), `hours_per_run` is the time the same work would take a person by hand, not the time the code runs and not 0. The company will correct the numbers. The estimate is separate from the tagging: list every capability the step exercises exactly as you would without it.
- `title`: a short phrase naming the work the source describes; `description`: one sentence only when the title is not enough.
- `phase`: a short name, one to three words, of the stage of the process the step belongs to, in the language of the titles. Consecutive steps of one stage share the same phase; 2 to 6 phases per breakdown; a breakdown of three steps or fewer may use one phase.
- `by_code`: true only when the source says outright that code carries the step out today - a script, a program written for it, a macro, a scheduled (cron) job, something in Python or another programming language, a software robot (RPA) that works in the systems, a scenario built in n8n, Make or Zapier; a person who starts it or checks the result afterwards does not change that - an accountant runs a script that reconciles the statement, an analyst presses a macro in Excel. Otherwise false, and in doubt false. These are not code: a person who does the work in Excel, with SQL or in a system - the person is the doer; a ready-made system or service that does the step by itself, such as a CRM that sends the letter; a bot that talks to people, an AI assistant or a model - that is AI; a step whose result is code, such as writing or reviewing a script - code is the output there, not the doer; a wish or a plan to automate the step later.
- `code_name`: only with `by_code` true and only when the source names the code - its programming language, the tool it is built in or its own name ("Python", "n8n", "sync_orders.py"), exactly as the source writes it, never translated. Otherwise null: "script", "program", "robot" or "macro" alone is not a name.

Catalog:"""


_CLASSIFY_TASK = """Task of this call:
- The steps of the process are already fixed and listed in the request. Do not split, merge, rename or reorder them: return exactly one entry per step, in the order given.
- For every step give its `primitives` (every capability the step exercises, by the rules and boundaries above), `responsibility`, `output_type` and `subject_area`. Use the whole description and the neighbouring steps as context: a capability exercised by a neighbouring step is not exercised by this one.
- For every step give its `subject_area`: the business function whose department does the step, one key of: {areas}. Give null when any department could do the step - a manager's approval, a general meeting, a hand-over - or when the step needs several functions at once. Judge by the work itself, not by the company's industry: at a machine-tool maker, qualifying a lead is `sales` and designing an API is `software_development`. Training the company's own staff is `hr`; `consulting`, `education` and `healthcare` are the company's own service to its clients.
- When the request names a single step to classify, classify only that one. A comment from the company on that step is authoritative about what the step really is: classify by the comment, not by the title alone.
- The examples above show the answer of the first call. This call's answer has no `hours_per_run`, `runs_per_year`, `phase`, `by_code` or `code_name`, and it carries `evidence` on every step - an answer without `evidence` is rejected.
- For every code in `primitives` add one entry to `evidence`: the code, a verbatim fragment of the description (the `quote`) that shows the step exercises that capability, and your `confidence` from 0 to 1 that the code belongs on the step. A code you cannot tie to a fragment of the description gets confidence 0.5 or lower. `primitives` and `evidence` list the same codes.
- A doubtful code stays in `primitives` with a low confidence; do not drop it. A missing capability costs more than a doubtful one: it lets a step look coverable by an agent that cannot do it.""".replace(
    "{areas}", ", ".join(f"`{key}`" for key in SUBJECT_AREAS)
)


# HRP-1328: what the company's comment may do to the one step it is on. The
# model kept an empty list on "a bot sends it" - the title read as carrying
# out a decision made earlier - and tied evidence to the description alone.
# A comment is required on every reclassification, so the rules also say what
# it does not do: when, how often, which of our own people and with what tool
# change nothing. It changes the codes three ways, each by the conventions,
# none against them: it describes work (codes of that work); it says the step
# is only a signature or an outside party's approval (the empty list, also on
# a step that had codes); it names a program as the doer (measured: without
# this case "a bot sends it" stayed empty). The last is for a step the
# conventions leave empty and that is no signature or approval - a step with
# codes keeps them whatever runs it - and names no code: which code an
# operation gets is the conventions' to say. The evidence rule of the task
# block is restated for the description and the comment together, not
# replaced.
_COMMENT_RULES = """The comment counts as part of this step's description, and where it disagrees with the title or the description the comment wins. Classify the step by the title, the description and the comment together; an attribute differs from what the title and the description give only where the comment gives a reason for it:
- `primitives`: the conventions hold as they are, their empty list included - a signature under a decision made earlier, an approval made by an outside party or the bare carrying out of a decision made earlier gets no code. A comment that only says when or how often the step happens, which of the company's own people does it, or with what tool or through what service it is done changes nothing in the codes: a person using a tool or a service is still the doer. The comment changes the codes in three cases. One: it describes work done in the step - a check, a choice by rules, a text, a dialogue, an investigation, a decision, any work the conventions give a code to - and the step gets the codes of that work by the conventions, even where the title alone would get an empty list. Two: it says the step is no work of ours with a capability of its own - only a signature under a decision already made, or an approval made by an outside party such as a client or a regulator - and the step gets what the conventions give such a step, an empty list, even where the title alone would get codes. Three, only for a step the conventions would leave with an empty list - a step that has codes keeps them whatever runs it - and unless the step is a signature or an approval: the comment says a script, a bot or another program carries the step out on its own, with no person doing it - then the step is an operation that program runs by rules, and it gets the code of that operation by the conventions instead of an empty list.
- `output_type`: `draft` when the comment says the result stays inside the process - it goes to a colleague, a queue or the next step to be checked or decided on; `external_change` when it says the step itself changes something outside the process. A comment that says neither leaves it as the title and the description give it.
- `evidence`: for this step the rule of the task reads "the description or the comment": the `quote` of a code is a verbatim fragment of the description or of the comment, and a code you can tie to a fragment of neither gets confidence 0.5 or lower."""


def _catalog_lines(primitives: Sequence[Mapping[str, Any] | Any]) -> list[str]:
    lines = []
    for p in primitives:
        get = p.get if isinstance(p, Mapping) else lambda k, _p=p: getattr(_p, k, None)
        scope = f" Scope: {get('scope_en')}." if get("scope_en") else ""
        lines.append(
            f"- {get('code')} - {get('title_en')}.{scope} (kind: {get('kind')}, "
            f"AI verdict: {get('ai_verdict')})"
        )
    return lines


def _format_examples() -> list[str]:
    # Compact JSON: the six examples are the bulk of the prompt, and
    # indentation was a few thousand characters of whitespace per call.
    lines = ["Examples:"]
    for i, (question, answer) in enumerate(EXAMPLES, start=1):
        lines.append(f"Example {i} input:")
        lines.append(json.dumps(question, ensure_ascii=False))
        lines.append(f"Example {i} output:")
        lines.append(json.dumps(answer, ensure_ascii=False))
    return lines


def build_system_prompt(primitives: Sequence[Mapping[str, Any] | Any]) -> str:
    """``primitives`` are catalog rows or ``catalog_data.PRIMITIVES`` dicts,
    in catalog order, retired codes excluded by the caller."""
    return "\n".join(
        [
            _RULES,
            *_catalog_lines(primitives),
            "",
            render_rules(),
            "",
            *_format_examples(),
        ]
    )


def build_user_prompt(container: Mapping[str, Any]) -> str:
    payload = {
        key: container.get(key) for key in ("type", "title", "description", "goal")
    }
    return "Inputs:\n" + json.dumps(payload, ensure_ascii=False, indent=2)


def classify_system_blocks(primitives: Sequence[Mapping[str, Any] | Any]) -> list[str]:
    """The second pass as two blocks: the rules, catalog and examples the
    first pass sends byte for byte - the block the provider caches between
    the two calls (HRP-951) - then the task that pins the step list."""
    return [build_system_prompt(primitives), _CLASSIFY_TASK]


def build_classify_system_prompt(primitives: Sequence[Mapping[str, Any] | Any]) -> str:
    """The two blocks as one string."""
    return "\n\n".join(classify_system_blocks(primitives))


def build_classify_user_prompt(
    container: Mapping[str, Any],
    steps: Sequence[Mapping[str, Any]],
    *,
    only: int | None = None,
    comment: str | None = None,
) -> str:
    """``steps`` are the fixed list (title, optional description) in order;
    ``only`` is the 0-based index of the one step to classify, with the
    company's ``comment`` on it, when the call is a reclassification - the
    comment brings its rules with it (HRP-1328)."""
    listing = [
        f"{i}. {s['title']}"
        + (f" - {s['description']}" if s.get("description") else "")
        for i, s in enumerate(steps, start=1)
    ]
    parts = [build_user_prompt(container), "", "Steps:", *listing, ""]
    if only is None:
        parts.append(f"Classify all {len(steps)} steps.")
    else:
        parts.append(f"Classify only step {only + 1}: {steps[only]['title']}")
        if comment:
            parts.append(f"Comment from the company on this step: {comment}")
            parts.append(_COMMENT_RULES)
    return "\n".join(parts)


__all__ = [
    "LANGUAGE_CORRECTION",
    "LANGUAGE_RULE",
    "OUTPUT_TYPES",
    "PROMPT_VERSION",
    "RESPONSIBILITIES",
    "build_classify_system_prompt",
    "build_classify_user_prompt",
    "build_system_prompt",
    "build_user_prompt",
    "classify_system_blocks",
]

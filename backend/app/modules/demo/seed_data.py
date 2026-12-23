"""Static fixtures for the investor-grade demo seed (HRP-250 — D2).

Two consumers:

* ``app.modules.demo.seed.clone_seed_into_demo_tenant`` — hosted demo
  sandbox endpoint (D3) clones these fixtures into a freshly created
  per-session ``Tenant``.
* ``scripts/seed_demo_investor.py`` — self-hosted CLI applies the same
  fixtures on top of the base ``Pulsar Technologies`` tenant.

One source of truth, two applications. The literals here are the
canonical demo dataset:
3 vacancies, 6 candidates, 2 completed interviews with deep AI
analysis (Elena + Tomás), and the matching interview transcript.

HRP-666: three candidates per vacancy, no more — and the three read as
strong / mixed / weak, so a visitor can see *why* one is recommended
without opening anything.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any

from app.modules.demo.seed_data_profiles import PROFILE_COMPETENCES

logger = logging.getLogger(__name__)


# Marker used to tag every row that belongs to this seed pack, so the
# self-hosted CLI can wipe just the investor data without touching the
# base tenant. Hosted demo tenants don't need it — purge cascades drop
# the whole tenant anyway — but tagging stays consistent across both
# applications so downstream code (analytics, exports) can filter.
INVESTOR_MARKER = "demo-investor"


# Canonical email of the demo's headline candidate. Source-of-truth for
# seed_data.candidates() below and the analysis killswitch
# (``recruitment.tasks.demo_analysis``) — keep them in lockstep by
# importing from here instead of duplicating the string.
DEMO_FIRST_SCREEN_CANDIDATE_EMAIL = "elena.volkova@example.com"


# Transcript is packaged alongside the module so an installed wheel
# can read it without depending on the source tree layout.
TRANSCRIPT_PATH = (
    Path(__file__).resolve().parent / "seed_assets" / "interview-transcript-elena.txt"
)


_TRANSCRIPT_FALLBACK = "Transcript artifact not bundled."


# HRP-275: the bundled transcripts are diarized on the page as
# ``[HH:MM:SS] Speaker: line``. Both writers of a demo transcript (the
# seed and the kill-switch replay) turn them back into InterviewSegment
# rows, so the transcript panel shows speakers and timecodes the way a
# diarizing provider would instead of one undifferentiated blob — the
# demo has no media to transcribe, but it should still look transcribed.
_SEGMENT_LINE = re.compile(
    r"^\[(?P<h>\d{2}):(?P<m>\d{2}):(?P<s>\d{2})\]\s*(?P<speaker>[^:]{1,40}):\s*(?P<text>.+)$"
)

# Last line of a transcript has no successor to bound it.
TRAILING_SEGMENT_SECONDS = 30


def parse_transcript_segments(transcript: str) -> list[dict]:
    """Split a bundled demo transcript into segment dicts.

    Header lines (title, candidate, date) carry no timecode and are
    skipped. ``end_sec`` is the next segment's start, so the player's
    sync-scroll has a window to highlight; the last line gets a fixed
    tail. An unparseable transcript yields an empty list and the caller
    falls back to showing the blob.
    """
    rows: list[dict] = []
    for line in (transcript or "").splitlines():
        match = _SEGMENT_LINE.match(line.strip())
        if match is None:
            continue
        start = (
            int(match.group("h")) * 3600
            + int(match.group("m")) * 60
            + int(match.group("s"))
        )
        rows.append(
            {
                "speaker": match.group("speaker").strip(),
                "start_sec": float(start),
                "text": match.group("text").strip(),
            }
        )
    for current, following in zip(rows, rows[1:], strict=False):
        current["end_sec"] = following["start_sec"]
    if rows:
        rows[-1]["end_sec"] = rows[-1]["start_sec"] + TRAILING_SEGMENT_SECONDS
    return rows


def load_transcript() -> str:
    """Read the packaged Elena interview transcript.

    Picks the seed-locale variant (``interview-transcript-elena.<locale>.txt``)
    when one is bundled, falling back to the English asset, and finally
    to a one-line stub when no asset is present so the seed still
    produces a syntactically valid Interview row in a stripped-down
    distribution.
    """
    from app.modules.demo.seed_i18n import ee_asset_path, seed_locale

    locale = seed_locale()
    paths = [TRANSCRIPT_PATH]
    if locale != "en":
        name = f"interview-transcript-elena.{locale}.txt"
        ee_path = ee_asset_path(name)
        if ee_path is not None:
            paths.insert(0, ee_path)
        paths.insert(0, TRANSCRIPT_PATH.with_name(name))
    for path in paths:
        try:
            return path.read_text(encoding="utf-8")
        except OSError:
            continue
    logger.warning("demo seed: transcript missing at %s, using stub", TRANSCRIPT_PATH)
    return _TRANSCRIPT_FALLBACK


# ---------------------------------------------------------------------------
# Vacancies
# ---------------------------------------------------------------------------

VACANCIES: list[dict] = [
    {
        "key": "senior-backend",
        # HRP-726: the vacancy list's Position column reads
        # ``Vacancy.position_id`` — every seeded role now names a
        # position from the company ladder instead of printing "---".
        "position_key": "p-be-l3",
        "title": "Senior Backend Engineer — Payments",
        "description": (
            "Own the merchant settlement pipeline. Python, FastAPI, "
            "PostgreSQL, Kafka. 50,000 active merchants, 2M transactions/day."
        ),
        # HRP-1353: the Overview tab prints every one of these, and printed
        # "---" for all of them. Index into ``EMPLOYEE_ASSIGNMENTS``: Adam
        # Kovacs, the Backend EM - not Daria Volkova, whose surname the
        # headline candidate Elena Volkova shares in en and ru.
        "hiring_manager_index": 0,
        "requirements": (
            "6+ years of backend development, 3+ of them owning a production service.\n"
            "Python in production: asyncio, typing, profiling.\n"
            "PostgreSQL beyond CRUD: query plans, indexes, migrations under load.\n"
            "Event streaming with Kafka or a similar broker.\n"
            "Payments or ledger experience is a plus."
        ),
        "responsibilities": (
            "Own the merchant settlement pipeline from ingestion to payout.\n"
            "Design and review changes to the ledger and reconciliation services.\n"
            "Take part in the on-call rotation, one week in six.\n"
            "Mentor two mid-level engineers on the team."
        ),
        "conditions": (
            "Full-time, hybrid: two office days a week in Berlin.\n"
            "30 days of paid leave.\n"
            "A yearly budget for conferences and courses.\n"
            "Relocation support."
        ),
        "tasks_main": (
            "Take over the settlement batch job and cut its run from 4 hours to under 1.\n"
            "Move reconciliation from nightly batches to Kafka events.\n"
            "Write the runbook for settlement incidents."
        ),
        "tasks_additional": (
            "Review the SEPA payout integration before the provider switch.\n"
            "Join the technical interviews for the backend team."
        ),
        "tasks_kpi": (
            "Settlement run finished by 06:00 on 99% of days.\n"
            "Reconciliation mismatches below 0.01% of transactions.\n"
            "Every settlement incident gets a post-mortem within 5 working days."
        ),
        "language": "en",
        "location": "Berlin (hybrid)",
        "employment_type": "full_time",
        "salary_min": 90000,
        "salary_max": 115000,
        "salary_currency": "EUR",
        "status": "open",
        # HRP-667: the library-linked requirements the internal matcher
        # reads. The ``profile`` block below is what the AI scores a
        # *candidate* against — free-text slugs the talent-market matcher
        # cannot resolve — so without these rows the headline vacancy
        # could not be posted to the internal talent market at all.
        #
        # Two invariants, both inherited from ``seed_data_talent_market``:
        # only competences the demo actually assesses can carry a card
        # (``_comp_percent_from_map`` scores an unassessed one as 0), and
        # the set has to leave somebody above the bar. The bridge builds
        # the card at the product default of 80%, and the seeded backend
        # engineers clear python + distributed but not python +
        # distributed + postgres — a third row would put the whole pool
        # in the seventies and print "nobody inside fits" on the one
        # screen this feature exists to demonstrate.
        "library_competences": [
            {"competence_key": "c-python", "skill_level_key": "sl-l3"},
            {"competence_key": "c-distributed", "skill_level_key": "sl-l3"},
        ],
        "profile": {
            # Soft competences carry slug ids too so the AI analysis can
            # mint AIAssessment rows for them and the Compact matrix
            # surfaces every dimension Elena's interview was scored on
            # (ownership / mentorship would otherwise be silently dropped
            # because the matrix iterates ``profile.competences`` only).
            "competences": PROFILE_COMPETENCES["senior-backend"],
            "soft_competences": [
                "Written communication (ADRs, post-mortems)",
            ],
            "disqualifiers": [
                "No prior backend ownership of a production service",
                "Unexplained resume gap > 12 months",
            ],
        },
    },
    {
        "key": "product-designer",
        "anchor_division_key": "design",
        "position_key": "p-designer-senior",
        "title": "Product Designer — Recruiting Suite",
        "description": (
            "Shape the recruiter and hiring-manager surfaces. End-to-end "
            "ownership of vacancy, candidate and interview review flows."
        ),
        "hiring_manager_index": 24,  # Yara Saito, head of Design
        "requirements": (
            "5+ years of product design on a B2B or SaaS product.\n"
            "A portfolio with at least two shipped flows, from research to release.\n"
            "Figma components and variants; you have contributed to a design system.\n"
            "You run user interviews yourself."
        ),
        "responsibilities": (
            "Design the recruiter and hiring-manager screens: vacancy, candidate, interview review.\n"
            "Talk to recruiters every sprint and bring what you learn into the backlog.\n"
            "Hand over specs the frontend team can build without a follow-up call.\n"
            "Keep the recruiting screens consistent with the design system."
        ),
        "conditions": (
            "Full-time, remote within EU time zones.\n"
            "A team week in Berlin twice a year, travel paid.\n"
            "A yearly learning budget.\n"
            "A laptop and a monitor of your choice."
        ),
        "tasks_main": (
            "Redesign the candidate page so the decision, the resume and the scores fit one screen.\n"
            "Test the new Decisions view with five recruiters and ship the fixes.\n"
            "Document the recruiting patterns in the design system."
        ),
        "tasks_additional": (
            "Review the interview analysis screen with the AI team.\n"
            "Prepare the screenshots for the help center."
        ),
        "tasks_kpi": (
            "A recruiter decides on a candidate in under 3 minutes in usability tests.\n"
            "At least 4 of 5 recruiters finish the new flow without help.\n"
            "No one-off components outside the design system."
        ),
        "language": "en",
        "location": "Remote (EU timezone)",
        "employment_type": "full_time",
        "salary_min": 75000,
        "salary_max": 100000,
        "salary_currency": "EUR",
        "status": "open",
        # HRP-726: same library-linked requirements the headline role
        # carries, so "search inside first" scores this vacancy too and
        # the recruiter no longer opens on the "add competences" banner.
        "library_competences": [
            {"competence_key": "c-design-systems", "skill_level_key": "sl-l3"},
            {"competence_key": "c-user-research", "skill_level_key": "sl-l2"},
        ],
        "profile": {
            "competences": PROFILE_COMPETENCES["product-designer"],
        },
    },
    {
        "key": "customer-success",
        "anchor_division_key": "gtm",
        # HRP-1353: the ladder carries a Customer Success Lead rung now -
        # anchoring this role to the nearest commercial one printed
        # "Account Executive", leaving it NULL printed "---".
        "position_key": "p-cs-lead",
        "title": "Customer Success Lead — Enterprise",
        "description": (
            "First CS hire. Own onboarding, expansion and retention for our "
            "first 25 enterprise customers."
        ),
        "hiring_manager_index": 33,  # Hannah Adler, head of Go-to-Market
        "requirements": (
            "5+ years in customer success or account management for B2B SaaS.\n"
            "You have owned enterprise accounts with 1,000+ seats.\n"
            "You have built an onboarding or renewal playbook from scratch.\n"
            "Fluent English; German is a plus."
        ),
        "responsibilities": (
            "Own onboarding, expansion and retention for the first 25 enterprise customers.\n"
            "Run a quarterly business review with every account.\n"
            "Bring customer feedback to the product team every month.\n"
            "Set up the customer success playbook and the account health score."
        ),
        "conditions": (
            "Full-time, Berlin or London office, two remote days a week.\n"
            "Variable pay tied to net revenue retention.\n"
            "A yearly learning budget.\n"
            "Customer travel paid by the company."
        ),
        "tasks_main": (
            "Meet all 25 accounts and agree on success criteria with each.\n"
            "Write the onboarding playbook and run the next three onboardings with it.\n"
            "Build a health score from product usage and support data."
        ),
        "tasks_additional": (
            "Find reference customers for the sales team.\n"
            "Draft the job description for the second CS hire."
        ),
        "tasks_kpi": (
            "Net revenue retention of 110% or more.\n"
            "Gross churn below 5% a year.\n"
            "Every new account onboarded within 30 days."
        ),
        "language": "en",
        "location": "Berlin or London",
        "employment_type": "full_time",
        "salary_min": 85000,
        "salary_max": 110000,
        "salary_currency": "EUR",
        "status": "open",
        "library_competences": [
            {"competence_key": "c-customer-discovery", "skill_level_key": "sl-l3"},
            {"competence_key": "c-cross-fn", "skill_level_key": "sl-l2"},
        ],
        "profile": {
            "competences": PROFILE_COMPETENCES["customer-success"],
        },
    },
]


# ---------------------------------------------------------------------------
# Candidates
# ---------------------------------------------------------------------------


# HRP-726: short seeded transcripts for the supporting funnels. Inline
# strings rather than ``seed_assets`` files: the whole transcript is one
# ``transcript`` value, so it costs a single catalog entry per interview
# instead of a three-file asset set per locale. Format is the diarized
# ``[HH:MM:SS] Speaker: line`` one ``parse_transcript_segments`` reads,
# so the panel shows speakers and timecodes like the Elena asset does.
_SOFIA_TRANSCRIPT = """Interview - Product Designer - Recruiting Suite
Candidate: Sofia Hartmann

[00:00:12] Recruiter: Walk me through the FlixBus checkout redesign - what problem were you actually solving?

[00:01:05] Candidate: Drop-off at the payment step. We assumed it was the form; the research said it was the price changing between search and checkout.

[00:02:20] Recruiter: How did you find that?

[00:03:02] Candidate: Eleven session recordings and six interviews. I ran them myself, a researcher helped me synthesise.

[00:05:40] Recruiter: And the design system - you built it from scratch?

[00:06:30] Candidate: From scratch. Twelve components at first, then adoption across four squads. The hard part was migration, not the components.

[00:09:15] Recruiter: What broke?

[00:10:02] Candidate: Two squads forked the button. We fixed it by making the system easier to use than the fork, not by writing a rule.

[00:13:40] Recruiter: What do you know about recruiting workflows?

[00:14:25] Candidate: Honestly, very little. I would want to sit with two recruiters for a week before drawing anything.
"""

_AISHA_TRANSCRIPT = """Interview - Customer Success Lead - Enterprise
Candidate: Aisha Patel

[00:00:10] Recruiter: You grew net revenue retention from 108 to 124. What actually moved it?

[00:00:58] Candidate: Two things. We stopped treating renewal as a date and started treating it as a quarter. And we let go of the accounts we could not save, early enough to reinvest the time.

[00:02:45] Recruiter: How do you decide an account cannot be saved?

[00:03:30] Candidate: No executive sponsor after two attempts, and usage flat for a quarter. If both are true I say so out loud instead of running a rescue play nobody believes in.

[00:06:10] Recruiter: You would be our first CS hire. No playbook, no team.

[00:07:00] Candidate: That is the part I want. I would spend the first month on the twenty-five accounts we already have and write the playbook out of what I find, not out of what I did at Gong.

[00:10:20] Recruiter: What would you need from us?

[00:11:05] Candidate: Product access to usage data on day one. Without it I am guessing, and guessing is how customer success turns into a support queue.
"""


# HRP-980: Tomás' recruiter screen used to ship as "[Transcript redacted
# for demo brevity.]" while his analysis cited six competences — evidence
# with nothing behind it. A real, short transcript gives every citation a
# segment to stand on (and the red flag its "eighteen months").
_TOMAS_TRANSCRIPT = """Interview - Senior Backend Engineer - Payments
Candidate: Tomás Becker

[00:00:15] Recruiter: Thanks for joining, Tomás. Let's start with what you do at Adyen today.

[00:00:40] Candidate: I am on the merchant settlement team. We compute what every merchant is owed at the end of the day and push the payouts. I have been on that pipeline for about a year and a half.

[00:03:10] Recruiter: What would you say about scale, how the on-call rotation works there, and how you reconcile settlements?

[00:03:45] Candidate: Reconciliation runs against the bank statements every night, and anything that does not match opens a ticket for the morning shift.

[00:07:20] Recruiter: Say a payout write succeeds and the message to the transfer service is lost. What happens?

[00:07:55] Candidate: That is why we write the transfer request into an outbox table in the same transaction as the settlement row. A relay reads the outbox and publishes it, so either both happen or neither does.

[00:12:30] Recruiter: Which stack is the settlement service on?

[00:12:58] Candidate: Python, FastAPI, async all the way down. The one trap is a blocking call inside a coroutine - we had a sync HTTP client in there once and the whole worker stalled.

[00:17:40] Recruiter: How comfortable are you with Postgres?

[00:18:05] Candidate: I can read a query plan and spot a sequential scan. Schema migrations were always owned by the platform team, so I have not run one myself.

[00:23:15] Recruiter: Walk me through designing payouts for a new market.

[00:23:50] Candidate: Aggregate per merchant, apply the fee table, create the transfer, mark the settlement paid. If the bank rejects a transfer I would probably just retry it.

[00:30:05] Recruiter: Have you been on call for it?

[00:30:30] Candidate: Yes, I carry the settlement pager one week in four. When a fix needed a design change I wrote it up and took it to the staff engineer rather than deciding alone.

[00:36:40] Recruiter: Anything you want to ask us?

[00:37:05] Candidate: How fast can you move? I am talking to two other companies and expect offers in the next couple of weeks.
"""


def candidates() -> list[dict]:
    """Return the candidate fixtures.

    A function (not a module-level constant) so the literal isn't built
    at import time — the CLI imports this module for cleanup paths that
    never touch the candidate list, and we'd rather not eat the alloc.
    """
    return [
        # --- Senior Backend Engineer pipeline ---
        {
            "vacancy_key": "senior-backend",
            "first_name": "Elena",
            "last_name": "Volkova",
            "email": DEMO_FIRST_SCREEN_CANDIDATE_EMAIL,
            "phone": "+49 30 23125 001",
            "location": "Berlin, Germany",
            "current_position": "Staff Engineer @ Klarna",
            "years": 9,
            "linkedin": "https://www.linkedin.com/in/elenavolkova-hrp-demo",
            "recruiter_note": "Offer sent; she asked for a week to decide. Notice period: two months.",
            # HRP-1353: the stage each held interview took place on - the
            # Interview row has no stage; ``_seed_stage_history`` reads it.
            "held_interview_stage": "tech_interview",
            "status": "offer",
            "ai_verdict": "recommended",
            "ai_summary": (
                "Nine years of payments-infra experience, owned a non-trivial "
                "Ruby→Python rewrite at Klarna with measurable latency wins. "
                "Strong systems thinking, comfortable on-call, mentors others."
            ),
            "ai_strength": "Owned end-to-end migration of payments reconciliation pipeline at scale.",
            "ai_risk": "Has not run merchant-side SEPA settlements specifically; ramp on domain expected.",
            "ai_mitigation": "Probe domain knowledge in a follow-up technical panel; pair with senior payments engineer on first sprint.",
            "interview": True,
            # HRP-666: the hiring manager scored her too, and lands where
            # the AI did — the demo's "both sides agree" row. Levels of the
            # default 1..4 assessment scale, keyed by the profile slug.
            "manager_scores": {
                "python-advanced": 4,
                "distributed-systems": 4,
                "postgres-advanced": 3,
                "system-design": 4,
                "payments-domain": 3,
                "ownership": 4,
                "mentorship": 3,
            },
        },
        {
            "vacancy_key": "senior-backend",
            "first_name": "Priya",
            "last_name": "Shah",
            "email": "priya.shah@example.com",
            "phone": "+91 98765 43210",
            "location": "Bangalore, India",
            "current_position": "Software Developer @ Freshworks",
            "years": 3,
            "linkedin": "https://www.linkedin.com/in/priyashah-hrp-demo",
            "recruiter_note": "Applied through the careers page. Below the senior bar on paper; keep in mind for a middle-level opening.",
            "status": "new",
            "ai_verdict": "not_recommended",
            "ai_summary": (
                "Three years of experience overall, mostly small-team work, no "
                "senior-level backend ownership demonstrated."
            ),
            "ai_strength": "Self-driven; has earned AWS Cloud Practitioner and pursues algorithmic study.",
            "ai_risk": "Years of experience and scope are below the senior bar for this role.",
            "ai_mitigation": "Decline for senior role; consider for future mid-level opening if pipeline has room.",
            "interview": False,
        },
        {
            "vacancy_key": "senior-backend",
            "first_name": "Tomás",
            "last_name": "Becker",
            "email": "tomas.becker@example.com",
            "phone": "+34 600 123 456",
            "location": "Barcelona, Spain",
            "linkedin": "https://www.linkedin.com/in/tomasbecker-hrp-demo",
            "recruiter_note": "Interviewing elsewhere too and wants an answer within two weeks. Salary expectation at the top of the band.",
            # HRP-1353: his hand-built interview is a recruiter screen.
            "held_interview_stage": "screening",
            "current_position": "Senior Backend Engineer @ Adyen",
            "years": 7,
            "status": "interview",
            "ai_verdict": "needs_check",
            "ai_summary": (
                "Direct payments-domain experience at Adyen with strong "
                "distributed-systems chops, but the screen never covered "
                "mentorship or cross-team work."
            ),
            "ai_strength": "Direct merchant-settlement experience at Adyen scale.",
            "ai_risk": "Likely to receive competing offers; comp negotiation may stretch.",
            "ai_mitigation": "Move fast; involve VP Engineering early to close.",
            "interview": True,
            "transcript": _TOMAS_TRANSCRIPT,
            # HRP-666: the demo's "the two sides disagree" row. The AI
            # rated the Adyen payments background near the top; the
            # manager who talked to him did not, so the Divergence badge
            # and the candidate-card divergence text have one concrete,
            # explainable cell to point at.
            "manager_scores": {
                "python-advanced": 3,
                "distributed-systems": 3,
                "payments-domain": 2,
                "mentorship": 3,
            },
        },
        # --- Product Designer pipeline ---
        {
            "vacancy_key": "product-designer",
            "first_name": "Sofia",
            "last_name": "Hartmann",
            "email": "sofia.hartmann@example.com",
            "phone": "+49 89 99998 001",
            "location": "Munich, Germany",
            "linkedin": "https://www.linkedin.com/in/sofiahartmann-hrp-demo",
            "recruiter_note": "Portfolio review done; next, a design exercise on the candidate page.",
            "current_position": "Senior Product Designer @ FlixBus",
            "years": 8,
            # ``screen`` so the funnel column matches her ``interview=False``
            # state — a previous fixture had her at the ``interview``
            # stage with no Interview row, which made her card show
            # "resume only" while she sat in the Interview column.
            "status": "screen",
            "ai_verdict": "recommended",
            "ai_summary": "Strong consumer travel design background, owns systems-thinking and research.",
            "ai_strength": "Built the booking design system at FlixBus from scratch.",
            "ai_risk": "Has only worked on consumer travel; broader range untested.",
            "ai_mitigation": "Probe motivation in next round; ask for portfolio across other domains if any.",
            # HRP-726: the supporting funnels get the same treatment the
            # headline one has had since HRP-666 — a real interview, a
            # real analysis run and a real manager round behind every
            # number the list prints. ``analysis_mode`` drives
            # ``build_candidate_analysis``; the verdict panel reuses the
            # four ``ai_*`` strings above so the mirror columns on
            # ``candidate_vacancies`` cannot drift from the run.
            "interview": True,
            "analysis_mode": "full",
            "next_step": "final_decision",
            "title_prefix": "Portfolio review — ",
            "held_interview_stage": "tech_interview",
            "duration_minutes": 45,
            "days_ago": 4,
            "transcript": _SOFIA_TRANSCRIPT,
            "competence_notes": [
                {
                    "competence_id": "product-design",
                    "score": 0.88,
                    "status": "assessed",
                    "quotes": [
                        "We assumed it was the form; the research said it was the price changing between search and checkout.",
                    ],
                    "reasoning": (
                        "Framed the checkout problem from research rather than "
                        "from the form, and carried it through to a shipped "
                        "metric."
                    ),
                },
                {
                    "competence_id": "design-systems",
                    "score": 0.9,
                    "status": "assessed",
                    "quotes": [
                        "Twelve components at first, then adoption across four squads.",
                        "We fixed it by making the system easier to use than the fork, not by writing a rule.",
                    ],
                    "reasoning": (
                        "Built the FlixBus system from scratch and solved "
                        "adoption by making it easier to use than the fork."
                    ),
                },
                {
                    "competence_id": "user-research",
                    "score": 0.7,
                    "status": "assessed",
                    "quotes": [
                        "Eleven session recordings and six interviews. I ran them myself, a researcher helped me synthesise.",
                    ],
                    "reasoning": (
                        "Runs her own interviews and recordings, but hands "
                        "synthesis to a researcher."
                    ),
                },
                {
                    "competence_id": "recruiting-workflows",
                    "score": None,
                    "status": "insufficient",
                    "reasoning": "Knows little about recruiting work yet and plans to sit with recruiters before designing.",
                    "quotes": [
                        "Honestly, very little. I would want to sit with two recruiters for a week before drawing anything."
                    ],
                },
            ],
            "blind_spots": [
                {
                    "competence_id": "user-research",
                    "human_score": None,
                    "suggested_question": (
                        "How would you plan research for a recruiter workflow "
                        "you have never used yourself?"
                    ),
                },
            ],
            "process_findings": [
                {
                    "finding_type": "too_detailed",
                    "severity": "minor",
                    "citations": [],
                    "full_description": (
                        "Nine minutes went into design-system migration while "
                        "the recruiting domain got the last two."
                    ),
                    "positive_reframe": (
                        "The systems depth was convincing; a time box would "
                        "leave room for the domain questions."
                    ),
                },
            ],
            "manager_scores": {
                "product-design": 4,
                "design-systems": 4,
                "user-research": 3,
            },
        },
        {
            "vacancy_key": "product-designer",
            "first_name": "James",
            "last_name": "O'Brien",
            "email": "james.obrien@example.com",
            "phone": "+353 1 234 5678",
            "location": "Dublin, Ireland",
            "linkedin": "https://www.linkedin.com/in/jamesobrien-hrp-demo",
            "recruiter_note": "Referred by a designer on the team. The portfolio is mostly dashboards; ask for an onboarding or content flow.",
            "current_position": "Product Designer @ Revolut",
            "years": 5,
            "status": "new",
            "ai_verdict": "needs_check",
            "ai_summary": "Capable designer with relevant enterprise context.",
            "ai_strength": "Has shipped payments-facing enterprise workflows.",
            "ai_risk": "Portfolio leans heavily on dashboards; less evidence of editorial UX.",
            "ai_mitigation": "Request to see process work on a complex flow.",
            "interview": False,
            # No ``manager_scores``: every funnel keeps one candidate
            # nobody has scored yet, so "Not scored yet" in the MANAGER
            # column is a true statement rather than missing seed data.
            "analysis_mode": "resume_only",
            "next_step": "schedule_interview",
            "competence_notes": [
                {
                    "competence_id": "product-design",
                    "score": 0.7,
                    "status": "assessed",
                    "reasoning": (
                        "Two years of business-account dashboards at Revolut, "
                        "all inside an existing design system."
                    ),
                    "source_company": "Revolut",
                    "source_period": "2022",
                    "skill": "Dashboards",
                },
                {
                    "competence_id": "design-systems",
                    "score": None,
                    "status": "not_covered",
                    "reasoning": (
                        "Works to an existing design system; the resume shows "
                        "no ownership of one."
                    ),
                },
                {
                    "competence_id": "user-research",
                    "score": None,
                    "status": "not_covered",
                    "reasoning": "No research work anywhere on the resume.",
                },
                {
                    "competence_id": "recruiting-workflows",
                    "score": None,
                    "status": "not_covered",
                    "reasoning": "Nothing on the resume touches recruiting or HR products.",
                },
            ],
            "blind_spots": [
                {
                    "competence_id": "recruiting-workflows",
                    "human_score": None,
                    "suggested_question": "Which hiring tool have you used as a candidate or interviewer, and what would you fix in it first?",
                },
                {
                    "competence_id": "design-systems",
                    "human_score": None,
                    "suggested_question": "Have you added a component to the shared library yourself? How did it get accepted?",
                },
                {
                    "competence_id": "user-research",
                    "human_score": None,
                    "suggested_question": (
                        "Which decision on your last project came from "
                        "research rather than from a stakeholder?"
                    ),
                },
            ],
        },
        # --- Customer Success pipeline ---
        {
            "vacancy_key": "customer-success",
            "first_name": "Aisha",
            "last_name": "Patel",
            "email": "aisha.patel@example.com",
            "phone": "+44 20 7946 0321",
            "location": "London, UK",
            "linkedin": "https://www.linkedin.com/in/aishapatel-hrp-demo",
            "recruiter_note": "Hiring manager interview done. Salary expectation above the band; discuss variable pay.",
            "current_position": "Senior CSM @ Gong",
            "years": 7,
            "status": "interview",
            "ai_verdict": "recommended",
            "ai_summary": "Top-of-funnel CS leader with measurable NRR impact.",
            "ai_strength": "Grew NRR from 108% to 124% at Gong over two years.",
            "ai_risk": "Comp expectations may exceed band.",
            "ai_mitigation": "Discuss equity-heavy package early.",
            "interview": True,
            "analysis_mode": "full",
            "next_step": "final_decision",
            "title_prefix": "Hiring manager interview — ",
            "held_interview_stage": "manager_interview",
            "duration_minutes": 40,
            "days_ago": 6,
            "transcript": _AISHA_TRANSCRIPT,
            "competence_notes": [
                {
                    "competence_id": "saas-cs",
                    "score": 0.9,
                    "status": "assessed",
                    "quotes": [
                        "We stopped treating renewal as a date and started treating it as a quarter.",
                        "No executive sponsor after two attempts, and usage flat for a quarter.",
                    ],
                    "reasoning": (
                        "Treats renewal as a quarter, not a date, and has a "
                        "written rule for when to stop rescuing an account."
                    ),
                },
                {
                    "competence_id": "enterprise-accounts",
                    "score": 0.85,
                    "status": "assessed",
                    "quotes": [
                        "And we let go of the accounts we could not save, early enough to reinvest the time.",
                        "I would spend the first month on the twenty-five accounts we already have",
                    ],
                    "reasoning": (
                        "Carried eighteen enterprise accounts and the "
                        "retention number attached to them."
                    ),
                },
                {
                    "competence_id": "cs-playbooks",
                    "score": 0.75,
                    "status": "assessed",
                    "reasoning": "Would write the first playbook from the accounts already here rather than copy her last company's.",
                    "quotes": [
                        "That is the part I want. I would spend the first month on the twenty-five accounts we already have and write the playbook out of what I find, not out of what I did at Gong."
                    ],
                },
            ],
            "blind_spots": [
                {
                    "competence_id": "saas-cs",
                    "human_score": None,
                    "suggested_question": (
                        "How would you run onboarding for a customer with no "
                        "dedicated admin on their side?"
                    ),
                },
            ],
            "process_findings": [
                {
                    "finding_type": "leading_question",
                    "severity": "minor",
                    "citations": [],
                    "full_description": (
                        "The question already named the missing playbook, so "
                        "the candidate was handed the answer the round was "
                        "meant to surface."
                    ),
                    "positive_reframe": (
                        "Ask what the first month looks like without naming "
                        "the gap first."
                    ),
                },
            ],
            "manager_scores": {"saas-cs": 4, "enterprise-accounts": 4},
        },
    ]


# ---------------------------------------------------------------------------
# Deep AI analysis for the two completed interviews
# ---------------------------------------------------------------------------

# ``analysis_data`` mirrors ``InterviewAnalysisResult`` (prompts_interview.py)
# field for field — the same payload ``analyze_interview_task`` writes on the
# real path. The demo renders through the production components, so a shape
# that diverges here shows up as an empty panel on the demo and nowhere else
# (HRP-598). ``competence_id`` carries the slug used in
# ``VACANCIES[*].profile.competences``: the UI resolves the display name
# through the profile, and the killswitch mints the same UUID the Canvas /
# Compact matrix looks up. Scores are on the canonical 0..1 raw AI scale.


def _cite(*quotes: str) -> list[dict]:
    """Citations given by their quote alone (HRP-980).

    Each quote is a verbatim fragment of the seeded transcript; the seed
    anchors it on the segment that holds it — ``segment_id`` and the
    segment's own timecodes — through the same check the real analysis
    runs (``check_analysis_citations``), so a quote the transcript does
    not hold can never reach the demo.
    """
    return [
        {"segment_id": None, "start_sec": None, "end_sec": None, "quote": quote}
        for quote in quotes
    ]


ELENA_INTERVIEW_ANALYSIS: dict = {
    "data_completeness": "full",
    "verdict": "recommended",
    "verdict_summary": (
        "Strong recommend. Elena demonstrated senior-level systems thinking on "
        "the settlement design question, including idempotency, reconciliation "
        "and partition strategy. Self-aware about domain gaps and proposed a "
        "concrete ramp plan."
    ),
    "key_strength": (
        "Designed the settlement system in real-time including a reconciliation "
        "loop for the case where the SEPA gateway loses idempotency keys — a "
        "trap most candidates miss."
    ),
    "key_risk": (
        "No direct experience with EUR merchant settlements at our exact volume. "
        "Has shipped comparable systems in adjacent domains."
    ),
    "risk_mitigation": (
        "Pair with senior payments engineer for first sprint, provide domain "
        "onboarding doc, ramp expectation of 6 weeks not 6 months."
    ),
    "competence_assessments": [
        {
            "competence_id": "python-advanced",
            "score": 0.9,
            "status": "assessed",
            "citations": _cite(
                "the fee calculation goes to a process pool — it is CPU-bound and would block the event loop",
                "a gateway timeout is retried, a validation error never is",
            ),
            "reasoning": "Designed async pipeline boundaries on the fly, type-aware error handling, mentioned aiocache and FastAPI internals.",
        },
        {
            "competence_id": "distributed-systems",
            "score": 0.9,
            "status": "assessed",
            "citations": _cite(
                "Each transfer gets a deterministic key derived from settlement_id plus merchant_id.",
                "Then we need a reconciliation job that runs every few hours and compares our outbox to the gateway's statement.",
            ),
            "reasoning": "Articulated idempotency keys, exactly-once semantics, reconciliation loop, divergence detection.",
        },
        {
            "competence_id": "postgres-advanced",
            "score": 0.85,
            "status": "assessed",
            "citations": _cite(
                "Partitioning by month is the obvious move.",
                "One trap I'd avoid is partitioning by merchant_id.",
            ),
            "reasoning": "Discussed monthly partitioning, archive strategy, anti-pattern of partitioning by merchant_id.",
        },
        {
            "competence_id": "system-design",
            "score": 0.9,
            "status": "assessed",
            "citations": _cite(
                "First question — what's the volume?",
                "So I'd think of this as three stages — aggregation, settlement, transfer initiation. Each stage idempotent.",
            ),
            "reasoning": "Led the design problem from clarifying questions to operational concerns (reconciliation, DST bug).",
        },
        {
            "competence_id": "payments-domain",
            "score": 0.6,
            "status": "assessed",
            "citations": _cite(
                "I don't have payments-domain experience in EUR settlements at the volume you're describing",
                "One was a Norwegian VAT rule that only applied to merchants who registered before 2019.",
            ),
            "reasoning": "Worked on Klarna payments reconciliation but not EUR merchant settlements specifically.",
        },
        {
            "competence_id": "ownership",
            "score": 0.85,
            "status": "assessed",
            "citations": _cite(
                "I rolled back the deploy, then we manually reconciled. Wrote the post-mortem the next day.",
                "we now require any date logic to ship with explicit timezone tests.",
            ),
            "reasoning": "Concrete DST-incident story including post-mortem and process change.",
        },
        {
            "competence_id": "mentorship",
            "score": 0.8,
            "status": "assessed",
            "citations": _cite(
                "With her I do more pair programming — once a week, two hours, working on a real ticket.",
                "Honestly I don't have a clean metric.",
            ),
            "reasoning": "Differentiated approach for mid-level vs junior, honest about lacking a clean metric.",
        },
        {
            # HRP-657: the interview never reached streaming — her blind
            # spot below asks about it. A missing cell drops out of the
            # matrix silently and quietly deflates the % match; a
            # ``not_covered`` cell says what happened and is scored over
            # the competences the round actually covered.
            "competence_id": "streaming",
            "score": None,
            "status": "not_covered",
            "citations": [],
            "reasoning": "Not assessed in this round.",
        },
    ],
    "process_findings": [
        {
            "finding_type": "leading_question",
            "severity": "minor",
            "citations": [],
            "full_description": "The settlement question already named idempotency keys, so the candidate was handed the concept the answer was supposed to surface.",
            "positive_reframe": "The design question worked well; next round, let the candidate reach for idempotency unprompted to see how she frames the problem herself.",
        },
        {
            "finding_type": "too_detailed",
            "severity": "minor",
            "citations": [],
            "full_description": "Eleven minutes went into PostgreSQL partitioning while mentorship and cross-team work were left to the last three minutes.",
            "positive_reframe": "The depth on partitioning was valuable; a time box on the database block would leave room for the collaboration questions.",
        },
    ],
    "blind_spots": [
        {
            "competence_id": "streaming",
            "human_score": None,
            "suggested_question": "How would you detect and recover from Kafka consumer lag in the settlement pipeline during a peak day?",
        },
    ],
    "red_flags": [],
}

TOMAS_INTERVIEW_ANALYSIS: dict = {
    "data_completeness": "partial",
    "verdict": "needs_check",
    "verdict_summary": (
        "Recommend with reservations. Direct payments-domain background and "
        "clear technical fundamentals, but candidate had limited time and the "
        "interview did not cover mentorship or cross-team work."
    ),
    "key_strength": "Direct experience operating EUR settlement systems at Adyen scale.",
    "key_risk": "Active in market — likely to entertain competing offers.",
    "risk_mitigation": "Compress remaining loops; involve VP Engineering for closing call.",
    "competence_assessments": [
        {
            "competence_id": "python-advanced",
            "score": 0.8,
            "status": "assessed",
            "citations": _cite(
                "Python, FastAPI, async all the way down.",
                "The one trap is a blocking call inside a coroutine",
            ),
            "reasoning": "Async-await fluency, comfortable with FastAPI tradeoffs.",
        },
        {
            "competence_id": "distributed-systems",
            "score": 0.8,
            "status": "assessed",
            "citations": _cite(
                "we write the transfer request into an outbox table in the same transaction as the settlement row",
            ),
            "reasoning": "Walked through outbox pattern unprompted.",
        },
        {
            "competence_id": "payments-domain",
            "score": 0.9,
            "status": "assessed",
            "citations": _cite(
                "We compute what every merchant is owed at the end of the day and push the payouts.",
            ),
            "reasoning": "Adyen merchant settlement experience.",
        },
        {
            "competence_id": "postgres-advanced",
            "score": 0.5,
            "status": "assessed",
            "citations": _cite(
                "I can read a query plan and spot a sequential scan.",
                "Schema migrations were always owned by the platform team",
            ),
            "reasoning": "Reads a query plan; has not owned a schema migration.",
        },
        {
            "competence_id": "system-design",
            "score": 0.55,
            "status": "assessed",
            "citations": _cite(
                "Aggregate per merchant, apply the fee table, create the transfer, mark the settlement paid.",
                "If the bank rejects a transfer I would probably just retry it.",
            ),
            "reasoning": "Sound on the happy path, thin on failure modes.",
        },
        {
            "competence_id": "ownership",
            "score": 0.7,
            "status": "assessed",
            "citations": _cite(
                "I carry the settlement pager one week in four.",
                "I wrote it up and took it to the staff engineer rather than deciding alone.",
            ),
            "reasoning": "Carried the settlement pager, escalated the design calls.",
        },
        {
            "competence_id": "mentorship",
            "score": None,
            "status": "not_covered",
            "citations": [],
            "reasoning": "Not assessed in this round.",
        },
        {
            "competence_id": "streaming",
            "score": None,
            "status": "not_covered",
            "citations": [],
            "reasoning": "Not assessed in this round.",
        },
    ],
    "process_findings": [
        {
            "finding_type": "overloaded_question",
            "severity": "moderate",
            "citations": [],
            "full_description": "Scale, on-call rotation and settlement reconciliation were asked in a single question, and the candidate answered only the last part.",
            "positive_reframe": "Splitting that question into three would give the candidate room to show what he knows about on-call as well.",
        },
    ],
    "blind_spots": [
        {
            "competence_id": "mentorship",
            "human_score": None,
            "suggested_question": "Tell me about a time you mentored a mid-level engineer through their first production incident.",
        },
    ],
    "red_flags": [
        {
            "flag_type": "resume_inconsistency",
            "severity": "minor",
            "evidence": [],
            "description": "The resume dates the merchant settlement work at three years; in the interview the same project was described as roughly eighteen months.",
        },
    ],
}


# ---------------------------------------------------------------------------
# Parsed resumes for the flagship pipeline (HRP-680)
# ---------------------------------------------------------------------------

# ``Candidate.parsed_resume_jsonb`` in the shape the LLM parser emits
# (RESUME_PARSE_PROMPT in prompts.py): ``position`` is the bare job
# title with ``role`` as its back-compat mirror, ``experience`` runs
# newest-first, ``end_date`` is null for the current role. The demo
# renders it through ``ParsedResumeEditor``, which anchors the
# resume-only citation chips on ``company`` + ``start_date — end_date``
# — so ``PRIYA_RESUME_ANALYSIS`` below quotes these entries verbatim.
#
# Keyed by the ASCII email, same lookup key ``_create_candidates`` uses.
# Only the three candidates on the flagship vacancy carry one: they are
# the pipeline the demo tour opens on, and every string here is a row in
# both locale catalogs.
PARSED_RESUMES: dict[str, dict] = {
    DEMO_FIRST_SCREEN_CANDIDATE_EMAIL: {
        "summary": (
            "Nine years in payments infrastructure. Owned the reconciliation "
            "pipeline at Klarna through a Ruby to Python rewrite. Comfortable "
            "on-call, writes ADRs, mentors mid-level engineers."
        ),
        "current_position": "Staff Engineer",
        "years_of_experience": 9,
        "location": "Berlin, Germany",
        "experience": [
            {
                "position": "Staff Engineer",
                "role": "Staff Engineer",
                "company": "Klarna",
                "start_date": "2021",
                "end_date": None,
                "description": (
                    "Owned the payments reconciliation pipeline end to end. Led "
                    "the Ruby to Python rewrite that cut settlement batch "
                    "latency from 40 minutes to 6. On-call for the settlement "
                    "domain; wrote the post-mortem process the team still uses."
                ),
            },
            {
                "position": "Senior Backend Engineer",
                "role": "Senior Backend Engineer",
                "company": "Klarna",
                "start_date": "2018",
                "end_date": "2021",
                "description": (
                    "Built the ledger service on PostgreSQL with monthly "
                    "partitioning and an archive tier. Introduced idempotency "
                    "keys across the payment intake API."
                ),
            },
            {
                "position": "Backend Engineer",
                "role": "Backend Engineer",
                "company": "SoundCloud",
                "start_date": "2016",
                "end_date": "2018",
                "description": (
                    "Python services behind the creator dashboard. First "
                    "exposure to Kafka consumers and at-least-once delivery."
                ),
            },
        ],
        "education": [
            {
                "institution": "TU Berlin",
                "degree": "MSc",
                "field": "Computer Science",
                "start_date": "2013",
                "end_date": "2016",
            },
        ],
        "skills": [
            "Python",
            "FastAPI",
            "asyncio",
            "PostgreSQL",
            "Kafka",
            "Redis",
            "Kubernetes",
            "Technical writing",
        ],
        "languages": [
            {"name": "Russian", "level": "C2"},
            {"name": "English", "level": "C2"},
            {"name": "German", "level": "C1"},
        ],
        "certificates": [
            {
                "name": "AWS Certified Solutions Architect — Associate",
                "issuer": "Amazon Web Services",
                "issued_at": "2022",
            },
        ],
    },
    "priya.shah@example.com": {
        "summary": (
            "Backend developer with three years on customer-support SaaS. "
            "Python and Django services, REST APIs, a first taste of async "
            "work. Studying distributed systems on the side."
        ),
        "current_position": "Software Developer",
        "years_of_experience": 3,
        "location": "Bangalore, India",
        "experience": [
            {
                "position": "Software Developer",
                "role": "Software Developer",
                "company": "Freshworks",
                "start_date": "2023",
                "end_date": None,
                "description": (
                    "Built and maintained REST endpoints for the ticket-routing "
                    "service in Python and Django. Added Redis caching that cut "
                    "the busiest endpoint's p95 from 780 ms to 210 ms. Team of "
                    "four, no on-call rotation."
                ),
            },
            {
                "position": "Junior Backend Developer",
                "role": "Junior Backend Developer",
                "company": "Zoho",
                "start_date": "2022",
                "end_date": "2023",
                "description": (
                    "Maintained the internal reporting APIs and the nightly "
                    "export jobs. First production PostgreSQL work: indexes, "
                    "query plans, a few schema migrations under review."
                ),
            },
        ],
        "education": [
            {
                "institution": "PES University",
                "degree": "BTech",
                "field": "Computer Science",
                "start_date": "2018",
                "end_date": "2022",
            },
        ],
        "skills": [
            "Python",
            "Django",
            "REST APIs",
            "PostgreSQL",
            "Redis",
            "Unit testing",
        ],
        "languages": [
            {"name": "English", "level": "C1"},
            {"name": "Hindi", "level": "C2"},
        ],
        "certificates": [
            {
                "name": "AWS Certified Cloud Practitioner",
                "issuer": "Amazon Web Services",
                "issued_at": "2024",
            },
        ],
    },
    "tomas.becker@example.com": {
        "summary": (
            "Seven years of backend work, the last stretch on merchant "
            "settlement at Adyen. Python and Go services, event-driven "
            "pipelines, direct EUR settlement experience."
        ),
        "current_position": "Senior Backend Engineer",
        "years_of_experience": 7,
        "location": "Barcelona, Spain",
        "experience": [
            {
                "position": "Senior Backend Engineer",
                "role": "Senior Backend Engineer",
                "company": "Adyen",
                "start_date": "2021",
                "end_date": None,
                # Three years here on purpose: the seeded red flag on
                # TOMAS_INTERVIEW_ANALYSIS calls out exactly this
                # sentence against the eighteen months he gave in the
                # screen, so the flag now has a resume to point at.
                "description": (
                    "Merchant settlement pipeline for EUR payouts, three years "
                    "on the settlement reconciliation service. Introduced the "
                    "outbox pattern to stop double payouts on partial failures."
                ),
            },
            {
                "position": "Backend Engineer",
                "role": "Backend Engineer",
                "company": "Typeform",
                "start_date": "2018",
                "end_date": "2021",
                "description": (
                    "Python services behind the form-response API. Moved the "
                    "export pipeline onto Kafka."
                ),
            },
        ],
        "education": [
            {
                "institution": "Universitat Politecnica de Catalunya",
                "degree": "BSc",
                "field": "Computer Engineering",
                "start_date": "2014",
                "end_date": "2018",
            },
        ],
        "skills": [
            "Python",
            "Go",
            "FastAPI",
            "Kafka",
            "PostgreSQL",
            "Kubernetes",
            "Event-driven architecture",
        ],
        "languages": [
            {"name": "Spanish", "level": "C2"},
            {"name": "English", "level": "C1"},
        ],
        "certificates": [
            {
                "name": "Certified Kubernetes Application Developer",
                "issuer": "Cloud Native Computing Foundation",
                "issued_at": "2021",
            },
        ],
    },
    # HRP-726: the three supporting pipelines used to open on an empty
    # candidate card while their list rows advertised a score. Same
    # payload shape as the headline candidates above — the card, the
    # "Last position" column and the resume-only citation chips all read
    # this one structure.
    "sofia.hartmann@example.com": {
        "summary": (
            "Eight years of product design in consumer travel. Owns the "
            "FlixBus booking flow and the design system behind it."
        ),
        "current_position": "Senior Product Designer",
        "years_of_experience": 8,
        "location": "Munich, Germany",
        "experience": [
            {
                "position": "Senior Product Designer",
                "role": "Senior Product Designer",
                "company": "FlixBus",
                "start_date": "2021",
                "end_date": None,
                "description": (
                    "Built the booking design system from scratch and drove "
                    "its adoption across four squads. Took the checkout "
                    "redesign from research to a 9% lift in completed bookings."
                ),
            },
            {
                "position": "Product Designer",
                "role": "Product Designer",
                "company": "Check24",
                "start_date": "2018",
                "end_date": "2021",
                "description": (
                    "Designed comparison and lead flows for the insurance "
                    "vertical. First exposure to research-led iteration."
                ),
            },
        ],
        "education": [
            {
                "institution": "Munich University of Applied Sciences",
                "degree": "BA",
                "field": "Communication Design",
                "start_date": "2014",
                "end_date": "2018",
            },
        ],
        "skills": [
            "Figma",
            "Design systems",
            "User research",
            "Prototyping",
            "Accessibility",
        ],
        "languages": [
            {"name": "German", "level": "C2"},
            {"name": "English", "level": "C1"},
        ],
        "certificates": [
            {
                "name": "UX Design Certificate",
                "issuer": "Interaction Design Foundation",
                "issued_at": "2021",
            },
        ],
    },
    "james.obrien@example.com": {
        "summary": (
            "Five years of product design in fintech. Strongest on dense "
            "dashboards and bulk operations; lighter on editorial work."
        ),
        "current_position": "Product Designer",
        "years_of_experience": 5,
        "location": "Dublin, Ireland",
        "experience": [
            {
                "position": "Product Designer",
                "role": "Product Designer",
                "company": "Revolut",
                "start_date": "2022",
                "end_date": None,
                "description": (
                    "Designs business-account dashboards and the bulk-payment "
                    "flows behind them. Works to an existing design system."
                ),
            },
            {
                "position": "UI Designer",
                "role": "UI Designer",
                "company": "Intercom",
                "start_date": "2019",
                "end_date": "2022",
                "description": (
                    "Built onboarding and marketing screens for the messenger product."
                ),
            },
        ],
        "education": [
            {
                "institution": "National College of Art and Design",
                "degree": "BA",
                "field": "Visual Communication",
                "start_date": "2015",
                "end_date": "2019",
            },
        ],
        "skills": [
            "Figma",
            "Dashboards",
            "Prototyping",
            "Design systems",
        ],
        "languages": [
            {"name": "English", "level": "C2"},
        ],
        "certificates": [
            {
                "name": "Google UX Design Certificate",
                "issuer": "Google",
                "issued_at": "2020",
            },
        ],
    },
    "aisha.patel@example.com": {
        "summary": (
            "Seven years in SaaS customer success, the last four on "
            "enterprise accounts. Carries a retention number, not a "
            "ticket queue."
        ),
        "current_position": "Senior Customer Success Manager",
        "years_of_experience": 7,
        "location": "London, UK",
        "experience": [
            {
                "position": "Senior Customer Success Manager",
                "role": "Senior Customer Success Manager",
                "company": "Gong",
                "start_date": "2021",
                "end_date": None,
                "description": (
                    "Owns 18 enterprise accounts. Grew net revenue retention "
                    "from 108% to 124% over two years and built the quarterly "
                    "business review format the team still uses."
                ),
            },
            {
                "position": "Customer Success Manager",
                "role": "Customer Success Manager",
                "company": "Zendesk",
                "start_date": "2017",
                "end_date": "2021",
                "description": (
                    "Ran onboarding for mid-market accounts across EMEA. "
                    "Handed the largest of them to the enterprise team."
                ),
            },
        ],
        "education": [
            {
                "institution": "University of Manchester",
                "degree": "BA",
                "field": "Business Management",
                "start_date": "2013",
                "end_date": "2016",
            },
        ],
        "skills": [
            "Account management",
            "Onboarding",
            "Renewals",
            "Executive stakeholder management",
        ],
        "languages": [
            {"name": "English", "level": "C2"},
            {"name": "Spanish", "level": "B2"},
        ],
        "certificates": [
            {
                "name": "Customer Success Manager Certification",
                "issuer": "SuccessCOACHING",
                "issued_at": "2020",
            },
        ],
    },
}


# ---------------------------------------------------------------------------
# Resume-only AI analysis (HRP-680)
# ---------------------------------------------------------------------------

# Mirrors ``ResumeOnlyAnalysisResult`` (prompts_interview.py) — the
# payload ``run_resume_only_analysis_task`` writes. Priya is the only
# candidate this mode can honestly describe: she has no interview (so
# a full run has nothing to read) and her ``not_recommended`` verdict
# clears ``apply_resume_only_verdict_guard``, which rewrites
# ``recommended`` in this mode.
#
# ``resume_excerpts`` are verbatim slices of
# ``PARSED_RESUMES["priya.shah@example.com"]`` and carry the
# ``source_company`` / ``source_period`` pair the parsed-resume editor
# matches on — the citation chips have to land on a real resume item,
# not on a section header.
PRIYA_RESUME_ANALYSIS: dict = {
    "data_completeness": "partial",
    "competence_assessments": [
        {
            "competence_id": "python-advanced",
            "score": 0.45,
            "status": "assessed",
            "resume_excerpts": [
                {
                    "section": "experience",
                    "excerpt_text": "Built and maintained REST endpoints for the ticket-routing service in Python and Django.",
                    "source_company": "Freshworks",
                    "source_period": "2023",
                },
                {
                    "section": "skills",
                    "excerpt_text": "Python",
                    "source_company": None,
                    "source_period": None,
                },
            ],
            "reasoning": "Three years of Python service work, but nothing in the resume shows async, typing or framework-internals depth at the level this role asks for.",
            "confidence": "medium",
        },
        {
            "competence_id": "postgres-advanced",
            "score": 0.3,
            "status": "assessed",
            "resume_excerpts": [
                {
                    "section": "experience",
                    "excerpt_text": "First production PostgreSQL work: indexes, query plans, a few schema migrations under review.",
                    "source_company": "Zoho",
                    "source_period": "2022 — 2023",
                },
            ],
            "reasoning": "Indexes and query plans under review is junior-level exposure; no partitioning, replication or incident work is claimed.",
            "confidence": "high",
        },
        {
            "competence_id": "distributed-systems",
            "score": None,
            "status": "insufficient",
            "resume_excerpts": [
                {
                    "section": "summary",
                    "excerpt_text": "Studying distributed systems on the side.",
                    "source_company": None,
                    "source_period": None,
                },
                {
                    "section": "education",
                    "excerpt_text": "PES University",
                    "source_company": None,
                    "source_period": None,
                },
            ],
            "reasoning": "Self-study and a CS degree are mentioned; nothing in the work history shows a distributed system she operated.",
            "confidence": "low",
        },
        {
            "competence_id": "ownership",
            "score": None,
            "status": "insufficient",
            "resume_excerpts": [
                {
                    "section": "experience",
                    "excerpt_text": "Team of four, no on-call rotation.",
                    "source_company": "Freshworks",
                    "source_period": "2023",
                },
            ],
            "reasoning": "One measurable improvement is claimed, but the resume states there was no on-call rotation, so production ownership cannot be judged from it.",
            "confidence": "low",
        },
        {
            "competence_id": "system-design",
            "score": None,
            "status": "not_covered",
            "resume_excerpts": [],
            "reasoning": "The resume names no design work she led.",
            "confidence": "low",
        },
        {
            "competence_id": "streaming",
            "score": None,
            "status": "not_covered",
            "resume_excerpts": [],
            "reasoning": "No Kafka, Kinesis or queue work appears anywhere in the resume.",
            "confidence": "low",
        },
        {
            "competence_id": "payments-domain",
            "score": None,
            "status": "not_covered",
            "resume_excerpts": [],
            "reasoning": "Both employers are support and productivity SaaS; no payments exposure is claimed.",
            "confidence": "low",
        },
        {
            "competence_id": "mentorship",
            "score": None,
            "status": "not_covered",
            "resume_excerpts": [],
            "reasoning": "No mentoring, onboarding or review-leadership is mentioned.",
            "confidence": "low",
        },
    ],
    "blind_spots": [
        {
            "competence_id": "system-design",
            "human_score": None,
            "suggested_question": "Walk me through the largest change you designed yourself at Freshworks and what you would do differently now.",
        },
        {
            "competence_id": "streaming",
            "human_score": None,
            "suggested_question": "Have you worked with a queue or an event log in production, and what went wrong the first time?",
        },
        {
            "competence_id": "payments-domain",
            "human_score": None,
            "suggested_question": "What do you know about settlement and reconciliation, and where would you start reading?",
        },
        {
            "competence_id": "mentorship",
            "human_score": None,
            "suggested_question": "Who have you helped level up on your team, and how did you go about it?",
        },
    ],
    "red_flags": [],
    "verdict": "not_recommended",
    # The four verdict strings are the candidate fixture's own AI copy —
    # one analysis, one story, and no second set of catalog entries.
    "verdict_summary": (
        "Three years of experience overall, mostly small-team work, no "
        "senior-level backend ownership demonstrated."
    ),
    "key_strength": "Self-driven; has earned AWS Cloud Practitioner and pursues algorithmic study.",
    "key_risk": "Years of experience and scope are below the senior bar for this role.",
    "risk_mitigation": "Decline for senior role; consider for future mid-level opening if pipeline has room.",
    "recommendation_for_next_step": "reject",
}


# ---------------------------------------------------------------------------
# Analysis payloads for the supporting funnels (HRP-726)
# ---------------------------------------------------------------------------


# HRP-1003 review: the candidates whose analysis is a payload of its own
# rather than spec-authored ``competence_notes``.
HEADLINE_ANALYSES: dict[str, dict] = {
    "elena.volkova@example.com": ELENA_INTERVIEW_ANALYSIS,
    "tomas.becker@example.com": TOMAS_INTERVIEW_ANALYSIS,
    "priya.shah@example.com": PRIYA_RESUME_ANALYSIS,
}


def analysis_scores(spec: dict) -> list[float]:
    """The per-competence scores a seeded analysis carries — what the
    product aggregates into the candidate's AI score
    (``aggregate_ai_score_sync``). The seed derives ``ai_score`` from these
    instead of a number typed beside them, which drifted from the rows."""
    payload = HEADLINE_ANALYSES.get(spec.get("email", ""))
    rows = (
        payload["competence_assessments"]
        if payload is not None
        else spec.get("competence_notes") or []
    )
    return [row["score"] for row in rows if row.get("score") is not None]


def build_candidate_analysis(spec: dict) -> dict:
    """Assemble one seeded ``AIAnalysisRun.analysis_data`` payload.

    HRP-726: the six supporting vacancies used to print an AI score and
    a verdict on every list row while the candidate card behind it was
    empty — the columns read the ``candidate_vacancies.ai_*`` mirrors,
    which the seed wrote by hand with no run behind them. Building the
    payload from the same spec that fills those mirrors makes the list a
    summary of the card again instead of an independent claim.

    The verdict block is not authored twice: ``verdict`` /
    ``verdict_summary`` / ``key_strength`` / ``key_risk`` /
    ``risk_mitigation`` are the spec's own ``ai_*`` strings, so one
    translation serves both the row and the run and the two cannot
    drift. Only the per-competence evidence is spec-authored
    (``competence_notes``).

    ``mode="full"`` produces an ``InterviewAnalysisResult`` whose
    citations are the note's ``quotes`` — verbatim fragments of the spec's
    transcript, which the seed anchors on their segments (HRP-980). Any other mode produces a ``ResumeOnlyAnalysisResult``
    whose excerpts anchor on the resume: the experience section matches
    on ``source_company`` + ``source_period`` and the optional ``skill``
    adds a second section, so a citation chip still lands on a real
    resume item after the fixture is translated.

    The caller passes an already-localized spec — this function only
    reshapes, it never translates.
    """
    mode = spec.get("analysis_mode")
    if mode is None:
        raise ValueError(f"spec {spec.get('email')!r} carries no analysis_mode")
    full = mode == "full"

    assessments: list[dict] = []
    for note in spec.get("competence_notes") or []:
        row: dict[str, Any] = {
            "competence_id": note["competence_id"],
            "score": note.get("score"),
            "status": note["status"],
            "reasoning": note.get("reasoning"),
        }
        # Evidence is evidence: a competence the source never covered
        # must not carry any (pinned by the shape guard).
        covered = note["status"] != "not_covered"
        if full:
            # HRP-980: verbatim transcript fragments, anchored on their
            # segments by the seed — never the reasoning restated.
            row["citations"] = _cite(*note.get("quotes", [])) if covered else []
        else:
            excerpts: list[dict] = []
            if covered:
                excerpts.append(
                    {
                        "section": "experience",
                        "excerpt_text": note["reasoning"],
                        "source_company": note.get("source_company"),
                        "source_period": note.get("source_period"),
                    }
                )
                if note.get("skill"):
                    excerpts.append(
                        {
                            "section": "skills",
                            "excerpt_text": note["skill"],
                            "source_company": None,
                            "source_period": None,
                        }
                    )
            row["resume_excerpts"] = excerpts
            row["confidence"] = note.get("confidence", "medium")
        assessments.append(row)

    payload: dict[str, Any] = {
        "data_completeness": spec.get(
            "data_completeness", "full" if full else "partial"
        ),
        "competence_assessments": assessments,
        "blind_spots": spec.get("blind_spots") or [],
        "red_flags": spec.get("red_flags") or [],
        "verdict": spec["ai_verdict"],
        "verdict_summary": spec["ai_summary"],
        "key_strength": spec["ai_strength"],
        "key_risk": spec["ai_risk"],
        "risk_mitigation": spec["ai_mitigation"],
    }
    if full:
        payload["process_findings"] = spec.get("process_findings") or []
    else:
        payload["recommendation_for_next_step"] = spec.get(
            "next_step", "schedule_interview"
        )
    return payload

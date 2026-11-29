"""Assessment cycle + PDP fixtures for the demo seed (HRP-281 — S4, HRP-314).

Minimal-but-complete enough to make the /assessments and /pdp pages
non-empty and surface every status in the kanban filters:

- Assessments span draft / in_progress / on_review / done /
  cancelled (status codes come from the origin assessment_statuses
  table seeded by migration ``c3fc300775f8``).
- PDPs span sent / in_progress / review / returned / done /
  cancelled (string enum on PDP.status, see
  ``pdp_service.PDP_STATUS_TRANSITIONS``). No drafts: the demo does not
  show them (HRP-1076). Titles read ``{Development plan | Growth path}
  {quarter} — {full name}``, no status and no call to action.

Each assessment spec carries an explicit ``criteria_type`` (one of
``competences`` / ``target_position`` / ``current_positions``) — this
matches ``CriteriaUpdate.criteria_type`` and is required for the
Draft → Sent transition (``service.py::_assert_transitions`` checks
``criteria_type IS NOT NULL``). All current demo specs use
``competences`` so the explicit ``competence_keys`` list resolves
directly to AssessmentCompetence rows.

For 180/360 cycles the chosen ``employee_index`` must have an assigned
head somewhere up the division chain other than themselves (their line
manager, ``company.line_manager.resolve_line_manager``); the seed fails
loud otherwise, since the demo would lose its manager-participant.

``result_overrides`` is consumed for done and on_review assessments
— each entry is ``(competence_key, avg_score_0_4, percent_0_100)`` and
produces one AssessmentResult row. Both numbers are *targets*: the seed
rewrites them from the answers it generates, so only values the answer
generator can actually reach survive. With one indicator per skill
level and two scoring roles the reachable grid is 1/6 of a scale point
(≈4.2 percentage points) — 85% rounds to 83, 44% to 42.

``self_bias`` (180/360 only) moves ``self_bias`` scale points per
indicator off the manager's total and onto the assessee's, holding the
mean — and therefore the approved result — exactly where it was. The
gap sits on the totals rather than on each individual answer, because
near the top of the scale a literal +1 per answer would clamp on the
ceiling and move the mean; what the spec guarantees is that the self
column reads at or above the manager column on every indicator and
strictly above it overall. Positive means the assessee rates themselves
higher (the usual case); negative is clamped just as safely.

``employee_index`` fields refer to indices into the EMPLOYEE_ASSIGNMENTS
list (i.e. NAME_POOL) so the same seed run picks deterministic
employees without coupling to ID generation order.
"""

from __future__ import annotations

# ---------------------------------------------------------------------------
# Assessments
# ---------------------------------------------------------------------------

ASSESSMENTS: list[dict] = [
    # --- Done (with results) ---
    # HRP-724 REDO: the reading Anna's Q3 plan is measured against. A
    # competence counts as raised only when an assessment completed after
    # a finished plan scores it above the one before the plan — so the demo
    # needs a "before". Python and mentoring, the two competences the Q3
    # plan worked on, sit lower here than in the Q4 review that follows the
    # plan, and the dynamics tile reads "2 competences raised" in every
    # period. Dated before the plan even started (7 + 83 days back).
    {
        "title": "Q2 360° review — Anna Rising",
        "employee_index": 2,
        "type_code": "360",
        "status_code": "done",
        "finished_days_ago": 120,
        "criteria_type": "competences",
        "specialization_key": "backend-dev",
        "grade_key": "g-senior",
        "competence_keys": ["c-python", "c-postgres", "c-distributed", "c-mentoring"],
        "result_overrides": [
            ("c-python", 2.8, 70),
            ("c-postgres", 3.0, 75),
            ("c-distributed", 2.6, 65),
            ("c-mentoring", 2.6, 65),
        ],
    },
    {
        "title": "Q4 360° review — Anna Rising",
        "employee_index": 2,  # Anna Rising, Backend L3 → manager Adam Kovacs (idx 0)
        "type_code": "360",
        "status_code": "done",
        "criteria_type": "competences",
        "specialization_key": "backend-dev",
        "grade_key": "g-senior",
        "competence_keys": ["c-python", "c-postgres", "c-distributed", "c-mentoring"],
        "result_overrides": [
            ("c-python", 3.4, 85),
            ("c-postgres", 3.1, 78),
            ("c-distributed", 2.8, 70),
            ("c-mentoring", 3.0, 75),
        ],
    },
    {
        "title": "Q4 360° review — Nadia Hassan",
        "employee_index": 13,  # Nadia Hassan, Frontend L3 → manager Leila Karam (idx 11)
        "type_code": "360",
        "status_code": "done",
        "criteria_type": "competences",
        "specialization_key": "frontend-dev",
        "grade_key": "g-senior",
        "competence_keys": [
            "c-typescript",
            "c-react",
            "c-design-systems",
            "c-web-perf",
        ],
        "result_overrides": [
            ("c-typescript", 3.6, 90),
            ("c-react", 3.5, 88),
            ("c-design-systems", 3.0, 75),
            ("c-web-perf", 2.7, 68),
        ],
    },
    # --- Done: dev-loop storyline A — GTM enablement review (HRP dashboard).
    # Three of the five sellers score below the default 75% bar on product
    # knowledge / objection handling and none has a development plan, so
    # the dashboard's action queue opens with a concrete, fixable problem.
    # Sean (top seller) and Hannah Adler (division head, "self" type — 360
    # would self-resolve the manager participant) pass for contrast.
    #
    # Severity is deliberately spread (HRP-661, re-cast by HRP-713): the
    # employee card paints a competence red below 50% and amber below 75%.
    # Victor is the "everything is red" card — all three sales competences
    # under 50 — Will carries one red (product knowledge) plus two ambers,
    # Sean is the green top seller, and Noah keeps the plain two-amber
    # card the queue needs to look like more than a handful of extremes.
    # Cards average the per-level breakdown up to the grade's required level,
    # so these targets are the ones verified on a seeded tenant, not guesses.
    {
        "title": "Sales enablement review — Victor Redd",
        "employee_index": 34,  # AE → manager Hannah Adler (idx 33)
        "type_code": "360",
        "status_code": "done",
        "criteria_type": "competences",
        "specialization_key": "sales",
        # Matches the AE position's fixture grade — a mismatch is latent
        # while criteria_type=competences NULLs grade_id, but one criteria
        # edit away from stamping a wrong grade (review finding).
        "grade_key": "g-senior",
        "competence_keys": [
            "c-product-knowledge",
            "c-objection-handling",
            "c-sales-discovery",
        ],
        # All three under the 50% red band (HRP-713): Victor is the card the
        # presenter opens to say "and sometimes it looks like this".
        "result_overrides": [
            ("c-product-knowledge", 1.67, 42),
            ("c-objection-handling", 1.83, 46),
            ("c-sales-discovery", 1.83, 46),
        ],
    },
    {
        "title": "Sales enablement review — Sean Best",
        "employee_index": 35,  # AE → manager Hannah Adler (idx 33)
        "type_code": "360",
        "status_code": "done",
        "criteria_type": "competences",
        "specialization_key": "sales",
        "grade_key": "g-senior",  # matches the AE position's grade
        # HRP-713: the top seller. Green on all three so the DACH vacancy
        # has somebody who actually clears its bar.
        "competence_keys": [
            "c-product-knowledge",
            "c-objection-handling",
            "c-sales-discovery",
        ],
        "result_overrides": [
            ("c-product-knowledge", 3.67, 92),
            ("c-objection-handling", 3.5, 88),
            ("c-sales-discovery", 3.67, 92),
        ],
    },
    {
        # HRP-713 — the demo's protagonist. Finished 200 days ago, past
        # ``issues.STALE_DAYS`` (180), so he sits in the dashboard's
        # "gap without a plan" AND "no recent assessment" chips at once.
        # One red (product knowledge) plus two ambers gives the card both
        # a hard and a soft gap to plan for. He deliberately has no PDP:
        # the presenter creates it live from his card.
        "title": "Sales enablement review — Will Gapp",
        "employee_index": 38,  # SDR → manager Hannah Adler (idx 33)
        "type_code": "360",
        "status_code": "done",
        "finished_days_ago": 200,
        "criteria_type": "competences",
        "specialization_key": "sales",
        "grade_key": "g-junior",
        "competence_keys": [
            "c-product-knowledge",
            "c-objection-handling",
            "c-sales-discovery",
        ],
        "result_overrides": [
            ("c-product-knowledge", 1.33, 33),
            ("c-objection-handling", 2.5, 62),
            ("c-sales-discovery", 2.67, 67),
        ],
    },
    # --- On review: the re-assessment the demo approves live (HRP-713).
    # Both participants have answered (the product's own
    # ``_maybe_auto_move_to_on_review`` leaves exactly this state:
    # is_completed on both, preliminary AssessmentResult rows, no
    # finished_at), so the presenter opens it, reads the self/manager
    # divergence and presses Finish — which lifts product knowledge from
    # 33% to 83% on Will's card and adds one to the Closed stage.
    {
        "title": "Sales enablement 180° — Will Gapp (re-assessment)",
        "employee_index": 38,  # SDR → manager Hannah Adler (idx 33)
        "type_code": "180",
        "status_code": "on_review",
        "criteria_type": "competences",
        "specialization_key": "sales",
        "grade_key": "g-junior",
        "competence_keys": [
            "c-product-knowledge",
            "c-objection-handling",
            "c-sales-discovery",
        ],
        # He rates himself a full scale point above his manager on every
        # indicator — the reason the On Review checkpoint exists.
        "self_bias": 1,
        "result_overrides": [
            ("c-product-knowledge", 3.33, 83),
            ("c-objection-handling", 3.17, 79),
            ("c-sales-discovery", 3.33, 83),
        ],
    },
    {
        "title": "Sales enablement review — Noah Larsson",
        "employee_index": 39,  # SDR → manager Hannah Adler (idx 33)
        "type_code": "360",
        "status_code": "done",
        "criteria_type": "competences",
        "specialization_key": "sales",
        "grade_key": "g-junior",
        "competence_keys": ["c-product-knowledge", "c-objection-handling"],
        "result_overrides": [
            ("c-product-knowledge", 2.9, 72),
            ("c-objection-handling", 2.4, 60),
        ],
    },
    {
        "title": "Sales enablement review — Hannah Adler",
        "employee_index": 33,  # division_head GTM — self type on purpose
        "type_code": "self",
        "status_code": "done",
        "criteria_type": "competences",
        "specialization_key": "sales",
        "grade_key": "g-senior",
        # HRP-913: written communication too - the one assessed P5 of the
        # demo. Coverage names only people an assessment confirms, and
        # without it the onboarding preset's training demo for the
        # customer's staff (P5 + B4) read as a second hire gap.
        "competence_keys": [
            "c-product-knowledge",
            "c-objection-handling",
            "c-sales-discovery",
            "c-written",
        ],
        "result_overrides": [
            ("c-product-knowledge", 3.5, 88),
            ("c-objection-handling", 3.4, 85),
            ("c-sales-discovery", 3.6, 90),
            ("c-written", 3.4, 85),
        ],
    },
    # --- Done: dev-loop storyline C — a gap confirmed closed by
    # re-assessment. Bella scored below the 75% bar on Python in last
    # year's review and above it in a fresh one, so the dashboard's
    # "Closed" stage shows a confirmed closure in every period.
    #
    # HRP-766: the baseline sits more than a year back on purpose. The
    # dynamics tile counts a competence as raised only against a reading
    # taken BEFORE the window opened, so a baseline 80 days old answered
    # "2 raised" over 30 days and "0" over 90 and 365 — the longer the
    # period, the less the demo appeared to have achieved.
    {
        "title": "Staff review — Bella Martins (spring)",
        "employee_index": 1,  # Backend L4 Staff → manager Adam Kovacs (idx 0)
        "type_code": "360",
        "status_code": "done",
        "finished_days_ago": 470,
        "criteria_type": "competences",
        "specialization_key": "backend-dev",
        "grade_key": "g-lead",
        "competence_keys": ["c-python", "c-distributed"],
        "result_overrides": [
            ("c-python", 2.8, 70),
            ("c-distributed", 3.2, 80),
        ],
    },
    {
        "title": "Staff review — Bella Martins (follow-up)",
        "employee_index": 1,
        "type_code": "360",
        "status_code": "done",
        "criteria_type": "competences",
        "specialization_key": "backend-dev",
        "grade_key": "g-lead",
        "competence_keys": ["c-python", "c-distributed"],
        "result_overrides": [
            ("c-python", 3.4, 85),
            ("c-distributed", 3.3, 82),
        ],
    },
    # --- Done: dev-loop storyline B — Platform gap with a stalled plan.
    # Ivan's distributed-systems score sits below the bar while his PDP
    # is stuck in "returned" (see the ``stuck`` flag in PDPS), so the
    # demo shows a gap that has a plan — but a plan going nowhere.
    {
        "title": "Architecture deep-dive — Ivan Petrov",
        "employee_index": 8,  # Platform L3 → manager Gabriel Santos (idx 6)
        "type_code": "360",
        "status_code": "done",
        "criteria_type": "competences",
        "specialization_key": "backend-dev",
        "grade_key": "g-senior",
        "competence_keys": ["c-python", "c-distributed"],
        "result_overrides": [
            ("c-python", 3.2, 80),
            ("c-distributed", 2.6, 65),
        ],
    },
    # --- In progress (sent, awaiting answers) ---
    {
        "title": "Mid-year self assessment — Daria Volkova",
        "employee_index": 3,  # Daria Volkova
        "type_code": "self",
        "status_code": "in_progress",
        "criteria_type": "competences",
        "specialization_key": "backend-dev",
        "grade_key": "g-senior",
        "competence_keys": ["c-python", "c-fastapi", "c-prompt"],
        "result_overrides": [],
    },
    {
        # Kate Highmore (idx 19) is a Senior PM under Sara Lindberg (idx 18 =
        # division_head Product). 180° needs a line manager other than the
        # assessee — Kate's is Sara.
        # HRP-713: done, not in progress — the promotion candidate needs
        # real numbers to be red *on somebody else's vacancy*. Strong on
        # her own ladder and on sales discovery (a PM who runs customer
        # calls), never assessed on objection handling — which the talent
        # matcher scores as a zero, so the DACH vacancy reads her as a
        # 42% and the demo can say "great results, wrong profession".
        "title": "Promotion-readiness 180° review — Kate Highmore",
        "employee_index": 19,
        "type_code": "180",
        "status_code": "done",
        "criteria_type": "competences",
        "specialization_key": "product-mgmt",
        "grade_key": "g-senior",
        "competence_keys": [
            "c-user-research",
            "c-roadmap",
            "c-cross-fn",
            "c-sales-discovery",
        ],
        "result_overrides": [
            ("c-user-research", 3.5, 88),
            ("c-roadmap", 3.5, 88),
            ("c-cross-fn", 3.33, 83),
            ("c-sales-discovery", 3.33, 83),
        ],
    },
    # --- Draft (not yet sent) ---
    {
        "title": "Q1 360° plan — Engineering Backend",
        "employee_index": 4,  # Ethan Williams, Backend L2 → manager Adam Kovacs (idx 0)
        "type_code": "360",
        "status_code": "draft",
        "criteria_type": "competences",
        "specialization_key": "backend-dev",
        "grade_key": "g-middle",
        "competence_keys": ["c-python", "c-fastapi", "c-postgres"],
        "result_overrides": [],
    },
    # --- Done: the appointed lead of the Design System Lead card
    # (seed_data_talent_market.tc-design-system-lead). Left as a draft it
    # gave the appointed candidate "no assessments" and "0 of 2" on the
    # very card she runs — worse than the unappointed alternative. Covers
    # the card's two Required Competences (design systems + React, the
    # rollout is a React SPA) so the roster reads the way the story does.
    {
        "title": "Q1 self assessment — Yara Saito",
        "employee_index": 24,  # Yara Saito, Senior Designer (division_head — fine for self)
        "type_code": "self",
        "status_code": "done",
        "criteria_type": "competences",
        "specialization_key": "product-design",
        "grade_key": "g-senior",
        "competence_keys": ["c-design-systems", "c-user-research", "c-react"],
        "result_overrides": [
            ("c-design-systems", 3.7, 93),
            ("c-user-research", 3.5, 88),
            ("c-react", 3.4, 85),
        ],
    },
    # --- Cancelled ---
    {
        "title": "Cancelled — was duplicated assignment",
        "employee_index": 7,  # Hana Okafor, Platform → manager Gabriel Santos (idx 6)
        "type_code": "360",
        "status_code": "cancelled",
        "criteria_type": "competences",
        "specialization_key": "backend-dev",
        "grade_key": "g-lead",
        "competence_keys": ["c-python", "c-distributed"],
        "result_overrides": [],
    },
]


# ---------------------------------------------------------------------------
# Personal Development Plans
# ---------------------------------------------------------------------------
#
# Each PDP has an ``items`` list — every entry becomes one PDPItem row.

PDPS: list[dict] = [
    # --- Active (in_progress) ---
    {
        "title": "Growth path Q1–Q2 — Marcus Johnson",
        "employee_index": 12,  # Marcus Johnson, Frontend L3
        "status": "in_progress",
        # Dev-loop storyline: two weeks past its deadline — feeds the
        # dashboard's "pdp_overdue" action-queue row.
        "overdue": True,
        "specialization_key": "frontend-dev",
        "grade_key": "g-senior",
        "items": [
            {
                "competence_key": "c-design-systems",
                "title": "Own a design system migration to v2 tokens",
                "is_passed": True,
            },
            {
                "competence_key": "c-mentoring",
                "title": "Mentor two Frontend L1 hires through onboarding",
                "is_passed": False,
            },
            {
                "competence_key": "c-written",
                "title": "Ship one RFC + post-mortem per quarter",
                "is_passed": False,
            },
        ],
    },
    {
        "title": "Growth path Q1–Q2 — Daria Volkova",
        "employee_index": 3,
        "status": "in_progress",
        "specialization_key": "backend-dev",
        "grade_key": "g-senior",
        "items": [
            {
                "competence_key": "c-distributed",
                "title": "Lead the settlement reconciliation redesign",
                "is_passed": False,
            },
            {
                "competence_key": "c-prompt",
                "title": "Adopt the AI code review workflow on PRs",
                "is_passed": True,
            },
            {
                "competence_key": "c-mentoring",
                "title": "Pair-program weekly with a Backend L2",
                "is_passed": False,
            },
        ],
    },
    {
        "title": "Growth path Q1–Q2 — Kate Highmore",
        "employee_index": 19,  # Kate Highmore, Senior PM
        "status": "in_progress",
        "specialization_key": "product-mgmt",
        "grade_key": "g-senior",
        "items": [
            {
                "competence_key": "c-customer-discovery",
                "title": "Run 12 enterprise discovery calls this quarter",
                "is_passed": False,
            },
            {
                "competence_key": "c-okrs",
                "title": "Re-baseline team OKRs against new strategy",
                "is_passed": True,
            },
        ],
    },
    # HRP-737: Anna's Q3 plan is closed, but her last review still leaves
    # distributed systems under the grade bar. The next cycle's plan is
    # already open, so the dashboard reads her as "in development" instead
    # of an unattended gap — the demo's "the loop repeats" beat, shown
    # rather than explained. Half the items are done, so the plan looks
    # genuinely under way rather than freshly minted.
    #
    # HRP-737 REDO (QA 29.09): the plan is built from her Q4 review the way
    # the assessment page's "Create development plan" button builds one
    # (HRP-731) — one item per growth zone of that review, titled by the
    # competence, with the competence's materials up to the level the
    # review measured (Advanced), not the grade ladder's Intermediate. The
    # concrete task stays as the item's description.
    {
        "title": "Growth path Q4 — Anna Rising",
        "employee_index": 2,  # Anna Rising, Backend L3
        "status": "in_progress",
        "from_assessment": True,
        "specialization_key": "backend-dev",
        "grade_key": "g-senior",
        "items": [
            {
                "competence_key": "c-distributed",
                "description": "Design the multi-region failover runbook",
                "is_passed": False,
            },
            {
                "competence_key": "c-mentoring",
                "description": "Run the Backend L2 mentoring circle",
                "is_passed": True,
            },
        ],
    },
    # --- Under review ---
    {
        "title": "Development plan Q4 — Ethan Williams",
        "employee_index": 4,
        "status": "review",
        "specialization_key": "backend-dev",
        "grade_key": "g-middle",
        "items": [
            # Submitted for review with one item reported done (HRP-1076
            # review): the chart shows the work behind the review, and the
            # open item keeps "Return" available — a plan with every item
            # accepted cannot be returned (pdp_all_items_accepted).
            {
                "competence_key": "c-python",
                "title": "Reach L2 Practitioner on the Python rubric",
                "is_passed": True,
            },
            {
                "competence_key": "c-postgres",
                "title": "Own one schema migration end-to-end",
                "is_passed": False,
            },
        ],
    },
    {
        "title": "Development plan Q4 — Petra Nowak",
        "employee_index": 15,
        "status": "review",
        "specialization_key": "frontend-dev",
        "grade_key": "g-middle",
        "items": [
            {
                "competence_key": "c-react",
                "title": "Lead a React server-components migration spike",
                "is_passed": True,
            },
        ],
    },
    # --- Returned ---
    {
        "title": "Development plan Q4 — Ivan Petrov",
        "employee_index": 8,  # Ivan Petrov
        "status": "returned",
        # Dev-loop storyline: returned three weeks ago and untouched —
        # feeds the dashboard's "pdp_stuck_review" action-queue row.
        "stuck": True,
        "specialization_key": "backend-dev",
        "grade_key": "g-senior",
        # Submitted with every item ticked; the reviewer reopened the vague
        # one and returned the plan — the chart goes 0 -> 100 -> 67, the
        # shape of QA's reference (HRP-1076 review).
        "items": [
            {
                "competence_key": "c-python",
                "title": "Profile and fix the slowest settlement endpoint",
                "is_passed": True,
            },
            {
                "competence_key": "c-postgres",
                "title": "Add the missing index on payouts and measure the gain",
                "is_passed": True,
            },
            {
                "competence_key": "c-distributed",
                "title": "TBD — needs concrete deliverable",
                "is_passed": False,
            },
        ],
    },
    # --- Done ---
    # HRP-766: three completed plans, one per period band (7 / 55 / 250
    # days back), so the dashboard's 30 / 90 / 365 switch reports 1, 2 and
    # 3 rather than the same snapshot three times.
    {
        "title": "Development plan Q3 — Anna Rising",
        "employee_index": 2,
        "status": "done",
        "specialization_key": "backend-dev",
        "grade_key": "g-senior",
        "items": [
            {
                "competence_key": "c-python",
                "title": "Reached L3 Builder on Python rubric",
                "is_passed": True,
            },
            {
                "competence_key": "c-mentoring",
                "title": "Mentored two L2 engineers through promotion",
                "is_passed": True,
            },
        ],
    },
    {
        "title": "Development plan Q3 — Kate Highmore",
        "employee_index": 19,  # Kate Highmore, Senior PM
        "status": "done",
        "finished_days_ago": 55,
        "specialization_key": "product-mgmt",
        "grade_key": "g-senior",
        "items": [
            {
                "competence_key": "c-customer-discovery",
                "title": "Ran the first enterprise discovery interview series",
                "is_passed": True,
            },
            {
                "competence_key": "c-okrs",
                "title": "Introduced the quarterly OKR check-in ritual",
                "is_passed": True,
            },
        ],
    },
    {
        "title": "Development plan Q1 — Marcus Johnson",
        "employee_index": 12,  # Marcus Johnson, Frontend L3
        "status": "done",
        "finished_days_ago": 250,
        "specialization_key": "frontend-dev",
        "grade_key": "g-senior",
        "items": [
            {
                "competence_key": "c-typescript",
                "title": "Reached L3 Builder on the TypeScript rubric",
                "is_passed": True,
            },
            {
                "competence_key": "c-react",
                "title": "Led the component library upgrade to React 19",
                "is_passed": True,
            },
        ],
    },
    # --- Cancelled ---
    {
        "title": "Development plan Q3 — Nadia Hassan",
        "employee_index": 13,
        "status": "cancelled",
        "specialization_key": "frontend-dev",
        "grade_key": "g-senior",
        "items": [
            {
                "competence_key": "c-typescript",
                "title": "Outdated goal",
                "is_passed": False,
            },
        ],
    },
    # --- Sent ---
    # HRP-1076: the demo shows no drafts. Nadia's plan is sent and not yet
    # started: her web-perf score sits below the bar, and an open plan keeps
    # her out of the admin "gaps without a plan" list so all four sellers
    # of the GTM storyline fit the finding's 5-row display cap (review
    # finding: Sean Best was truncated out of the very list he was seeded
    # for).
    {
        "title": "Development plan Q1 — Nadia Hassan",
        "employee_index": 13,  # Nadia Hassan, Frontend L3
        "status": "sent",
        "specialization_key": "frontend-dev",
        "grade_key": "g-senior",
        "items": [
            {
                "competence_key": "c-web-perf",
                "title": "Bring Core Web Vitals budget under control",
                "is_passed": False,
            },
        ],
    },
]

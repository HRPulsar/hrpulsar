"""Vacancy competency profiles for the demo seed (HRP-1003).

Each demo vacancy carries the profile a real vacancy gets from the AI
generator (``recruitment.prompts`` profile schema): competences grouped
by subject with critical / important / desirable weight, why each matters
and how it shows, three observable indicators and three interview
questions with a good, an acceptable and a weak answer. The top-level
``indicator_question`` / ``*_answer`` fields mirror ``questions[0]``, as
the generator writes them for older readers. Generated from one source
with the de / ru catalog entries; ``test_demo_vacancy_profiles.py`` holds
the invariant.
"""

from __future__ import annotations


def _competence(
    id: str,
    group: str,
    subgroup: str,
    name: str,
    criticality: str,
    why_important: str,
    how_manifests: str,
    indicators: list[str],
    questions: list[tuple[str, str, str, str]],
) -> dict:
    qs = [
        {
            "text": text,
            "good_answer": good,
            "acceptable_answer": acceptable,
            "poor_answer": poor,
        }
        for text, good, acceptable, poor in questions
    ]
    return {
        "id": id,
        "group": group,
        "subgroup": subgroup,
        "name": name,
        "criticality": criticality,
        "why_important": why_important,
        "how_manifests": how_manifests,
        "indicators": indicators,
        "questions": qs,
        "indicator_question": qs[0]["text"],
        "good_answer": qs[0]["good_answer"],
        "acceptable_answer": qs[0]["acceptable_answer"],
        "poor_answer": qs[0]["poor_answer"],
    }


PROFILE_COMPETENCES: dict[str, list[dict]] = {
    "senior-backend": [
        _competence(
            "python-advanced",
            "Backend engineering",
            "Core stack",
            "Python (advanced)",
            "critical",
            "The payments services are written in Python and must stay fast and readable under load.",
            "Writes typed, tested async code and finds performance problems with a profiler.",
            [
                "Uses asyncio without blocking the event loop",
                "Profiles before optimising and shows the numbers",
                "Keeps type hints and tests on every change",
            ],
            [
                (
                    "Describe a Python service you made faster. How did you find the bottleneck?",
                    "Profiled, names the hot path, the fix and the before/after numbers.",
                    "Found the problem by reading code; no measurements.",
                    "Added caching or more servers without knowing the cause.",
                ),
                (
                    "When would you not use asyncio in a backend service?",
                    "CPU-bound work, blocking libraries; offers processes or a worker queue.",
                    "Knows it is for I/O but cannot give a counter-example.",
                    "Uses async everywhere because it is faster.",
                ),
                (
                    "How do you keep a large Python codebase safe to change?",
                    "Types checked in CI, focused tests, small modules with clear boundaries.",
                    "Relies on tests but has no view on structure.",
                    "Relies on careful manual checks.",
                ),
            ],
        ),
        _competence(
            "postgres-advanced",
            "Backend engineering",
            "Core stack",
            "PostgreSQL (advanced)",
            "important",
            "Ledger and settlement data live in PostgreSQL; slow or locking queries stop payouts.",
            "Reads query plans, designs indexes and runs schema migrations without downtime.",
            [
                "Explains a query plan and picks the right index",
                "Ships migrations that do not lock hot tables",
                "Chooses isolation levels on purpose",
            ],
            [
                (
                    "Walk us through a slow query you fixed.",
                    "Read EXPLAIN ANALYZE, found the scan, added an index, measured the gain.",
                    "Added an index that helped but cannot say why.",
                    "Rewrote the query in application code.",
                ),
                (
                    "How do you add a NOT NULL column to a busy table?",
                    "Nullable column, backfill in batches, then the constraint.",
                    "Knows about locking but has no step-by-step plan.",
                    "Runs ALTER TABLE with a default and hopes for the best.",
                ),
                (
                    "When does READ COMMITTED stop being enough?",
                    "Gives a lost-update example and offers row locks or SERIALIZABLE.",
                    "Knows the levels by name but gives no example.",
                    "Never had to think about it.",
                ),
            ],
        ),
        _competence(
            "distributed-systems",
            "Backend engineering",
            "Architecture",
            "Distributed systems",
            "critical",
            "A payment touches several services; partial failures must never charge twice or lose money.",
            "Designs idempotent operations, retries and reconciliation for failures between services.",
            [
                "Makes every money-moving call idempotent",
                "Plans retries with backoff and a dead-letter path",
                "Builds reconciliation to catch what still slipped through",
            ],
            [
                (
                    "A provider times out after charging the card. What happens in your design?",
                    "Idempotency key, status check before retry, reconciliation closes the gap.",
                    "Retries safely but has no plan for the unknown state.",
                    "Retries the charge.",
                ),
                (
                    "How do you keep two services consistent without a distributed transaction?",
                    "Outbox or saga with compensations, and explains the trade-offs.",
                    "Names a pattern but not how failures are compensated.",
                    "Writes to both and hopes both succeed.",
                ),
                (
                    "Tell us about an incident caused by a partial failure.",
                    "Explains the timeline, the root cause and the design change that followed.",
                    "Describes the fix but not what prevents a repeat.",
                    "Cannot recall one or blames another team.",
                ),
            ],
        ),
        _competence(
            "system-design",
            "Backend engineering",
            "Architecture",
            "System design",
            "critical",
            "The engineer owns the design of new payment flows end to end.",
            "Turns a business need into a written design with options, trade-offs and a rollout plan.",
            [
                "Writes a design doc with at least two options",
                "Estimates load and sizes the system from numbers",
                "Plans rollout and rollback before building",
            ],
            [
                (
                    "Design a payout service for 50,000 merchants a day.",
                    "Clarifies requirements, sizes load, covers idempotency, batching and failures.",
                    "Draws sensible boxes but skips failure modes.",
                    "Jumps to a technology list without requirements.",
                ),
                (
                    "Tell us about a design you would do differently today.",
                    "Names the wrong assumption and what it cost.",
                    "Gives a minor change without reflection.",
                    "Would change nothing.",
                ),
                (
                    "How do you roll out a risky change to the payment path?",
                    "Feature flag, shadow traffic or canary, clear metrics and a rollback.",
                    "Uses a flag but no success metric.",
                    "Deploys and watches the logs.",
                ),
            ],
        ),
        _competence(
            "streaming",
            "Backend engineering",
            "Architecture",
            "Streaming (Kafka/Kinesis)",
            "desirable",
            "Payment events feed fraud checks and reporting through a stream.",
            "Builds consumers that handle replays, ordering and schema changes.",
            [
                "Makes consumers safe to replay",
                "Chooses partition keys for the ordering that matters",
                "Evolves event schemas without breaking consumers",
            ],
            [
                (
                    "A consumer crashed and restarted from an old offset. What happens?",
                    "Events reprocess; idempotent handling makes that harmless.",
                    "Knows about duplicates but not how to handle them.",
                    "Assumes each event arrives exactly once.",
                ),
                (
                    "How do you change an event's schema in production?",
                    "Backward-compatible change, schema registry, consumers first.",
                    "Versions the topic but has no migration order.",
                    "Changes the producer and fixes consumers when they break.",
                ),
                (
                    "Where would you not use a stream?",
                    "Request/response needs, tiny volumes, strict synchronous consistency.",
                    "Gives one example.",
                    "Would stream everything.",
                ),
            ],
        ),
        _competence(
            "payments-domain",
            "Domain and ownership",
            "Payments",
            "Payments domain",
            "important",
            "Mistakes in money flows cost real money and break regulatory rules.",
            "Understands authorisation, capture, refunds, chargebacks and settlement.",
            [
                "Explains the life of a card payment step by step",
                "Stores money as integers with a currency",
                "Knows where PCI rules limit the design",
            ],
            [
                (
                    "Walk us through a card payment from checkout to the merchant's bank.",
                    "Authorisation, capture, clearing, settlement, with who is involved at each step.",
                    "Knows authorisation and capture, vague after that.",
                    "Thinks the money moves at checkout.",
                ),
                (
                    "How do you store and add up money amounts?",
                    "Integer minor units or decimals, never floats, currency kept with the amount.",
                    "Uses decimals but forgets the currency.",
                    "Uses floats and rounds at the end.",
                ),
                (
                    "A customer disputes a payment. What does the system have to do?",
                    "Tracks the chargeback lifecycle, holds funds, collects evidence by deadline.",
                    "Knows a refund is involved but not the deadlines.",
                    "Refunds immediately and moves on.",
                ),
            ],
        ),
        _competence(
            "ownership",
            "Domain and ownership",
            "Ways of working",
            "Ownership",
            "important",
            "The team is small; each engineer runs what they ship.",
            "Takes problems to the end, follows up after release and owns on-call for their services.",
            [
                "Watches metrics after every release",
                "Raises risks early, with a proposal",
                "Closes the loop after incidents",
            ],
            [
                (
                    "Tell us about a problem you fixed that was not assigned to you.",
                    "Noticed it, agreed with the owner, fixed it and told the team.",
                    "Reported it but did not follow up.",
                    "Cannot name one.",
                ),
                (
                    "What do you do the day after your feature goes live?",
                    "Checks usage and error metrics and talks to support.",
                    "Looks at errors if someone reports them.",
                    "Starts the next ticket.",
                ),
                (
                    "A deadline is at risk. When and how do you say so?",
                    "As soon as it is known, with options and a new estimate.",
                    "Says so near the deadline.",
                    "Works late and hopes to catch up.",
                ),
            ],
        ),
        _competence(
            "mentorship",
            "Domain and ownership",
            "Ways of working",
            "Mentorship",
            "desirable",
            "Two mid-level engineers join next quarter and need a senior to grow with.",
            "Reviews code to teach, pairs on hard problems and gives regular feedback.",
            [
                "Explains the why in code review",
                "Hands over tasks that stretch the mentee",
                "Gives feedback that names behaviour and impact",
            ],
            [
                (
                    "Tell us about someone you helped grow. What changed for them?",
                    "Names the goal, the steps and a visible result.",
                    "Helped often but cannot name an outcome.",
                    "Mentoring was answering questions in chat.",
                ),
                (
                    "A junior keeps making the same review mistake. What do you do?",
                    "Pairs once on the root cause and agrees a check they can run.",
                    "Explains again in more detail.",
                    "Fixes it themselves to save time.",
                ),
                (
                    "How do you give difficult feedback?",
                    "Soon, in private, with a concrete example and an agreed next step.",
                    "In private but in general terms.",
                    "Waits for the performance review.",
                ),
            ],
        ),
    ],
    "product-designer": [
        _competence(
            "product-design",
            "Design",
            "Interaction design",
            "Product design",
            "critical",
            "The role owns the recruiter and hiring-manager surfaces end to end.",
            "Turns a workflow problem into flows and prototypes, tests them and ships with engineering.",
            [
                "Starts from the problem, not from screens",
                "Tests a prototype before handing it over",
                "Covers empty, error and loading states",
            ],
            [
                (
                    "Walk us through a flow you redesigned. What problem did it solve?",
                    "States the problem with data, the options considered and the measured result.",
                    "Shows good screens but a vague problem.",
                    "Talks only about the visual style.",
                ),
                (
                    "Engineering says your design takes three sprints. What do you do?",
                    "Finds the core value together and cuts a first version that ships.",
                    "Accepts the estimate and waits.",
                    "Insists on the full design.",
                ),
                (
                    "How do you know a shipped design worked?",
                    "Agrees a metric before release and checks it after.",
                    "Asks a few users for their opinion.",
                    "If nobody complains.",
                ),
            ],
        ),
        _competence(
            "design-systems",
            "Design",
            "Design systems",
            "Design systems",
            "important",
            "Every new surface must reuse and extend the shared component library, not fork it.",
            "Designs from existing components, proposes new ones with usage rules and plans their adoption.",
            [
                "Builds new screens from existing components first",
                "Documents a new component with states and usage rules",
                "Plans migration so teams adopt changes without forks",
            ],
            [
                (
                    "Tell us about a component you added to a design system. How did teams start using it?",
                    "Names the gap, the rules written and how adoption was measured.",
                    "Describes the component well but not how it spread.",
                    "Only drew screens; the system was someone else's job.",
                ),
                (
                    "A team forked a shared component. What do you do?",
                    "Finds out why, fixes the gap in the system, helps migrate back.",
                    "Asks the team to switch back without changing the system.",
                    "Ignores it or forbids forks without asking why.",
                ),
                (
                    "How do you decide a pattern belongs in the system?",
                    "Repeated need across teams, stable behaviour, an owner to maintain it.",
                    "When two screens look alike.",
                    "Adds everything that was designed once.",
                ),
            ],
        ),
        _competence(
            "user-research",
            "Research and domain",
            "User research",
            "User research",
            "important",
            "Decisions on recruiter workflows must rest on evidence, not on the designer's guesses.",
            "Plans and runs interviews and usability tests and turns findings into design changes.",
            [
                "Writes a research plan with a clear question",
                "Runs interviews without leading the participant",
                "Links each design change to a finding",
            ],
            [
                (
                    "Tell us about research that changed your design. What did you learn?",
                    "Names the method, the finding and the design decision it changed.",
                    "Describes the study but not what changed after it.",
                    "Research only confirmed what was already decided.",
                ),
                (
                    "How many users do you talk to before a decision, and how do you pick them?",
                    "Recruits by segment and stops when answers start repeating.",
                    "Gives a fixed number without explaining why.",
                    "Asks colleagues instead of users.",
                ),
                (
                    "A stakeholder disagrees with your findings. What do you do?",
                    "Shows the raw evidence and invites them to the next session.",
                    "Repeats the conclusion more firmly.",
                    "Drops the finding to avoid conflict.",
                ),
            ],
        ),
        _competence(
            "recruiting-workflows",
            "Research and domain",
            "Recruiting domain",
            "Recruiting workflows",
            "desirable",
            "Knowing how recruiters and hiring managers work shortens the path to the right design.",
            "Knows the hiring funnel, its roles and where time is lost, or learns it fast on the job.",
            [
                "Names the stages of a hiring funnel",
                "Knows what recruiters and hiring managers each need",
                "Plans time with recruiters before designing",
            ],
            [
                (
                    "Where do you think recruiters lose the most time?",
                    "Names screening, scheduling or feedback chasing and explains why.",
                    "Gives a plausible guess without reasons.",
                    "Has no idea and no plan to find out.",
                ),
                (
                    "How would you learn this domain in your first month?",
                    "Shadows recruiters, joins interviews, reads support tickets.",
                    "Reads articles about recruiting.",
                    "Expects product to explain it.",
                ),
                (
                    "What does a hiring manager need from a candidate page?",
                    "A fast verdict with evidence and a clear next action.",
                    "All the candidate data in one place.",
                    "The same as the recruiter.",
                ),
            ],
        ),
    ],
    "customer-success": [
        _competence(
            "saas-cs",
            "Customer success",
            "Managing accounts",
            "SaaS customer success",
            "critical",
            "As the first CS hire, the lead sets how the first 25 enterprise customers are onboarded and kept.",
            "Runs onboarding to first value, tracks health and acts before a customer churns.",
            [
                "Defines first value for each customer",
                "Tracks health signals and acts on red ones",
                "Runs regular business reviews with the sponsor",
            ],
            [
                (
                    "Tell us about a customer you saved from churning.",
                    "Spotted the signal early, found the cause, agreed a plan, kept the account.",
                    "Saved it with a discount.",
                    "Learned about the churn at renewal.",
                ),
                (
                    "What does onboarding to first value look like for a 500-person customer?",
                    "Agreed goal, champion, milestones with dates, first win in weeks.",
                    "Training sessions and a checklist.",
                    "Sends the documentation.",
                ),
                (
                    "Which health signals would you track first?",
                    "Active usage against plan, sponsor engagement, open issues.",
                    "Logins only.",
                    "Waits for the customer to say something is wrong.",
                ),
            ],
        ),
        _competence(
            "enterprise-accounts",
            "Customer success",
            "Managing accounts",
            "Enterprise accounts",
            "important",
            "Enterprise customers buy through committees and expect a named partner.",
            "Maps stakeholders, works across their departments and handles renewals and expansion.",
            [
                "Keeps a stakeholder map for each account",
                "Builds relationships above the day-to-day user",
                "Starts renewals months before the date",
            ],
            [
                (
                    "How do you map who decides in a large customer?",
                    "Names roles: sponsor, buyer, champion, blockers, and how each was met.",
                    "Knows the main contact and their manager.",
                    "Works only through one contact.",
                ),
                (
                    "Your champion leaves the customer. What now?",
                    "Asks for an introduction, re-maps, rebuilds the case with the new owner.",
                    "Waits to see who takes over.",
                    "Has no plan for it.",
                ),
                (
                    "Tell us about an expansion you closed.",
                    "Found a new need, proved value with data, worked with sales to close.",
                    "Passed a lead to sales.",
                    "Has not worked on expansion.",
                ),
            ],
        ),
        _competence(
            "cs-playbooks",
            "Building the function",
            "Playbooks",
            "Customer success playbooks",
            "desirable",
            "The next CS hires should start from written practice, not from scratch.",
            "Writes down onboarding, escalation and renewal steps that others can follow.",
            [
                "Writes a playbook after the second repeat",
                "Keeps playbooks short and checkable",
                "Updates them after each miss",
            ],
            [
                (
                    "Show us a playbook you wrote. How did others use it?",
                    "Names the steps, owners and what improved after.",
                    "Wrote it but does not know if it is used.",
                    "Keeps the process in their head.",
                ),
                (
                    "What goes into an escalation playbook?",
                    "Triggers, owners, response times, customer communication, closing review.",
                    "Who to call.",
                    "Not sure such a thing is needed.",
                ),
                (
                    "How would you onboard the second CS hire?",
                    "Playbooks, shadowing, a first account with support, a 30-day check.",
                    "Shadowing only.",
                    "Gives them accounts and answers questions.",
                ),
            ],
        ),
    ],
    "em-frontend": [
        _competence(
            "hiring",
            "People leadership",
            "Hiring",
            "Hiring + interview craft",
            "critical",
            "The Frontend org grows this year; the manager runs the loop and signs off every hire.",
            "Writes the role, runs structured interviews and decides on evidence with the panel.",
            [
                "Writes a scorecard before the first interview",
                "Asks the same core questions to every candidate",
                "Runs a debrief where evidence, not liking, decides",
            ],
            [
                (
                    "Tell us about a hire you got wrong. What changed in your process?",
                    "Names the missed signal and the interview change that catches it now.",
                    "Admits the mistake but changed nothing.",
                    "Blames the candidate.",
                ),
                (
                    "How do you keep interviewers consistent?",
                    "Shared scorecard, trained panel, calibration on past candidates.",
                    "Shares a list of questions.",
                    "Trusts each interviewer's judgement.",
                ),
                (
                    "The panel is split on a candidate. How do you decide?",
                    "Goes back to the scorecard, looks at evidence per criterion, decides and explains.",
                    "Holds another interview.",
                    "Goes with the most senior voice.",
                ),
            ],
        ),
        _competence(
            "mentoring",
            "People leadership",
            "Team growth",
            "Mentoring",
            "critical",
            "The manager grows the next tech leads of the Frontend org.",
            "Holds regular one-on-ones, agrees growth goals and hands over real ownership.",
            [
                "Keeps written growth goals for each report",
                "Delegates ownership, not only tasks",
                "Gives feedback within a week of the event",
            ],
            [
                (
                    "Tell us about an engineer you grew into a lead.",
                    "Names the gap, what was delegated and how the person now leads.",
                    "Gave them more tasks over time.",
                    "They grew on their own.",
                ),
                (
                    "What happens in your one-on-ones?",
                    "The report's agenda: growth, blockers, feedback both ways.",
                    "Mostly status updates.",
                    "Holds them when there is a problem.",
                ),
                (
                    "Someone wants a promotion they are not ready for. What do you do?",
                    "Says so with examples and agrees a concrete path and timeline.",
                    "Promises to revisit next cycle.",
                    "Promotes them to keep them.",
                ),
            ],
        ),
        _competence(
            "react",
            "Frontend engineering",
            "Stack",
            "React",
            "important",
            "The manager still reviews architecture and keeps the bar on the recruiter SPA.",
            "Reviews component design, state and rendering choices and unblocks the team on hard ones.",
            [
                "Spots unnecessary re-renders in review",
                "Chooses where state lives and says why",
                "Knows when server components help",
            ],
            [
                (
                    "A page re-renders on every keystroke. How do you find out why?",
                    "Profiler first, then state placement or unstable props.",
                    "Adds memo until it is fast.",
                    "Blames React.",
                ),
                (
                    "Where should form state live in a large app?",
                    "Local to the form unless shared; explains the cost of global state.",
                    "In a global store, to be safe.",
                    "Has no rule.",
                ),
                (
                    "How do you keep code quality while coding less yourself?",
                    "Review standards, architecture decision records, senior reviewers.",
                    "Reviews every pull request personally.",
                    "Trusts the team to manage.",
                ),
            ],
        ),
        _competence(
            "design-systems",
            "Frontend engineering",
            "Platform",
            "Design Systems",
            "desirable",
            "The design system is shared by every product team; its owner moves to the manager's org.",
            "Keeps an owner and a roadmap for the system and funds its maintenance.",
            [
                "Names an owner for the system",
                "Plans maintenance time every quarter",
                "Measures adoption across teams",
            ],
            [
                (
                    "How would you fund design system work against feature work?",
                    "A fixed share per quarter tied to adoption goals.",
                    "When there is spare time.",
                    "Features always come first.",
                ),
                (
                    "Two teams want different versions of the same component. What do you do?",
                    "Gets the system owner and both teams to one design; variants only with a reason.",
                    "Lets each team decide.",
                    "Picks one without asking.",
                ),
                (
                    "How do you know the design system is healthy?",
                    "Adoption, number of forks, time to ship a new screen.",
                    "Designers are happy with it.",
                    "It has many components.",
                ),
            ],
        ),
    ],
    "junior-backend": [
        _competence(
            "python",
            "Engineering fundamentals",
            "Languages",
            "Python",
            "critical",
            "The first customer-facing feature is written in Python within 90 days.",
            "Writes clear functions with tests and reads existing code before changing it.",
            [
                "Writes a test for each function they add",
                "Uses the standard library before adding a package",
                "Reads an error trace and finds the failing line",
            ],
            [
                (
                    "Tell us about a Python project you built. What was hardest?",
                    "Explains the problem, how they got unstuck and what they would do next time.",
                    "Describes the project but not the difficulty.",
                    "Followed a tutorial step by step.",
                ),
                (
                    "What is the difference between a list and a dict, and when do you use each?",
                    "Order vs key lookup, with an example and the lookup cost.",
                    "Knows the syntax, no use case.",
                    "Mixes them up.",
                ),
                (
                    "Your test fails only on CI. What do you check?",
                    "Environment, test order, time zones; reproduces locally before fixing.",
                    "Re-runs the pipeline.",
                    "Asks someone else to look.",
                ),
            ],
        ),
        _competence(
            "sql-basics",
            "Engineering fundamentals",
            "Languages",
            "SQL basics",
            "important",
            "Most features read or write PostgreSQL; a junior must write correct queries.",
            "Writes joins and aggregates and checks results against the data.",
            [
                "Writes a join without duplicating rows",
                "Uses GROUP BY with the right columns",
                "Never builds SQL from user input by hand",
            ],
            [
                (
                    "Write a query: customers with no orders this month.",
                    "LEFT JOIN or NOT EXISTS with a correct date filter.",
                    "Right idea, date filter in the wrong place.",
                    "Uses an INNER JOIN and gets nothing.",
                ),
                (
                    "Why are parameterised queries important?",
                    "Prevent SQL injection; shows how the driver passes values.",
                    "Knows the term, not the mechanism.",
                    "Has not heard of it.",
                ),
                (
                    "A report shows twice the expected revenue. Where do you look?",
                    "A join that multiplies rows; checks counts before and after it.",
                    "In the report formula.",
                    "Assumes the data is wrong.",
                ),
            ],
        ),
        _competence(
            "code-review",
            "Engineering fundamentals",
            "Team practices",
            "Git and code review",
            "desirable",
            "Every change ships through a reviewed pull request.",
            "Keeps pull requests small, writes clear descriptions and acts on review comments.",
            [
                "Opens small, focused pull requests",
                "Explains what and why in the description",
                "Answers every review comment",
            ],
            [
                (
                    "You disagree with a review comment. What do you do?",
                    "Asks why, explains their reasoning, accepts the team's call.",
                    "Changes it without asking.",
                    "Ignores the comment.",
                ),
                (
                    "You committed to the wrong branch. How do you fix it?",
                    "Cherry-picks to the right branch and resets the wrong one.",
                    "Copies the changes by hand.",
                    "Deletes the repository and clones again.",
                ),
                (
                    "What makes a pull request easy to review?",
                    "One purpose, small diff, tests, a description of how to check it.",
                    "Good commit messages.",
                    "Has not thought about it.",
                ),
            ],
        ),
    ],
    "designer-mobile": [
        _competence(
            "ux-mobile",
            "Design",
            "Interaction design",
            "Mobile UX",
            "critical",
            "Hiring managers will review candidates on the phone between meetings.",
            "Designs for one hand, short sessions and poor connections, following platform conventions.",
            [
                "Puts the main action within thumb reach",
                "Designs offline and slow-network states",
                "Follows iOS and Android conventions where they differ",
            ],
            [
                (
                    "Show us a mobile flow you designed. What did you leave out compared to desktop?",
                    "Cut to the core task and explains each removal with user data.",
                    "Made the desktop layout fit the screen.",
                    "Has only designed for desktop.",
                ),
                (
                    "How do you test a mobile design before it is built?",
                    "Clickable prototype on a real phone with target users.",
                    "Reviews it on a desktop screen.",
                    "Waits for the first build.",
                ),
                (
                    "A hiring manager opens a candidate on a train with weak signal. What do they see?",
                    "Cached essentials first, clear loading and a retry, no lost input.",
                    "A spinner until it loads.",
                    "Has not considered it.",
                ),
            ],
        ),
        _competence(
            "design-systems",
            "Design",
            "Design systems",
            "Design Systems",
            "important",
            "Every new surface must reuse and extend the shared component library, not fork it.",
            "Designs from existing components, proposes new ones with usage rules and plans their adoption.",
            [
                "Builds new screens from existing components first",
                "Documents a new component with states and usage rules",
                "Plans migration so teams adopt changes without forks",
            ],
            [
                (
                    "Tell us about a component you added to a design system. How did teams start using it?",
                    "Names the gap, the rules written and how adoption was measured.",
                    "Describes the component well but not how it spread.",
                    "Only drew screens; the system was someone else's job.",
                ),
                (
                    "A team forked a shared component. What do you do?",
                    "Finds out why, fixes the gap in the system, helps migrate back.",
                    "Asks the team to switch back without changing the system.",
                    "Ignores it or forbids forks without asking why.",
                ),
                (
                    "How do you decide a pattern belongs in the system?",
                    "Repeated need across teams, stable behaviour, an owner to maintain it.",
                    "When two screens look alike.",
                    "Adds everything that was designed once.",
                ),
            ],
        ),
        _competence(
            "user-research",
            "Research and domain",
            "User research",
            "User Research",
            "desirable",
            "Decisions on recruiter workflows must rest on evidence, not on the designer's guesses.",
            "Plans and runs interviews and usability tests and turns findings into design changes.",
            [
                "Writes a research plan with a clear question",
                "Runs interviews without leading the participant",
                "Links each design change to a finding",
            ],
            [
                (
                    "Tell us about research that changed your design. What did you learn?",
                    "Names the method, the finding and the design decision it changed.",
                    "Describes the study but not what changed after it.",
                    "Research only confirmed what was already decided.",
                ),
                (
                    "How many users do you talk to before a decision, and how do you pick them?",
                    "Recruits by segment and stops when answers start repeating.",
                    "Gives a fixed number without explaining why.",
                    "Asks colleagues instead of users.",
                ),
                (
                    "A stakeholder disagrees with your findings. What do you do?",
                    "Shows the raw evidence and invites them to the next session.",
                    "Repeats the conclusion more firmly.",
                    "Drops the finding to avoid conflict.",
                ),
            ],
        ),
    ],
    "recruitment-lead": [
        _competence(
            "hiring",
            "Recruiting",
            "Hiring craft",
            "Hiring",
            "critical",
            "The lead still runs key searches while the team grows from 3 to 7.",
            "Sources, screens and closes candidates and partners with hiring managers on the profile.",
            [
                "Agrees the profile with the hiring manager before sourcing",
                "Tracks funnel conversion per stage",
                "Closes offers by knowing what the candidate values",
            ],
            [
                (
                    "Tell us about a hard search you closed. What made it work?",
                    "Names the obstacle, the change in approach and the funnel numbers.",
                    "Worked harder until it closed.",
                    "The candidate came through a referral by luck.",
                ),
                (
                    "A hiring manager rejects every candidate. What do you do?",
                    "Reviews rejections together, sharpens the profile, calibrates on two CVs.",
                    "Sends more candidates.",
                    "Escalates to HR leadership.",
                ),
                (
                    "Which funnel numbers do you watch weekly?",
                    "Conversion per stage, time in stage, offer acceptance, source quality.",
                    "Number of open roles and hires.",
                    "Does not track numbers.",
                ),
            ],
        ),
        _competence(
            "team-leadership",
            "Leadership",
            "Recruiting team",
            "Leading a recruiting team",
            "important",
            "Half of the role is coaching: the bench more than doubles in a year.",
            "Hires and onboards recruiters, sets team goals and coaches on live searches.",
            [
                "Sets clear goals per recruiter",
                "Reviews searches with the recruiter weekly",
                "Onboards a new recruiter to a first hire",
            ],
            [
                (
                    "How would you onboard a new recruiter in their first month?",
                    "Shadowing, a first search with support, weekly reviews, a 30-day goal.",
                    "Gives them a few roles and checks in.",
                    "Expects them to learn by doing.",
                ),
                (
                    "A recruiter misses targets two months in a row. What do you do?",
                    "Looks at the funnel with them, finds the stage, agrees a plan.",
                    "Reminds them of the target.",
                    "Takes over their searches.",
                ),
                (
                    "How do you split your time between your own searches and the team?",
                    "A conscious split that shifts to the team as it grows.",
                    "Whatever is urgent.",
                    "Mostly own searches.",
                ),
            ],
        ),
        _competence(
            "people-ops",
            "Operations",
            "People ops",
            "People ops fundamentals",
            "desirable",
            "Offers, contracts and onboarding must be right for every hire in Germany and abroad.",
            "Knows offer approval, contracts, notice periods and hands over cleanly to onboarding.",
            [
                "Gets offers approved before calling the candidate",
                "Knows the notice periods that affect start dates",
                "Hands every hire over to onboarding with a checklist",
            ],
            [
                (
                    "What has to be in place before you make a verbal offer?",
                    "Approved budget, salary band, start date logic, approvals in writing.",
                    "The hiring manager's go-ahead.",
                    "Nothing; details come later.",
                ),
                (
                    "A candidate abroad accepts. What changes in the process?",
                    "Employment model, work permit, payroll, start date; involves legal early.",
                    "Mentions the visa only.",
                    "Treats it like a local hire.",
                ),
                (
                    "How do you hand a new hire over to onboarding?",
                    "A checklist with documents, equipment, first-week plan and an owner.",
                    "An email to the manager.",
                    "The new hire asks around.",
                ),
            ],
        ),
    ],
}

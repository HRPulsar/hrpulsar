"""HRP-1404: every write route of a self-guarded section has a row in a
role matrix.

In a self-guarded section (``Section.self_guarded``) the global gate only
closes ``none``; each route rules its own writes - ``require_section(...,
"manage")``, a role, a scope dependency, a check in the handler. Nothing made
a new write route say who may call it. Here the walk over ``app.routes`` and
``MATRIX`` must name the same routes, and every role must get the cell its
row says. The rows are what the routes answered on the day they were written
down, oddities included.

How a cell is read. Each role, on the default section matrix of a fresh
tenant, sends the route one request: no body, ``PROBE_ID`` in every path
parameter. FastAPI runs a route's dependencies before it validates the body,
so a refusal is never hidden behind the empty body:

- ``403`` - refused with the code ``auth_insufficient_permissions``: for
  the level or the role (the gate at ``none``, a ``require_section``, a role
  check) - and, on three rows, for a sheet the caller does not own (see the
  first limit below);
- ``403s`` - refused with any other code: a scope that cannot place
  ``PROBE_ID`` in the caller's reach (``outside_division_scope``,
  ``outside_recruitment_scope``, ``not_the_author`` today). Below the admin
  level a scope refuses an unknown id whatever the caller's level, so the
  two must not share a cell: a route that loses its level check keeps
  answering 403 from its scope, and only the code tells;
- ``403?`` - refused with no code to read: a bare ``HTTPException(403)``, a
  body that is not a JSON object. Such a refusal says neither level nor
  scope, so the split above is lost for the route: give the refusal a code.
  No cell reads so today;
- ``422`` - every dependency let the caller through and the empty body
  stopped the request;
- ``404`` - likewise let through; nothing lives under ``PROBE_ID``;
- anything else - the handler ran (a route with neither a body nor an id).
  The roles go in ``PROBED`` order on one tenant, so a later role may meet
  what an earlier one left: the demo seed answers 201, then 409.

A ``*`` after a ``platform_admin`` cell marks a route behind
``require_admin()``: the role gets that cell only where the edition counts it
as an admin (``rbac_hooks.admin_equivalent_codes``), and ``403`` elsewhere.

What the probe cannot see:

- a check made in the handler after the body is validated or the resource
  is loaded, or in a dependency that needs the resource to exist. Where
  every role that reaches the section gets one and the same answer, the
  probe sees no rule at all - such a row has to say, after ``#``, where the
  rule lives; what it does is the business of the section's own
  ``test_*_section_access``. One such dependency answers with the gate's
  own code: ``sheet_owner_checker`` refuses a hiring manager a sheet that
  is not theirs and a sheet that does not exist alike, so the ``403`` in
  the hiring manager's cell of the three rows under
  ``/api/v1/assessments/{assessment_id}`` (``competence-scores``,
  ``indicator-scores``, ``submit``) would stay if the owner comparison
  went;
- a route outside the sections' prefixes that asks a self-guarded section
  for ``manage`` itself: the four under ``/api/ai`` (``ai/router.py``) have
  no row, and a new one would need none;
- anything but the default matrix of the tenant, and callers with an
  ``Employee`` row: the probing accounts have none, so the manager here heads
  no division;
- a route that lost its authentication: there is no anonymous probe, and
  on a row that answers every role alike nothing would change;
- the roles a tenant makes for itself.

A new route with neither a body nor an id is not merely probed: the handler
runs for every role it lets in, side effects included. A 200 or a 201 in a
new row is that signal.
"""

import logging
import re
import runpy

from app.config import settings
from app.core import rbac_hooks, sections
from app.main import app
from fastapi.routing import APIRoute

from tests.unit.test_catalogue_and_position_scope import _headers, _user

# ``platform_admin`` has no column in the section matrix: ``matrix_levels``
# gives it ``manage`` everywhere, so it passes every ``require_section(...,
# "manage")`` in its own tenant. It is refused only where a role is asked for
# by its code and, in the community edition, behind ``require_admin()``. The
# column pins that as it is, not as a goal.
PROBED = (*sections.ROLE_CODES, sections.PLATFORM_ROLE)
GATE = "auth_insufficient_permissions"
PROBE_ID = "5f0c1b7e-3d2a-4e8b-9c41-7a6d0e2f8b13"
_PARAM = re.compile(r"\{[^}]+\}")

# One row per write route: the cell each role gets, in PROBED order (admin,
# hr, manager, recruiter, hiring_manager, employee, platform_admin), then the
# route.
MATRIX_ROWS = """
422  422  403  403  403  403  422   POST   /api/ai-workforce/agents
404  404  403  403  403  403  404   DELETE /api/ai-workforce/agents/{agent_id}
422  422  403  403  403  403  422   PATCH  /api/ai-workforce/agents/{agent_id}
422  422  403  403  403  403  422   PUT    /api/ai-workforce/agents/{agent_id}/primitives
404  404  403  403  403  403  404   DELETE /api/ai-workforce/agents/{agent_id}/run-key
404  404  403  403  403  403  404   POST   /api/ai-workforce/agents/{agent_id}/run-key
422  422  403  403  403  403  422   POST   /api/ai-workforce/assignments
422  422  422  422  422  422  422   POST   /api/ai-workforce/assignments/request  # self-service: anyone in Coverage asks for an agent for themselves
422  422  403  403  403  403  422   PATCH  /api/ai-workforce/assignments/{assignment_id}
422  422  403  403  403  403  422   POST   /api/ai-workforce/assignments/{assignment_id}/approve
422  422  403  403  403  403  422   POST   /api/ai-workforce/assignments/{assignment_id}/change-supervision
422  422  403  403  403  403  422   POST   /api/ai-workforce/assignments/{assignment_id}/reject
422  422  403  403  403  403  422   POST   /api/ai-workforce/assignments/{assignment_id}/revoke
422  422  403  403  403  403  422   POST   /api/ai-workforce/workflows
404  404  403  403  403  403  404   DELETE /api/ai-workforce/workflows/{workflow_id}
422  422  403  403  403  403  422   PATCH  /api/ai-workforce/workflows/{workflow_id}
422  422  403  403  403  403  403   POST   /api/answer-scales
404  404  403  403  403  403  403   DELETE /api/answer-scales/{scale_id}
422  422  403  403  403  403  403   PUT    /api/answer-scales/{scale_id}
422  403  422  403  403  403  422   POST   /api/assessment-groups
422  403  403s 403  403  403  422   PATCH  /api/assessment-groups/{group_id}
422  403  403s 403  403  403  422   PUT    /api/assessment-groups/{group_id}/criteria
422  403  403s 403  403  403  422   PUT    /api/assessment-groups/{group_id}/scale
422  403  403s 403  403  403  422   POST   /api/assessment-groups/{group_id}/status
422  403  422  403  403  403  422   POST   /api/assessments
422  403  403s 403  403  403  422   PATCH  /api/assessments/{assessment_id}
422  422  422  422  422  422  422   POST   /api/assessments/{assessment_id}/answers  # the respondent's half: the service checks the participant
422  403  403s 403  403  403  422   POST   /api/assessments/{assessment_id}/calibrate
404  403  403s 403  403  403  404   POST   /api/assessments/{assessment_id}/calibration/cancel
422  403  403s 403  403  403  422   POST   /api/assessments/{assessment_id}/calibration/save
404  403  403s 403  403  403  404   POST   /api/assessments/{assessment_id}/calibration/start
422  403  403s 403  403  403  422   POST   /api/assessments/{assessment_id}/competences
422  403  403s 403  403  403  422   PUT    /api/assessments/{assessment_id}/criteria
422  403  403s 403  403  403  422   POST   /api/assessments/{assessment_id}/external-reviewers
404  403  403s 403  403  403  404   DELETE /api/assessments/{assessment_id}/external-reviewers/{reviewer_id}
422  403  403s 403  403  403  422   POST   /api/assessments/{assessment_id}/participants
422  403  403s 403  403  403  422   PUT    /api/assessments/{assessment_id}/scale
422  403  403s 403  403  403  422   POST   /api/assessments/{assessment_id}/status
404  404  404  404  404  404  404   DELETE /api/bot-skills/{skill_id}  # the skill's own access (bot_skills.access): an unknown id is 404 to every role
404  404  404  404  404  404  404   PUT    /api/bot-skills/{skill_id}/access  # the skill's own access (bot_skills.access): an unknown id is 404 to every role
404  404  404  404  404  404  404   POST   /api/bot-skills/{skill_id}/owner  # the skill's own access (bot_skills.access): an unknown id is 404 to every role
404  404  404  404  404  404  404   POST   /api/bot-skills/{skill_id}/versions  # the skill's own access (bot_skills.access): an unknown id is 404 to every role
404  404  404  404  404  404  404   POST   /api/bot-skills/{skill_id}/versions/{version}/restore  # the skill's own access (bot_skills.access): an unknown id is 404 to every role
422  422  422  422  422  422  422   POST   /api/bot-skills/upload  # anyone may bring a skill of their own; a taken name asks for the right to edit that skill
422  403  403  403  403  403  403   PUT    /api/company
422  403  403  403  403  403  403   POST   /api/competence-generation/sessions
404  403  403  403  403  403  403   DELETE /api/competence-generation/sessions/{session_id}
422  403  403  403  403  403  403   POST   /api/competence-generation/sessions/{session_id}/apply
404  403  403  403  403  403  403   POST   /api/competence-generation/sessions/{session_id}/clear
422  403  403  403  403  403  403   POST   /api/competence-generation/sessions/{session_id}/refine
404  403  403  403  403  403  403   POST   /api/competence-generation/sessions/{session_id}/regenerate
422  403  403  403  403  403  403   PATCH  /api/competence-generation/sessions/{session_id}/selection
422  403  403  403  403  403  403   PUT    /api/competence-generation/sessions/{session_id}/selection-state
422  403  403  403  403  403  403   POST   /api/competence-generation/specialization-matrix-sessions
422  422  403  403  403  403  422   POST   /api/competence-groups
404  403  403  403  403  403  403   DELETE /api/competence-groups/{group_id}
422  422  403  403  403  403  422   PUT    /api/competence-groups/{group_id}
404  404  403  403  403  403  404   PATCH  /api/competence-groups/{group_id}/activate
422  422  422  403  403  403  422   POST   /api/competence-groups/{group_id}/competences/bulk  # ``view`` writes a personal draft, the handler tells it from ``manage`` (HRP-632)
404  404  403  403  403  403  404   PATCH  /api/competence-groups/{group_id}/deactivate
404  404  403  403  403  403  404   POST   /api/competence-groups/{group_id}/move
422  422  422  403  403  403  422   POST   /api/competences  # ``view`` writes a personal draft, the handler tells it from ``manage`` (HRP-632)
404  403  404  403  403  403  403   DELETE /api/competences/{competence_id}
422  422  422  403  403  403  422   PUT    /api/competences/{competence_id}  # ``view`` writes a personal draft, the handler tells it from ``manage`` (HRP-632)
404  404  403  403  403  403  404   PATCH  /api/competences/{competence_id}/activate
422  422  403  403  403  403  422   POST   /api/competences/{competence_id}/ai-generate-materials
404  404  403  403  403  403  404   PATCH  /api/competences/{competence_id}/deactivate
422  422  403  403  403  403  422   POST   /api/competences/{competence_id}/indicators
422  422  403  403  403  403  422   POST   /api/competences/{competence_id}/indicators/bulk
422  422  403  403  403  403  422   POST   /api/competences/{competence_id}/material-overrides
404  404  403  403  403  403  404   DELETE /api/competences/{competence_id}/material-overrides/{override_id}
422  422  403  403  403  403  422   POST   /api/competences/{competence_id}/materials
422  422  403  403  403  403  422   POST   /api/competences/{competence_id}/materials/bulk
422  422  403  403  403  403  422   POST   /api/competences/{competence_id}/move
404  404  403  403  403  403  404   POST   /api/competences/{competence_id}/publish
404  404  403  403  403  403  404   POST   /api/competences/{competence_id}/unpublish
422  403  422  403  403  403  422   POST   /api/cpa
422  403  403s 403  403  403  422   POST   /api/cpa/{cpa_id}/copy
422  403  403s 403  403  403  422   POST   /api/cpa/{cpa_id}/criteria
422  403  403s 403  403  403  422   POST   /api/cpa/{cpa_id}/participants
422  403  422  403  403  403  422   POST   /api/divisions
404  403  403  403  403  403  403   DELETE /api/divisions/{division_id}
422  403  422  403  403  403  422   PUT    /api/divisions/{division_id}
422  403  422  403  403  403  422   POST   /api/divisions/{division_id}/specializations
404  403  403s 403  403  403  404   DELETE /api/divisions/{division_id}/specializations/{specialization_id}
422  403  422  403  403  403  422   POST   /api/employees
404  403  403  403  403  403  403   DELETE /api/employees/{employee_id}
422  403  422  403  403  403  422   PUT    /api/employees/{employee_id}
422  403  422  403  403  403  422   POST   /api/employees/{employee_id}/compensation
404  403  404  403  403  403  404   DELETE /api/employees/{employee_id}/compensation/{item_id}
422  403  422  403  403  403  422   PUT    /api/employees/{employee_id}/compensation/{item_id}
422  422  422  422  422  422  422   POST   /api/employees/{employee_id}/courses  # the owner or ``manage``, told apart in the service (HRP-66)
404  404  404  404  404  404  404   DELETE /api/employees/{employee_id}/courses/{item_id}  # the owner or ``manage``, told apart in the service (HRP-66)
422  422  422  422  422  422  422   PUT    /api/employees/{employee_id}/courses/{item_id}  # the owner or ``manage``, told apart in the service (HRP-66)
422  422  422  422  422  422  422   POST   /api/employees/{employee_id}/education  # the owner or ``manage``, told apart in the service (HRP-66)
404  404  404  404  404  404  404   DELETE /api/employees/{employee_id}/education/{item_id}  # the owner or ``manage``, told apart in the service (HRP-66)
422  422  422  422  422  422  422   PUT    /api/employees/{employee_id}/education/{item_id}  # the owner or ``manage``, told apart in the service (HRP-66)
422  403  422  403  403  403  422   POST   /api/employees/{employee_id}/events
422  403  422  403  403  403  422   POST   /api/employees/{employee_id}/previous-employment
404  403  404  403  403  403  404   DELETE /api/employees/{employee_id}/previous-employment/{item_id}
422  403  422  403  403  403  422   PUT    /api/employees/{employee_id}/previous-employment/{item_id}
422  403  403  403  403  403  422*  PUT    /api/employees/{employee_id}/role
404  403  403  403  403  403  404*  POST   /api/employees/{employee_id}/set-password-link
422  403  422  403  403  403  422   POST   /api/employees/{employee_id}/work-experience
404  403  404  403  403  403  404   DELETE /api/employees/{employee_id}/work-experience/{item_id}
422  403  422  403  403  403  422   PUT    /api/employees/{employee_id}/work-experience/{item_id}
422  403  403  403  403  403  403   POST   /api/grade-system/chains
404  403  403  403  403  403  403   DELETE /api/grade-system/chains/{chain_id}
422  403  403  403  403  403  403   PUT    /api/grade-system/chains/{chain_id}
422  403  403  403  403  403  403   POST   /api/grade-system/chains/{chain_id}/competences
404  403  403  403  403  403  403   DELETE /api/grade-system/links/{link_id}
404  403  403  403  403  403  403   DELETE /api/indicators/{indicator_id}
422  422  403  403  403  403  422   PUT    /api/indicators/{indicator_id}
404  404  403  403  403  403  404   PATCH  /api/indicators/{indicator_id}/activate
404  404  403  403  403  403  404   PATCH  /api/indicators/{indicator_id}/deactivate
422  422  403  403  403  403  422   POST   /api/indicators/{indicator_id}/move
404  403  403  403  403  403  403   DELETE /api/materials/{material_id}
422  422  403  403  403  403  422   PUT    /api/materials/{material_id}
404  404  403  403  403  403  404   PATCH  /api/materials/{material_id}/activate
404  404  403  403  403  403  404   PATCH  /api/materials/{material_id}/deactivate
422  422  403  403  403  403  422   POST   /api/materials/{material_id}/move
200  403  403  403  403  403  403   POST   /api/onboarding/complete
422  403  422  403  403  403  422   POST   /api/pdp
422  403  403s 403  403  403  422   PATCH  /api/pdp/{pdp_id}
422  422  403s 403s 403s 403s 422   POST   /api/pdp/{pdp_id}/comments
422  403  403s 403  403  403  422   POST   /api/pdp/{pdp_id}/items
422  403  403s 403  403  403  422   POST   /api/pdp/{pdp_id}/items/reorder
404  403  403s 403  403  403  404   DELETE /api/pdp/{pdp_id}/items/{item_id}
422  403  403s 403  403  403  422   PATCH  /api/pdp/{pdp_id}/items/{item_id}
422  403  403s 403  403  403  422   POST   /api/pdp/{pdp_id}/items/{item_id}/materials
404  403  403s 403  403  403  404   DELETE /api/pdp/{pdp_id}/items/{item_id}/materials/{material_id}
422  403  403s 403  403  403  422   PATCH  /api/pdp/{pdp_id}/items/{item_id}/materials/{material_id}
404  404  403s 403s 403s 403s 404   POST   /api/pdp/{pdp_id}/items/{item_id}/pass
422  422  403s 403s 403s 403s 422   POST   /api/pdp/{pdp_id}/status
404  403  403s 403  403  403  404   POST   /api/pdp/{pdp_id}/versions/{version_id}/restore
422  403  422  403  403  403  422   POST   /api/positions
422  403  422  403  403  403  422   POST   /api/positions/bulk-action
404  403  403  403  403  403  403   DELETE /api/positions/{position_id}
422  403  403s 403  403  403  422   PUT    /api/positions/{position_id}
404  403  403s 403  403  403  404   POST   /api/positions/{position_id}/deactivate
422  403  403s 403  403  403  422   POST   /api/positions/{position_id}/status
422  403  403  403  403  403  403   POST   /api/primitives/internal/map
422  403  403  403  403  403  403   POST   /api/primitives/internal/mappings/review
404  404  404  404  404  403  404   POST   /api/recruitment/_test/candidates/{candidate_id}/consent  # a dev seed route: the router's dependency answers 404 outside E2E mode
404  404  404  404  404  403  404   POST   /api/recruitment/_test/seed-parsed-files  # a dev seed route: the router's dependency answers 404 outside E2E mode
404  404  404  404  404  403  404   POST   /api/recruitment/_test/seed-verdict  # a dev seed route: the router's dependency answers 404 outside E2E mode
404  404  403  404  403  403  404   POST   /api/recruitment/ai-analyses/{run_id}/cancel
422  422  403  422  403s 403  422   PATCH  /api/recruitment/assessments/{assessment_id}
422  422  403  422  403  403  422   POST   /api/recruitment/candidate-vacancies
422  422  403  422  403  403  422   POST   /api/recruitment/candidate-vacancies/{candidate_vacancy_id}/ai-analyses
404  404  403  404  403  403  404   DELETE /api/recruitment/candidate-vacancies/{cv_id}
422  422  403  422  403s 403  422   PATCH  /api/recruitment/candidate-vacancies/{cv_id}
422  422  403  422  403s 403  422   POST   /api/recruitment/candidate-vacancies/{cv_id}/assessments
422  422  403  422  403s 403  422   POST   /api/recruitment/candidate-vacancies/{cv_id}/assessments/{competence_id}/evaluators/{evaluator_id}/revert
422  422  403  422  403  403  422   POST   /api/recruitment/candidate-vacancies/{cv_id}/interviews
422  422  403  422  403s 403  422   PATCH  /api/recruitment/candidate-vacancies/{cv_id}/status
422  422  403  422  403  403  422   POST   /api/recruitment/candidates
404  404  403  404  403  403  404   DELETE /api/recruitment/candidates/{candidate_id}
422  422  403  422  403  403  422   PATCH  /api/recruitment/candidates/{candidate_id}
422  422  403  422  403  403  422   PUT    /api/recruitment/candidates/{candidate_id}
404  404  403  404  403  403  404   POST   /api/recruitment/candidates/{candidate_id}/consent/resend
422  422  403  422  403  403  422   POST   /api/recruitment/candidates/{candidate_id}/consent/send
404  404  403  404  403  403  404   POST   /api/recruitment/candidates/{candidate_id}/vacancies/{vacancy_id}/generate-questions
422  422  403  422  403  403  422   POST   /api/recruitment/candidates/{candidate_id}/vacancies/{vacancy_id}/questions
422  422  403  422  403s 403  422   POST   /api/recruitment/candidates/{candidate_id}/vacancies/{vacancy_id}/questions/pdf
422  403  403  403  403  403  403   POST   /api/recruitment/consent-templates
422  403  403  403  403  403  403   PUT    /api/recruitment/consent-templates/{template_id}
404  404  404  404  404  404  404   POST   /api/recruitment/consent/{token}/revoke  # a token link: no account, no role
404  404  404  404  404  404  404   POST   /api/recruitment/consent/{token}/sign  # a token link: no account, no role
422  422  403  403  403  403  403   POST   /api/recruitment/gdpr-erase
422  422  403  403  403  403  403   POST   /api/recruitment/gdpr-export
422  422  403  422  403  403  422   PUT    /api/recruitment/interviews/{interview_id}
404  404  403  404  403  403  404   POST   /api/recruitment/interviews/{interview_id}/analyze
404  404  403  404  403  403  404   POST   /api/recruitment/interviews/{interview_id}/archive
404  404  403  404  403  403  404   POST   /api/recruitment/interviews/{interview_id}/replace-file
404  404  403  404  403  403  404   POST   /api/recruitment/interviews/{interview_id}/restore
422  422  403  422  403  403  422   PUT    /api/recruitment/interviews/{interview_id}/segments/{segment_id}
404  404  403  404  403  403  404   POST   /api/recruitment/interviews/{interview_id}/transcribe
422  422  403  422  403  403  422   PUT    /api/recruitment/interviews/{interview_id}/transcript
422  422  403  422  403  403  422   POST   /api/recruitment/interviews/{interview_id}/transcript-text
422  422  403  422  403  403  422   POST   /api/recruitment/interviews/{interview_id}/upload/abort
422  422  403  422  403  403  422   POST   /api/recruitment/interviews/{interview_id}/upload/complete
422  422  403  422  403  403  422   POST   /api/recruitment/interviews/{interview_id}/upload/init
422  422  403  422  403  403  422   POST   /api/recruitment/interviews/{interview_id}/upload/part-url
404  404  403  404  403  403  404   DELETE /api/recruitment/interviews/{interview_id}/upload/{upload_id}
422  422  403  422  403  403  422   PATCH  /api/recruitment/interviews/{interview_id}/upload/{upload_id}
200  200  403  200  403  403  200   POST   /api/recruitment/onboarding/demo-cleanup
201  409  403  409  403  403  409   POST   /api/recruitment/onboarding/demo-seed
200  200  403  200  403  403  200   POST   /api/recruitment/onboarding/dismiss
404  404  403  404  403  403  404   DELETE /api/recruitment/questions/{question_id}
422  422  403  422  403  403  422   PUT    /api/recruitment/questions/{question_id}
404  404  403  404  403  403  404   DELETE /api/recruitment/reports/{export_id}
422  422  403  422  403  403  422   POST   /api/recruitment/reports/{report_id}/share
404  404  403  404  403  403  404   DELETE /api/recruitment/reports/{report_id}/shares/{share_id}
422  422  403  422  403  403  422   PUT    /api/recruitment/resumes/{resume_id}/parsed-data
422  403  403  403  403  403  403   PUT    /api/recruitment/settings/branding
422  403  403  403  403  403  403   POST   /api/recruitment/settings/llm-providers
404  403  403  403  403  403  403   DELETE /api/recruitment/settings/llm-providers/{config_id}
422  403  403  403  403  403  403   PUT    /api/recruitment/settings/llm-providers/{config_id}
404  403  403  403  403  403  403   POST   /api/recruitment/settings/llm-providers/{config_id}/test
422  403  403  403  403  403  403   PUT    /api/recruitment/settings/matrix
422  403  403  403  403  403  403   PUT    /api/recruitment/settings/retention
422  403  403  403  403  403  403   POST   /api/recruitment/settings/scales
404  403  403  403  403  403  403   DELETE /api/recruitment/settings/scales/{scale_id}
422  403  403  403  403  403  403   PUT    /api/recruitment/settings/scales/{scale_id}
422  403  403  403  403  403  403   POST   /api/recruitment/settings/transcription-providers
404  403  403  403  403  403  403   DELETE /api/recruitment/settings/transcription-providers/{config_id}
422  403  403  403  403  403  403   PUT    /api/recruitment/settings/transcription-providers/{config_id}
404  403  403  403  403  403  403   POST   /api/recruitment/settings/transcription-providers/{config_id}/test
422  403  403  403  403  403  403   POST   /api/recruitment/stages
404  403  403  403  403  403  403   DELETE /api/recruitment/stages/{stage_id}
422  403  403  403  403  403  403   PUT    /api/recruitment/stages/{stage_id}
422  422  403  422  403  403  422   POST   /api/recruitment/vacancies
404  404  403  404  403  403  404   DELETE /api/recruitment/vacancies/{vacancy_id}
422  422  403  422  403  403  422   PATCH  /api/recruitment/vacancies/{vacancy_id}
422  422  403  422  403  403  422   PUT    /api/recruitment/vacancies/{vacancy_id}
422  422  403  422  403  403  422   POST   /api/recruitment/vacancies/{vacancy_id}/ai-analyses/bulk
404  404  403  404  403  403  404   POST   /api/recruitment/vacancies/{vacancy_id}/archive
422  422  403  422  403  403  422   POST   /api/recruitment/vacancies/{vacancy_id}/attachments
404  404  403  404  403  403  404   DELETE /api/recruitment/vacancies/{vacancy_id}/attachments/{attachment_id}
422  422  403  422  403  403  422   POST   /api/recruitment/vacancies/{vacancy_id}/candidates
422  422  403  422  403  403  422   POST   /api/recruitment/vacancies/{vacancy_id}/candidates/from-parsed
422  422  403  422  403  403  422   POST   /api/recruitment/vacancies/{vacancy_id}/close
422  422  403  422  403  403  422   PATCH  /api/recruitment/vacancies/{vacancy_id}/competences
422  422  403  422  403  403  422   PUT    /api/recruitment/vacancies/{vacancy_id}/funnel-stages
404  404  403  404  403  403  404   POST   /api/recruitment/vacancies/{vacancy_id}/internal-candidates/{employee_id}/add
422  422  403  422  403  403  422   PUT    /api/recruitment/vacancies/{vacancy_id}/profile
404  404  403  404  403  403  404   POST   /api/recruitment/vacancies/{vacancy_id}/profile/generate
422  422  403  422  403  403  422   POST   /api/recruitment/vacancies/{vacancy_id}/profile/sessions/apply
404  404  403  404  403  403  404   POST   /api/recruitment/vacancies/{vacancy_id}/profile/sessions/cancel
422  422  403  422  403  403  422   POST   /api/recruitment/vacancies/{vacancy_id}/reports
404  404  403  404  403  403  404   POST   /api/recruitment/vacancies/{vacancy_id}/restore
404  404  403  404  403  403  404   POST   /api/recruitment/vacancies/{vacancy_id}/resumes/bulk-upload
422  422  403  422  403  403  422   POST   /api/recruitment/vacancies/{vacancy_id}/stages
422  422  403  422  403  403  422   POST   /api/recruitment/vacancies/{vacancy_id}/status
404  404  403  404  403  403  404   POST   /api/recruitment/vacancies/{vacancy_id}/talent-card
422  422  422  422  422  422  422   POST   /api/review/{token}/submit  # a token link: no account, no role
422  403  403  403  403  403  403   PUT    /api/settings/company-profile
422  403  403  403  403  403  403   POST   /api/settings/company-profile/activity-fields
404  403  403  403  403  403  403   DELETE /api/settings/company-profile/activity-fields/{activity_field_id}
404  403  403  403  403  403  403   DELETE /api/settings/company-profile/logo
422  403  403  403  403  403  403   POST   /api/settings/company-profile/logo
422  403  403  403  403  403  403   POST   /api/settings/company-profile/logo/from-url
422  403  403  403  403  403  403   PUT    /api/settings/section-access
422  403  403  403  403  403  403   POST   /api/skill-levels
404  403  403  403  403  403  403   DELETE /api/skill-levels/{skill_level_id}
422  403  403  403  403  403  403   PATCH  /api/skill-levels/{skill_level_id}
422  422  403  403  403  403  403   POST   /api/specializations/{spec_id}/grades
422  422  403  403  403  403  403   PATCH  /api/specializations/{spec_id}/grades/reorder
404  404  403  403  403  403  403   DELETE /api/specializations/{spec_id}/grades/{grade_id}
422  422  403  403  403  403  403   PATCH  /api/specializations/{spec_id}/grades/{grade_id}
422  422  403  403  403  403  403   PUT    /api/specializations/{spec_id}/matrix
422  422  403  403  403  403  403   PUT    /api/specializations/{spec_id}/matrix-bulk
422  403  422  403  403  403  422   POST   /api/talent-market
422  422  422  422  422  422  422   POST   /api/talent-market/search  # a read sent as POST: the scope narrows the answer
404  403  403s 403  403  403  404   DELETE /api/talent-market/{card_id}
422  403  403s 403  403  403  422   PUT    /api/talent-market/{card_id}
404  403  403s 403  403  403  404   POST   /api/talent-market/{card_id}/cancel
422  403  403s 403  403  403  422   POST   /api/talent-market/{card_id}/candidates
422  403  403s 403  403  403  422   POST   /api/talent-market/{card_id}/candidates/bulk
404  403  403s 403  403  403  404   POST   /api/talent-market/{card_id}/candidates/{candidate_id}/appoint
422  403  403s 403  403  403  422   POST   /api/talent-market/{card_id}/candidates/{candidate_id}/development-plan
404  403  403s 403  403  403  404   DELETE /api/talent-market/{card_id}/candidates/{employee_id}
404  403  403s 403  403  403  404   POST   /api/talent-market/{card_id}/complete
404  403  403s 403  403  403  404   POST   /api/talent-market/{card_id}/publish
404  404  404  404  404  404  404   POST   /api/talent-market/{card_id}/react  # the candidate's half: the service checks the candidacy
404  403  403s 403  403  403  404   POST   /api/talent-market/{card_id}/recompute
404  404  404  404  404  404  404   POST   /api/talent-market/{card_id}/request-development-plan  # the candidate's half: the service checks the candidacy
422  403  403s 403  403  403  422   POST   /api/talent-market/{card_id}/required-competences
404  403  403s 403  403  403  404   DELETE /api/talent-market/{card_id}/required-competences/{link_id}
422  403  403s 403  403  403  422   PUT    /api/talent-market/{card_id}/required-competences/{link_id}
422  403  403s 403  403  403  422   POST   /api/talent-market/{card_id}/required-specializations
404  403  403s 403  403  403  404   DELETE /api/talent-market/{card_id}/required-specializations/{link_id}
422  403  403s 403  403  403  422   PUT    /api/talent-market/{card_id}/required-specializations/{link_id}
422  403  403s 403  403  403  422   POST   /api/talent-market/{card_id}/requirements
422  422  403s 422  403  403  422   PATCH  /api/v1/assessment-rounds/{round_id}
422  422  403s 422  403  403  422   POST   /api/v1/assessment-rounds/{round_id}/evaluators
404  404  403  404  403  403  404   DELETE /api/v1/assessment-scales/{scale_id}
422  422  403  422  403  403  422   PATCH  /api/v1/assessment-scales/{scale_id}
404  404  403  404  403  403  404   POST   /api/v1/assessment-scales/{scale_id}/archive
422  422  403s 422  403  403  422   PATCH  /api/v1/assessments/{assessment_id}/competence-scores/{competence_id}
422  422  403s 422  403  403  422   PATCH  /api/v1/assessments/{assessment_id}/indicator-scores/{indicator_id}
404  404  403s 404  403  403  404   POST   /api/v1/assessments/{assessment_id}/submit
422  422  403s 422  403  403  422   POST   /api/v1/candidate-vacancies/{cv_id}/assessment-rounds
422  422  403s 422  403  403  422   POST   /api/v1/candidate-vacancies/{cv_id}/manager-assessment-invites
422  422  403  422  403  403  422   POST   /api/v1/candidate-vacancies/{cv_id}/question-sets
422  422  403s 422  403  403  422   POST   /api/v1/manager-assessment-invites/{invite_id}/extend
404  404  403s 404  403  403  404   POST   /api/v1/manager-assessment-invites/{invite_id}/resend
404  404  403s 404  403  403  404   POST   /api/v1/manager-assessment-invites/{invite_id}/revoke
404  404  403  404  403  403  404   POST   /api/v1/question-sets/{set_id}/cancel
422  422  403  422  403s 403  422   POST   /api/v1/question-sets/{set_id}/export-pdf
422  422  403  422  403  403  422   POST   /api/v1/question-sets/{set_id}/questions
404  404  403  404  403  403  404   DELETE /api/v1/questions/{question_id}
422  422  403  422  403  403  422   PATCH  /api/v1/questions/{question_id}
422  422  403  422  403  403  422   POST   /api/v1/tenants/me/assessment-scales
422  422  403  422  403  403  422   PATCH  /api/v1/vacancies/{vacancy_id}/assessment-scale
422  422  403  403  403  403  422   POST   /api/work/containers
404  404  403  403  403  403  404   DELETE /api/work/containers/{container_id}
404  404  404  404  404  404  404   PATCH  /api/work/containers/{container_id}  # the process's own access (work.access): an unknown id is 404 to every role
404  404  404  404  404  404  404   POST   /api/work/containers/{container_id}/accept  # the process's own access (work.access): an unknown id is 404 to every role
404  404  404  404  404  404  404   PUT    /api/work/containers/{container_id}/access  # the process's own access (work.access): an unknown id is 404 to every role
422  422  403  403  403  403  422   POST   /api/work/containers/{container_id}/gaps/hire-need
404  404  404  404  404  404  404   POST   /api/work/containers/{container_id}/steps  # the process's own access (work.access): an unknown id is 404 to every role
404  404  404  404  404  404  404   PUT    /api/work/containers/{container_id}/steps/order  # the process's own access (work.access): an unknown id is 404 to every role
422  422  422  422  422  422  422   POST   /api/work/decomposition/sessions  # the process arrives in the body: the handler asks for its edit right
404  404  404  404  404  404  404   DELETE /api/work/decomposition/sessions/{session_id}  # the process's own access (work.access): an unknown id is 404 to every role
404  404  404  404  404  404  404   POST   /api/work/decomposition/sessions/{session_id}/apply  # the process's own access (work.access): an unknown id is 404 to every role
404  404  404  404  404  404  404   DELETE /api/work/steps/{step_id}  # the process's own access (work.access): an unknown id is 404 to every role
404  404  404  404  404  404  404   PATCH  /api/work/steps/{step_id}  # the process's own access (work.access): an unknown id is 404 to every role
404  404  404  404  404  404  404   PUT    /api/work/steps/{step_id}/primitives  # the process's own access (work.access): an unknown id is 404 to every role
404  404  404  404  404  404  404   DELETE /api/work/steps/{step_id}/primitives/{code}  # the process's own access (work.access): an unknown id is 404 to every role
404  404  404  404  404  404  404   POST   /api/work/steps/{step_id}/primitives/{code}/confirm  # the process's own access (work.access): an unknown id is 404 to every role
404  404  404  404  404  404  404   POST   /api/work/steps/{step_id}/reclassify  # the process's own access (work.access): an unknown id is 404 to every role
404  404  404  404  404  404  404   POST   /api/work/steps/{step_id}/skill  # the process's own access (work.access): an unknown id is 404 to every role
"""


def _parse(rows: str) -> tuple[dict[str, tuple[str, ...]], set[str]]:
    matrix: dict[str, tuple[str, ...]] = {}
    explained: set[str] = set()
    for line in rows.splitlines():
        row, _, why = line.partition("#")
        if not row.strip():
            continue
        *cells, method, path = row.split()
        key = f"{method} {path}"
        assert len(cells) == len(PROBED), (
            f"{len(cells)} cells for the {len(PROBED)} roles of PROBED - if "
            f"ROLE_CODES changed, add a column to every row: {row.strip()}"
        )
        assert key not in matrix, f"duplicate row: {key}"
        matrix[key] = tuple(cells)
        if why.strip():
            explained.add(key)
    return matrix, explained


MATRIX, EXPLAINED = _parse(MATRIX_ROWS)


def _expected(key: str) -> tuple[str, ...] | None:
    """The row's cells, the ``*`` of the platform role resolved for the
    edition under test."""
    cells = MATRIX.get(key)
    if cells is None or not cells[-1].endswith("*"):
        return cells
    is_admin = sections.PLATFORM_ROLE in rbac_hooks.admin_equivalent_codes()
    return (*cells[:-1], cells[-1].removesuffix("*") if is_admin else "403")


def _cell(response) -> str:
    if response.status_code != 403:
        return str(response.status_code)
    try:
        body = response.json()
    except ValueError:
        return "403?"
    if not isinstance(body, dict):
        return "403?"
    detail = body.get("detail")
    code = body.get("code") or body.get("error_code")
    if not code and isinstance(detail, dict):
        code = detail.get("error_code")
    if not code:
        return "403?"
    return "403" if code == GATE else "403s"


def is_enterprise(route: APIRoute) -> bool:
    return route.endpoint.__module__.split(".")[0] == "ee"


def write_routes(*, enterprise: bool = False) -> set[str]:
    """``METHOD /path`` of every write route in a self-guarded section:
    core's own, or the ones enterprise adds. The monorepo always registers
    enterprise, so the two are told apart by the handler's module."""
    found: set[str] = set()
    for route in app.routes:
        if not isinstance(route, APIRoute):
            continue
        section = sections.section_for_path(route.path)
        if section is None or not section.self_guarded:
            continue
        if is_enterprise(route) is not enterprise:
            continue
        found.update(f"{m} {route.path}" for m in route.methods - {"GET", "HEAD"})
    return found


def test_every_write_route_of_a_self_guarded_section_has_a_row():
    routes = write_routes()
    new, gone = sorted(routes - MATRIX.keys()), sorted(MATRIX.keys() - routes)
    assert not new, (
        "add a row to MATRIX_ROWS for each new write route "
        "(test_every_role_gets_the_answer_its_row_says prints it): "
        f"{new}"
    )
    assert not gone, f"delete the MATRIX_ROWS rows of routes that are gone: {gone}"


def test_a_row_that_answers_every_role_alike_says_why():
    for key, statuses in MATRIX.items():
        defaults = sections.section_for_path(key.split(" ", 1)[1]).defaults
        reached = {
            status
            for role, status in zip(PROBED, statuses, strict=True)
            # The platform role has no default level of its own to compare.
            if role != sections.PLATFORM_ROLE and defaults[role] != "none"
        }
        if len(reached) == 1:
            assert key in EXPLAINED, (
                f"{key} answers every role that reaches the section alike, so "
                "the probe cannot see who may write: say after # in its row "
                "where the rule lives, or guard the route with a dependency"
            )
        else:
            assert key not in EXPLAINED, (
                f"{key} now answers the roles differently: drop the note "
                "after # from its row"
            )


async def test_every_role_gets_the_answer_its_row_says(
    client, db, tenant, monkeypatch, caplog
):
    # The ``_test`` seed routes answer as they do in production, whatever
    # the operator's .env says.
    monkeypatch.setattr(settings, "e2e_mode", False)
    # One INFO line a request would bury the rows below.
    caplog.set_level(logging.WARNING, logger="httpx")
    callers = [_headers(await _user(db, tenant, role)) for role in PROBED]
    differ = []
    for key in sorted(write_routes(), key=lambda k: k.split(" ", 1)[::-1]):
        method, path = key.split(" ", 1)
        url = _PARAM.sub(PROBE_ID, path)
        got = []
        for caller in callers:
            got.append(_cell(await client.request(method, url, headers=caller)))
        if tuple(got) != _expected(key):
            cells = " ".join(f"{cell:<4}" for cell in got)
            differ.append(f"{cells}  {method:<6} {path}")
    assert not differ, (
        "these routes answer the roles differently from MATRIX_ROWS (or have "
        f"no row); what they answer now, for {', '.join(PROBED)} (put a * after "
        "the platform_admin cell of a route behind require_admin(), or the row "
        "fails in the community edition):\n" + "\n".join(differ)
    )


def test_core_itself_does_not_count_the_platform_role_as_an_admin():
    # The ``*`` cells and ``require_admin()`` read the same seam, so the matrix
    # stays green whatever core answers. The file is run afresh: the imported
    # module may already be rebound by enterprise.
    core = runpy.run_path(rbac_hooks.__file__)
    assert sections.PLATFORM_ROLE not in core["admin_equivalent_codes"]()


async def test_the_platform_role_stops_at_admin_only_routes_without_a_row(
    client, db, tenant
):
    # ``require_role("admin")`` outside the self-guarded sections: the API
    # keys and the email log.
    caller = _headers(await _user(db, tenant, sections.PLATFORM_ROLE))
    for method, path in (
        ("GET", "/api/settings/email-logs"),
        ("GET", "/api/settings/api-keys"),
        ("POST", "/api/settings/api-keys"),
        ("POST", f"/api/settings/api-keys/{PROBE_ID}/revoke"),
        ("GET", "/api/api-keys"),
        ("POST", "/api/api-keys"),
        ("DELETE", f"/api/api-keys/{PROBE_ID}"),
    ):
        response = await client.request(method, path, headers=caller)
        assert _cell(response) == "403", f"{method} {path}: {response.status_code}"

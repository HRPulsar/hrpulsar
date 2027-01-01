"""Tests for async AI generation and export endpoints.

After the POOL_HOLD_REDUCTION refactor (2026-04-30):
- POST /api/ai/generate-* default to async (202 + task_id) and pass
  tenant_id + user_id as the first two args to the Celery task.
- ?sync=true preserves the old synchronous flow for legacy clients.
- Tasks live in app.modules.ai.tasks (moved from app.core.tasks).

CR15 (2026-05-02): all enqueue sites now go through `enqueue_task`, which
calls `task.apply_async(args=[...], headers={tenant_id, user_id, module,
action})` instead of `task.delay(...)`. Tests assert against `apply_async`
kwargs accordingly.
"""

from unittest.mock import MagicMock, patch

from app.modules.assessment.models import Assessment
from httpx import AsyncClient


class TestAsyncAIEndpoints:
    @patch("app.modules.ai.tasks.generate_competences_task")
    async def test_generate_competences_default_async(
        self, mock_task, auth_client: AsyncClient
    ):
        mock_result = MagicMock()
        mock_result.id = "test-task-id-123"
        mock_task.apply_async.return_value = mock_result

        resp = await auth_client.post(
            "/api/ai/generate-competences",
            json={
                "specialization": "Backend Developer",
                "company_description": "Tech startup",
            },
        )
        assert resp.status_code == 202
        data = resp.json()
        assert data["task_id"] == "test-task-id-123"
        # First two positional args are tenant_id_str and user_id_str.
        kwargs = mock_task.apply_async.call_args.kwargs
        assert kwargs["args"][2] == "Backend Developer"
        assert kwargs["args"][3] == "Tech startup"
        assert kwargs["headers"]["module"] == "ai"
        assert kwargs["headers"]["action"] == "generate_competences"

    @patch("app.modules.ai.tasks.generate_indicators_task")
    async def test_generate_indicators_default_async(
        self, mock_task, auth_client: AsyncClient
    ):
        mock_result = MagicMock()
        mock_result.id = "test-task-id-456"
        mock_task.apply_async.return_value = mock_result

        resp = await auth_client.post(
            "/api/ai/generate-indicators",
            json={"competence_title": "Problem Solving"},
        )
        assert resp.status_code == 202
        data = resp.json()
        assert data["task_id"] == "test-task-id-456"

    @patch("app.modules.ai.tasks.generate_positions_task")
    async def test_generate_positions_default_async(
        self, mock_task, auth_client: AsyncClient
    ):
        mock_result = MagicMock()
        mock_result.id = "task-pos-1"
        mock_task.apply_async.return_value = mock_result

        resp = await auth_client.post("/api/ai/generate-positions")
        assert resp.status_code == 202
        assert resp.json()["task_id"] == "task-pos-1"

    @patch("app.modules.ai.tasks.suggest_pdp_task")
    async def test_suggest_pdp_default_async(
        self,
        mock_task,
        auth_client: AsyncClient,
        db,
        tenant,
        user,
        employee,
        assessment_statuses,
        assessment_types,
    ):
        # HRP-1226: an id that names nothing is refused before the queue.
        assessment = Assessment(
            tenant_id=tenant.id,
            employee_id=employee.id,
            type_id=assessment_types["360"].id,
            status_id=assessment_statuses["done"].id,
            initiator_id=user.id,
        )
        db.add(assessment)
        await db.commit()
        mock_result = MagicMock()
        mock_result.id = "task-pdp-1"
        mock_task.apply_async.return_value = mock_result

        resp = await auth_client.post(
            "/api/ai/suggest-pdp",
            json={"assessment_id": str(assessment.id)},
        )
        assert resp.status_code == 202
        assert resp.json()["task_id"] == "task-pdp-1"


class TestAsyncExportEndpoint:
    @patch("app.modules.analytics.tasks.export_assessments_task")
    async def test_export_assessments_async(self, mock_task, auth_client: AsyncClient):
        mock_result = MagicMock()
        mock_result.id = "export-task-id-789"
        mock_task.apply_async.return_value = mock_result

        resp = await auth_client.post("/api/analytics/export/assessments/async")
        assert resp.status_code == 200
        data = resp.json()
        assert data["task_id"] == "export-task-id-789"


class TestTaskStatusEndpoint:
    @patch("app.core.task_router.AsyncResult")
    async def test_task_pending(self, mock_async_result, auth_client: AsyncClient):
        mock_result = MagicMock()
        mock_result.status = "PENDING"
        mock_result.successful.return_value = False
        mock_result.failed.return_value = False
        mock_async_result.return_value = mock_result

        resp = await auth_client.get("/api/tasks/some-task-id")
        assert resp.status_code == 200
        data = resp.json()
        assert data["task_id"] == "some-task-id"
        assert data["status"] == "PENDING"

    @patch("app.core.task_router.AsyncResult")
    async def test_task_success(self, mock_async_result, auth_client: AsyncClient):
        mock_result = MagicMock()
        mock_result.status = "SUCCESS"
        mock_result.successful.return_value = True
        mock_result.failed.return_value = False
        mock_result.result = [{"title": "Leadership", "level": "Senior"}]
        mock_async_result.return_value = mock_result

        resp = await auth_client.get("/api/tasks/completed-task-id")
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "SUCCESS"
        assert data["result"] == [{"title": "Leadership", "level": "Senior"}]

    @patch("app.core.task_router.AsyncResult")
    async def test_task_failure(self, mock_async_result, auth_client: AsyncClient):
        mock_result = MagicMock()
        mock_result.status = "FAILURE"
        mock_result.successful.return_value = False
        mock_result.failed.return_value = True
        mock_result.result = Exception("LLM API error")
        mock_async_result.return_value = mock_result

        resp = await auth_client.get("/api/tasks/failed-task-id")
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "FAILURE"
        assert "LLM API error" in data["error"]

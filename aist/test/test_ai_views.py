from __future__ import annotations

import csv
import json
from io import BytesIO, StringIO
from pathlib import Path
from unittest.mock import patch

from django.contrib.staticfiles import finders
from django.templatetags.static import static
from django.urls import reverse
from django.utils import timezone
from dojo.models import Engagement, Finding, Test, Test_Type
from openpyxl import load_workbook

from aist.models import AISTAIResponse, AISTPipeline, AISTStatus, PipelineLaunchRequestState
from aist.test.test_api import AISTApiBase


class AISTAIViewsTests(AISTApiBase):
    def _json(self, resp):
        return json.loads(resp.content.decode("utf-8") or "{}")

    def setUp(self):
        super().setUp()
        self.login_as_superuser()
        self.engagement = Engagement.objects.create(
            name="Engage",
            target_start=timezone.now(),
            target_end=timezone.now(),
            product=self.product,
        )
        self.semgrep = Test_Type.objects.create(name="Semgrep")
        self.trivy = Test_Type.objects.create(name="Trivy")
        self.test_semgrep = Test.objects.create(
            engagement=self.engagement,
            target_start=timezone.now(),
            target_end=timezone.now(),
            test_type=self.semgrep,
        )
        self.test_trivy = Test.objects.create(
            engagement=self.engagement,
            target_start=timezone.now(),
            target_end=timezone.now(),
            test_type=self.trivy,
        )

    def test_product_analyzers_json_distinct(self):
        Finding.objects.create(
            test=self.test_semgrep,
            title="A",
            severity="High",
            date=timezone.now(),
            reporter=self.user,
        )
        Finding.objects.create(
            test=self.test_semgrep,
            title="B",
            severity="Low",
            date=timezone.now(),
            reporter=self.user,
        )
        Finding.objects.create(
            test=self.test_trivy,
            title="C",
            severity="Low",
            date=timezone.now(),
            reporter=self.user,
        )

        url = reverse("aist:product_analyzers_json", kwargs={"product_id": self.product.id})
        resp = self.client.get(url)

        self.assertEqual(resp.status_code, 200)
        data = self._json(resp)
        keys = {a["key"] for a in data["analyzers"]}
        self.assertIn("semgrep", keys)
        self.assertIn("trivy", keys)

    def test_search_findings_json_filters(self):
        f1 = Finding.objects.create(
            test=self.test_semgrep,
            title="SQL Injection",
            severity="High",
            cwe=89,
            date=timezone.now(),
            reporter=self.user,
        )
        Finding.objects.create(
            test=self.test_trivy,
            title="Info",
            severity="Low",
            cwe=1,
            date=timezone.now(),
            reporter=self.user,
        )

        url = reverse("aist:search_findings_json")
        resp = self.client.get(
            url,
            data={
                "product": self.product.id,
                "analyzers": "semgrep",
                "cwe": "89",
                "query": "SQL",
            },
        )

        self.assertEqual(resp.status_code, 200)
        results = self._json(resp)["results"]
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["id"], f1.id)

    @patch("aist.tasks.ai.push_request_to_ai")
    def test_send_request_to_ai_happy_path(self, mock_push):
        pipeline = AISTPipeline.objects.create(
            id="pipe-1",
            project=self.project,
            project_version=self.pv,
            status=AISTStatus.WAITING_CONFIRMATION_TO_PUSH_TO_AI,
        )
        f1 = Finding.objects.create(
            test=self.test_semgrep,
            title="SQL",
            severity="High",
            date=timezone.now(),
            reporter=self.user,
        )

        url = reverse("aist:send_request_to_ai", kwargs={"pipeline_id": pipeline.id})
        with self.captureOnCommitCallbacks(execute=True):
            resp = self.client.post(
                url,
                data=json.dumps({"finding_ids": [f1.id], "filters": {"limit": 1}}),
                content_type="application/json",
            )

        self.assertEqual(resp.status_code, 200)
        pipeline.refresh_from_db()
        self.assertEqual(pipeline.status, AISTStatus.PUSH_TO_AI)
        mock_push.delay.assert_called_once_with(pipeline.id, [f1.id], {"limit": 1})

    def test_send_request_to_ai_rejects_invalid_ids(self):
        pipeline = AISTPipeline.objects.create(
            id="pipe-2",
            project=self.project,
            project_version=self.pv,
            status=AISTStatus.WAITING_CONFIRMATION_TO_PUSH_TO_AI,
        )
        url = reverse("aist:send_request_to_ai", kwargs={"pipeline_id": pipeline.id})
        resp = self.client.post(
            url,
            data=json.dumps({"finding_ids": ["bad"]}),
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 400)

    def test_ai_filter_reference(self):
        url = reverse("aist:ai_filter_reference")
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        data = self._json(resp)
        self.assertTrue(data["ok"])
        self.assertIn("EQUALS", data["comparisons"])
        self.assertTrue(data["keywords"])
        self.assertTrue(data["fields"])

    def test_ai_filter_validate_ok(self):
        url = reverse("aist:ai_filter_validate")
        resp = self.client.post(
            url,
            data=json.dumps({"raw": '{"limit": 10, "severity": [{"comparison": "EXISTS", "value": true}]}'}),
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200)
        data = self._json(resp)
        self.assertTrue(data["ok"])
        self.assertIn("normalized", data)

    def test_ai_filter_validate_rejects_bad_json(self):
        url = reverse("aist:ai_filter_validate")
        resp = self.client.post(
            url,
            data=json.dumps({"raw": '{"limit": 10, "severity": ['}),
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 400)

    def test_ai_filter_validate_accepts_filter_object(self):
        url = reverse("aist:ai_filter_validate")
        resp = self.client.post(
            url,
            data=json.dumps(
                {
                    "filter": {
                        "limit": 10,
                        "severity": [{"comparison": "EXISTS", "value": True}],
                    },
                },
            ),
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200)
        data = self._json(resp)
        self.assertTrue(data["ok"])

    def test_launching_dashboard_context_includes_action_modal_data(self):
        url = reverse("aist:launching_dashboard")
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        self.assertIn("aist_status_choices", resp.context)
        self.assertTrue(resp.context["aist_status_choices"])
        self.assertIn("aist_action_types", resp.context)
        self.assertTrue(resp.context["aist_action_types"])
        self.assertIn("api_launch_config_action_create_template", resp.context)
        template = resp.context["api_launch_config_action_create_template"]
        self.assertIn("{project_id}", template)
        self.assertIn("{config_id}", template)
        self.assertIn("{project_id}", resp.context["api_project_dast_bindings_template"])
        self.assertIn("{project_id}", resp.context["api_project_meta_template"])

        body = resp.content.decode("utf-8")
        self.assertIn('id="dast-preset-binding"', body)
        self.assertIn('id="dast-preset-trigger"', body)
        self.assertIn('id="dast-preset-params-help"', body)
        self.assertIn('id="form-dast-binding"', body)

    def test_launching_dashboard_queue_renders_all_launch_request_states(self):
        """
        H17 regression: the queue tab must render a distinct badge for every
        PipelineLaunchRequestState member, not the old compat `dispatched` boolean that
        collapsed FAILED/EXPIRED/CANCELLED/etc. into the same "Pending" bucket as PENDING.
        """
        url = reverse("aist:launching_dashboard")
        resp = self.client.get(url)
        self.assertEqual(resp.status_code, 200)
        body = resp.content.decode("utf-8")

        # The queue tab's badges come from the script the page loads.
        self.assertIn(static("aist/js/launching/queue.js"), body)
        queue_script = Path(finders.find("aist/js/launching/queue.js")).read_text(encoding="utf-8")
        for state in PipelineLaunchRequestState:
            with self.subTest(state=state.value):
                self.assertIn(f"{state.value}: ", queue_script)

        self.assertIn("Only pending", body)
        self.assertNotIn("dispatched=false", body)
        self.assertIn("Origin", body)
        self.assertIn("Type", body)

    def test_export_ai_results_requires_ai_response(self):
        pipeline = AISTPipeline.objects.create(
            id="pipe-export-1",
            project=self.project,
            project_version=self.pv,
            status=AISTStatus.FINISHED,
        )
        url = reverse("aist:export_ai_results", kwargs={"pipeline_id": pipeline.id})
        resp = self.client.post(url, data={"format": "csv"})
        self.assertEqual(resp.status_code, 400)

    def test_export_ai_results_csv_filters_false_positives(self):
        pipeline = AISTPipeline.objects.create(
            id="pipe-export-2",
            project=self.project,
            project_version=self.pv,
            status=AISTStatus.FINISHED,
        )
        payload = {
            "results": [
                {
                    "title": "Real Finding",
                    "originalFinding": {"file": "a.py", "line": 10, "cwe": 79, "snippet": "x = 1"},
                    "reasoning": "ok",
                    "falsePositive": False,
                    "impactScore": 2,
                },
                {
                    "title": "False Positive",
                    "originalFinding": {"file": "b.py", "line": 20, "cwe": 80, "snippet": "y = 2"},
                    "reasoning": "no",
                    "falsePositive": True,
                    "impactScore": 5,
                },
            ],
        }
        AISTAIResponse.objects.create(pipeline=pipeline, payload=payload)

        url = reverse("aist:export_ai_results", kwargs={"pipeline_id": pipeline.id})
        resp = self.client.post(
            url,
            data={"format": "csv", "columns": ["title", "file"]},
        )

        self.assertEqual(resp.status_code, 200)
        content = resp.content.decode("utf-8").strip().splitlines()
        self.assertEqual(content[0], "Title,File")
        self.assertEqual(content[1], "Real Finding,a.py")
        self.assertEqual(len(content), 2)

        workbook_response = self.client.post(url, data={"format": "xlsx", "columns": ["title", "file"]})
        self.assertEqual(workbook_response.status_code, 200)
        workbook = load_workbook(BytesIO(workbook_response.content), read_only=True)
        self.assertEqual(list(workbook.active.values), [("Title", "File"), ("Real Finding", "a.py")])

    def test_export_preserves_formula_like_titles_as_text(self):
        pipeline = AISTPipeline.objects.create(
            id="export-text-cells", project=self.project, project_version=self.pv, status=AISTStatus.FINISHED,
        )
        AISTAIResponse.objects.create(pipeline=pipeline, payload={
            "results": [{"title": "=1+1", "falsePositive": False, "originalFinding": {"file": "fixture.py"}}],
        })
        url = reverse("aist:export_ai_results", args=[pipeline.id])
        response = self.client.post(url, data={"format": "csv", "columns": ["title"]})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(csv.reader(StringIO(response.content.decode()))), [["Title"], ["'=1+1"]])
        response = self.client.post(url, data={"format": "xlsx", "columns": ["title"]})
        self.assertEqual(response.status_code, 200)
        workbook = load_workbook(BytesIO(response.content), read_only=True)
        self.assertEqual(workbook.active["A2"].value, "=1+1")
        self.assertEqual(workbook.active["A2"].data_type, "s")

    def test_export_projects_all_finding_columns_to_csv_and_xlsx(self):
        pipeline = AISTPipeline.objects.create(
            id="export-columns", project=self.project, project_version=self.pv, status=AISTStatus.FINISHED,
        )
        AISTAIResponse.objects.create(pipeline=pipeline, payload={"results": [
            {"title": "Minimal", "impactScore": 1},
            {"title": "Complete", "reasoning": "Review evidence", "falsePositive": True, "impactScore": 5,
             "originalFinding": {"cwe": 79, "file": "fixture.py", "line": 12, "snippet": "example()"}},
        ]})
        columns = ["title", "project_version", "cwe", "file", "line", "description", "code_snippet", "false_positive"]
        expected = [
            ["Title", "Project version", "CWE", "File", "Line", "Description", "Code snippet", "False positive"],
            ["Complete", self.pv.source_ref(), "79", "fixture.py", "12", "Review evidence", "example()", "True"],
            ["Minimal", self.pv.source_ref(), "", "", "", "", "", "False"],
        ]
        for fmt in ("csv", "xlsx"):
            with self.subTest(format=fmt):
                response = self.client.post(reverse("aist:export_ai_results", args=[pipeline.id]), data={
                    "format": fmt, "columns": columns, "ignore_false_positives": "0",
                })
                self.assertEqual(response.status_code, 200)
                if fmt == "csv":
                    rows = list(csv.reader(StringIO(response.content.decode())))
                else:
                    workbook = load_workbook(BytesIO(response.content), read_only=True)
                    rows = [["" if cell is None else str(cell) for cell in row] for row in workbook.active.values]
                self.assertEqual(rows, expected)

    def test_export_ai_results_csv_includes_false_positive_column(self):
        pipeline = AISTPipeline.objects.create(
            id="pipe-export-3",
            project=self.project,
            project_version=self.pv,
            status=AISTStatus.FINISHED,
        )
        payload = {
            "results": [
                {
                    "title": "Low Impact",
                    "originalFinding": {"file": "a.py", "line": 10},
                    "reasoning": "ok",
                    "falsePositive": False,
                    "impactScore": 1,
                },
                {
                    "title": "High Impact FP",
                    "originalFinding": {"file": "b.py", "line": 20},
                    "reasoning": "no",
                    "falsePositive": True,
                    "impactScore": 9,
                },
            ],
        }
        AISTAIResponse.objects.create(pipeline=pipeline, payload=payload)

        url = reverse("aist:export_ai_results", kwargs={"pipeline_id": pipeline.id})
        resp = self.client.post(
            url,
            data={
                "format": "csv",
                "columns": ["title"],
                "ignore_false_positives": "0",
            },
        )

        self.assertEqual(resp.status_code, 200)
        content = resp.content.decode("utf-8").strip().splitlines()
        self.assertEqual(content[0], "Title,False positive")
        self.assertEqual(content[1], "High Impact FP,True")
        self.assertEqual(content[2], "Low Impact,False")

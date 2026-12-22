from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import Mock, patch
from urllib.parse import urlencode

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from dojo.models import Engagement, Finding, Product, Product_Type, SLA_Configuration, System_Settings, Test, Test_Type

from aist.actions import EmailAction, SlackAction, WriteLogAction
from aist.models import (
    AISTAIResponse,
    AISTLaunchConfigAction,
    AISTPipeline,
    AISTProject,
    AISTProjectLaunchConfig,
    AISTProjectVersion,
    AISTStatus,
    Organization,
    OrgIntegration,
    VersionType,
)


@override_settings(DB_KEY="test-secret")
class ActionsTests(TestCase):
    def setUp(self):
        self.sla = SLA_Configuration.objects.create(name="SLA default")
        self.prod_type = Product_Type.objects.create(name="PT")
        self.product = Product.objects.create(
            name="Test Product",
            description="desc",
            prod_type=self.prod_type,
            sla_configuration_id=self.sla.id,
        )
        self.reporter = get_user_model().objects.create_user(username="actions-reporter", email="actions@example.com")
        self.project = AISTProject.objects.create(
            product=self.product,
            supported_languages=["python"],
            compilable=False,
            profile={},
        )
        self.pv = AISTProjectVersion.objects.create(
            project=self.project,
            version_type=VersionType.GIT_HASH,
            version="main",
        )
        self.launch_config = AISTProjectLaunchConfig.objects.create(
            project=self.project,
            name="Preset",
            description="",
            params={"project_version": {"id": self.pv.id}},
            is_default=False,
        )
        self.pipeline = AISTPipeline.objects.create(
            id="pipe-1",
            project=self.project,
            project_version=self.pv,
            status=AISTStatus.WAITING_RESULT_FROM_AI,
        )
        # Org-level Slack integration used by the resolver in SlackAction.
        self.org = Organization.objects.create(
            name="Actions Test Org",
            product_type=self.prod_type,
        )
        self.slack_integration = OrgIntegration.objects.create(
            organization=self.org,
            integration_type="SLACK",
            name="Slack",
            secret="xoxb-test",  # noqa: S106
        )
        self.email_integration = OrgIntegration.objects.create(
            organization=self.org,
            integration_type="EMAIL",
            name="Email",
            config={"emails": ["integration@example.com"]},
        )

    def _create_ai_response(self):
        payload = {
            "results": {
                "true_positives": [
                    {
                        "title": "Test",
                        "impactScore": 10,
                        "falsePositive": False,
                        "originalFinding": {
                            "cwe": 22,
                            "file": "file.py",
                            "line": 1,
                            "snippet": "print('x')",
                        },
                    },
                ],
            },
        }
        return AISTAIResponse.objects.create(pipeline=self.pipeline, payload=payload)

    def _make_action(self, action_type: str, config: dict, secret: dict | None = None):
        # ``secret`` param is ignored: tokens are resolved from OrgIntegration.
        return AISTLaunchConfigAction.objects.create(
            launch_config=self.launch_config,
            trigger_status=AISTStatus.FINISHED,
            action_type=action_type,
            config=config,
        )

    def _attach_pipeline_findings(self):
        engagement = Engagement.objects.create(
            name="Engage",
            target_start=timezone.now(),
            target_end=timezone.now(),
            product=self.product,
        )
        test_type = Test_Type.objects.create(name="Semgrep")
        dd_test = Test.objects.create(
            engagement=engagement,
            target_start=timezone.now(),
            target_end=timezone.now(),
            test_type=test_type,
        )
        Finding.objects.create(
            test=dd_test,
            title="Critical finding",
            severity="Critical",
            false_p=False,
            date=timezone.now(),
            reporter=self.reporter,
        )
        Finding.objects.create(
            test=dd_test,
            title="High finding",
            severity="High",
            false_p=False,
            date=timezone.now(),
            reporter=self.reporter,
        )
        Finding.objects.create(
            test=dd_test,
            title="Low finding",
            severity="Low",
            active=False,
            false_p=True,
            date=timezone.now(),
            reporter=self.reporter,
        )
        self.pipeline.tests.add(dd_test)
        self.pipeline.started = timezone.now() - timedelta(minutes=5, seconds=7)
        self.pipeline.updated = timezone.now()
        self.pipeline.save(update_fields=["started", "updated"])

    @patch("aist.actions.AISTSlackNotificationManager.send_message_with_file")
    def test_slack_action_sends_file_when_requested(self, mock_send_file):
        self._create_ai_response()
        action = self._make_action(
            AISTLaunchConfigAction.ActionType.PUSH_TO_SLACK,
            {"channels": ["#alerts"], "include_ai_csv": True},
            {"slack_token": "xoxb-test"},
        )
        SlackAction(action).run(pipeline=self.pipeline, new_status=AISTStatus.FINISHED)
        self.assertTrue(mock_send_file.called)
        args = mock_send_file.call_args.kwargs
        self.assertTrue(args.get("file_content"))
        self.assertNotIn("AI report (CSV)", args.get("message", ""))

    def test_slack_action_fails_without_ai_response_when_csv_requested(self):
        action = self._make_action(
            AISTLaunchConfigAction.ActionType.PUSH_TO_SLACK,
            {"channels": ["#alerts"], "include_ai_csv": True},
            {"slack_token": "xoxb-test"},
        )
        with self.assertRaises(RuntimeError):
            SlackAction(action).run(pipeline=self.pipeline, new_status=AISTStatus.FINISHED)

    @patch("aist.actions.AISTSlackNotificationManager.post_message_with_token")
    def test_slack_action_sends_message_without_csv(self, mock_post):
        action = self._make_action(
            AISTLaunchConfigAction.ActionType.PUSH_TO_SLACK,
            {"channels": ["#alerts"], "include_ai_csv": False},
            {"slack_token": "xoxb-test"},
        )
        SlackAction(action).run(pipeline=self.pipeline, new_status=AISTStatus.FINISHED)
        self.assertTrue(mock_post.called)

    @patch("aist.actions.AISTSlackNotificationManager.send_message_with_file")
    @patch("aist.actions.AISTSlackNotificationManager.post_message_with_token")
    def test_an_organization_without_slack_never_posts_through_the_platform_token(self, mock_post, mock_file):
        platform_slack_credential = "xoxb-platform"
        settings_row = System_Settings.objects.first() or System_Settings.objects.create()
        settings_row.slack_token = platform_slack_credential
        settings_row.save()
        self.assertTrue(System_Settings.objects.filter(slack_token=platform_slack_credential).exists())
        self.slack_integration.delete()
        action = self._make_action(
            AISTLaunchConfigAction.ActionType.PUSH_TO_SLACK,
            {"channels": ["#alerts"], "include_ai_csv": False},
        )

        SlackAction(action).run(pipeline=self.pipeline, new_status=AISTStatus.FINISHED)

        mock_post.assert_not_called()
        mock_file.assert_not_called()

    @patch("aist.actions.AISTSlackNotificationManager.post_message_with_token")
    def test_a_branch_name_cannot_become_a_slack_mention(self, mock_post):
        """Refnames allow < > !, so a contributor could otherwise page the whole workspace."""
        AISTProjectVersion.objects.create(
            project=self.project,
            version_type=VersionType.GIT_BRANCH,
            version="<!channel>",
        )
        self.pipeline.project_version = AISTProjectVersion.objects.create(
            project=self.project,
            version_type=VersionType.GIT_HASH,
            version="deadbeef",
            resolved_from_branch=AISTProjectVersion.objects.get(version="<!channel>"),
        )
        self.pipeline.save(update_fields=["project_version", "updated"])
        action = self._make_action(
            AISTLaunchConfigAction.ActionType.PUSH_TO_SLACK,
            {"channels": ["#alerts"], "include_ai_csv": False},
            {"slack_token": "xoxb-test"},
        )

        SlackAction(action).run(pipeline=self.pipeline, new_status=AISTStatus.FINISHED)

        message = mock_post.call_args.kwargs["message"]
        self.assertNotIn("<!channel>", message)
        self.assertIn("&lt;!channel&gt;", message)

    @patch("aist.actions.AISTSlackNotificationManager.post_message_with_token")
    def test_an_operator_written_description_keeps_its_markup(self, mock_post):
        """Config text is authored by an operator, so deliberate Slack markup must survive."""
        action = self._make_action(
            AISTLaunchConfigAction.ActionType.PUSH_TO_SLACK,
            {
                "channels": ["#alerts"],
                "include_ai_csv": False,
                "description": "<https://runbook.example.test|Runbook>",
            },
            {"slack_token": "xoxb-test"},
        )

        SlackAction(action).run(pipeline=self.pipeline, new_status=AISTStatus.FINISHED)

        self.assertIn("<https://runbook.example.test|Runbook>", mock_post.call_args.kwargs["message"])

    @override_settings(SITE_URL="https://aist.internal", PUBLIC_BASE_URL="https://aist.internal")
    @patch("aist.actions.AISTSlackNotificationManager.post_message_with_token")
    def test_slack_action_default_message_includes_project_commit_and_findings_url(self, mock_post):
        branch = AISTProjectVersion.objects.create(
            project=self.project,
            version_type=VersionType.GIT_BRANCH,
            version="main",
        )
        hash_version = AISTProjectVersion.objects.create(
            project=self.project,
            version_type=VersionType.GIT_HASH,
            version="abc123def",
            resolved_from_branch=branch,
        )
        self.pipeline.project_version = hash_version
        self.pipeline.save(update_fields=["project_version", "updated"])
        action = self._make_action(
            AISTLaunchConfigAction.ActionType.PUSH_TO_SLACK,
            {"channels": ["#alerts"], "include_ai_csv": False},
            {"slack_token": "xoxb-test"},
        )

        SlackAction(action).run(pipeline=self.pipeline, new_status=AISTStatus.FINISHED)

        message = mock_post.call_args.kwargs["message"]
        self.assertIn("Project: Test Product", message)
        self.assertIn("Branch: main", message)
        self.assertIn("Commit: abc123def", message)
        # Slack decodes &amp; back to & when it renders, so the link arrives intact.
        expected = f"https://aist.internal{reverse('findings')}?{urlencode({'product': self.product.id, 'pipeline': self.pipeline.id})}"
        self.assertIn(expected.replace("&", "&amp;"), message)

    @patch("aist.actions.AISTSlackNotificationManager.post_message_with_token")
    def test_slack_action_common_summary_contains_pipeline_stats(self, mock_post):
        self._attach_pipeline_findings()
        action = self._make_action(
            AISTLaunchConfigAction.ActionType.PUSH_TO_SLACK,
            {"channels": ["#alerts"], "include_common_summary": True},
            {"slack_token": "xoxb-test"},
        )

        SlackAction(action).run(pipeline=self.pipeline, new_status=AISTStatus.FINISHED)

        message = mock_post.call_args.kwargs["message"]
        self.assertIn("AIST Pipeline Summary", message)
        self.assertIn("Findings total:* 3", message)
        self.assertIn("False positives:* 1", message)
        self.assertIn("Project version:* GIT_HASH:main", message)
        self.assertIn("Severity:* Critical: 1 | High: 1 | Medium: 0 | Low: 1 | Info: 0", message)

    @patch("aist.actions.AISTSlackNotificationManager.post_message_with_token")
    def test_slack_action_common_summary_severity_aggregation_uses_real_counts(self, mock_post):
        engagement = Engagement.objects.create(
            name="Engage duplicates",
            target_start=timezone.now(),
            target_end=timezone.now(),
            product=self.product,
        )
        test_type = Test_Type.objects.create(name="Semgrep duplicates")
        dd_test = Test.objects.create(
            engagement=engagement,
            target_start=timezone.now(),
            target_end=timezone.now(),
            test_type=test_type,
        )
        Finding.objects.create(
            test=dd_test,
            title="High finding 1",
            severity="High",
            false_p=False,
            date=timezone.now(),
            reporter=self.reporter,
        )
        Finding.objects.create(
            test=dd_test,
            title="High finding 2",
            severity="High",
            active=False,
            false_p=True,
            date=timezone.now(),
            reporter=self.reporter,
        )
        Finding.objects.create(
            test=dd_test,
            title="High finding 3",
            severity="High",
            false_p=False,
            date=timezone.now(),
            reporter=self.reporter,
        )
        Finding.objects.create(
            test=dd_test,
            title="Low finding",
            severity="Low",
            false_p=False,
            date=timezone.now(),
            reporter=self.reporter,
        )
        self.pipeline.tests.add(dd_test)

        action = self._make_action(
            AISTLaunchConfigAction.ActionType.PUSH_TO_SLACK,
            {"channels": ["#alerts"], "include_common_summary": True},
            {"slack_token": "xoxb-test"},
        )

        SlackAction(action).run(pipeline=self.pipeline, new_status=AISTStatus.FINISHED)

        message = mock_post.call_args.kwargs["message"]
        self.assertIn("Findings total:* 4", message)
        self.assertIn("False positives:* 1", message)
        self.assertIn("Severity:* Critical: 0 | High: 3 | Medium: 0 | Low: 1 | Info: 0", message)

    @patch("aist.actions.AISTSlackNotificationManager.post_message_with_token")
    def test_slack_common_summary_uses_project_version_branch_commit_and_created_duration_fallback(self, mock_post):
        branch = AISTProjectVersion.objects.create(
            project=self.project,
            version_type=VersionType.GIT_BRANCH,
            version="release/main",
        )
        hash_version = AISTProjectVersion.objects.create(
            project=self.project,
            version_type=VersionType.GIT_HASH,
            version="abcdef1234567890",
            resolved_from_branch=branch,
        )
        self.pipeline.project_version = hash_version
        self.pipeline.save(update_fields=["project_version", "updated"])

        engagement = Engagement.objects.create(
            name="Engage Summary Branch Commit",
            target_start=timezone.now(),
            target_end=timezone.now(),
            product=self.product,
        )
        test_type = Test_Type.objects.create(name="Semgrep summary")
        dd_test = Test.objects.create(
            engagement=engagement,
            target_start=timezone.now(),
            target_end=timezone.now(),
            test_type=test_type,
            branch_tag="release/main",
            commit_hash="abcdef1234567890",
        )
        self.pipeline.tests.add(dd_test)
        self.pipeline.created = timezone.now() - timedelta(minutes=7, seconds=3)
        self.pipeline.started = self.pipeline.updated
        self.pipeline.save(update_fields=["created", "started", "updated"])

        action = self._make_action(
            AISTLaunchConfigAction.ActionType.PUSH_TO_SLACK,
            {"channels": ["#alerts"], "include_common_summary": True},
            {"slack_token": "xoxb-test"},
        )

        SlackAction(action).run(pipeline=self.pipeline, new_status=AISTStatus.FINISHED)

        message = mock_post.call_args.kwargs["message"]
        self.assertIn("Branch:* release/main", message)
        self.assertIn("Commit:* abcdef1234567890", message)
        self.assertNotIn("Duration:* 0s", message)

    @patch("aist.actions.AISTSlackNotificationManager.post_message_with_token")
    def test_slack_summary_duration_runs_from_launch_to_finish_like_the_pipeline_pages(self, mock_post):
        launched = timezone.now() - timedelta(days=1)
        AISTPipeline.objects.filter(pk=self.pipeline.pk).update(
            status=AISTStatus.FINISHED,
            created=launched,
            started=launched + timedelta(minutes=2),
            finished_at=launched + timedelta(minutes=12, seconds=30),
            updated=launched + timedelta(hours=3),
        )
        self.pipeline.refresh_from_db()
        action = self._make_action(
            AISTLaunchConfigAction.ActionType.PUSH_TO_SLACK,
            {"channels": ["#alerts"], "include_common_summary": True},
            {"slack_token": "xoxb-test"},
        )

        SlackAction(action).run(pipeline=self.pipeline, new_status=AISTStatus.FINISHED)

        self.assertIn("Duration:* 12m 30s", mock_post.call_args.kwargs["message"])

    @patch("aist.actions.EmailMessage.attach")
    @patch("aist.actions.EmailMessage.send")
    @patch("aist.actions.EmailNotificationManger.send_mail_notification")
    def test_email_action_with_csv_flag_sends_csv_attachment(self, mock_send_mail, mock_send_email, mock_attach):
        self._create_ai_response()
        action = self._make_action(
            AISTLaunchConfigAction.ActionType.SEND_EMAIL,
            {"emails": ["a@example.com"], "include_ai_csv": True},
        )
        EmailAction(action).run(pipeline=self.pipeline, new_status=AISTStatus.FINISHED)
        self.assertFalse(mock_send_mail.called)
        self.assertTrue(mock_send_email.called)
        self.assertTrue(mock_attach.called)
        self.assertEqual(mock_attach.call_args.kwargs["filename"], f"aist_ai_results_{self.pipeline.id}.csv")

    @patch("aist.actions.EmailNotificationManger.send_mail_notification")
    def test_email_action_sends_without_csv(self, mock_send):
        action = self._make_action(
            AISTLaunchConfigAction.ActionType.SEND_EMAIL,
            {"emails": ["a@example.com"], "include_ai_csv": False},
        )
        EmailAction(action).run(pipeline=self.pipeline, new_status=AISTStatus.FINISHED)
        self.assertTrue(mock_send.called)

    def test_email_action_fails_without_ai_response_when_csv_requested(self):
        action = self._make_action(
            AISTLaunchConfigAction.ActionType.SEND_EMAIL,
            {"emails": ["a@example.com"], "include_ai_csv": True},
        )
        with self.assertRaises(RuntimeError):
            EmailAction(action).run(pipeline=self.pipeline, new_status=AISTStatus.FINISHED)

    @override_settings(SITE_URL="https://aist.internal", PUBLIC_BASE_URL="https://aist.internal")
    @patch("aist.actions.EmailNotificationManger.send_mail_notification")
    def test_email_action_default_message_includes_project_commit_and_findings_url(self, mock_send):
        branch = AISTProjectVersion.objects.create(
            project=self.project,
            version_type=VersionType.GIT_BRANCH,
            version="main",
        )
        hash_version = AISTProjectVersion.objects.create(
            project=self.project,
            version_type=VersionType.GIT_HASH,
            version="abc123def",
            resolved_from_branch=branch,
        )
        self.pipeline.project_version = hash_version
        self.pipeline.save(update_fields=["project_version", "updated"])
        action = self._make_action(
            AISTLaunchConfigAction.ActionType.SEND_EMAIL,
            {"emails": ["a@example.com"], "include_ai_csv": False},
        )

        EmailAction(action).run(pipeline=self.pipeline, new_status=AISTStatus.FINISHED)

        kwargs = mock_send.call_args.kwargs
        self.assertIn("Test Product", kwargs["title"])
        self.assertIn("Project: Test Product", kwargs["description"])
        self.assertIn("Branch: main", kwargs["description"])
        self.assertIn("Commit: abc123def", kwargs["description"])
        self.assertIn(
            f"https://aist.internal{reverse('findings')}?{urlencode({'product': self.product.id, 'pipeline': self.pipeline.id})}",
            kwargs["description"],
        )

    @patch("aist.actions.EmailNotificationManger.send_mail_notification")
    def test_email_action_common_summary_contains_pipeline_stats(self, mock_send):
        self._attach_pipeline_findings()
        action = self._make_action(
            AISTLaunchConfigAction.ActionType.SEND_EMAIL,
            {"emails": ["a@example.com"], "include_common_summary": True},
        )

        EmailAction(action).run(pipeline=self.pipeline, new_status=AISTStatus.FINISHED)

        kwargs = mock_send.call_args.kwargs
        self.assertIn("**AIST Pipeline Summary**", kwargs["description"])
        self.assertIn("**Findings total:** 3", kwargs["description"])
        self.assertIn("**False positives:** 1", kwargs["description"])
        self.assertIn("**Project version:** GIT_HASH:main", kwargs["description"])
        self.assertIn("**Severity:** Critical: 1 | High: 1 | Medium: 0 | Low: 1 | Info: 0", kwargs["description"])
        self.assertIn("**Findings:** [Open findings](", kwargs["description"])

    @patch("aist.actions.EmailNotificationManger.send_mail_notification")
    def test_email_action_reads_recipients_from_integration(self, mock_send):
        # action config has no emails — they come from the org EMAIL integration
        action = self._make_action(
            AISTLaunchConfigAction.ActionType.SEND_EMAIL,
            {"include_ai_csv": False},
        )
        EmailAction(action).run(pipeline=self.pipeline, new_status=AISTStatus.FINISHED)
        self.assertTrue(mock_send.called)
        self.assertEqual(mock_send.call_args.kwargs["recipient"], "integration@example.com")

    @patch("aist.actions.EmailNotificationManger.send_mail_notification")
    def test_email_action_integration_emails_override_action_config(self, mock_send):
        # Both action config and integration have emails — integration wins
        action = self._make_action(
            AISTLaunchConfigAction.ActionType.SEND_EMAIL,
            {"emails": ["action@example.com"], "include_ai_csv": False},
        )
        EmailAction(action).run(pipeline=self.pipeline, new_status=AISTStatus.FINISHED)
        self.assertTrue(mock_send.called)
        self.assertEqual(mock_send.call_args.kwargs["recipient"], "integration@example.com")

    @patch("aist.actions.EmailNotificationManger.send_mail_notification")
    def test_email_action_falls_back_to_action_config_when_no_integration(self, mock_send):
        self.email_integration.delete()
        action = self._make_action(
            AISTLaunchConfigAction.ActionType.SEND_EMAIL,
            {"emails": ["fallback@example.com"], "include_ai_csv": False},
        )
        EmailAction(action).run(pipeline=self.pipeline, new_status=AISTStatus.FINISHED)
        self.assertTrue(mock_send.called)
        self.assertEqual(mock_send.call_args.kwargs["recipient"], "fallback@example.com")

    @patch("aist.actions.install_pipeline_logging")
    def test_write_log_action_with_csv_flag_logs_simple_message(self, mock_install):
        mock_install.return_value = SimpleNamespace(info=lambda *_a, **_k: None)
        action = self._make_action(
            AISTLaunchConfigAction.ActionType.WRITE_LOG,
            {"level": "INFO", "include_ai_csv": True},
        )
        WriteLogAction(action).run(pipeline=self.pipeline, new_status=AISTStatus.FINISHED)

    @patch("aist.actions.install_pipeline_logging")
    def test_write_log_action_logs_without_csv(self, mock_install):
        logger = Mock()
        logger.info = Mock()
        mock_install.return_value = logger
        action = self._make_action(
            AISTLaunchConfigAction.ActionType.WRITE_LOG,
            {"level": "INFO", "include_ai_csv": False},
        )
        WriteLogAction(action).run(pipeline=self.pipeline, new_status=AISTStatus.FINISHED)
        self.assertTrue(logger.info.called)

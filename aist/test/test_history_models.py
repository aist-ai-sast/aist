"""Configuration and relation changes an operator needs to reconstruct."""
from __future__ import annotations

import pghistory
from django.apps import apps
from django.db import connection
from django.utils import timezone

from aist.models import (
    AISTLaunchConfigAction,
    AISTPipeline,
    AISTProjectLaunchConfig,
    AISTProjectScript,
    AISTProjectVersion,
    AISTStatus,
    DastProjectBinding,
    DastTarget,
    DastTestBinding,
    LaunchSchedule,
    OrgIntegration,
    OrgIntegrationBuildEnvVar,
    OrgIntegrationVPNSecret,
    PipelineLaunchOrigin,
    PipelineLaunchRequest,
    ProjectIntegrationOverride,
    TicketCreationSettings,
    VersionType,
    WorkItemProvider,
)
from aist.test.history_fixtures import HistoryFixtureBase


class ConfigurationHistoryTests(HistoryFixtureBase):
    def _events(self, model_name, pk):
        return apps.get_model("aist", f"{model_name}Event").objects.filter(pgh_obj_id=pk).order_by("pgh_id")

    def test_launch_configuration_actions_and_schedule_survive_cascade(self):
        with pghistory.context(user=self.user.pk):
            config = AISTProjectLaunchConfig.objects.create(project=self.project, name="Nightly", params={"ai": False})
            action = AISTLaunchConfigAction.objects.create(
                launch_config=config, trigger_status=AISTStatus.FINISHED, action_type="WRITE_LOG", config={"message": "Done"},
            )
            schedule = LaunchSchedule.objects.create(launch_config=config, cron_expression="0 3 * * *")
            AISTProjectLaunchConfig.objects.filter(pk=config.pk).update(params={"ai": True})
            AISTLaunchConfigAction.objects.filter(pk=action.pk).update(config={"message": "Completed"})
            LaunchSchedule.objects.filter(pk=schedule.pk).update(enabled=False)
            # Scheduler bookkeeping is deliberately outside the configuration history.
            LaunchSchedule.objects.filter(pk=schedule.pk).update(last_attempt_at=timezone.now())
            ids = {"AISTProjectLaunchConfig": config.pk, "AISTLaunchConfigAction": action.pk, "LaunchSchedule": schedule.pk}
            config.delete()
        for model_name, pk in ids.items():
            with self.subTest(model=model_name):
                events = list(self._events(model_name, pk))
                update_label = {
                    "AISTProjectLaunchConfig": "params_changed", "AISTLaunchConfigAction": "config_changed",
                    "LaunchSchedule": "update",
                }[model_name]
                self.assertEqual([event.pgh_label for event in events], ["insert", update_label, "delete"])
                self.assertTrue(all(event.pgh_context["user"] == self.user.pk for event in events))

    def test_queued_launch_keeps_requester_after_deletion(self):
        with pghistory.context(user=self.user.pk):
            request = PipelineLaunchRequest.objects.create(
                project=self.project, requester=self.user, origin=PipelineLaunchOrigin.MANUAL,
            )
            request_id = request.pk
            request.delete()
        events = list(self._events("PipelineLaunchRequest", request_id))
        self.assertEqual([event.pgh_label for event in events], ["insert", "delete"])
        self.assertTrue(all(event.requester_id == self.user.pk for event in events))
        self.assertTrue(all(event.pgh_context["user"] == self.user.pk for event in events))

    def test_secret_capable_json_is_not_copied_to_history(self):
        with pghistory.context(user=self.user.pk):
            config = AISTProjectLaunchConfig.objects.create(project=self.project, name="Sensitive", params={"token": "fixture-private"})
            action = AISTLaunchConfigAction.objects.create(
                launch_config=config, trigger_status=AISTStatus.FINISHED, action_type="WRITE_LOG",
                config={"token": "fixture-private", "level": "INFO"},
            )
            AISTLaunchConfigAction.objects.filter(pk=action.pk).update(config={"token": "fixture-rotated"})
            AISTProjectLaunchConfig.objects.filter(pk=config.pk).update(params={"token": "fixture-rotated"})
        for model_name, obj, field in (
            ("AISTLaunchConfigAction", action, "config"), ("AISTProjectLaunchConfig", config, "params"),
        ):
            with self.subTest(model=model_name):
                rows = list(self._events(model_name, obj.pk).values())
                self.assertTrue(all(field not in row for row in rows))
                self.assertEqual(rows[-1]["pgh_label"], f"{field}_changed")
                self.assertEqual(rows[-1]["pgh_context"]["user"], self.user.pk)
                event_model = self._events(model_name, obj.pk).model
                with connection.cursor() as cursor:
                    columns = connection.introspection.get_table_description(cursor, event_model._meta.db_table)
                self.assertNotIn(field, {column.name for column in columns})

    def test_integration_and_version_json_changes_record_actor_without_values(self):
        integration = OrgIntegration.objects.create(organization=self.org, integration_type="DAST", name="DAST")
        target = DastTarget.objects.create(integration=integration, provider_id="target", last_seen_at=timezone.now())
        binding = DastProjectBinding.objects.create(project=self.project, target=target)
        override = ProjectIntegrationOverride.objects.create(
            project=self.project, integration_type="DAST", org_integration=integration,
        )
        provider = WorkItemProvider.objects.create(organization=self.org, provider_type="JIRA", name="Jira")
        for obj, field in (
            (integration, "config"), (provider, "provider_config"), (override, "config_override"),
            (binding, "parameter_snapshot"), (self.pv, "metadata"),
        ):
            with self.subTest(model=type(obj).__name__, field=field):
                events = self._events(type(obj).__name__, obj.pk)
                previous_id = events.last().pgh_id
                with pghistory.context(user=self.user.pk):
                    type(obj).objects.filter(pk=obj.pk).update(**{field: {"token": "fixture-private"}})
                rows = list(events.filter(pgh_id__gt=previous_id).values())
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]["pgh_label"], f"{field}_changed")
                self.assertEqual(rows[0]["pgh_context"]["user"], self.user.pk)
                self.assertNotIn(field, rows[0])
                with connection.cursor() as cursor:
                    columns = connection.introspection.get_table_description(cursor, events.model._meta.db_table)
                self.assertNotIn(field, {column.name for column in columns})

    def test_organization_changes_keep_actor_and_skip_metadata_values(self):
        with pghistory.context(user=self.user.pk):
            self.org.name = "Renamed organization"
            self.org.metadata = {"private": "fixture-value"}
            self.org.save(update_fields=["name", "metadata"])
        events = list(self._events("Organization", self.org.pk))
        changed = [event for event in events if event.pgh_label != "insert"]
        self.assertEqual({event.pgh_label for event in changed}, {"update", "metadata_changed"})
        self.assertTrue(all(event.name == "Renamed organization" for event in changed))
        self.assertTrue(all(event.pgh_context["user"] == self.user.pk for event in changed))
        self.assertNotIn("metadata", {field.name for field in events[-1]._meta.fields})

    def test_vpn_credentials_and_build_environment_never_enter_snapshots(self):
        integration = OrgIntegration.objects.create(organization=self.org, integration_type="VPN", name="VPN")
        vpn = OrgIntegrationVPNSecret.objects.create(integration=integration, ovpn_content="private-ovpn-fixture")
        env = OrgIntegration.objects.create(organization=self.org, integration_type="BUILD_ENV", name="Builder")
        variable = OrgIntegrationBuildEnvVar.objects.create(integration=env, name="BUILD_TOKEN", value="private-env-fixture")
        with pghistory.context(user=self.user.pk):
            OrgIntegrationVPNSecret.objects.filter(pk=vpn.pk).update(client_key="private-key-fixture")
            OrgIntegrationBuildEnvVar.objects.filter(pk=variable.pk).update(value="rotated-env-fixture")
        for model_name, obj, excluded in (
            ("OrgIntegrationVPNSecret", vpn, {"ovpn_content", "ca_cert", "client_cert", "client_key", "tls_auth_key", "vpn_username", "vpn_password"}),
            ("OrgIntegrationBuildEnvVar", variable, {"value"}),
        ):
            with self.subTest(model=model_name):
                rows = list(self._events(model_name, obj.pk).values())
                self.assertEqual([row["pgh_label"] for row in rows], ["insert", "credentials_written"])
                self.assertFalse(excluded.intersection(rows[0]))
                self.assertEqual(rows[-1]["pgh_context"]["user"], self.user.pk)

    def test_provider_rotation_and_ticket_creation_settings_are_audited(self):
        provider = WorkItemProvider.objects.create(organization=self.org, provider_type="JIRA", name="Jira")
        creation = TicketCreationSettings.objects.create(provider=provider, project_key="SEC", issue_type="Bug")
        with pghistory.context(user=self.user.pk):
            WorkItemProvider.objects.filter(pk=provider.pk).update(api_token="private-provider-fixture")  # noqa: S106
            TicketCreationSettings.objects.filter(pk=creation.pk).update(enabled=True)
        event = self._events("WorkItemProvider", provider.pk).last()
        self.assertEqual(event.pgh_label, "credentials_written")
        self.assertNotIn("api_token", {field.name for field in event._meta.fields})
        self.assertTrue(self._events("TicketCreationSettings", creation.pk).last().enabled)

    def test_dast_binding_and_test_namespace_changes(self):
        integration = OrgIntegration.objects.create(organization=self.org, integration_type="DAST", name="DAST")
        target = DastTarget.objects.create(integration=integration, provider_id="target", last_seen_at=timezone.now())
        with pghistory.context(user=self.user.pk):
            binding = DastProjectBinding.objects.create(project=self.project, target=target)
            test_binding = DastTestBinding.objects.create(test=self.test, binding=binding, repository="service")
            DastProjectBinding.objects.filter(pk=binding.pk).update(enabled=False)
            DastTestBinding.objects.filter(pk=test_binding.pk).update(repository="renamed-service")
        self.assertFalse(self._events("DastProjectBinding", binding.pk).last().enabled)
        self.assertEqual(self._events("DastTestBinding", test_binding.pk).last().repository, "renamed-service")

    def test_project_settings_script_binding_and_override(self):
        integration = OrgIntegration.objects.create(organization=self.org, integration_type="SLACK", name="Slack")
        with pghistory.context(user=self.user.pk):
            self.project.profile = {"exclude_paths": ["tests/**"]}
            self.project.save(update_fields=["profile"])
            script = AISTProjectScript.objects.create(project=self.project, content="echo fixture", created_by=self.user)
            version = AISTProjectVersion.objects.create(
                project=self.project, version="release", version_type=VersionType.GIT_BRANCH, script=script,
            )
            override = ProjectIntegrationOverride.objects.create(
                project=self.project, integration_type="SLACK", org_integration=integration, config_override={"channel": "security"},
            )
            ProjectIntegrationOverride.objects.filter(pk=override.pk).update(is_disabled=True)
        self.assertEqual(self._events("AISTProject", self.project.pk).last().pgh_label, "profile_changed")
        self.assertEqual(self._events("AISTProjectVersion", version.pk).last().script_id, script.pk)
        self.assertEqual(self._events("AISTProjectScript", script.pk).last().sha256, script.sha256)
        self.assertTrue(self._events("ProjectIntegrationOverride", override.pk).last().is_disabled)

    def test_script_body_only_bulk_update_records_actor_without_copying_body(self):
        script = AISTProjectScript.objects.create(project=self.project, content="echo initial")
        with pghistory.context(user=self.user.pk):
            AISTProjectScript.objects.filter(pk=script.pk).update(content="echo changed")
        event = self._events("AISTProjectScript", script.pk).last()
        self.assertEqual(event.pgh_label, "content_changed")
        self.assertEqual(event.pgh_context["user"], self.user.pk)
        self.assertNotIn("content", {field.name for field in event._meta.fields})

    def test_pipeline_status_and_many_to_many_add_remove_clear(self):
        version = AISTProjectVersion.objects.create(project=self.project, version="main", version_type=VersionType.GIT_BRANCH)
        with pghistory.context(user=self.user.pk):
            pipeline = AISTPipeline.objects.create(id="history-pipeline", project=self.project, project_version=version)
            AISTPipeline.objects.filter(pk=pipeline.pk).update(status=AISTStatus.EXECUTING, response_from_ai={"large": "payload"})
            pipeline.tests.add(self.test)
            pipeline.tests.remove(self.test)
            pipeline.tests.add(self.test)
            pipeline.tests.clear()
            version.findings.add(self.finding)
            version.findings.clear()
        events = self._events("AISTPipeline", pipeline.pk)
        self.assertEqual(list(events.values_list("status", flat=True)), [AISTStatus.ADMITTED, AISTStatus.EXECUTING])
        self.assertNotIn("response_from_ai", events.values().last())
        memberships = apps.get_model("aist", "PipelineTestMembershipEvent").objects.filter(aistpipeline_id=pipeline.pk).order_by("pgh_id")
        self.assertEqual(list(memberships.values_list("pgh_label", flat=True)), ["insert", "delete", "insert", "delete"])
        findings = apps.get_model("aist", "VersionFindingMembershipEvent").objects.filter(aistprojectversion_id=version.pk).order_by("pgh_id")
        self.assertEqual(list(findings.values_list("pgh_label", flat=True)), ["insert", "delete"])
        self.assertTrue(all(event.pgh_context["user"] == self.user.pk for event in memberships))

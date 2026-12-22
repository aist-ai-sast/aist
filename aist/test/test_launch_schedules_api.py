from __future__ import annotations

import json

from django.urls import reverse
from dojo.authorization.roles_permissions import Roles
from rest_framework.test import APIClient

from aist.models import (
    AISTApiToken,
    AISTProjectLaunchConfig,
    ApiTokenScope,
    LaunchSchedule,
    Organization,
    PipelineLaunchRequest,
)
from aist.test.test_api import AISTApiBase


class LaunchSchedulesAPITests(AISTApiBase):

    """Schedules launch pipelines unattended, so only a platform administrator manages them."""

    def setUp(self):
        super().setUp()
        self.organization = Organization.objects.create(
            name="Launch schedules API organization",
            product_type=self.prod_type,
        )
        self.maintainer_session = self.client_for_member("schedule-maintainer", Roles.Maintainer, session=True)
        self.login_as_superuser()

    def _json(self, resp):
        return json.loads(resp.content.decode("utf-8") or "{}")

    def _create_config(self):
        return AISTProjectLaunchConfig.objects.create(
            project=self.project,
            name="Preset",
            description="",
            params={"project_version": {"id": self.pv.id}},
            is_default=True,
        )

    def _schedule_url(self, config):
        return reverse(
            "aist_admin_api:launch_config_schedule",
            kwargs={"project_id": config.project_id, "config_id": config.pk},
        )

    def test_config_scoped_put_supports_two_configs_without_conflict(self):
        first_config = self._create_config()
        second_config = AISTProjectLaunchConfig.objects.create(
            project=self.project,
            name="Second preset",
            params={"project_version": {"id": self.pv.id}, "log_level": "DEBUG"},
        )

        first = self.client.put(
            self._schedule_url(first_config),
            data={
                "cron_expression": "*/5 * * * *",
                "enabled": True,
                "max_concurrent_runs": 2,
            },
            format="json",
        )
        second = self.client.put(
            self._schedule_url(second_config),
            data={
                "cron_expression": "15 * * * *",
                "enabled": True,
                "max_concurrent_runs": 1,
            },
            format="json",
        )
        updated = self.client.put(
            self._schedule_url(first_config),
            data={
                "cron_expression": "*/10 * * * *",
                "enabled": False,
                "max_concurrent_runs": 3,
            },
            format="json",
        )
        patched = self.client.patch(
            self._schedule_url(first_config),
            data={"enabled": True},
            format="json",
        )
        retrieved = self.client.get(self._schedule_url(first_config))

        self.assertEqual(first.status_code, 201)
        self.assertEqual(second.status_code, 201)
        self.assertEqual(updated.status_code, 200)
        self.assertEqual(patched.status_code, 200)
        self.assertEqual(retrieved.status_code, 200)
        self.assertTrue(retrieved.data["enabled"])
        self.assertEqual(LaunchSchedule.objects.count(), 2)
        sched = LaunchSchedule.objects.get(launch_config=first_config)
        self.assertEqual(retrieved.data["id"], sched.id)
        self.assertEqual(sched.cron_expression, "*/10 * * * *")
        self.assertTrue(sched.enabled)
        self.assertEqual(sched.max_concurrent_runs, 3)

    def test_project_maintainer_and_read_only_pat_cannot_schedule_or_run(self):
        own_config = self._create_config()
        sched = LaunchSchedule.objects.create(
            cron_expression="*/5 * * * *", enabled=False, max_concurrent_runs=1, launch_config=own_config,
        )
        payload = {
            "cron_expression": "*/5 * * * *",
            "enabled": True,
            "max_concurrent_runs": 1,
        }
        _token, raw = AISTApiToken.issue(
            user=self.user,
            organization=self.organization,
            name="schedule-read-only",
            scope=ApiTokenScope.READ_ONLY,
        )
        token_client = APIClient()
        token_client.credentials(HTTP_AUTHORIZATION=f"Bearer {raw}")
        run_once_url = reverse("aist_admin_api:launch_schedule_run_once", kwargs={"launch_schedule_id": sched.id})

        for client in (self.maintainer_session, token_client):
            with self.subTest(client=client):
                responses = [
                    client.put(self._schedule_url(own_config), payload, format="json"),
                    client.get(reverse("aist_admin_api:launch_schedule_list")),
                    client.post(
                        reverse("aist_admin_api:launch_schedule_preview"),
                        {"cron_expression": "*/5 * * * *"},
                        format="json",
                    ),
                    client.post(run_once_url),
                ]
                self.assertEqual([response.status_code for response in responses], [403, 403, 403, 403])
        sched.refresh_from_db()
        self.assertFalse(sched.enabled)
        self.assertFalse(PipelineLaunchRequest.objects.exists())

    def test_list(self):
        cfg = self._create_config()
        sched = LaunchSchedule.objects.create(
            cron_expression="*/5 * * * *",
            enabled=True,
            max_concurrent_runs=1,
            launch_config=cfg,
        )

        list_url = reverse("aist_admin_api:launch_schedule_list")
        resp = self.client.get(list_url, data={"project_id": self.project.id})
        self.assertEqual(resp.status_code, 200)
        rows = self._json(resp)["results"]
        self.assertEqual([row["id"] for row in rows], [sched.id])
        self.assertEqual(rows[0]["cron_expression"], "*/5 * * * *")

    def test_preview(self):
        url = reverse("aist_admin_api:launch_schedule_preview")
        resp = self.client.post(url, data={"cron_expression": "*/5 * * * *", "count": 3}, format="json")
        self.assertEqual(resp.status_code, 200)
        data = self._json(resp)
        self.assertEqual(data["count"], 3)
        self.assertEqual(len(data["runs"]), 3)
        self.assertEqual(LaunchSchedule.objects.count(), 0, "preview must not persist a LaunchSchedule")

    def test_bulk_disable(self):
        cfg = self._create_config()
        LaunchSchedule.objects.create(
            cron_expression="*/5 * * * *",
            enabled=True,
            max_concurrent_runs=1,
            launch_config=cfg,
        )
        url = reverse("aist_admin_api:launch_schedule_bulk_disable")
        resp = self.client.post(url, data={"project_id": self.project.id}, format="json")
        self.assertEqual(resp.status_code, 200)
        LaunchSchedule.objects.get(launch_config=cfg).refresh_from_db()
        self.assertFalse(LaunchSchedule.objects.get(launch_config=cfg).enabled)

    def test_run_once(self):
        cfg = self._create_config()
        sched = LaunchSchedule.objects.create(
            cron_expression="*/5 * * * *",
            enabled=True,
            max_concurrent_runs=1,
            launch_config=cfg,
        )
        url = reverse("aist_admin_api:launch_schedule_run_once", kwargs={"launch_schedule_id": sched.id})
        resp = self.client.post(url)
        self.assertEqual(resp.status_code, 200)
        data = self._json(resp)
        self.assertTrue(data["ok"])
        self.assertEqual(data["queue_item"]["schedule_id"], sched.id)

    def test_run_once_idempotency_key_replays_same_queue_item(self):
        cfg = self._create_config()
        sched = LaunchSchedule.objects.create(
            cron_expression="*/5 * * * *",
            enabled=True,
            max_concurrent_runs=1,
            launch_config=cfg,
        )
        url = reverse("aist_admin_api:launch_schedule_run_once", kwargs={"launch_schedule_id": sched.id})

        first = self.client.post(url, HTTP_IDEMPOTENCY_KEY="run-once-42")
        replay = self.client.post(url, HTTP_IDEMPOTENCY_KEY="run-once-42")

        self.assertEqual(first.status_code, 200)
        self.assertEqual(replay.status_code, 200)
        self.assertEqual(first.data["queue_item"]["id"], replay.data["queue_item"]["id"])
        self.assertEqual(PipelineLaunchRequest.objects.count(), 1)

    def test_delete_schedule(self):
        cfg = self._create_config()
        sched = LaunchSchedule.objects.create(
            cron_expression="*/5 * * * *",
            enabled=True,
            max_concurrent_runs=1,
            launch_config=cfg,
        )
        url = self._schedule_url(cfg)
        resp = self.client.delete(url)
        self.assertEqual(resp.status_code, 204)
        self.assertFalse(LaunchSchedule.objects.filter(id=sched.id).exists())

    def test_upsert_rejects_invalid_cron(self):
        cfg = self._create_config()
        resp = self.client.put(
            self._schedule_url(cfg),
            data={
                "cron_expression": "not a cron",
                "enabled": True,
                "max_concurrent_runs": 1,
            },
            format="json",
        )
        self.assertEqual(resp.status_code, 400)

    def test_upsert_rejects_invalid_limit(self):
        cfg = self._create_config()
        resp = self.client.put(
            self._schedule_url(cfg),
            data={
                "cron_expression": "*/5 * * * *",
                "enabled": True,
                "max_concurrent_runs": 0,
            },
            format="json",
        )
        self.assertEqual(resp.status_code, 400)

    def test_upsert_rejects_body_launch_config_override(self):
        cfg = self._create_config()
        resp = self.client.put(
            self._schedule_url(cfg),
            data={
                "cron_expression": "*/5 * * * *",
                "enabled": True,
                "max_concurrent_runs": 1,
                "launch_config_id": 999999,
            },
            format="json",
        )
        self.assertEqual(resp.status_code, 400)

        self.assertFalse(LaunchSchedule.objects.filter(launch_config=cfg).exists())

    def test_list_rejects_invalid_enabled(self):
        url = reverse("aist_admin_api:launch_schedule_list")
        resp = self.client.get(url, data={"enabled": "maybe"})
        self.assertEqual(resp.status_code, 400)

    def test_list_rejects_invalid_ordering(self):
        url = reverse("aist_admin_api:launch_schedule_list")
        resp = self.client.get(url, data={"ordering": "bad"})
        self.assertEqual(resp.status_code, 400)

    def test_list_rejects_invalid_pagination(self):
        url = reverse("aist_admin_api:launch_schedule_list")
        resp = self.client.get(url, data={"limit": "x", "offset": "y"})
        self.assertEqual(resp.status_code, 400)

    def test_preview_rejects_invalid_cron(self):
        url = reverse("aist_admin_api:launch_schedule_preview")
        resp = self.client.post(url, data={"cron_expression": "bad"}, format="json")
        self.assertEqual(resp.status_code, 400)

    def test_bulk_disable_requires_scope(self):
        url = reverse("aist_admin_api:launch_schedule_bulk_disable")
        resp = self.client.post(url, data={}, format="json")
        self.assertEqual(resp.status_code, 400)

    def test_run_once_not_found(self):
        url = reverse("aist_admin_api:launch_schedule_run_once", kwargs={"launch_schedule_id": 999999})
        resp = self.client.post(url)
        self.assertEqual(resp.status_code, 404)


class LaunchScheduleTableAPITests(AISTApiBase):

    """The schedules table on the Launch Scheduling page: the server filters, orders and pages it."""

    def setUp(self):
        super().setUp()
        self.login_as_superuser()
        self.url = reverse("aist_admin_api:launch_schedule_list")
        # Created so that name order disagrees with creation order.
        self.minutely = self._schedule(self.project, "Smoke", "* * * * *")
        self.yearly = self._schedule(self.project, "Nightly", "0 0 1 1 *")

    def _schedule(self, project, name, cron):
        config = AISTProjectLaunchConfig.objects.create(project=project, name=name, description="", params={})
        return LaunchSchedule.objects.create(
            cron_expression=cron, enabled=True, max_concurrent_runs=1, launch_config=config,
        )

    def _ids(self, **params):
        return self.table_rows(self.url, "id", **params)

    def test_the_next_run_orders_every_schedule_before_the_page_is_cut(self):
        self.assertEqual(self._ids(ordering="next_tick", limit=1), ([self.minutely.pk], 2))
        self.assertEqual(self._ids(ordering="next_tick", limit=1, offset=1), ([self.yearly.pk], 2))
        self.assertEqual(self._ids(ordering="-next_tick", limit=1), ([self.yearly.pk], 2))

    def test_every_column_the_table_sorts_by_is_accepted(self):
        self.assertEqual(self._ids(ordering="id"), ([self.minutely.pk, self.yearly.pk], 2))
        self.assertEqual(self._ids(ordering="-id"), ([self.yearly.pk, self.minutely.pk], 2))
        for key in ("project", "cron", "enabled", "max_concurrent_runs", "due_tick", "next_tick"):
            with self.subTest(ordering=key):
                self.assertEqual(self.client.get(self.url, data={"ordering": key}).status_code, 200)

    def test_launch_config_order_and_search_cover_the_names_the_table_shows(self):
        self.assertEqual(self._ids(ordering="launch_config"), ([self.yearly.pk, self.minutely.pk], 2))
        self.assertEqual(self._ids(ordering="-launch_config"), ([self.minutely.pk, self.yearly.pk], 2))
        self.assertEqual(self._ids(search="smoke"), ([self.minutely.pk], 1))
        self.assertEqual(self._ids(search=self.project.product.name), ([self.yearly.pk, self.minutely.pk], 2))

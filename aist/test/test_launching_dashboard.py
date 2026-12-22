from __future__ import annotations

from html.parser import HTMLParser

from django.urls import reverse

from aist.models import AISTProjectLaunchConfig, LaunchSchedule, PipelineLaunchRequest
from aist.test.test_api import AISTApiBase

# The list endpoint each table on the page reads, by the table's id and the root attribute naming it.
TABLE_ENDPOINTS = {
    "tbl-schedules": "data-url-schedules-list",
    "tbl-queue": "data-url-queue",
    "tbl-launch-configs": "data-url-launch-configs-dashboard",
}


class LaunchingDashboardPage(HTMLParser):

    """What the rendered Launch Scheduling page hands its scripts: its root attributes, each table's sort keys and the schedule form's payload keys."""

    def __init__(self, html: str):
        super().__init__()
        self.root: dict[str, str] = {}
        self.sort_keys: dict[str, list[str]] = {}
        self.schedule_payload_keys: list[str] = []
        self._table: str | None = None
        self._in_schedule_form = False
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if attributes.get("id") == "launching-dashboard":
            self.root = attributes
        if tag == "table":
            self._table = attributes.get("id")
        if tag == "th" and self._table and attributes.get("data-sort-key"):
            self.sort_keys.setdefault(self._table, []).append(attributes["data-sort-key"])
        if tag == "form" and attributes.get("id") == "schedule-form":
            self._in_schedule_form = True
        if self._in_schedule_form and attributes.get("data-payload-key"):
            self.schedule_payload_keys.append(attributes["data-payload-key"])

    def handle_endtag(self, tag):
        if tag == "table":
            self._table = None
        if tag == "form":
            self._in_schedule_form = False


class LaunchingDashboardTests(AISTApiBase):

    """The Launch Scheduling page asks its endpoints only for what they accept."""

    def setUp(self):
        super().setUp()
        self.login_as_superuser()
        scheduled = AISTProjectLaunchConfig.objects.create(project=self.project, name="Nightly", description="", params={})
        self.unscheduled = AISTProjectLaunchConfig.objects.create(
            project=self.project, name="Weekly", description="", params={},
        )
        LaunchSchedule.objects.create(
            cron_expression="0 3 * * *", enabled=True, max_concurrent_runs=1, launch_config=scheduled,
        )
        PipelineLaunchRequest.objects.create(project=self.project, launch_config=scheduled)
        self.page = LaunchingDashboardPage(self.client.get(reverse("aist:launching_dashboard")).content.decode())

    def test_every_column_a_table_sorts_by_is_one_its_endpoint_orders_by_in_both_directions(self):
        listed = {
            "tbl-schedules": LaunchSchedule.objects.count(),
            "tbl-queue": PipelineLaunchRequest.objects.count(),
            "tbl-launch-configs": AISTProjectLaunchConfig.objects.count(),
        }
        param = self.page.root["data-ordering-param"]

        for table, url_attribute in TABLE_ENDPOINTS.items():
            keys = self.page.sort_keys.get(table, [])
            self.assertTrue(keys, table)
            for key in keys:
                for ordering in (key, f"-{key}"):
                    with self.subTest(table=table, ordering=ordering):
                        response = self.client.get(self.page.root[url_attribute], {param: ordering})
                        self.assertEqual(response.status_code, 200)
                        self.assertEqual(response.json()["count"], listed[table])

    def test_the_schedule_form_saves_a_schedule_with_the_fields_it_sends(self):
        self.assertEqual(
            sorted(self.page.schedule_payload_keys), ["cron_expression", "enabled", "max_concurrent_runs"],
        )
        values = {"cron_expression": "*/5 * * * *", "enabled": True, "max_concurrent_runs": 2}

        response = self.client.put(
            reverse(
                "aist_admin_api:launch_config_schedule",
                kwargs={"project_id": self.project.id, "config_id": self.unscheduled.id},
            ),
            {key: values[key] for key in self.page.schedule_payload_keys},
            format="json",
        )

        self.assertIn(response.status_code, (200, 201))
        schedule = LaunchSchedule.objects.get(launch_config=self.unscheduled)
        self.assertEqual(
            (schedule.cron_expression, schedule.enabled, schedule.max_concurrent_runs), ("*/5 * * * *", True, 2),
        )

from __future__ import annotations

from datetime import timedelta
from unittest.mock import patch

from django.urls import reverse
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from dojo.authorization.roles_permissions import Roles

from aist.models import (
    AISTPipeline,
    AISTProjectLaunchConfig,
    AISTStatus,
    Organization,
    PipelineExecutionLease,
    PipelineExecutionType,
    PipelineLaunchOrigin,
    PipelineLaunchRequest,
    PipelineLaunchRequestState,
)
from aist.test import dast_fixtures
from aist.test.project_fixtures import create_project
from aist.test.test_api import AISTApiBase


class _LaunchQueueBase(AISTApiBase):

    """The launch queue is platform-administrator API: tests drive it as a superuser session."""

    def setUp(self):
        super().setUp()
        self.login_as_superuser()


class LaunchRequestAdminAPITests(_LaunchQueueBase):
    def test_an_organization_maintainer_can_neither_read_nor_delete_the_queue(self):
        item = PipelineLaunchRequest.objects.create(project=self.project)
        maintainer = self.client_for_member("queue_maintainer", Roles.Maintainer, session=True)

        listing = maintainer.get(reverse("aist_admin_api:pipeline_launch_request_list"))
        removal = maintainer.delete(reverse("aist_admin_api:pipeline_launch_request_detail", kwargs={"request_id": item.id}))

        self.assertEqual([listing.status_code, removal.status_code], [403, 403])
        self.assertTrue(PipelineLaunchRequest.objects.filter(id=item.id).exists())

    def test_manual_and_scheduled_retries_expose_the_same_request_state(self):
        manual = PipelineLaunchRequest.objects.create(
            project=self.project,
            origin=PipelineLaunchOrigin.MANUAL,
            state=PipelineLaunchRequestState.PENDING,
            capacity_retry_count=2,
        )
        scheduled = PipelineLaunchRequest.objects.create(
            project=self.project,
            origin=PipelineLaunchOrigin.SCHEDULE,
            state=PipelineLaunchRequestState.PENDING,
            capacity_retry_count=2,
        )

        response = self.client.get(reverse("aist_admin_api:pipeline_launch_request_list"))

        self.assertEqual(response.status_code, 200)
        by_id = {item["id"]: item for item in response.data["results"]}
        for request in (manual, scheduled):
            item = by_id[request.pk]
            self.assertEqual(item["state"], PipelineLaunchRequestState.PENDING)
            self.assertEqual(item["capacity_retry_count"], 2)
            self.assertEqual(parse_datetime(item["not_before"]), request.not_before)
            self.assertIn("expires_at", item)

    def test_queue_rows_name_their_origin_execution_type_and_state(self):
        request = PipelineLaunchRequest.objects.create(
            project=self.project,
            origin=PipelineLaunchOrigin.SCM_WEBHOOK,
            execution_type=PipelineExecutionType.SAST,
            state=PipelineLaunchRequestState.CLAIMED,
        )

        response = self.client.get(reverse("aist_admin_api:pipeline_launch_request_list"))

        row = next(item for item in response.data["results"] if item["id"] == request.pk)
        self.assertEqual(
            (row["origin_label"], row["execution_type_label"], row["state_label"]),
            ("SCM webhook", "SAST", "Claimed"),
        )
        self.assertEqual(row["project_name"], self.project.product.name)

    def test_delete_launch_request(self):
        cfg = AISTProjectLaunchConfig.objects.create(
            project=self.project,
            name="Preset",
            description="",
            params={"project_version": {"id": self.pv.id}},
            is_default=False,
        )
        item = PipelineLaunchRequest.objects.create(
            project=self.project,
            launch_config=cfg,
        )
        url = reverse("aist_admin_api:pipeline_launch_request_detail", kwargs={"request_id": item.id})
        resp = self.client.delete(url)
        self.assertEqual(resp.status_code, 204)
        self.assertFalse(PipelineLaunchRequest.objects.filter(id=item.id).exists())

    def _lease(self, request, *, released_at=None):
        now = timezone.now()
        return PipelineExecutionLease.objects.create(
            request=request,
            resource_key=f"sast-project:{request.project_id}",
            slot=0,
            acquired_at=now - timedelta(minutes=5),
            heartbeat_at=now,
            expires_at=now + timedelta(minutes=5),
            released_at=released_at,
        )

    def test_delete_launch_request_with_open_lease_is_conflict_not_a_crash(self):
        """Regression for H12: PROTECT on the lease FK used to turn this into a 500."""
        item = PipelineLaunchRequest.objects.create(
            project=self.project,
            state=PipelineLaunchRequestState.DISPATCHED,
        )
        lease = self._lease(item)

        url = reverse("aist_admin_api:pipeline_launch_request_detail", kwargs={"request_id": item.id})
        resp = self.client.delete(url)

        self.assertEqual(resp.status_code, 409)
        self.assertTrue(PipelineLaunchRequest.objects.filter(id=item.id).exists())
        self.assertTrue(PipelineExecutionLease.objects.filter(id=lease.id, released_at__isnull=True).exists())

    def test_delete_launch_request_mid_flight_is_conflict(self):
        item = PipelineLaunchRequest.objects.create(
            project=self.project,
            state=PipelineLaunchRequestState.PLANNED,
        )
        url = reverse("aist_admin_api:pipeline_launch_request_detail", kwargs={"request_id": item.id})

        resp = self.client.delete(url)

        self.assertEqual(resp.status_code, 409)
        self.assertTrue(PipelineLaunchRequest.objects.filter(id=item.id).exists())

    def test_delete_launch_request_with_released_lease_cascades(self):
        item = PipelineLaunchRequest.objects.create(
            project=self.project,
            state=PipelineLaunchRequestState.DISPATCHED,
        )
        lease = self._lease(item, released_at=timezone.now())
        url = reverse("aist_admin_api:pipeline_launch_request_detail", kwargs={"request_id": item.id})

        resp = self.client.delete(url)

        self.assertEqual(resp.status_code, 204)
        self.assertFalse(PipelineLaunchRequest.objects.filter(id=item.id).exists())
        self.assertFalse(PipelineExecutionLease.objects.filter(id=lease.id).exists())

    def test_clear_dispatched_skips_requests_with_open_lease(self):
        old = timezone.now() - timedelta(days=10)
        stuck = PipelineLaunchRequest.objects.create(
            project=self.project,
            state=PipelineLaunchRequestState.DISPATCHED,
            dispatched_at=old,
        )
        self._lease(stuck)
        finished = PipelineLaunchRequest.objects.create(
            project=self.project,
            state=PipelineLaunchRequestState.DISPATCHED,
            dispatched_at=old,
        )
        self._lease(finished, released_at=timezone.now())

        resp = self.client.post(
            reverse("aist_admin_api:pipeline_launch_request_clear_dispatched"),
            data={"days": 1},
            format="json",
        )

        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data["deleted"], 1)
        self.assertTrue(PipelineLaunchRequest.objects.filter(id=stuck.id).exists())
        self.assertFalse(PipelineLaunchRequest.objects.filter(id=finished.id).exists())


class LaunchRequestCancelAPITests(_LaunchQueueBase):
    def _url(self, request):
        return reverse("aist_admin_api:pipeline_launch_request_cancel", kwargs={"request_id": request.id})

    def _lease(self, request, *, released_at=None):
        now = timezone.now()
        return PipelineExecutionLease.objects.create(
            request=request,
            resource_key=f"sast-project:{request.project_id}",
            slot=0,
            acquired_at=now - timedelta(minutes=5),
            heartbeat_at=now,
            expires_at=now + timedelta(minutes=5),
            released_at=released_at,
        )

    def test_cancel_pending_request(self):
        item = PipelineLaunchRequest.objects.create(
            project=self.project,
            state=PipelineLaunchRequestState.PENDING,
        )

        resp = self.client.post(self._url(item), format="json")

        self.assertEqual(resp.status_code, 200)
        item.refresh_from_db()
        self.assertEqual(item.state, PipelineLaunchRequestState.CANCELLED)

    def test_cancel_published_unstarted_pipeline_releases_capacity(self):
        pipeline = self.make_pipeline("unstarted", status=AISTStatus.ADMITTED)
        item = PipelineLaunchRequest.objects.create(
            project=self.project, state=PipelineLaunchRequestState.PUBLISHED, pipeline=pipeline,
        )
        lease = self._lease(item)

        response = self.client.post(self._url(item), format="json")

        self.assertEqual(response.status_code, 200)
        item.refresh_from_db()
        pipeline.refresh_from_db()
        lease.refresh_from_db()
        self.assertEqual(item.state, PipelineLaunchRequestState.CANCELLED)
        self.assertEqual(pipeline.status, AISTStatus.FINISHED_WITH_WARNINGS)
        self.assertIsNotNone(lease.released_at)

    def test_reader_cannot_cancel_recovery_request(self):
        self._assert_recovery_cancel_forbidden(self.client_for_member("reader", Roles.Reader, session=True))

    def test_project_maintainer_cannot_cancel_recovery_request(self):
        self._assert_recovery_cancel_forbidden(self.client_for_member("maintainer", Roles.Maintainer, session=True))

    def _assert_recovery_cancel_forbidden(self, client):
        pipeline = self.make_pipeline("recovering", status=AISTStatus.EXECUTING, project_version=self.pv)
        item = PipelineLaunchRequest.objects.create(
            project=self.project, state=PipelineLaunchRequestState.PUBLISHED, pipeline=pipeline,
        )
        lease = self._lease(item)

        with patch("aist.api.queue.stop_pipeline") as stop:
            response = client.post(self._url(item), format="json")

        self.assertEqual(response.status_code, 403)
        stop.assert_not_called()
        item.refresh_from_db()
        pipeline.refresh_from_db()
        lease.refresh_from_db()
        self.assertEqual(item.state, PipelineLaunchRequestState.PUBLISHED)
        self.assertEqual(pipeline.status, AISTStatus.EXECUTING)
        self.assertIsNone(lease.released_at)

    def test_cancel_claimed_request_releases_its_lease(self):
        item = PipelineLaunchRequest.objects.create(
            project=self.project,
            state=PipelineLaunchRequestState.CLAIMED,
            claim_owner="worker-1",
        )
        lease = self._lease(item)

        resp = self.client.post(self._url(item), format="json")

        self.assertEqual(resp.status_code, 200)
        item.refresh_from_db()
        lease.refresh_from_db()
        self.assertEqual(item.state, PipelineLaunchRequestState.CANCELLED)
        self.assertIsNotNone(lease.released_at)

    def test_cancel_already_terminal_request_is_conflict(self):
        item = PipelineLaunchRequest.objects.create(
            project=self.project,
            state=PipelineLaunchRequestState.CANCELLED,
        )

        resp = self.client.post(self._url(item), format="json")

        self.assertEqual(resp.status_code, 409)

    @patch("aist.api.queue.stop_pipeline")
    def test_cancel_dispatched_request_stops_the_pipeline_instead(self, mock_stop_pipeline):
        pipeline = AISTPipeline.objects.create(
            id="deadbeefdeadbeefdeadbeefdeadbeef",
            project=self.project,
            project_version=self.pv,
        )
        item = PipelineLaunchRequest.objects.create(
            project=self.project,
            state=PipelineLaunchRequestState.DISPATCHED,
            pipeline=pipeline,
        )

        resp = self.client.post(self._url(item), format="json")

        self.assertEqual(resp.status_code, 200)
        mock_stop_pipeline.assert_called_once_with(pipeline)
        item.refresh_from_db()
        self.assertEqual(item.state, PipelineLaunchRequestState.DISPATCHED)

    def test_cancel_dispatched_request_without_pipeline_is_conflict(self):
        item = PipelineLaunchRequest.objects.create(
            project=self.project,
            state=PipelineLaunchRequestState.DISPATCHED,
        )

        resp = self.client.post(self._url(item), format="json")

        self.assertEqual(resp.status_code, 409)


class LaunchRequestTableAPITests(_LaunchQueueBase):

    """The launch-request table on the Launch Scheduling page: the server filters, orders and pages it."""

    def setUp(self):
        super().setUp()
        self.url = reverse("aist_admin_api:pipeline_launch_request_list")
        now = timezone.now()
        self.billing = self._request(
            self.project, created=now - timedelta(hours=3),
            pipeline=self.make_pipeline("pipe-billing-01", status=AISTStatus.FINISHED),
        )
        audit = create_project(name="Audit service", product_type=self.prod_type, sla=self.sla)
        integration, _state = dast_fixtures.create_dast_integration(
            organization=Organization.objects.create(name="Launch table organization", product_type=self.prod_type),
        )
        self.audit = self._request(
            audit, created=now - timedelta(hours=1), state=PipelineLaunchRequestState.CLAIMED,
            origin=PipelineLaunchOrigin.SCM_WEBHOOK, execution_type=PipelineExecutionType.DAST,
            dast_binding=dast_fixtures.create_dast_binding(
                project=audit,
                target=dast_fixtures.create_dast_target(
                    integration=integration, wire=dast_fixtures.perimeter_target_wire(),
                ),
            ),
        )
        catalog = create_project(name="Catalog service", product_type=self.prod_type, sla=self.sla)
        self.catalog = self._request(
            catalog, created=now - timedelta(hours=2),
            launch_config=AISTProjectLaunchConfig.objects.create(
                project=catalog, name="Nightly preset", description="", params={},
            ),
        )

    def _request(self, project, *, created, state=PipelineLaunchRequestState.PENDING, **fields):
        request = PipelineLaunchRequest.objects.create(project=project, state=state, **fields)
        PipelineLaunchRequest.objects.filter(pk=request.pk).update(created=created)
        return request

    def _ids(self, **params):
        return self.table_rows(self.url, "id", **params)

    def test_rows_are_ordered_by_the_requested_column_over_the_whole_queue(self):
        # Audit service, Catalog service, Test Product.
        by_project = [self.audit.pk, self.catalog.pk, self.billing.pk]

        self.assertEqual(self._ids(ordering="project"), (by_project, 3))
        self.assertEqual(self._ids(ordering="-project"), (by_project[::-1], 3))
        # The oldest request has waited longest.
        self.assertEqual(self._ids(ordering="-age")[0], [self.billing.pk, self.catalog.pk, self.audit.pk])
        # A page holds the rows of the whole ordered queue, not an order of the page alone.
        self.assertEqual(
            self._ids(ordering="-age", offset=1, limit=1), ([self.catalog.pk], 3),
        )

    def test_newest_request_comes_first_when_no_order_is_asked_for(self):
        self.assertEqual(self._ids()[0], [self.audit.pk, self.catalog.pk, self.billing.pk])

    def test_the_search_matches_the_text_every_column_shows(self):
        for term, expected in (
            ("catalog", [self.catalog.pk]),         # project
            ("nightly preset", [self.catalog.pk]),  # launch config
            ("billing-01", [self.billing.pk]),      # pipeline
            ("scm webhook", [self.audit.pk]),       # origin, as labelled rather than stored
            ("dast", [self.audit.pk]),              # execution type
            ("claimed", [self.audit.pk]),           # state, as labelled
        ):
            with self.subTest(search=term):
                self.assertEqual(self._ids(search=term), (expected, 1))

    def test_the_pending_filter_narrows_both_the_rows_and_the_count(self):
        self.assertEqual(
            self._ids(only_pending="true", ordering="created"), ([self.billing.pk, self.catalog.pk], 2),
        )

    def test_an_unknown_order_or_page_is_refused(self):
        for params in ({"ordering": "project__product__prod_type"}, {"limit": "all"}, {"limit": 5000}):
            with self.subTest(params=params):
                self.assertEqual(self.client.get(self.url, data=params).status_code, 400)

    def test_one_request_reads_as_its_table_row_to_an_administrator_only(self):
        detail_url = reverse("aist_admin_api:pipeline_launch_request_detail", kwargs={"request_id": self.billing.pk})

        response = self.client.get(detail_url)

        self.assertEqual(response.status_code, 200)
        # The fields the staging canary polls on: the request's state and the pipeline it was given.
        self.assertEqual(
            (response.data["id"], response.data["state"], response.data["pipeline_id"]),
            (self.billing.pk, "PENDING", "pipe-billing-01"),
        )
        self.assertEqual(response.data["project_name"], self.product.name)
        reader = self.client_for_member("table_reader", Roles.Reader, session=True)
        self.assertEqual(reader.get(detail_url).status_code, 403)

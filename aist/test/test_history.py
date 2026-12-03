"""PostgreSQL history of administrator changes, including bulk writes and deletion."""
from __future__ import annotations

import pghistory
import pgtrigger
from django.apps import apps
from django.db import DatabaseError, transaction
from django.utils import timezone

from aist.models import Organization, OrgIntegration
from aist.test.test_api import AISTApiBase


class IntegrationHistoryTests(AISTApiBase):
    def setUp(self):
        super().setUp()
        self.org = Organization.objects.create(name="History organization", product_type=self.prod_type)

    def test_bulk_update_and_delete_preserve_snapshots_and_actor(self):
        with pghistory.context(user=self.user.pk):
            integration = OrgIntegration.objects.create(
                organization=self.org, integration_type="GITLAB", name="Production", secret="private-fixture",  # noqa: S106
            )
            OrgIntegration.objects.filter(pk=integration.pk).update(name="Renamed")
            integration_id = integration.pk
            integration.delete()

        events = apps.get_model("aist", "OrgIntegrationEvent").objects.filter(pgh_obj_id=integration_id)
        rows = list(events.order_by("pgh_id").values())
        self.assertEqual([row["pgh_label"] for row in rows], ["insert", "update", "delete"])
        self.assertEqual([row["name"] for row in rows], ["Production", "Renamed", "Renamed"])
        self.assertTrue(all(row["pgh_context"]["user"] == self.user.pk for row in rows))
        self.assertTrue(all(row["organization_id"] == self.org.pk for row in rows))
        self.assertTrue(all("secret" not in row for row in rows))

    def test_credential_write_is_visible_without_values(self):
        integration = OrgIntegration.objects.create(organization=self.org, integration_type="GITLAB", name="GitLab")
        with pghistory.context(user=self.user.pk):
            OrgIntegration.objects.filter(pk=integration.pk).update(secret="rotated-fixture")  # noqa: S106
        event_model = apps.get_model("aist", "OrgIntegrationEvent")
        event = event_model.objects.filter(pgh_obj_id=integration.pk).latest("pgh_id")
        self.assertEqual(event.pgh_label, "credentials_written")
        self.assertEqual(event.pgh_context["user"], self.user.pk)
        self.assertNotIn("secret", {field.name for field in event_model._meta.fields})

    def test_timestamp_only_update_does_not_create_event(self):
        integration = OrgIntegration.objects.create(organization=self.org, integration_type="GITLAB", name="GitLab")
        event_model = apps.get_model("aist", "OrgIntegrationEvent")
        count = event_model.objects.count()
        OrgIntegration.objects.filter(pk=integration.pk).update(updated=timezone.now())
        self.assertEqual(event_model.objects.count(), count)

    def test_history_cannot_be_rewritten_or_deleted(self):
        integration = OrgIntegration.objects.create(organization=self.org, integration_type="GITLAB", name="GitLab")
        events = apps.get_model("aist", "OrgIntegrationEvent").objects.filter(pgh_obj_id=integration.pk)
        with self.assertRaises(DatabaseError), transaction.atomic():
            events.update(name="Tampered")
        with self.assertRaises(DatabaseError), transaction.atomic():
            events.delete()

    def test_rolled_back_change_has_no_history(self):
        event_model = apps.get_model("aist", "OrgIntegrationEvent")
        count = event_model.objects.count()
        with transaction.atomic():
            OrgIntegration.objects.create(organization=self.org, integration_type="GITLAB", name="Rolled back")
            transaction.set_rollback(True)
        self.assertEqual(event_model.objects.count(), count)

    def test_native_maintenance_bypass_is_limited_and_restored(self):
        integration = OrgIntegration.objects.create(organization=self.org, integration_type="GITLAB", name="GitLab")
        events = apps.get_model("aist", "OrgIntegrationEvent").objects.filter(pgh_obj_id=integration.pk)
        with pgtrigger.ignore("aist.OrgIntegrationEvent:append_only"):
            events.delete()
            with self.assertRaises(DatabaseError), transaction.atomic():
                apps.get_model("aist", "OrganizationEvent").objects.filter(pgh_obj_id=self.org.pk).delete()
        OrgIntegration.objects.filter(pk=integration.pk).update(name="Retained")
        with self.assertRaises(DatabaseError), transaction.atomic():
            events.delete()

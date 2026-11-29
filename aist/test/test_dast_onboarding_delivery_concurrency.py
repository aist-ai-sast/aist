"""Slow VPN setup retains delivery ownership; a displaced worker cannot deliver a command."""

import uuid
from contextlib import contextmanager
from datetime import timedelta
from threading import Event, Thread
from unittest.mock import MagicMock

from django.db import close_old_connections, connections
from django.test import TransactionTestCase, override_settings
from django.utils import timezone
from dojo.models import Product, Product_Type, SLA_Configuration

from aist.models import AISTProject, DastTargetOnboarding, Organization, OrgIntegration, OrgIntegrationType
from aist.services.dast_target_onboarding import process_task
from aist.test.test_dast_target_onboarding_contract import document


@override_settings(AIST_DAST_ONBOARDING_LEASE_SECONDS=2)
class OnboardingDeliveryConcurrencyTests(TransactionTestCase):
    def setUp(self):
        product_type = Product_Type.objects.create(name="Onboarding delivery PT")
        organization = Organization.objects.create(name="Onboarding delivery org", product_type=product_type)
        product = Product.objects.create(
            name="Onboarding delivery product", description="Delivery concurrency acceptance", prod_type=product_type,
            sla_configuration=SLA_Configuration.objects.create(name="Onboarding delivery SLA"),
        )
        project = AISTProject.objects.create(product=product)
        integration = OrgIntegration.objects.create(
            organization=organization, integration_type=OrgIntegrationType.DAST, name="DAST", is_active=True,
        )
        self.task = DastTargetOnboarding.objects.create(project=project, integration=integration)
        self.started, self.release = Event(), Event()
        self.errors = []
        self.client = MagicMock()
        self.client.onboarding_read.return_value = document()

    @contextmanager
    def slow_vpn(self, _integration, **_kwargs):
        self.started.set()
        if not self.release.wait(10):
            msg = "Test did not release the simulated VPN connection"
            raise AssertionError(msg)
        yield self.client

    def start_delivery(self):
        def deliver():
            close_old_connections()
            try:
                process_task(self.task.pk, client_context_factory=self.slow_vpn)
            except Exception as error:  # report worker failures on the test thread
                self.errors.append(error)
            finally:
                connections.close_all()

        worker = Thread(target=deliver, daemon=True)
        worker.start()
        self.assertTrue(self.started.wait(5), "worker did not reach VPN setup")
        return worker

    def finish_delivery(self, worker):
        self.release.set()
        worker.join(timeout=5)
        self.assertFalse(worker.is_alive(), "delivery did not settle")
        self.assertEqual(self.errors, [])

    def test_slow_vpn_does_not_allow_a_second_worker_to_claim_the_conversation(self):
        worker = self.start_delivery()
        try:
            self.assertFalse(self.release.wait(2.5))
            competing_client = MagicMock()
            process_task(self.task.pk, client_context_factory=competing_client)
            competing_client.assert_not_called()
            self.task.refresh_from_db()
            self.assertGreater(self.task.claim_until, timezone.now())
        finally:
            self.finish_delivery(worker)
        self.task.refresh_from_db()
        self.assertEqual(self.task.document["descriptor_digest"], document()["descriptor_digest"])
        self.assertIsNone(self.task.claim_token)
        self.client.onboarding_read.assert_called_once()

    def test_displaced_worker_cannot_use_the_connection_or_overwrite_new_ownership(self):
        worker = self.start_delivery()
        replacement = uuid.uuid4()
        try:
            DastTargetOnboarding.objects.filter(pk=self.task.pk).update(
                claim_token=replacement, claim_until=timezone.now() + timedelta(minutes=1),
            )
        finally:
            self.finish_delivery(worker)
        self.task.refresh_from_db()
        self.assertEqual(self.task.claim_token, replacement)
        self.assertEqual(self.task.document, {})
        self.client.onboarding_read.assert_not_called()
        self.client.onboarding_command.assert_not_called()

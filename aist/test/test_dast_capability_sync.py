from contextlib import contextmanager
from datetime import timedelta
from threading import Event, Thread
from unittest.mock import MagicMock, patch

from django.db import close_old_connections, connection, connections, transaction
from django.test import TransactionTestCase
from django.utils import timezone
from dojo.models import Product_Type

from aist.integrations.dast_capability_sync import (
    SYNC_IN_FLIGHT_GRACE,
    SYNC_STATUS_STALLED,
    prepare_dast_capability_sync,
    reported_sync_status,
    run_dast_capability_sync,
)
from aist.integrations.dast_config import DastTargetSnapshot
from aist.integrations.dast_gateway_client import (
    DastGatewayClientError,
    DastTargetCatalog,
)
from aist.models import (
    DastCapabilitySyncStatus,
    DastIntegrationState,
    DastIntegrationValidationState,
    DastTarget,
    Organization,
    OrgIntegration,
    OrgIntegrationType,
)
from aist.services.dast_integration_lifecycle import delete_dast_integration, disable_dast_integration
from aist.services.dast_targets import refresh_dast_targets


def _target(provider_id="app", **overrides):
    payload = {
        "id": provider_id,
        "display_name": f"{provider_id} API",
        "contract_revision": "2.0",
        "capability_revision": "sha256:" + "b" * 64,
        "schema_digest": "sha256:" + "c" * 64,
        "parameter_schema": {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "type": "object",
            "additionalProperties": False,
            "properties": {},
        },
        "defaults": {},
        "repository_keys": ["source"],
        "launch_requirements": ["repository-trigger"],
        "autonomous_ready": True,
    }
    payload.update(overrides)
    return DastTargetSnapshot.from_snapshot(payload)


class DastCapabilitySyncTests(TransactionTestCase):

    def setUp(self):
        organization = Organization.objects.create(
            name="DAST sync org",
            product_type=Product_Type.objects.create(name="DAST sync PT"),
        )
        self.integration = OrgIntegration.objects.create(
            organization=organization,
            integration_type=OrgIntegrationType.DAST,
            name="DAST gateway",
            config={
                "gateway_url": "https://gateway.example",
                "ca_bundle": "",
                "contract_major": 2,
                "integrator_public_id": "pub_aist",
                "server_fingerprint": "sha256:server-fingerprint",
            },
            secret="pub_aist.secretvaluevaluevalue",  # noqa: S106
        )
        self.state = DastIntegrationState.objects.create(
            integration=self.integration,
            validation_state=DastIntegrationValidationState.READY,
            contract_version="2.0",
        )

    def _client_context(self, client):
        @contextmanager
        def factory(_integration, *, execution_id):
            self.assertFalse(connection.in_atomic_block)
            self.assertTrue(execution_id.startswith("dast-capability-sync-"))
            yield client

        return factory

    def test_success_atomically_adds_changes_and_marks_missing_targets_unavailable(self):
        old, removed = refresh_dast_targets(
            self.integration,
            (_target("app", display_name="Old name"), _target("removed")),
        )
        ticket = prepare_dast_capability_sync(self.integration)
        client = MagicMock()
        client.catalog.return_value = DastTargetCatalog(
            contract_version="2.0",
            etag="catalog-2",
            targets=(_target("app", display_name="New name"), _target("added")),
        )

        result = run_dast_capability_sync(ticket, client_context_factory=self._client_context(client))

        old.refresh_from_db()
        removed.refresh_from_db()
        self.state.refresh_from_db()
        self.assertEqual(result.etag, "catalog-2")
        self.assertEqual(old.display_name, "New name")
        self.assertFalse(removed.is_available)
        self.assertTrue(DastTarget.objects.get(integration=self.integration, provider_id="added").is_available)
        self.assertEqual(self.state.capabilities_etag, "catalog-2")
        self.assertIsNotNone(self.state.capabilities_synced_at)

    @patch("aist.integrations.dast_capability_sync.refresh_dast_targets")
    def test_304_and_unchanged_etag_do_not_rewrite_targets(self, mock_refresh):
        self.state.capabilities_etag = "catalog-1"
        self.state.save(update_fields=["capabilities_etag"])
        for catalog in (
            DastTargetCatalog(contract_version="", etag="catalog-1", targets=(), not_modified=True),
            DastTargetCatalog(contract_version="2.0", etag="catalog-1", targets=(_target(),)),
        ):
            ticket = prepare_dast_capability_sync(self.integration)
            client = MagicMock()
            client.catalog.return_value = catalog

            run_dast_capability_sync(ticket, client_context_factory=self._client_context(client))

        mock_refresh.assert_not_called()

    def test_invalid_catalog_keeps_last_known_good_targets_and_etag(self):
        target = refresh_dast_targets(self.integration, (_target(),))[0]
        self.state.capabilities_etag = "last-known-good"
        self.state.capabilities_synced_at = timezone.now()
        self.state.save(update_fields=["capabilities_etag", "capabilities_synced_at"])
        ticket = prepare_dast_capability_sync(self.integration)
        client = MagicMock()
        client.catalog.side_effect = DastGatewayClientError("CATALOG_INVALID")

        result = run_dast_capability_sync(ticket, client_context_factory=self._client_context(client))

        self.state.refresh_from_db()
        target.refresh_from_db()
        self.assertEqual(result.error_code, "CATALOG_INVALID")
        self.assertEqual(self.state.capabilities_etag, "last-known-good")
        self.assertTrue(target.is_available)

    def test_stale_sync_cannot_replace_catalog(self):
        ticket = prepare_dast_capability_sync(self.integration)
        client = MagicMock()

        def supersede_during_catalog(**_kwargs):
            prepare_dast_capability_sync(self.integration)
            return DastTargetCatalog(contract_version="2.0", etag="stale", targets=(_target(),))

        client.catalog.side_effect = supersede_during_catalog

        result = run_dast_capability_sync(ticket, client_context_factory=self._client_context(client))

        self.state.refresh_from_db()
        self.assertTrue(result.stale)
        self.assertEqual(self.state.capabilities_etag, "")
        self.assertFalse(DastTarget.objects.filter(integration=self.integration).exists())

    def _sync_status(self):
        self.state.refresh_from_db()
        return self.state.sync_status

    def test_operator_sync_reports_pending_running_then_succeeded(self):
        """The Synchronize button waits on this status; each phase must be observable."""
        ticket = prepare_dast_capability_sync(self.integration)
        self.assertEqual(self._sync_status(), DastCapabilitySyncStatus.PENDING)
        observed = {}
        client = MagicMock()

        def catalog(**_kwargs):
            observed["during_fetch"] = DastIntegrationState.objects.get(pk=self.state.pk).sync_status
            return DastTargetCatalog(contract_version="2.0", etag="catalog-1", targets=(_target(),))

        client.catalog.side_effect = catalog

        run_dast_capability_sync(ticket, client_context_factory=self._client_context(client))

        self.assertEqual(observed["during_fetch"], DastCapabilitySyncStatus.RUNNING)
        self.assertEqual(self._sync_status(), DastCapabilitySyncStatus.SUCCEEDED)

    def test_gateway_failure_reports_failed_with_its_code(self):
        ticket = prepare_dast_capability_sync(self.integration)
        client = MagicMock()
        client.catalog.side_effect = DastGatewayClientError("CATALOG_INVALID")

        run_dast_capability_sync(ticket, client_context_factory=self._client_context(client))

        self.assertEqual(self._sync_status(), DastCapabilitySyncStatus.FAILED)
        self.assertEqual(self.state.sync_error_code, "CATALOG_INVALID")

    def test_a_new_sync_clears_the_previous_failure(self):
        self.state.sync_status = DastCapabilitySyncStatus.FAILED
        self.state.sync_error_code = "CATALOG_INVALID"
        self.state.save(update_fields=["sync_status", "sync_error_code"])

        prepare_dast_capability_sync(self.integration)

        self.assertEqual(self._sync_status(), DastCapabilitySyncStatus.PENDING)
        self.assertEqual(self.state.sync_error_code, "")

    def test_superseded_sync_leaves_the_newer_sync_pending(self):
        ticket = prepare_dast_capability_sync(self.integration)
        client = MagicMock()

        def supersede_during_catalog(**_kwargs):
            prepare_dast_capability_sync(self.integration)
            return DastTargetCatalog(contract_version="2.0", etag="stale", targets=(_target(),))

        client.catalog.side_effect = supersede_during_catalog

        run_dast_capability_sync(ticket, client_context_factory=self._client_context(client))

        self.assertEqual(self._sync_status(), DastCapabilitySyncStatus.PENDING)

    def test_unchanged_catalog_refreshes_last_seen_of_available_targets_only(self):
        listed, delisted = refresh_dast_targets(self.integration, (_target("app"), _target("gone")))
        refresh_dast_targets(self.integration, (_target("app"),))
        earlier = timezone.now() - timedelta(days=2)
        DastTarget.objects.filter(integration=self.integration).update(last_seen_at=earlier)
        self.state.capabilities_etag = "catalog-1"
        self.state.save(update_fields=["capabilities_etag"])
        ticket = prepare_dast_capability_sync(self.integration)
        client = MagicMock()
        client.catalog.return_value = DastTargetCatalog(
            contract_version="", etag="catalog-1", targets=(), not_modified=True,
        )

        run_dast_capability_sync(ticket, client_context_factory=self._client_context(client))

        listed.refresh_from_db()
        delisted.refresh_from_db()
        self.assertGreater(listed.last_seen_at, earlier)
        self.assertEqual(delisted.last_seen_at, earlier)
        self.assertEqual(self._sync_status(), DastCapabilitySyncStatus.SUCCEEDED)

    def test_in_flight_sync_is_reported_stalled_after_the_grace_window(self):
        prepare_dast_capability_sync(self.integration)
        self.state.refresh_from_db()
        past_grace = self.state.sync_requested_at + SYNC_IN_FLIGHT_GRACE + timedelta(seconds=1)

        self.assertEqual(reported_sync_status(self.state), DastCapabilitySyncStatus.PENDING)
        self.assertEqual(reported_sync_status(self.state, now=past_grace), SYNC_STATUS_STALLED)

        self.state.sync_status = DastCapabilitySyncStatus.RUNNING
        self.state.sync_claimed_at = past_grace
        self.assertEqual(reported_sync_status(self.state, now=past_grace), DastCapabilitySyncStatus.RUNNING)
        self.assertEqual(
            reported_sync_status(self.state, now=past_grace + SYNC_IN_FLIGHT_GRACE + timedelta(seconds=1)),
            SYNC_STATUS_STALLED,
        )

        self.state.sync_status = DastCapabilitySyncStatus.SUCCEEDED
        self.assertEqual(
            reported_sync_status(self.state, now=past_grace + timedelta(days=1)),
            DastCapabilitySyncStatus.SUCCEEDED,
        )

    def test_disabling_the_integration_cancels_an_in_flight_sync(self):
        prepare_dast_capability_sync(self.integration)

        disable_dast_integration(self.integration.pk)

        self.assertEqual(self._sync_status(), DastCapabilitySyncStatus.IDLE)

    def _refresh_while_retiring(self, *, delete):
        ticket = prepare_dast_capability_sync(self.integration)
        fetched, integration_locked, refresh_waiting = Event(), Event(), Event()
        failures = []
        results = []
        integration_id = self.integration.pk

        @contextmanager
        def client_context(*_args, **_kwargs):
            client = MagicMock()

            def catalog(**_options):
                fetched.set()
                self.assertTrue(integration_locked.wait(5), "retirement did not acquire the integration")
                return DastTargetCatalog(contract_version="2.0", etag="concurrent", targets=(_target(),))

            client.catalog.side_effect = catalog
            yield client

        def observe_integration_lock(execute, sql, params, many, context):
            if fetched.is_set() and OrgIntegration._meta.db_table in sql and "FOR UPDATE" in sql:
                refresh_waiting.set()
            return execute(sql, params, many, context)

        def refresh():
            with connection.execute_wrapper(observe_integration_lock):
                results.append(run_dast_capability_sync(ticket, client_context_factory=client_context))

        def retire():
            self.assertTrue(fetched.wait(5), "refresh did not fetch its catalog")
            with transaction.atomic():
                OrgIntegration.objects.select_for_update().get(pk=integration_id)
                integration_locked.set()
                self.assertTrue(refresh_waiting.wait(5), "refresh did not reach catalog commit")
                disable_dast_integration(integration_id)
                if delete:
                    delete_dast_integration(integration_id)

        def run(operation):
            close_old_connections()
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SET lock_timeout = '5s'")
                operation()
            except Exception as error:
                failures.append(error)
            finally:
                connections.close_all()

        workers = [Thread(target=run, args=(operation,), daemon=True) for operation in (refresh, retire)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=15)
        self.assertFalse(any(worker.is_alive() for worker in workers), "catalog/retirement deadlocked")
        self.assertEqual(failures, [])
        self.assertTrue(results[0].stale)
        self.assertFalse(DastTarget.objects.filter(integration_id=integration_id).exists())
        if delete:
            self.assertFalse(OrgIntegration.objects.filter(pk=integration_id).exists())
        else:
            self.integration.refresh_from_db()
            self.assertFalse(self.integration.is_active)
            self.assertEqual(self._sync_status(), DastCapabilitySyncStatus.IDLE)

    def test_catalog_commit_and_disable_finish_without_deadlock_or_stale_targets(self):
        self._refresh_while_retiring(delete=False)

    def test_catalog_commit_and_delete_finish_without_deadlock_or_resurrection(self):
        self._refresh_while_retiring(delete=True)

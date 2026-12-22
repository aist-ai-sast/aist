"""Migration 0079 gives every API token without an expiry one a year away, and leaves set expiries alone."""
from __future__ import annotations

from datetime import timedelta

from django.utils import timezone

from aist.test.migration_state import HistoricalMigrationTestCase, seed_historical_organization


class ApiTokenMaxLifetimeMigrationTests(HistoricalMigrationTestCase):
    migrate_from = [("aist", "0078_vpn_tls_key_type")]
    migrate_to = [("aist", "0079_api_token_max_lifetime")]

    def prepare(self, old_apps):
        user = old_apps.get_model("auth", "User").objects.create(username="token-lifetime-migration")
        organization = seed_historical_organization(old_apps, "token-lifetime-migration")
        token_model = old_apps.get_model("aist", "AISTApiToken")
        self.set_expiry = timezone.now() + timedelta(days=30)
        common = {"user": user, "organization": organization, "secret_hash": "x", "last4": "abcd"}
        self.unexpiring_id = token_model.objects.create(name="forever", public_id="forever", **common).pk
        self.expiring_id = token_model.objects.create(
            name="soon", public_id="soon", expires_at=self.set_expiry, **common,
        ).pk
        self.migrated_after = timezone.now()

    def test_a_token_without_expiry_expires_a_year_after_the_migration(self):
        token_model = self.apps.get_model("aist", "AISTApiToken")
        expires_at = token_model.objects.get(pk=self.unexpiring_id).expires_at
        self.assertGreaterEqual(expires_at, self.migrated_after + timedelta(days=365))
        self.assertLessEqual(expires_at, timezone.now() + timedelta(days=365))

    def test_a_token_with_an_expiry_keeps_it(self):
        token_model = self.apps.get_model("aist", "AISTApiToken")
        self.assertEqual(token_model.objects.get(pk=self.expiring_id).expires_at, self.set_expiry)

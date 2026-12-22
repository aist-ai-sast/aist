"""Migration 0078 stores tls-auth for every VPN secret whose key type is blank or undeclared, and keeps the declared ones."""
from __future__ import annotations

from aist.test.migration_state import HistoricalMigrationTestCase

STORED_TO_MIGRATED = {
    "": "tls-auth",
    "tls-crypt": "tls-crypt",
    "tls-crypt-v2": "tls-crypt-v2",
    "junk": "tls-auth",
}


class VpnTlsKeyTypeMigrationTests(HistoricalMigrationTestCase):
    migrate_from = [("aist", "0077_unified_invitations")]
    migrate_to = [("aist", "0078_vpn_tls_key_type")]

    def prepare(self, old_apps):
        organization = old_apps.get_model("aist", "Organization").objects.create(name="tls-key-type-migration")
        integration_model = old_apps.get_model("aist", "OrgIntegration")
        secret_model = old_apps.get_model("aist", "OrgIntegrationVPNSecret")
        self.secret_ids = {}
        for stored in STORED_TO_MIGRATED:
            integration = integration_model.objects.create(
                organization=organization, integration_type="VPN", name=f"vpn-{stored or 'blank'}",
            )
            secret = secret_model.objects.create(integration=integration, tls_key_type=stored)
            self.secret_ids[stored] = secret.pk

    def test_every_secret_holds_a_declared_key_type_and_declared_ones_are_kept(self):
        secret_model = self.apps.get_model("aist", "OrgIntegrationVPNSecret")
        for stored, expected in STORED_TO_MIGRATED.items():
            with self.subTest(stored=stored):
                self.assertEqual(secret_model.objects.get(pk=self.secret_ids[stored]).tls_key_type, expected)

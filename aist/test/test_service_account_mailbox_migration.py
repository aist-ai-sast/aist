"""Migration 0081 clears the internal service account's nonexistent address, and no other address."""
from __future__ import annotations

from aist.test.migration_state import HistoricalMigrationTestCase


class ServiceAccountMailboxMigrationTests(HistoricalMigrationTestCase):
    migrate_from = [("aist", "0080_invitation_declined")]
    migrate_to = [("aist", "0081_service_account_without_mailbox")]

    def prepare(self, old_apps):
        users = old_apps.get_model("auth", "User").objects
        users.filter(username="aist-service").delete()
        self.service_id = users.create(username="aist-service", email="aist-service@internal.local").pk
        self.person_id = users.create(username="mailbox-migration", email="person@example.test").pk

    def test_only_the_nonexistent_address_is_cleared(self):
        users = self.apps.get_model("auth", "User").objects
        self.assertEqual(users.get(pk=self.service_id).email, "")
        self.assertEqual(users.get(pk=self.person_id).email, "person@example.test")

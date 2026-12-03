"""A project with an imported finding for history integration scenarios."""
from aist.models import Organization
from aist.test.pipeline_execution_helpers import make_test_with_finding
from aist.test.test_api import AISTApiBase


class HistoryFixtureBase(AISTApiBase):
    def setUp(self):
        super().setUp()
        self.org = Organization.objects.create(name="History", product_type=self.prod_type)
        self.test, self.finding = make_test_with_finding(self.product, self.user)

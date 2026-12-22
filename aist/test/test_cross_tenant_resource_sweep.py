"""
Every registered resource, swept for cross-tenant leakage.

For each resource in ``RESOURCE_GETTERS``, at every named ``Action``, a member of one
organization sees its own row and none of another organization's.

Driven by the registry: a resource added to ``RESOURCE_GETTERS`` without a fixture here
fails ``test_every_registered_resource_is_covered``, and each pair also asserts "owner
sees its own", so a fixture that builds nothing fails rather than passing vacuously.
"""
from __future__ import annotations

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from dojo.authorization.roles_permissions import Roles
from dojo.models import (
    Engagement,
    Finding,
    Product,
    Product_Type,
    Product_Type_Member,
    Role,
    SLA_Configuration,
    Test,
    Test_Type,
)

from aist.authz.policy import RESOURCE_GETTERS, Action, ResourceActions, queryset_for_action
from aist.models import (
    AISTApiToken,
    AISTLaunchConfigAction,
    AISTPipeline,
    AISTProject,
    AISTProjectLaunchConfig,
    AISTProjectVersion,
    ApiTokenScope,
    DastProjectBinding,
    DastTarget,
    DastTargetOnboarding,
    DastTargetOnboardingCommand,
    LaunchSchedule,
    Organization,
    OrgIntegration,
    OrgIntegrationType,
    PipelineLaunchRequest,
    WorkItemProvider,
)

User = get_user_model()


class Tenant:

    """One organization with a full object graph, so every resource has a real row."""

    def __init__(self, label: str, sla: SLA_Configuration):
        self.label = label
        self.product_type = Product_Type.objects.create(name=label)
        self.organization = Organization.objects.create(name=label, product_type=self.product_type)
        self.product = Product.objects.create(
            name=label, description="d", prod_type=self.product_type,
            sla_configuration_id=sla.id,
        )
        self.project = AISTProject.objects.create(
            product=self.product, supported_languages=["python"], compilable=False, profile={},
        )
        self.version = AISTProjectVersion.objects.create(project=self.project, version="main")
        # A SAST row must carry its effective version to satisfy
        # the aist_pipeline_execution_source_valid check constraint.
        self.pipeline = AISTPipeline.objects.create(
            id=f"pipe-{label}", project=self.project, project_version=self.version,
        )
        self.launch_config = AISTProjectLaunchConfig.objects.create(
            project=self.project, name=f"cfg-{label}",
        )
        self.launch_config_action = AISTLaunchConfigAction.objects.create(
            launch_config=self.launch_config, trigger_status="FINISHED", action_type="NOTIFY",
        )
        self.schedule = LaunchSchedule.objects.create(
            launch_config=self.launch_config, cron_expression="0 0 * * *",
        )
        self.launch_request = PipelineLaunchRequest.objects.create(project=self.project)
        # A tenant-administered type: the sweep checks every action, writes included.
        self.org_integration = OrgIntegration.objects.create(
            organization=self.organization, integration_type=OrgIntegrationType.GITLAB, name=f"int-{label}",
        )
        self.dast_integration = OrgIntegration.objects.create(
            organization=self.organization, integration_type=OrgIntegrationType.DAST, name=f"dast-{label}",
        )
        self.work_item_provider = WorkItemProvider.objects.create(
            organization=self.organization, provider_type="JIRA", name=f"wip-{label}",
        )
        self.dast_target = DastTarget.objects.create(
            integration=self.dast_integration, provider_id=f"t-{label}",
            display_name=f"target-{label}", contract_revision="1",
            capability_revision="1", schema_digest="d", last_seen_at=timezone.now(),
        )
        self.dast_binding = DastProjectBinding.objects.create(
            project=self.project, target=self.dast_target,
        )
        self.dast_onboarding = DastTargetOnboarding.objects.create(
            project=self.project, integration=self.dast_integration,
        )
        self.dast_onboarding_command = DastTargetOnboardingCommand.objects.create(
            task=self.dast_onboarding, action="attach", descriptor_digest="descriptor",
        )
        self.engagement = Engagement.objects.create(
            name=f"eng-{label}", target_start=timezone.now(), target_end=timezone.now(),
            product=self.product,
        )
        test_type, _ = Test_Type.objects.get_or_create(name="Semgrep JSON Report")
        self.test = Test.objects.create(
            engagement=self.engagement, test_type=test_type,
            target_start=timezone.now(), target_end=timezone.now(),
        )

    def add_finding(self, reporter):
        self.finding = Finding.objects.create(
            test=self.test, title=f"f-{self.label}", severity="High",
            description="d", numerical_severity="S1", date=timezone.now(), reporter=reporter,
        )
        return self.finding

    def owned(self) -> dict:
        """The row of each registered resource that belongs to this tenant."""
        return {
            Product: self.product,
            AISTProject: self.project,
            AISTProjectVersion: self.version,
            DastProjectBinding: self.dast_binding,
            DastTargetOnboarding: self.dast_onboarding,
            DastTargetOnboardingCommand: self.dast_onboarding_command,
            AISTPipeline: self.pipeline,
            AISTProjectLaunchConfig: self.launch_config,
            AISTLaunchConfigAction: self.launch_config_action,
            LaunchSchedule: self.schedule,
            PipelineLaunchRequest: self.launch_request,
            Finding: self.finding,
            Test: self.test,
            Engagement: self.engagement,
            Organization: self.organization,
            OrgIntegration: self.org_integration,
            WorkItemProvider: self.work_item_provider,
        }


class CrossTenantResourceSweepTests(TestCase):
    def setUp(self):
        sla = SLA_Configuration.objects.create(name="SLA")
        self.owner_role, _ = Role.objects.get_or_create(id=Roles.Owner, defaults={"name": "Owner"})
        self.alpha = Tenant("alpha", sla)
        self.beta = Tenant("beta", sla)

        self.alpha_owner = self._owner_of(self.alpha, "alpha_owner")
        self.beta_owner = self._owner_of(self.beta, "beta_owner")
        self.alpha.add_finding(self.alpha_owner)
        self.beta.add_finding(self.beta_owner)

    def _owner_of(self, tenant: Tenant, username: str):
        user = User.objects.create_user(username, f"{username}@example.com", "pass")
        Product_Type_Member.objects.create(
            product_type=tenant.product_type, user=user, role=self.owner_role,
        )
        return user

    def test_every_registered_resource_is_covered(self):
        """The registry drives the sweep, so a new resource cannot slip through uncovered."""
        self.assertEqual(
            set(RESOURCE_GETTERS),
            set(self.alpha.owned()),
            "A resource is registered in RESOURCE_GETTERS with no fixture in this sweep "
            "(or the other way round). Add it to Tenant.owned() so it is actually checked.",
        )

    def test_no_action_leaks_a_resource_across_organizations(self):
        for resource in RESOURCE_GETTERS:
            own = self.alpha.owned()[resource]
            foreign = self.beta.owned()[resource]
            for action in Action:
                with self.subTest(resource=resource.__name__, action=action.value):
                    visible = queryset_for_action(
                        resource=resource, action=action, user=self.alpha_owner,
                    )
                    # Owner qualifies for every action, so anything missing here is tenancy,
                    # not role — and a fixture that built nothing fails right here.
                    self.assertTrue(
                        visible.filter(pk=own.pk).exists(),
                        f"{resource.__name__}: an Owner cannot see its own organization's row",
                    )
                    self.assertFalse(
                        visible.filter(pk=foreign.pk).exists(),
                        f"{resource.__name__}: leaked another organization's row",
                    )


class PlatformAdministeredIntegrationScopeTests(TestCase):

    """Tenants read DAST and build-environment integrations; only platform administrators change them."""

    def setUp(self):
        sla = SLA_Configuration.objects.create(name="SLA")
        owner_role, _ = Role.objects.get_or_create(id=Roles.Owner, defaults={"name": "Owner"})
        self.alpha = Tenant("alpha", sla)
        self.beta = Tenant("beta", sla)
        self.alpha_build_env = OrgIntegration.objects.create(
            organization=self.alpha.organization, integration_type=OrgIntegrationType.BUILD_ENV, name="conan",
        )
        self.alpha_owner = User.objects.create_user("alpha_owner", "alpha_owner@example.com", "pass")
        Product_Type_Member.objects.create(product_type=self.alpha.product_type, user=self.alpha_owner, role=owner_role)
        self.superuser = User.objects.create_superuser("platform_admin", "platform_admin@example.com", "pass")
        self.administered = (self.alpha.dast_integration, self.alpha_build_env)

    def _visible(self, action: Action, user, integration) -> bool:
        return queryset_for_action(resource=OrgIntegration, action=action, user=user).filter(pk=integration.pk).exists()

    def test_an_owner_reads_but_cannot_manage_platform_administered_integrations(self):
        for integration in self.administered:
            with self.subTest(integration_type=integration.integration_type):
                self.assertTrue(self._visible(Action.ORG_MANAGE_READ, self.alpha_owner, integration))
                self.assertFalse(self._visible(Action.ORG_MANAGE, self.alpha_owner, integration))
        self.assertTrue(self._visible(Action.ORG_MANAGE, self.alpha_owner, self.alpha.org_integration))

    def test_a_platform_administrator_reads_and_manages_them_in_every_organization(self):
        for integration in (*self.administered, self.beta.dast_integration):
            with self.subTest(integration=integration.name):
                self.assertTrue(self._visible(Action.ORG_MANAGE_READ, self.superuser, integration))
                self.assertTrue(self._visible(Action.ORG_MANAGE, self.superuser, integration))

    def test_the_owners_integration_actions_exclude_platform_administered_rows(self):
        actions = ResourceActions.org_integrations(self.alpha_owner)

        self.assertEqual(actions.for_resource(self.alpha.org_integration.pk), [Action.ORG_MANAGE.value])
        for integration in self.administered:
            with self.subTest(integration_type=integration.integration_type):
                self.assertEqual(actions.for_resource(integration.pk), [])
        self.assertEqual(actions.for_resource(self.beta.org_integration.pk), [])

    def test_a_read_only_token_of_the_owner_manages_no_integration(self):
        token, _secret = AISTApiToken.issue(
            user=self.alpha_owner, organization=self.alpha.organization, name="ro", scope=ApiTokenScope.READ_ONLY,
        )
        actions = ResourceActions.org_integrations(token.scoped_user())

        for integration in (self.alpha.org_integration, *self.administered):
            with self.subTest(integration=integration.name):
                self.assertEqual(actions.for_resource(integration.pk), [])

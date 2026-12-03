from django import forms
from dojo.authorization.roles_permissions import Roles

from aist.api.org_integrations import OrgIntegrationSerializer
from aist.authz.policy import Action, queryset_for_action
from aist.members.service import AIST_ASSIGNABLE_ROLE_IDS
from aist.models import AISTProject, Organization, OrgIntegrationType
from aist.models.google_access import GoogleRequestStatus
from aist.models.organizations import GoogleLoginMode
from aist.sso.decisions import GoogleAccessMode, GoogleApproval, GoogleDecision


class GoogleStartForm(forms.Form):
    email = forms.EmailField(label="Google account email", max_length=254, widget=forms.EmailInput(attrs={
        "autocomplete": "email", "placeholder": "you@example.com", "autofocus": True,
    }))


class GoogleIntegrationForm(forms.Form):
    client_id = forms.CharField(label="Client ID", max_length=255)
    client_secret = forms.CharField(label="Client Secret", required=False, max_length=4096,
                                   widget=forms.PasswordInput(render_value=False),
                                   help_text="Stored encrypted. Leave blank to keep the saved secret.")
    is_active = forms.BooleanField(label="Enable this Google Auth integration", required=False, initial=True)

    def __init__(self, *args, organization, **kwargs):
        self.organization = organization
        self.integration = organization.integrations.filter(integration_type=OrgIntegrationType.GOOGLE_AUTH).first()
        if self.integration:
            kwargs["initial"] = {"client_id": self.integration.config.get("client_id", ""), "is_active": self.integration.is_active}
        super().__init__(*args, **kwargs)

    def clean(self):
        data = super().clean()
        if self.errors:
            return data
        payload = {"integration_type": OrgIntegrationType.GOOGLE_AUTH, "name": self.integration.name if self.integration else "Google sign-in",
                   "config": {"client_id": data["client_id"]}, "is_active": data["is_active"]}
        if data["client_secret"]:
            payload["secret"] = data["client_secret"]
        self.serializer = OrgIntegrationSerializer(self.integration, data=payload, partial=self.integration is not None,
                                                   context={"organization": self.organization})
        if not self.serializer.is_valid():
            for field, errors in self.serializer.errors.items():
                self.add_error({"config": "client_id", "secret": "client_secret"}.get(field), errors)
        return data

    def save(self, actor):
        extra = {"created_by": actor} if self.integration is None else {}
        return self.serializer.save(organization=self.organization, **extra)


class GoogleRequestFilterForm(forms.Form):
    status = forms.ChoiceField(required=False, choices=[("", "All statuses"), *GoogleRequestStatus.choices])
    q = forms.CharField(required=False, max_length=254, label="Email", widget=forms.TextInput(attrs={"placeholder": "Search email"}))
    page_size = forms.TypedChoiceField(
        required=False, coerce=int, empty_value=25, label="Per page",
        choices=[(size, str(size)) for size in (25, 50, 75, 100, 150)],
    )


class GoogleOrganizationForm(forms.ModelForm):
    class Meta:
        model = Organization
        fields = ("google_login_mode", "google_workspace_domains", "google_allowed_emails", "google_accept_requests")
        help_texts = {
            "google_workspace_domains": "Comma-separated Workspace domains used to route new sign-ins. Google must verify the Workspace domain after sign-in.",
            "google_allowed_emails": "Comma-separated email addresses.",
            "google_accept_requests": "Allow eligible new users to submit requests. Approval is always required.",
        }


class GooglePreparationForm(forms.Form):
    organization = forms.ModelChoiceField(queryset=Organization.objects.none(), label="Sign-in policy organization")
    confirm = forms.BooleanField(label="Require Google sign-in and revoke existing browser sessions")

    def __init__(self, *args, actor, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["organization"].queryset = queryset_for_action(
            resource=Organization, action=Action.ORG_MANAGE, user=actor,
        ).exclude(google_login_mode=GoogleLoginMode.DISABLED)


class GoogleApprovalForm(forms.Form):
    organization = forms.ModelChoiceField(queryset=Organization.objects.none(), label="Organization")
    access = forms.ChoiceField(choices=GoogleAccessMode.choices)
    role = forms.TypedChoiceField(required=False, coerce=int, empty_value=None,
                                 choices=[("", "Choose a role"), *[(value, Roles(value).name) for value in sorted(AIST_ASSIGNABLE_ROLE_IDS)]])
    projects = forms.ModelMultipleChoiceField(queryset=AISTProject.objects.none(), required=False)
    link_existing = forms.BooleanField(required=False, label="Approve linking the existing AIST account and replacing its password sign-in")

    def __init__(self, *args, actor, **kwargs):
        super().__init__(*args, **kwargs)
        for name in ("organization", "access"):
            self.fields[name].widget.attrs.update({
                "hx-post": "", "hx-trigger": "change", "hx-include": "closest form",
                "hx-vals": '{"decision":"projects"}', "hx-target": "#approval-fields",
                "hx-select": "#approval-fields", "hx-swap": "outerHTML",
                "hx-sync": "closest form:replace", "hx-indicator": "#access-loading",
            })
        self.fields["organization"].queryset = queryset_for_action(resource=Organization, action=Action.ORG_MANAGE, user=actor)
        org_id = self.data.get("organization") if self.is_bound else self.initial.get("organization")
        if str(org_id).isdigit():
            self.fields["projects"].queryset = queryset_for_action(
                resource=AISTProject, action=Action.PROJECT_OPERATE, user=actor,
            ).filter(product__prod_type__aist_organization__pk=org_id)

    def clean(self):
        data = super().clean()
        access = data.get("access")
        if access in {GoogleAccessMode.FULL, GoogleAccessMode.RESTRICTED} and data.get("role") is None:
            self.add_error("role", "Choose a role.")
        if access == GoogleAccessMode.RESTRICTED and not data.get("projects"):
            self.add_error("projects", "Choose at least one project.")
        if access == GoogleAccessMode.KEEP and not data.get("link_existing"):
            self.add_error("link_existing", "Confirm linking the existing account.")
        return data

    def approval(self) -> GoogleApproval:
        data = self.cleaned_data
        return GoogleApproval(
            organization=data["organization"], access=GoogleAccessMode(data["access"]),
            link_existing=data["link_existing"], role_id=data["role"],
            project_ids=tuple(p.pk for p in data["projects"]),
        )


class GoogleDecisionForm(forms.Form):
    decision = forms.ChoiceField(choices=GoogleDecision.choices)

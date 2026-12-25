from django import forms
from dojo.authorization.roles_permissions import Roles

from aist.api.members import AISTProjectGrantWriteSerializer
from aist.authz.members import managed_organizations
from aist.models import Organization
from aist.models.invitations import ProjectAccessGrant
from aist.models.organizations import GoogleLoginMode
from aist.roles import ASSIGNABLE_ROLES
from aist.sso.decisions import GoogleAccessMode, GoogleApproval, GoogleDecision


class GoogleStartForm(forms.Form):
    email = forms.EmailField(label="Google account email", max_length=254, widget=forms.EmailInput(attrs={
        "autocomplete": "email", "placeholder": "you@example.com", "autofocus": True,
    }))


class GoogleRequestFilterForm(forms.Form):

    """The access-requests table's page size; its filters and order are ``AccessRequestFilter``'s."""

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
    confirm = forms.BooleanField(label="Disable password sign-in, end previous sessions and revoke personal API tokens after Google connects")

    def __init__(self, *args, actor, platform=False, **kwargs):
        super().__init__(*args, **kwargs)
        if platform:
            self.fields.pop("organization")
            return
        self.fields["organization"].queryset = managed_organizations(actor).exclude(google_login_mode=GoogleLoginMode.DISABLED)


class GoogleApprovalForm(forms.Form):
    organization = forms.ModelChoiceField(queryset=Organization.objects.none(), label="Organization")
    access = forms.ChoiceField(choices=GoogleAccessMode.choices)
    role_id = forms.TypedChoiceField(required=False, coerce=int, empty_value=None,
                                 choices=[("", "Choose a role"), *[(value, Roles(value).name) for value in ASSIGNABLE_ROLES]])
    project_grants = forms.JSONField(required=False)
    link_existing = forms.BooleanField(required=False)

    def __init__(self, *args, actor, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["organization"].queryset = managed_organizations(actor)

    def clean_project_grants(self):
        serializer = AISTProjectGrantWriteSerializer(data=self.cleaned_data["project_grants"] or [], many=True)
        if not serializer.is_valid():
            msg = "Choose a valid project and role."
            raise forms.ValidationError(msg)
        return ProjectAccessGrant.from_rows(serializer.validated_data)

    def approval(self) -> GoogleApproval:
        return GoogleApproval(**self.cleaned_data)


class GoogleDecisionForm(forms.Form):
    decision = forms.ChoiceField(choices=GoogleDecision.choices)

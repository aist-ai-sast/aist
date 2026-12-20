from allauth.socialaccount.providers.google.views import oauth2_callback
from django.urls import path

from aist.sso import views
from aist.sso.decisions import EditorMode
from aist.views import user_admin

urlpatterns = [
    path("aist-admin/user/add", user_admin.user_workspace, {"mode": EditorMode.ADD}),
    path("aist-admin/user/<int:uid>", user_admin.user_card, name="admin_user_card"),
    path("aist-admin/user/<int:uid>/edit", user_admin.user_card, name="admin_user_edit"),
    path("aist-admin/user/invitations/", user_admin.user_workspace, {"mode": EditorMode.INVITATIONS}, name="admin_invitations"),
    path("aist-admin/user/invitations/data/", user_admin.platform_invitations, name="admin_invitation_data"),
    path("aist-admin/user/invitations/platform/", user_admin.platform_invitations, {"create": True}, name="admin_invite_platform"),
    path("auth/invitation/", views.accept_invitation, name="accept_invitation"),
    path("auth/google/", views.google_start, name="google_access_start"),
    path("auth/google/callback/", oauth2_callback, name="google_callback"),
    path("auth/access-request/", views.google_status, name="google_access_status"),
    path("aist-admin/user/access-requests/", views.access_requests, name="google_access_requests"),
    path("aist-admin/user/access-requests/<int:pk>/", views.review_request, name="google_access_review"),
    path("aist-admin/user/<int:uid>/google/", views.prepare_user, name="google_prepare_user"),
    path("aist-admin/user/organization-sign-in/", views.organization_policies, name="google_organization_policies"),
    path("aist-admin/user/organization-sign-in/<int:pk>/", views.organization_policy, name="google_organization_policy"),
]

from allauth.socialaccount.providers.google.views import oauth2_callback
from django.urls import path

from aist.sso import views

urlpatterns = [
    path("auth/google/", views.google_start, name="google_access_start"),
    path("auth/google/callback/", oauth2_callback, name="google_callback"),
    path("auth/access-request/", views.google_status, name="google_access_status"),
    path("aist-admin/user/access-requests/", views.access_requests, name="google_access_requests"),
    path("aist-admin/user/access-requests/<int:pk>/", views.review_request, name="google_access_review"),
    path("aist-admin/user/<int:uid>/google/", views.prepare_user, name="google_prepare_user"),
    path("aist-admin/user/organization-sign-in/", views.organization_policies, name="google_organization_policies"),
    path("aist-admin/user/organization-sign-in/<int:pk>/", views.organization_policy, name="google_organization_policy"),
]

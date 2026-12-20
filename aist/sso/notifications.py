from django.contrib.auth import get_user_model
from django.urls import reverse

from aist.members.email import send_action_email
from aist.utils.urls import public_url


def notify_request(application):
    recipients = list(get_user_model().objects.filter(is_superuser=True, is_active=True).exclude(email="").values_list("email", flat=True))
    for email in recipients:
        send_action_email(
            email, "AIST access request", heading="New access request",
            intro=f"{application.email} requested access to AIST. Review the request to assign an organization and permissions.",
            cta="Review access request", action_url=public_url(reverse("google_access_requests")),
        )


def notify_approval(user):
    send_action_email(
        user.email, "Your AIST access is approved", heading="Your AIST access is approved",
        recipient_name=user.first_name or user.username,
        intro="Your access to AIST has been approved. Use your Google account to sign in.",
        cta="Sign in with Google", action_url=public_url(reverse("google_access_start")),
    )

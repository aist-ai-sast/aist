from django.contrib.auth import get_user_model
from django.core.mail import send_mail
from django.template.loader import render_to_string
from django.urls import reverse

from aist.utils.urls import public_url


def _send_action_email(subject, recipients, context):
    send_mail(
        subject,
        render_to_string("aist/email/action.txt", context),
        None,
        recipients,
        html_message=render_to_string("aist/email/action.html", context),
    )


def notify_request(application):
    recipients = list(get_user_model().objects.filter(is_superuser=True, is_active=True).exclude(email="").values_list("email", flat=True))
    if recipients:
        _send_action_email("AIST access request", recipients, {
            "heading": "New access request",
            "intro": f"{application.email} requested access to AIST. Review the request to assign an organization and permissions.",
            "cta": "Review access request",
            "action_url": public_url(reverse("google_access_requests")),
        })


def notify_approval(user):
    _send_action_email("Your AIST access is approved", [user.email], {
        "heading": "Your AIST access is approved",
        "recipient_name": user.first_name or user.username,
        "intro": "Your access to AIST has been approved. Use your Google account to sign in.",
        "cta": "Sign in with Google",
        "action_url": public_url(reverse("google_access_start")),
    })

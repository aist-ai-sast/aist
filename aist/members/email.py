"""Account notifications. Invitation and password reset credentials never overlap."""
from django.contrib.auth.tokens import default_token_generator
from django.core.mail import EmailMultiAlternatives
from django.template.loader import render_to_string
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode
from rest_framework.exceptions import ValidationError

from aist.authz.accounts import password_reset_error
from aist.utils.urls import public_url


def send_action_email(email, subject, *, template="action", **context):
    body = render_to_string(f"aist/email/{template}.txt", context)
    message = EmailMultiAlternatives(subject=subject, body=body, to=[email])
    message.attach_alternative(render_to_string(f"aist/email/{template}.html", context), "text/html")
    if not message.send():
        msg = "The email was not sent."
        raise OSError(msg)


def send_set_password_email(user):
    error = password_reset_error(user)
    if error is not None:
        raise error
    uid = urlsafe_base64_encode(force_bytes(user.pk))
    token = default_token_generator.make_token(user)
    try:
        send_action_email(
            user.email, "Reset your AIST password", template="set_password", heading="Reset your password",
            recipient_name=user.first_name or user.username, cta="Choose a new password",
            intro="We received a request to set a new password for your AIST account.",
            action_url=public_url(f"/auth/set-password/{uid}/{token}/"),
        )
    except Exception as exc:
        msg = "Could not send the email. Check the mail server configuration."
        raise ValidationError({"email": msg}) from exc

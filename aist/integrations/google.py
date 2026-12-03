"""Google credential shape shared by integration management surfaces."""
import re

from django.core.exceptions import ValidationError


def validate_google_credentials(config, secret):
    if not isinstance(config, dict) or set(config) != {"client_id"}:
        raise ValidationError({"config": "Google Auth config must contain only client_id. Store the client secret in the secret field."})
    client_id = config["client_id"]
    if not isinstance(client_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]+\.apps\.googleusercontent\.com", client_id):
        raise ValidationError({"config": "Enter the Google Web application client ID ending in .apps.googleusercontent.com."})
    if not isinstance(secret, str) or not secret.strip():
        raise ValidationError({"secret": "A Google client secret is required."})


def probe_google(integration):
    try:
        validate_google_credentials(integration.config, integration.secret)
    except ValidationError as exc:
        return False, "; ".join(exc.messages)
    return True, "Credential format is valid. Complete Google sign-in to verify the client, audience and registered callback."

from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import make_password
from django.core.exceptions import PermissionDenied
from django.db.models import Q

from aist.models.google_access import GoogleAccountPolicy


class GooglePasswordGuard:

    """Stop Django's backend chain before any password authenticator for SSO-managed users."""

    def authenticate(self, request, username=None, password=None, **kwargs):
        if username and password is not None:
            users = get_user_model().objects.filter(Q(username=username) | Q(email__iexact=username))
            if GoogleAccountPolicy.objects.filter(user__in=users).exists():
                # Unknown identifiers are hashed by both local backends. The
                # email backend skips empty passwords; ModelBackend does not.
                for _ in range(2 if password else 1):
                    make_password(password)
                msg = "Use Google to sign in to this account."
                raise PermissionDenied(msg)

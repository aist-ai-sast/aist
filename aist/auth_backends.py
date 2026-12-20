"""Resolve a unique email first. Django handles username lookup."""
from __future__ import annotations

from django.contrib.auth import get_user_model

from aist.sso.backends import PasswordBackend

User = get_user_model()


class EmailBackend(PasswordBackend):
    def password_user(self, request, username=None, password=None, **kwargs):
        if not username or not password:
            return None
        try:
            user = User.objects.get(email__iexact=username)
        except (User.DoesNotExist, User.MultipleObjectsReturned):
            # Hash a dummy password so a nonexistent/ambiguous email takes
            # roughly as long as a real one — mirrors ModelBackend's own
            # countermeasure against timing-based user enumeration.
            User().set_password(password)
            return None
        if not user.check_password(password) or not self.user_can_authenticate(user):
            return None
        return user

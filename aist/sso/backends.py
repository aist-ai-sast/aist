from django.contrib.auth.backends import ModelBackend

from aist.authz.accounts import password_allowed


class PasswordBackend(ModelBackend):

    """Apply credential policy to the account resolved by each password backend."""

    def authenticate(self, request, username=None, password=None, **kwargs):
        user = self.password_user(request, username=username, password=password, **kwargs)
        return user if user and password_allowed(user) else None

    def password_user(self, request, **credentials):
        return super().authenticate(request, **credentials)

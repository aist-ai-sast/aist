"""Account allocation shared by all admission paths."""
from allauth.account.adapter import get_adapter
from django.contrib.auth import get_user_model
from django.db import IntegrityError, connection, transaction
from dojo.models import UserContactInfo
from rest_framework.exceptions import ValidationError

User = get_user_model()


def lock_address(email):
    """Always acquire before request, invitation, organization and user rows."""
    normalized = email.strip().lower()
    if not normalized or not connection.in_atomic_block:
        msg = "An email and an active transaction are required."
        raise ValueError(msg)
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", [normalized])
    return normalized


def account_for(email):
    accounts = list(User.objects.select_for_update().filter(email__iexact=email).order_by("pk")[:2])
    if len(accounts) > 1:
        raise ValidationError({"email": "Multiple accounts use this address. Contact a platform administrator."})
    return accounts[0] if accounts else None


def allocate_account(source, *, superuser=False):
    """Caller holds the address lock and has excluded an existing account."""
    for _attempt in range(5):
        username = get_adapter().generate_unique_username([source.email])
        try:
            with transaction.atomic():
                user = User.objects.create_user(
                    username=username, email=source.email, first_name=source.first_name, last_name=source.last_name,
                    is_superuser=superuser, is_staff=superuser,
                )
        except IntegrityError:
            continue
        UserContactInfo.objects.get_or_create(user=user)
        return user
    raise ValidationError({"email": "Could not allocate a unique username. Please retry."})

from datetime import timedelta

from django.db import migrations
from django.utils import timezone

# The lifetime in force when this migration was written; a later change of the setting does not
# change what this migration did.
MAX_LIFETIME = timedelta(days=365)


def give_unexpiring_tokens_the_maximum_lifetime(apps, schema_editor):
    """A token without an expiry keeps working for the maximum lifetime from now, then expires."""
    token_model = apps.get_model("aist", "AISTApiToken")
    token_model.objects.filter(expires_at__isnull=True).update(expires_at=timezone.now() + MAX_LIFETIME)


class Migration(migrations.Migration):

    dependencies = [
        ("aist", "0078_vpn_tls_key_type"),
    ]

    operations = [
        migrations.RunPython(give_unexpiring_tokens_the_maximum_lifetime, migrations.RunPython.noop),
    ]

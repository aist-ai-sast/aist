from django.conf import settings
from django.db import migrations


def clear_the_nonexistent_mailbox(apps, schema_editor):
    """The internal service account was created with an address nobody receives, so its mail bounced."""
    user_model = apps.get_model(settings.AUTH_USER_MODEL)
    user_model.objects.filter(username="aist-service", email="aist-service@internal.local").update(email="")


class Migration(migrations.Migration):

    dependencies = [
        ("aist", "0080_invitation_declined"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.RunPython(clear_the_nonexistent_mailbox, migrations.RunPython.noop),
    ]

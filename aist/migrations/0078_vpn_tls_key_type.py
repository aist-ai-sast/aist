from django.db import migrations, models

TLS_KEY_TYPE_CHOICES = [("tls-auth", "tls-auth"), ("tls-crypt", "tls-crypt"), ("tls-crypt-v2", "tls-crypt-v2")]


def undeclared_tls_key_type_to_tls_auth(apps, schema_editor):
    """A blank key type is read as tls-auth and no other undeclared value names a key block; store tls-auth."""
    secret_model = apps.get_model("aist", "OrgIntegrationVPNSecret")
    declared = [value for value, _label in TLS_KEY_TYPE_CHOICES]
    secret_model.objects.exclude(tls_key_type__in=declared).update(tls_key_type="tls-auth")


class Migration(migrations.Migration):

    dependencies = [
        ("aist", "0077_unified_invitations"),
    ]

    operations = [
        migrations.RunPython(undeclared_tls_key_type_to_tls_auth, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="orgintegrationvpnsecret",
            name="tls_key_type",
            field=models.CharField(choices=TLS_KEY_TYPE_CHOICES, default="tls-auth", max_length=16),
        ),
        migrations.AlterField(
            model_name="orgintegrationvpnsecretevent",
            name="tls_key_type",
            field=models.CharField(choices=TLS_KEY_TYPE_CHOICES, default="tls-auth", max_length=16),
        ),
    ]

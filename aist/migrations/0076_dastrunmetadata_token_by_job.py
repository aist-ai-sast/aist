from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("aist", "0075_google_auth_integration"),
    ]

    operations = [
        migrations.AddField(
            model_name="dastrunmetadata",
            name="token_by_job",
            field=models.JSONField(blank=True, default=None, null=True),
        ),
    ]

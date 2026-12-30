import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("aist", "0083_dast_refused_outcome"),
    ]

    operations = [
        migrations.CreateModel(
            name="AISTFindingReproduction",
            fields=[
                ("finding", models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, primary_key=True, related_name="aist_reproduction", serialize=False, to="dojo.finding")),
                ("steps", models.JSONField(blank=True, default=list, help_text="The steps that repeat the finding; empty when its report gave them as plain text.")),
                ("blocking_precondition", models.JSONField(blank=True, default=list, help_text="What was missing to verify the finding in full.")),
            ],
            options={"verbose_name": "Finding reproduction"},
        ),
    ]

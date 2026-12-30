from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("aist", "0084_finding_reproduction"),
    ]

    operations = [
        migrations.AddField(
            model_name="findingretest",
            name="addresses",
            field=models.JSONField(blank=True, default=list, help_text="What was seen at each address it was checked at."),
        ),
        migrations.RemoveField(model_name="findingretest", name="address"),
        migrations.AddConstraint(
            model_name="findingretest",
            constraint=models.UniqueConstraint(fields=("pipeline", "finding"), name="aist_one_answer_per_retest"),
        ),
    ]

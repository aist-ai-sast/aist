from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("aist", "0082_finding_retest"),
    ]

    operations = [
        migrations.AlterField(
            model_name="dastexecutionstate",
            name="outcome",
            field=models.CharField(blank=True, choices=[("RUNNING", "Running"), ("STOP_PENDING", "Remote stop pending"), ("TERMINAL", "Provider terminal"), ("CANCELLED_BEFORE_START", "Cancelled before provider start"), ("UNREACHABLE", "Provider unreachable"), ("REFUSED", "Refused by the provider")], default="", max_length=32),
        ),
    ]

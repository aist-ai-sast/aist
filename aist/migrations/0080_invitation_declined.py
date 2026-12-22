from django.db import migrations, models

INVITATION_STATUS_CHOICES = [
    ("pending", "Pending"), ("accepted", "Accepted"), ("revoked", "Revoked"), ("declined", "Declined"),
]


class Migration(migrations.Migration):

    dependencies = [
        ("aist", "0079_api_token_max_lifetime"),
    ]

    operations = [
        migrations.AlterField(
            model_name="invitation",
            name="status",
            field=models.CharField(choices=INVITATION_STATUS_CHOICES, default="pending", max_length=12),
        ),
        migrations.AlterField(
            model_name="invitationevent",
            name="status",
            field=models.CharField(choices=INVITATION_STATUS_CHOICES, default="pending", max_length=12),
        ),
    ]

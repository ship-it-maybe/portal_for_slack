from django.db import migrations, models
from django.db.models import Q


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0039_zone_description"),
    ]

    operations = [
        migrations.AlterUniqueTogether(
            name="zone",
            unique_together=set(),
        ),
        migrations.AddConstraint(
            model_name="zone",
            constraint=models.UniqueConstraint(
                fields=("team", "intake_path", "name"),
                name="uniq_zone_team_path_name",
                violation_error_message="A domain with this name already exists in this request type.",
            ),
        ),
        migrations.AddConstraint(
            model_name="zone",
            constraint=models.UniqueConstraint(
                fields=("team", "name"),
                condition=Q(intake_path__isnull=True),
                name="uniq_zone_team_legacy_name",
                violation_error_message="A legacy domain with this name already exists in this team.",
            ),
        ),
    ]

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0038_intake_breadcrumb_naming_uat"),
    ]

    operations = [
        migrations.AddField(
            model_name="zone",
            name="description",
            field=models.CharField(
                blank=True,
                default="",
                help_text="Short subtitle shown under the name in the wizard's second step.",
                max_length=255,
                verbose_name="Description",
            ),
        ),
    ]

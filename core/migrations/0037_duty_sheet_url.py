from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0036_f17_naming_uat'),
    ]

    operations = [
        migrations.AddField(
            model_name='team',
            name='duty_sheet_url',
            field=models.URLField(blank=True, default='', help_text='The link from Google Sheets «File → Share → Publish to web → CSV». The schedule is synced from it once an hour.', verbose_name='Duty schedule — Google Sheets link'),
        ),
        migrations.AlterField(
            model_name='dutyrosterentry',
            name='source',
            field=models.CharField(choices=[('manual', 'Manual'), ('gcal', 'Google Calendar sync'), ('sheet', 'Google Sheets sync')], default='manual', help_text='«Manual» rows are never touched by any sync. «Google Calendar sync» / «Google Sheets sync» rows are created/updated/deleted automatically by their own sync only — each leaves the other source (and «Manual») alone.', max_length=16, verbose_name='Source'),
        ),
    ]

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0030_alter_intakepath_is_urgent_flow'),
    ]

    operations = [
        migrations.AlterModelOptions(
            name='dutycalendar',
            options={'ordering': ['team', 'sort_order', 'id'], 'verbose_name': 'Duty: Google calendar (fallback)', 'verbose_name_plural': 'Duty: Google calendars (fallback)'},
        ),
        migrations.AlterModelOptions(
            name='dutymember',
            options={'ordering': ['team', 'display_name'], 'verbose_name': 'Duty: member', 'verbose_name_plural': 'Duty: members'},
        ),
        migrations.AlterModelOptions(
            name='dutyrosterentry',
            options={'ordering': ['team', '-date', 'role'], 'verbose_name': 'Duty: schedule entry', 'verbose_name_plural': 'Duty: schedule'},
        ),
        migrations.AlterModelOptions(
            name='intakepath',
            options={'ordering': ['team', 'sort_order', 'name'], 'verbose_name': 'Request type', 'verbose_name_plural': 'Request types'},
        ),
        migrations.AlterModelOptions(
            name='intaketemplate',
            options={'ordering': ['team', 'key'], 'verbose_name': 'Outcome reply template', 'verbose_name_plural': 'Outcome reply templates'},
        ),
        migrations.AlterField(
            model_name='intakeoutcomelog',
            name='intake_path',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='outcome_logs', to='core.intakepath', verbose_name='Request type'),
        ),
        migrations.AlterField(
            model_name='intakepath',
            name='name',
            field=models.CharField(help_text="What the user sees in step 1 of the wizard — «What's your question?». Real-life examples: «Question / consultation», «Submit a task», «Report a problem», «Idea / feature request».", max_length=128, verbose_name='Name'),
        ),
        migrations.AlterField(
            model_name='intaketemplate',
            name='key',
            field=models.SlugField(help_text='Internal label for finding it in the list, e.g. «metrics-stub», «sos-ping» — the user never sees it, only the «Text» below.', max_length=64, verbose_name='Key'),
        ),
        migrations.AlterField(
            model_name='intaketemplate',
            name='text',
            field=models.TextField(help_text='The exact reply text the user will see. Placeholders: {duty_mention}, {channel_link}, {user}. Only these three are recognized — anything else is rejected on save. Links to boards/docs go as plain text right in the template.', verbose_name='Text'),
        ),
        migrations.AlterField(
            model_name='zone',
            name='intake_path',
            field=models.ForeignKey(blank=True, help_text='Which request type (step 1 of the wizard) this domain belongs to. Empty — legacy single-level team (no wizard branching).', null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='zones', to='core.intakepath', verbose_name='Request type'),
        ),
    ]

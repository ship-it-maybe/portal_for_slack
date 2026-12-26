import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0011_remove_team_gcal_calendar_id'),
    ]

    operations = [
        migrations.AlterModelOptions(
            name='zone',
            options={'ordering': ['team', 'sort_order', 'name'], 'verbose_name': 'Домен ответственности', 'verbose_name_plural': 'Домены ответственности'},
        ),
        migrations.AlterField(
            model_name='request',
            name='zone',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='requests', to='core.zone', verbose_name='Домен ответственности'),
        ),
    ]

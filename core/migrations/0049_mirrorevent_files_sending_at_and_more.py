from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('core', '0048_alter_mirrorevent_files_status'),
    ]

    operations = [
        migrations.AddField(
            model_name='mirrorevent',
            name='files_sending_at',
            field=models.DateTimeField(blank=True, null=True, verbose_name='Files claim time (PENDING→SENDING)'),
        ),
        migrations.AddField(
            model_name='mirrorevent',
            name='text_sending_at',
            field=models.DateTimeField(blank=True, null=True, verbose_name='Text claim time (PENDING→SENDING)'),
        ),
    ]

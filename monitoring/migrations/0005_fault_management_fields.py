from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('monitoring', '0004_feeder_device_tracking_energy'),
    ]

    operations = [
        migrations.AddField(
            model_name='sensorreading',
            name='severity',
            field=models.CharField(blank=True, choices=[('critical', 'Critical'), ('major', 'Major'), ('minor', 'Minor')], max_length=20),
        ),
        migrations.AddField(
            model_name='sensorreading',
            name='cause',
            field=models.CharField(blank=True, max_length=200),
        ),
        migrations.AddField(
            model_name='sensorreading',
            name='root_cause',
            field=models.TextField(blank=True),
        ),
        migrations.AddField(
            model_name='sensorreading',
            name='corrective_action',
            field=models.TextField(blank=True),
        ),
        migrations.AddField(
            model_name='sensorreading',
            name='duration_seconds',
            field=models.FloatField(blank=True, null=True),
        ),
    ]

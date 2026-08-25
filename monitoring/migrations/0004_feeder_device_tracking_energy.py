import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('monitoring', '0003_alter_device_id_alter_sensorreading_id'),
    ]

    operations = [
        migrations.CreateModel(
            name='Feeder',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('name', models.CharField(max_length=120)),
                ('code', models.CharField(max_length=40, unique=True)),
                ('substation', models.CharField(blank=True, max_length=120)),
                ('rated_capacity_kva', models.FloatField(default=500.0)),
                ('status', models.CharField(choices=[('online', 'Online'), ('offline', 'Offline'), ('maintenance', 'Maintenance')], default='online', max_length=20)),
            ],
            options={
                'ordering': ['name'],
            },
        ),
        migrations.AddField(
            model_name='device',
            name='last_seen',
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='device',
            name='feeder',
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='devices', to='monitoring.feeder'),
        ),
        migrations.AddField(
            model_name='sensorreading',
            name='energy_kwh',
            field=models.FloatField(default=0.0),
        ),
        migrations.AddIndex(
            model_name='sensorreading',
            index=models.Index(fields=['-timestamp'], name='monitoring__timesta_5c9c4a_idx'),
        ),
        migrations.AddIndex(
            model_name='sensorreading',
            index=models.Index(fields=['fault_status', '-timestamp'], name='monitoring__fault_s_2e6c1c_idx'),
        ),
    ]

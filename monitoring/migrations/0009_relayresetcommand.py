# Generated manually for the dashboard relay-reset command audit trail.
import uuid

from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [('monitoring', '0008_alter_feeder_options')]

    operations = [
        migrations.CreateModel(
            name='RelayResetCommand',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('command_id', models.UUIDField(default=uuid.uuid4, unique=True)),
                ('status', models.CharField(choices=[('pending', 'Pending'), ('accepted', 'Accepted'), ('executed', 'Executed'), ('rejected', 'Rejected'), ('offline', 'Offline'), ('timeout', 'Timed out')], default='pending', max_length=16)),
                ('result_code', models.CharField(blank=True, max_length=80)),
                ('detail', models.CharField(blank=True, max_length=255)),
                ('relay_state', models.CharField(blank=True, max_length=32)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('acknowledged_at', models.DateTimeField(blank=True, null=True)),
                ('device', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='relay_reset_commands', to='monitoring.device')),
            ],
            options={'ordering': ['-created_at']},
        ),
    ]

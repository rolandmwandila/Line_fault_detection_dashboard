from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


WORKERS = (
    ('FW01/001', 'Roland', 'Mwandila'),
    ('FW01/002', 'Misheck', 'Banda'),
    ('FW01/003', 'Gilbert', 'Shadreck'),
)


def create_registered_workers(apps, schema_editor):
    Worker = apps.get_model('monitoring', 'Worker')
    database = schema_editor.connection.alias
    for worker_id, first_name, last_name in WORKERS:
        Worker.objects.using(database).get_or_create(
            worker_id=worker_id,
            defaults={'first_name': first_name, 'last_name': last_name},
        )


class Migration(migrations.Migration):

    dependencies = [
        ('monitoring', '0010_faultincident'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name='Worker',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('worker_id', models.CharField(max_length=20, unique=True)),
                ('first_name', models.CharField(max_length=80)),
                ('last_name', models.CharField(max_length=80)),
                ('user', models.OneToOneField(
                    blank=True,
                    null=True,
                    on_delete=django.db.models.deletion.SET_NULL,
                    related_name='worker_profile',
                    to=settings.AUTH_USER_MODEL,
                )),
            ],
            options={
                'ordering': ['worker_id'],
            },
        ),
        migrations.RunPython(create_registered_workers, migrations.RunPython.noop),
    ]

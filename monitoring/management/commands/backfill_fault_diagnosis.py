from django.core.management.base import BaseCommand

from monitoring.fault_diagnosis import diagnose_fault
from monitoring.models import SensorReading


class Command(BaseCommand):
    help = 'Populate severity, cause, root cause, and corrective action for stored fault readings.'

    def handle(self, *args, **options):
        updated = 0
        for reading in SensorReading.objects.filter(fault_status=True).iterator():
            diagnosis = diagnose_fault({
                'fault_status': reading.fault_status,
                'fault_type': reading.fault_type,
                'phase_r_voltage': reading.phase_r_voltage,
                'phase_y_voltage': reading.phase_y_voltage,
                'phase_b_voltage': reading.phase_b_voltage,
                'phase_r_current': reading.phase_r_current,
                'phase_y_current': reading.phase_y_current,
                'phase_b_current': reading.phase_b_current,
                'frequency': reading.frequency,
                'system_load': reading.system_load,
            })
            SensorReading.objects.filter(pk=reading.pk).update(**diagnosis)
            updated += 1

        self.stdout.write(self.style.SUCCESS(f'Diagnosed {updated} stored fault reading(s).'))
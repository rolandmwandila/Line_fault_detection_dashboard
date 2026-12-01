from datetime import datetime, time, timedelta

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone
from django.utils.dateparse import parse_date

from monitoring.models import Device, FaultIncident, Feeder, SensorReading


class Command(BaseCommand):
    help = 'Create reproducible sample telemetry and fault incidents for PDF reports.'

    def add_arguments(self, parser):
        parser.add_argument(
            '--date',
            help='Local report date in YYYY-MM-DD format (defaults to today).',
        )

    def handle(self, *args, **options):
        report_date = parse_date(options['date']) if options['date'] else timezone.localdate()
        if not report_date:
            raise CommandError('--date must use YYYY-MM-DD format.')

        feeder, _ = Feeder.objects.get_or_create(
            code='SAMPLE-REPORT',
            defaults={
                'name': 'Sample Report Distributor',
                'substation': 'FaultWatch Sample Substation',
            },
        )
        online_device, _ = Device.objects.get_or_create(
            identifier='sample-report-online',
            defaults={
                'name': 'Sample Online Monitor',
                'location': 'Sample North Distributor',
                'feeder': feeder,
            },
        )
        offline_device, _ = Device.objects.get_or_create(
            identifier='sample-report-offline',
            defaults={
                'name': 'Sample Offline Monitor',
                'location': 'Sample South Distributor',
                'feeder': feeder,
            },
        )
        now = timezone.now()
        online_device.last_seen = now
        online_device.save(update_fields=['last_seen'])
        offline_device.last_seen = now - timedelta(seconds=90)
        offline_device.save(update_fields=['last_seen'])

        local_day = timezone.make_aware(
            datetime.combine(report_date, time(9, 0)),
            timezone.get_current_timezone(),
        )
        sample_events = [
            (online_device, 'Line-to-ground', 'Sample North Distributor', 0, 'critical'),
            (online_device, 'Overcurrent', 'Sample North Distributor', 90, 'major'),
            (offline_device, 'Line-to-line', 'Sample South Distributor', 300, 'minor'),
        ]
        for device, fault_type, location, offset, severity in sample_events:
            timestamp = local_day + timedelta(seconds=offset)
            measurements = {
                'phase_r_voltage': 230.0,
                'phase_y_voltage': 218.0 if severity == 'critical' else 229.0,
                'phase_b_voltage': 231.0,
                'phase_r_current': 2.4,
                'phase_y_current': 2.1,
                'phase_b_current': 2.2,
                'fault_distance': 0.67,
            }
            FaultIncident.objects.get_or_create(
                device=device,
                fault_type=fault_type,
                fault_location=location,
                start_timestamp=timestamp,
                defaults={
                    'last_update_timestamp': timestamp,
                    'active': True,
                    'severity': severity,
                    'cause': 'Sample insulation and load condition',
                    'root_cause': 'Sample report data created without hardware.',
                    'measurements': measurements,
                },
            )
            SensorReading.objects.get_or_create(
                device=device,
                timestamp=timestamp,
                defaults={
                    'phase_r_voltage': measurements['phase_r_voltage'],
                    'phase_y_voltage': measurements['phase_y_voltage'],
                    'phase_b_voltage': measurements['phase_b_voltage'],
                    'phase_r_current': measurements['phase_r_current'],
                    'phase_y_current': measurements['phase_y_current'],
                    'phase_b_current': measurements['phase_b_current'],
                    'frequency': 50.0,
                    'power_factor': 0.92,
                    'active_power': 1_500.0,
                    'system_load': 42.0,
                    'energy_kwh': 0.0125,
                    'fault_status': True,
                    'fault_type': fault_type,
                    'fault_location': location,
                    'severity': severity,
                    'cause': 'Sample insulation and load condition',
                },
            )
        self.stdout.write(self.style.SUCCESS(
            f'Sample report incidents are ready for {report_date.isoformat()}.'
        ))

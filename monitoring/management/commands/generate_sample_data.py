from datetime import timedelta
import random

from django.core.management.base import BaseCommand
from django.utils import timezone

from monitoring.models import Device, Feeder, SensorReading

FEEDER_SEED = [
    {'code': 'FDR-01', 'name': 'North Industrial Feeder', 'substation': 'Substation A', 'capacity': 750.0},
    {'code': 'FDR-02', 'name': 'South Residential Feeder', 'substation': 'Substation A', 'capacity': 500.0},
    {'code': 'FDR-03', 'name': 'East Commercial Feeder', 'substation': 'Substation B', 'capacity': 630.0},
]

DEVICE_SEED = [
    {'identifier': 'esp32-01', 'name': 'Monitor Unit 1', 'location': 'Section A', 'feeder': 'FDR-01'},
    {'identifier': 'esp32-02', 'name': 'Monitor Unit 2', 'location': 'Section B', 'feeder': 'FDR-02'},
    {'identifier': 'esp32-03', 'name': 'Monitor Unit 3', 'location': 'Section C', 'feeder': 'FDR-03'},
    # Deliberately left "offline" (last_seen far in the past) to exercise
    # the offline-device KPI and status indicators.
    {'identifier': 'esp32-04', 'name': 'Monitor Unit 4', 'location': 'Section D', 'feeder': 'FDR-02'},
]


FAULT_PROFILES = [
    {
        'severity': 'critical',
        'cause': 'Insulation breakdown',
        'root_cause': 'Degraded cable insulation allowed a line-to-ground short under load.',
        'corrective_action': 'Isolate the affected segment, replace the damaged cable run, and re-test insulation resistance before re-energizing.',
    },
    {
        'severity': 'major',
        'cause': 'Sustained overload',
        'root_cause': 'Load on this feeder exceeded rated capacity during peak demand, tripping protection.',
        'corrective_action': 'Rebalance load across adjacent feeders and review demand forecasts for this section.',
    },
    {
        'severity': 'minor',
        'cause': 'Transient disturbance',
        'root_cause': 'A brief external disturbance (likely a switching transient) caused a momentary trip.',
        'corrective_action': 'No physical repair required; monitor for recurrence and log the event.',
    },
]


class Command(BaseCommand):
    help = 'Generate sample feeders, devices, and sensor readings for the dashboard.'

    def add_arguments(self, parser):
        parser.add_argument('--hours', type=int, default=6, help='How many hours of history to generate.')
        parser.add_argument('--interval', type=int, default=1, help='Minutes between samples.')

    def handle(self, *args, **options):
        hours = options['hours']
        interval = options['interval']

        feeders = {}
        for spec in FEEDER_SEED:
            feeder, _ = Feeder.objects.update_or_create(
                code=spec['code'],
                defaults={
                    'name': spec['name'],
                    'substation': spec['substation'],
                    'rated_capacity_kva': spec['capacity'],
                    'status': Feeder.STATUS_ONLINE,
                },
            )
            feeders[spec['code']] = feeder

        devices = {}
        for spec in DEVICE_SEED:
            device, _ = Device.objects.update_or_create(
                identifier=spec['identifier'],
                defaults={
                    'name': spec['name'],
                    'location': spec['location'],
                    'feeder': feeders[spec['feeder']],
                    'is_active': True,
                },
            )
            devices[spec['identifier']] = device

        now = timezone.now()
        SensorReading.objects.filter(device__in=devices.values()).delete()

        steps = int((hours * 60) / interval)
        cumulative_energy = {identifier: 0.0 for identifier in devices}

        for identifier, device in devices.items():
            for step in range(steps, -1, -1):
                timestamp = now - timedelta(minutes=step * interval)
                phase_r_voltage = random.uniform(220, 246)
                phase_y_voltage = random.uniform(218, 244)
                phase_b_voltage = random.uniform(219, 245)
                phase_r_current = random.uniform(10, 35)
                phase_y_current = random.uniform(11, 34)
                phase_b_current = random.uniform(12, 33)
                frequency = random.uniform(49.8, 50.2)
                power_factor = random.uniform(0.85, 0.99)
                active_power = random.uniform(5.0, 45.0)
                system_load = random.uniform(40.0, 90.0)
                fault_status = step > 0 and step % 90 == 0
                fault_type = random.choice(['Line-to-line', 'Line-to-ground', 'Overload']) if fault_status else ''
                fault_distance = round(random.uniform(0.2, 2.5), 2) if fault_status else None
                fault_location = device.location if fault_status else ''

                profile = random.choice(FAULT_PROFILES) if fault_status else None
                severity = profile['severity'] if profile else ''
                cause = profile['cause'] if profile else ''
                root_cause = profile['root_cause'] if profile else ''
                corrective_action = profile['corrective_action'] if profile else ''
                # The fault "cleared" on the next sample in this generator,
                # so duration is simply one sampling interval, jittered a
                # little so the fault list doesn't show identical durations.
                duration_seconds = round(interval * 60 * random.uniform(0.6, 1.8), 1) if fault_status else None

                energy_kwh = active_power * (interval / 60.0) / 1000.0
                cumulative_energy[identifier] += energy_kwh

                SensorReading.objects.create(
                    device=device,
                    phase_r_voltage=phase_r_voltage,
                    phase_y_voltage=phase_y_voltage,
                    phase_b_voltage=phase_b_voltage,
                    phase_r_current=phase_r_current,
                    phase_y_current=phase_y_current,
                    phase_b_current=phase_b_current,
                    frequency=frequency,
                    power_factor=power_factor,
                    active_power=active_power,
                    system_load=system_load,
                    energy_kwh=energy_kwh,
                    fault_status=fault_status,
                    fault_type=fault_type,
                    fault_distance=fault_distance,
                    fault_location=fault_location,
                    severity=severity,
                    cause=cause,
                    root_cause=root_cause,
                    corrective_action=corrective_action,
                    duration_seconds=duration_seconds,
                    timestamp=timestamp,
                )

        # Heartbeats: three devices "recently seen" (online), one stale (offline).
        for identifier in ('esp32-01', 'esp32-02', 'esp32-03'):
            devices[identifier].last_seen = now
            devices[identifier].save(update_fields=['last_seen'])
        devices['esp32-04'].last_seen = now - timedelta(hours=2)
        devices['esp32-04'].save(update_fields=['last_seen'])

        self.stdout.write(self.style.SUCCESS(
            f'Generated {steps + 1} readings x {len(devices)} devices across {len(feeders)} feeders.'
        ))

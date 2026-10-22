from django.utils import timezone

from rest_framework import serializers
from django.db import transaction

from .models import Device, FaultIncident, SensorReading
from .fault_diagnosis import diagnose_fault


class DeviceSerializer(serializers.ModelSerializer):
    is_online = serializers.BooleanField(read_only=True)
    feeder_code = serializers.CharField(source='feeder.code', read_only=True, default=None)

    class Meta:
        model = Device
        fields = ['id', 'name', 'identifier', 'location', 'is_active', 'feeder', 'feeder_code', 'last_seen', 'is_online']


class SensorReadingSerializer(serializers.ModelSerializer):
    device_identifier = serializers.CharField(write_only=True, default='esp32-01')
    device_name = serializers.CharField(source='device.name', read_only=True, default=None)
    # ESP32 devices do not need RTC/NTP configuration merely to report a
    # measurement. The server records receipt time when no timestamp arrives.
    timestamp = serializers.DateTimeField(required=False)

    class Meta:
        model = SensorReading
        fields = [
            'id',
            'device_identifier',
            'device',
            'device_name',
            'phase_r_voltage',
            'phase_y_voltage',
            'phase_b_voltage',
            'phase_r_current',
            'phase_y_current',
            'phase_b_current',
            'frequency',
            'power_factor',
            'active_power',
            'system_load',
            'energy_kwh',
            'fault_status',
            'fault_type',
            'fault_distance',
            'fault_location',
            'severity',
            'cause',
            'root_cause',
            'corrective_action',
            'timestamp',
        ]
        read_only_fields = [
            'id', 'device', 'energy_kwh', 'severity', 'cause', 'root_cause',
            'corrective_action',
        ]

    def create(self, validated_data):
        device_identifier = validated_data.pop('device_identifier', 'esp32-01')
        if not validated_data.get('fault_status', False):
            validated_data['fault_type'] = ''
            validated_data['fault_distance'] = None
            validated_data['fault_location'] = ''
        validated_data.update(diagnose_fault(validated_data))
        device, _ = Device.objects.get_or_create(
            identifier=device_identifier,
            defaults={'name': 'ESP32 Device', 'location': 'Primary Feeder'}
        )

        # Integrate active power over the elapsed time since this device's
        # previous reading to get an incremental energy figure (kWh).
        timestamp = validated_data.get('timestamp') or timezone.now()
        validated_data['timestamp'] = timestamp
        previous = SensorReading.objects.filter(device=device).order_by('-timestamp').first()
        energy_kwh = 0.0
        if previous:
            elapsed_hours = (timestamp - previous.timestamp).total_seconds() / 3600.0
            if 0 < elapsed_hours < 1:  # ignore stale/backfilled gaps
                active_power = validated_data.get('active_power', 0.0)
                energy_kwh = max(active_power, 0.0) * elapsed_hours / 1000.0  # W*h -> kWh

        device.last_seen = timestamp
        device.save(update_fields=['last_seen'])

        with transaction.atomic():
            device = Device.objects.select_for_update().get(pk=device.pk)
            reading = SensorReading.objects.create(device=device, energy_kwh=energy_kwh, **validated_data)
            identity = {
                'device': device,
                'fault_type': reading.fault_type or '',
                'fault_location': reading.fault_location or '',
            }
            if reading.fault_status:
                incident = FaultIncident.objects.select_for_update().filter(**identity, active=True).first()
                measurements = {key: getattr(reading, key) for key in (
                    'phase_r_voltage','phase_y_voltage','phase_b_voltage','phase_r_current',
                    'phase_y_current','phase_b_current','fault_distance')}
                if incident:
                    incident.last_update_timestamp = max(incident.last_update_timestamp, timestamp)
                    incident.measurements = measurements
                    incident.severity = reading.severity
                    incident.cause = reading.cause
                    incident.root_cause = reading.root_cause
                    incident.corrective_action = reading.corrective_action
                    incident.save()
                else:
                    FaultIncident.objects.create(**identity, start_timestamp=timestamp,
                        last_update_timestamp=timestamp, measurements=measurements,
                        severity=reading.severity, cause=reading.cause,
                        root_cause=reading.root_cause, corrective_action=reading.corrective_action)
            else:
                # A valid healthy telemetry sample is the existing clearance signal.
                # Missing/invalid submissions never reach serializer.create().
                for incident in FaultIncident.objects.select_for_update().filter(device=device, active=True):
                    incident.active = False
                    incident.end_timestamp = timestamp
                    incident.last_update_timestamp = max(incident.last_update_timestamp, timestamp)
                    incident.duration_seconds = max(0, (timestamp - incident.start_timestamp).total_seconds())
                    incident.save(update_fields=['active','end_timestamp','last_update_timestamp','duration_seconds'])
            return reading

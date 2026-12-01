import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone

# A device is considered "offline" if we haven't heard from it within this window.
# Telemetry is posted every 30 seconds, so allow a missed post before marking
# the device offline.
DEVICE_OFFLINE_THRESHOLD_SECONDS = 75


class Worker(models.Model):
    worker_id = models.CharField(max_length=20, unique=True)
    first_name = models.CharField(max_length=80)
    last_name = models.CharField(max_length=80)
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name='worker_profile',
    )

    class Meta:
        ordering = ['worker_id']

    def __str__(self):
        return f'{self.worker_id} - {self.first_name} {self.last_name}'


class Feeder(models.Model):
    """A distribution feeder / line segment that one or more devices report on."""

    STATUS_ONLINE = 'online'
    STATUS_OFFLINE = 'offline'
    STATUS_MAINTENANCE = 'maintenance'
    STATUS_CHOICES = [
        (STATUS_ONLINE, 'Online'),
        (STATUS_OFFLINE, 'Offline'),
        (STATUS_MAINTENANCE, 'Maintenance'),
    ]

    name = models.CharField(max_length=120)
    code = models.CharField(max_length=40, unique=True)
    substation = models.CharField(max_length=120, blank=True)
    rated_capacity_kva = models.FloatField(default=500.0)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_ONLINE)

    class Meta:
        ordering = ['name']
        verbose_name = 'Tap_source'
        verbose_name_plural = 'Tap_source'

    def __str__(self):
        return f'{self.code} - {self.name}'


class Device(models.Model):
    name = models.CharField(max_length=120)
    identifier = models.CharField(max_length=120, unique=True)
    location = models.CharField(max_length=120, blank=True)
    is_active = models.BooleanField(default=True)
    feeder = models.ForeignKey(
        Feeder, on_delete=models.SET_NULL, null=True, blank=True, related_name='devices'
    )
    last_seen = models.DateTimeField(null=True, blank=True)

    def __str__(self):
        return self.name

    @property
    def is_online(self):
        if not self.is_active or not self.last_seen:
            return False
        age = (timezone.now() - self.last_seen).total_seconds()
        return age <= DEVICE_OFFLINE_THRESHOLD_SECONDS


class SensorReading(models.Model):
    SEVERITY_CRITICAL = 'critical'
    SEVERITY_MAJOR = 'major'
    SEVERITY_MINOR = 'minor'
    SEVERITY_CHOICES = [
        (SEVERITY_CRITICAL, 'Critical'),
        (SEVERITY_MAJOR, 'Major'),
        (SEVERITY_MINOR, 'Minor'),
    ]

    device = models.ForeignKey(Device, on_delete=models.CASCADE, related_name='readings')
    phase_r_voltage = models.FloatField()
    phase_y_voltage = models.FloatField()
    phase_b_voltage = models.FloatField()
    phase_r_current = models.FloatField()
    phase_y_current = models.FloatField()
    phase_b_current = models.FloatField()
    frequency = models.FloatField()
    power_factor = models.FloatField()
    active_power = models.FloatField()
    system_load = models.FloatField()
    # Energy consumed since the previous reading for this device, in kWh.
    # Populated by integrating active_power over the sampling interval.
    energy_kwh = models.FloatField(default=0.0)
    fault_status = models.BooleanField(default=False)
    fault_type = models.CharField(max_length=120, blank=True)
    fault_distance = models.FloatField(null=True, blank=True)
    fault_location = models.CharField(max_length=120, blank=True)
    # Fault management fields (Phase 3). Only meaningful when fault_status
    # is True; left blank/null otherwise.
    severity = models.CharField(max_length=20, choices=SEVERITY_CHOICES, blank=True)
    cause = models.CharField(max_length=200, blank=True)
    root_cause = models.TextField(blank=True)
    corrective_action = models.TextField(blank=True)
    # How long the fault persisted, in seconds. Populated once the fault
    # clears; null while still active or for non-fault readings. Live
    # ingestion doesn't compute this yet (would need a "fault cleared"
    # event to close it out) — sample data fills it in directly.
    duration_seconds = models.FloatField(null=True, blank=True)
    timestamp = models.DateTimeField()

    class Meta:
        ordering = ['-timestamp']
        indexes = [
            models.Index(fields=['-timestamp']),
            models.Index(fields=['fault_status', '-timestamp']),
        ]

    def __str__(self):
        return f"Reading {self.id} @ {self.timestamp:%Y-%m-%d %H:%M:%S}"

    @property
    def fault_id(self):
        """Human-readable fault identifier used throughout the UI/exports."""
        return f'FLT-{self.id:05d}'


class FaultIncident(models.Model):
    """One lifecycle record per continuous fault on a device/location/type."""
    incident_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    device = models.ForeignKey(Device, on_delete=models.CASCADE, related_name='fault_incidents')
    fault_type = models.CharField(max_length=120, blank=True)
    fault_location = models.CharField(max_length=120, blank=True)
    start_timestamp = models.DateTimeField()
    last_update_timestamp = models.DateTimeField()
    end_timestamp = models.DateTimeField(null=True, blank=True)
    active = models.BooleanField(default=True)
    measurements = models.JSONField(default=dict)
    severity = models.CharField(max_length=20, blank=True)
    cause = models.CharField(max_length=200, blank=True)
    root_cause = models.TextField(blank=True)
    corrective_action = models.TextField(blank=True)
    duration_seconds = models.FloatField(null=True, blank=True)

    class Meta:
        ordering = ['-start_timestamp']
        constraints = [models.UniqueConstraint(fields=['device', 'fault_type', 'fault_location'], condition=models.Q(active=True), name='one_active_fault_per_device_type_location')]

    @property
    def pk(self):
        return self.id

    @property
    def timestamp(self):
        return self.start_timestamp

    @property
    def fault_status(self):
        return self.active

    @property
    def fault_id(self):
        return f'FLT-{str(self.incident_id)[:8].upper()}'

    def __getattr__(self, name):
        if name in {'phase_r_voltage','phase_y_voltage','phase_b_voltage','phase_r_current','phase_y_current','phase_b_current','fault_distance'}:
            return self.measurements.get(name)
        raise AttributeError(name)

    def get_severity_display(self):
        return dict(SensorReading.SEVERITY_CHOICES).get(self.severity, self.severity)


class RelayResetCommand(models.Model):
    """An auditable dashboard request and the ESP32 acknowledgement for it."""

    STATUS_PENDING = 'pending'
    STATUS_ACCEPTED = 'accepted'
    STATUS_EXECUTED = 'executed'
    STATUS_REJECTED = 'rejected'
    STATUS_OFFLINE = 'offline'
    STATUS_TIMEOUT = 'timeout'
    STATUS_CHOICES = [
        (STATUS_PENDING, 'Pending'), (STATUS_ACCEPTED, 'Accepted'),
        (STATUS_EXECUTED, 'Executed'), (STATUS_REJECTED, 'Rejected'),
        (STATUS_OFFLINE, 'Offline'), (STATUS_TIMEOUT, 'Timed out'),
    ]

    command_id = models.UUIDField(default=uuid.uuid4, unique=True)
    device = models.ForeignKey(Device, on_delete=models.CASCADE, related_name='relay_reset_commands')
    status = models.CharField(max_length=16, choices=STATUS_CHOICES, default=STATUS_PENDING)
    result_code = models.CharField(max_length=80, blank=True)
    detail = models.CharField(max_length=255, blank=True)
    relay_state = models.CharField(max_length=32, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    acknowledged_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-created_at']

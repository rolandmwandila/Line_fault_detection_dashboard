from django.contrib import admin

from .models import Device, Feeder, SensorReading


@admin.register(Feeder)
class FeederAdmin(admin.ModelAdmin):
    list_display = ('code', 'name', 'substation', 'status', 'rated_capacity_kva')
    search_fields = ('code', 'name', 'substation')
    list_filter = ('status',)


@admin.register(Device)
class DeviceAdmin(admin.ModelAdmin):
    list_display = ('name', 'identifier', 'feeder', 'location', 'is_active', 'last_seen', 'is_online')
    search_fields = ('name', 'identifier', 'location')
    list_filter = ('is_active', 'feeder')

    def is_online(self, obj):
        return obj.is_online
    is_online.boolean = True


@admin.register(SensorReading)
class SensorReadingAdmin(admin.ModelAdmin):
    list_display = (
        'device',
        'timestamp',
        'phase_r_voltage',
        'phase_y_voltage',
        'phase_b_voltage',
        'fault_status',
        'fault_type',
        'severity',
        'duration_seconds',
    )
    list_filter = ('fault_status', 'fault_type', 'severity', 'device')
    search_fields = ('fault_location', 'cause', 'root_cause')
    date_hierarchy = 'timestamp'

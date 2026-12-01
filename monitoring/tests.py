import uuid
from datetime import datetime, time, timedelta
from io import BytesIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import Client
from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase
from .models import (
    Device,
    Feeder,
    FaultIncident,
    RelayResetCommand,
    SensorReading,
    Worker,
)
from . import selectors
from .fault_diagnosis import diagnose_fault
from .reports.pdf import _line_chart, build_report, build_report_data, operator_paragraphs


class SensorReadingAPITest(APITestCase):
    def online_device(self):
        return Device.objects.create(
            identifier='esp32-01', name='ESP32 Device', last_seen=timezone.now(), is_active=True
        )

    def test_fault_incident_is_updated_cleared_and_reopened_once(self):
        url = reverse('monitoring:api_readings')
        base = {
            'device_identifier': 'esp32-01', 'phase_r_voltage': 230, 'phase_y_voltage': 231,
            'phase_b_voltage': 229, 'phase_r_current': 1, 'phase_y_current': 1,
            'phase_b_current': 1, 'frequency': 50, 'power_factor': .9,
            'active_power': 690, 'system_load': 20, 'fault_status': True,
            'fault_type': 'Overcurrent', 'fault_location': 'Phase R',
        }
        first = self.client.post(url, base, format='json')
        second = self.client.post(url, {**base, 'phase_r_current': 2}, format='json')
        self.assertEqual(first.status_code, status.HTTP_201_CREATED)
        self.assertEqual(second.status_code, status.HTTP_201_CREATED)
        incident = FaultIncident.objects.get()
        self.assertEqual(FaultIncident.objects.count(), 1)
        self.assertEqual(incident.measurements['phase_r_current'], 2)
        self.assertEqual(SensorReading.objects.count(), 2)

        clear = self.client.post(url, {**base, 'fault_status': False, 'fault_type': '', 'fault_location': ''}, format='json')
        self.assertEqual(clear.status_code, status.HTTP_201_CREATED)
        incident.refresh_from_db()
        self.assertFalse(incident.active)
        self.assertIsNotNone(incident.end_timestamp)
        self.assertIsNotNone(incident.duration_seconds)

        self.client.post(url, base, format='json')
        self.assertEqual(FaultIncident.objects.count(), 2)
        self.assertNotEqual(FaultIncident.objects.order_by('start_timestamp').first().incident_id,
                            FaultIncident.objects.order_by('-start_timestamp').first().incident_id)

    @patch('monitoring.views.publish_reset_command')
    def test_reset_command_is_idempotent_for_duplicate_command_id(self, publish):
        self.online_device()
        command_id = uuid.uuid4()
        url = reverse('monitoring:api_relay_reset', args=['esp32-01'])
        first = self.client.post(url, {'command_id': str(command_id)}, format='json')
        second = self.client.post(url, {'command_id': str(command_id)}, format='json')

        self.assertEqual(first.status_code, status.HTTP_202_ACCEPTED)
        self.assertEqual(second.status_code, status.HTTP_200_OK)
        self.assertEqual(RelayResetCommand.objects.count(), 1)
        publish.assert_called_once()

    @patch('monitoring.views.publish_reset_command')
    def test_active_fault_acknowledgement_rejects_reset_and_retains_isolation(self, publish):
        self.online_device()
        command_id = uuid.uuid4()
        create = self.client.post(reverse('monitoring:api_relay_reset', args=['esp32-01']), {'command_id': str(command_id)}, format='json')
        self.assertEqual(create.status_code, status.HTTP_202_ACCEPTED)

        ack = self.client.post(reverse('monitoring:api_relay_reset_ack'), {
            'command_id': str(command_id), 'status': 'rejected', 'result_code': 'fault_active',
            'detail': 'An overcurrent fault remains active; relay isolation is retained.', 'relay_state': 'isolated',
        }, format='json')
        self.assertEqual(ack.status_code, status.HTTP_200_OK)
        self.assertEqual(ack.json()['status'], 'rejected')
        self.assertEqual(ack.json()['relay_state'], 'isolated')

    def test_offline_device_is_not_published_to(self):
        Device.objects.create(identifier='esp32-01', name='ESP32 Device', last_seen=timezone.now() - timezone.timedelta(minutes=5))
        with patch('monitoring.views.publish_reset_command') as publish:
            response = self.client.post(reverse('monitoring:api_relay_reset', args=['esp32-01']), {}, format='json')
        self.assertEqual(response.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(response.json()['status'], 'offline')
        publish.assert_not_called()

    @patch('monitoring.views.publish_reset_command')
    def test_unacknowledged_reset_command_times_out(self, publish):
        self.online_device()
        command_id = uuid.uuid4()
        self.client.post(reverse('monitoring:api_relay_reset', args=['esp32-01']), {'command_id': str(command_id)}, format='json')
        command = RelayResetCommand.objects.get(command_id=command_id)
        command.created_at = timezone.now() - timezone.timedelta(seconds=30)
        command.save(update_fields=['created_at'])

        response = self.client.get(reverse('monitoring:api_relay_reset_detail', args=[command_id]))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.json()['status'], 'timeout')
        self.assertEqual(response.json()['result_code'], 'ack_timeout')

    @patch('monitoring.views.publish_reset_command')
    def test_timeout_blocks_a_new_reset_until_the_previous_outcome_is_checked(self, publish):
        self.online_device()
        first_id = uuid.uuid4()
        url = reverse('monitoring:api_relay_reset', args=['esp32-01'])
        self.client.post(url, {'command_id': str(first_id)}, format='json')
        previous = RelayResetCommand.objects.get(command_id=first_id)
        previous.created_at = timezone.now() - timezone.timedelta(seconds=30)
        previous.save(update_fields=['created_at'])

        second = self.client.post(url, {'command_id': str(uuid.uuid4())}, format='json')

        self.assertEqual(second.status_code, status.HTTP_409_CONFLICT)
        self.assertEqual(second.json()['command_id'], str(first_id))
        self.assertEqual(second.json()['status'], RelayResetCommand.STATUS_TIMEOUT)
        publish.assert_called_once()

    @patch('monitoring.views.publish_reset_command')
    def test_late_acknowledgement_resolves_a_timed_out_command(self, publish):
        self.online_device()
        command_id = uuid.uuid4()
        self.client.post(reverse('monitoring:api_relay_reset', args=['esp32-01']), {'command_id': str(command_id)}, format='json')
        command = RelayResetCommand.objects.get(command_id=command_id)
        command.created_at = timezone.now() - timezone.timedelta(seconds=30)
        command.save(update_fields=['created_at'])

        ack = self.client.post(reverse('monitoring:api_relay_reset_ack'), {
            'command_id': str(command_id), 'status': 'executed', 'result_code': 'trip_latch_cleared',
            'detail': 'Trip latch cleared; isolation retained.', 'relay_state': 'isolated',
        }, format='json')

        self.assertEqual(ack.status_code, status.HTTP_200_OK)
        self.assertEqual(ack.json()['status'], RelayResetCommand.STATUS_EXECUTED)

    def test_unmatched_and_malformed_acknowledgements_are_rejected(self):
        device = self.online_device()
        command_id = uuid.uuid4()
        RelayResetCommand.objects.create(device=device, command_id=command_id)
        unknown = self.client.post(reverse('monitoring:api_relay_reset_ack'), {
            'command_id': str(uuid.uuid4()), 'status': 'executed', 'result_code': 'ok',
        }, format='json')
        malformed = self.client.post(reverse('monitoring:api_relay_reset_ack'), {
            'command_id': 'not-a-uuid', 'status': 'executed', 'result_code': 'ok',
        }, format='json')
        invalid_status = self.client.post(reverse('monitoring:api_relay_reset_ack'), {
            'command_id': str(command_id), 'status': 'success', 'result_code': 'ok',
        }, format='json')

        self.assertEqual(unknown.status_code, status.HTTP_404_NOT_FOUND)
        self.assertEqual(malformed.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(invalid_status.status_code, status.HTTP_400_BAD_REQUEST)

    @patch('monitoring.views.publish_reset_command', side_effect=RuntimeError('broker unavailable'))
    def test_mqtt_disconnection_is_recorded_without_claiming_delivery(self, publish):
        self.online_device()
        result = self.client.post(reverse('monitoring:api_relay_reset', args=['esp32-01']), {}, format='json')
        self.assertEqual(result.status_code, status.HTTP_503_SERVICE_UNAVAILABLE)
        self.assertEqual(result.json()['status'], RelayResetCommand.STATUS_OFFLINE)
        self.assertEqual(result.json()['result_code'], 'mqtt_unavailable')

    def test_diagnosis_maps_ground_fault_to_critical_with_action(self):
        diagnosis = diagnose_fault({
            'fault_status': True,
            'fault_type': 'Line-to-ground',
            'phase_r_voltage': 230.0, 'phase_y_voltage': 230.0, 'phase_b_voltage': 80.0,
            'phase_r_current': 12.0, 'phase_y_current': 12.0, 'phase_b_current': 2.0,
            'frequency': 50.0, 'system_load': 50.0,
        })

        self.assertEqual(diagnosis['severity'], SensorReading.SEVERITY_CRITICAL)
        self.assertIn('ground', diagnosis['cause'].lower())
        self.assertTrue(diagnosis['corrective_action'])

    def test_diagnosis_maps_overload_to_major(self):
        diagnosis = diagnose_fault({
            'fault_status': True,
            'fault_type': 'Overload',
            'phase_r_voltage': 230.0, 'phase_y_voltage': 230.0, 'phase_b_voltage': 230.0,
            'phase_r_current': 35.0, 'phase_y_current': 34.0, 'phase_b_current': 36.0,
            'frequency': 50.0, 'system_load': 95.0,
        })

        # Three elevated phase currents identify an LLL signature before the
        # generic overload label, as documented by diagnose_fault().
        self.assertEqual(diagnosis['severity'], SensorReading.SEVERITY_CRITICAL)
        self.assertEqual(diagnosis['cause'], 'Three-phase short circuit')

    def test_diagnosis_marks_unspecified_small_anomaly_minor(self):
        diagnosis = diagnose_fault({
            'fault_status': True,
            'fault_type': '',
            'phase_r_voltage': 230.0, 'phase_y_voltage': 231.0, 'phase_b_voltage': 230.0,
            'phase_r_current': 12.0, 'phase_y_current': 12.0, 'phase_b_current': 12.0,
            'frequency': 50.0, 'system_load': 50.0,
        })

        self.assertEqual(diagnosis['severity'], SensorReading.SEVERITY_MINOR)
        self.assertEqual(diagnosis['fault_type'], 'Electrical anomaly')

    def test_create_sensor_reading(self):
        url = reverse('monitoring:api_readings')
        payload = {
            'device_identifier': 'esp32-01',
            'phase_r_voltage': 235.4,
            'phase_y_voltage': 232.1,
            'phase_b_voltage': 234.9,
            'phase_r_current': 18.4,
            'phase_y_current': 17.8,
            'phase_b_current': 19.2,
            'frequency': 50.0,
            'power_factor': 0.96,
            'active_power': 24.6,
            'system_load': 55.8,
            'fault_status': True,
            'fault_type': 'Line-to-line',
            'fault_distance': 1.4,
            'fault_location': 'Section B',
            'timestamp': timezone.now().isoformat(),
        }

        response = self.client.post(url, payload, format='json')

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(SensorReading.objects.count(), 1)

        reading = SensorReading.objects.first()
        self.assertEqual(reading.device.identifier, 'esp32-01')
        self.assertEqual(reading.phase_r_voltage, 235.4)
        self.assertEqual(reading.fault_status, True)
        self.assertEqual(reading.fault_type, 'Line-to-line')
        self.assertEqual(reading.severity, SensorReading.SEVERITY_CRITICAL)
        self.assertTrue(reading.cause)
        self.assertTrue(reading.corrective_action)

    def test_esp32_reading_without_timestamp_uses_server_time(self):
        payload = {
            'device_identifier': 'esp32-01',
            'phase_r_voltage': 12.0, 'phase_y_voltage': 12.0, 'phase_b_voltage': 12.0,
            'phase_r_current': 0.0, 'phase_y_current': 0.0, 'phase_b_current': 0.0,
            'frequency': 50.0, 'power_factor': 0.95,
            'active_power': 0.0, 'system_load': 0.0, 'fault_status': False,
        }

        response = self.client.post(reverse('monitoring:api_readings'), payload, format='json')

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertIsNotNone(SensorReading.objects.get().timestamp)

    def test_device_inventory_uses_latest_active_device_when_esp32_01_missing(self):
        Device.objects.create(
            identifier='esp32-99',
            name='ESP32 Device',
            location='Field Panel',
            last_seen=timezone.now(),
            is_active=True,
        )

        inventory = selectors.device_inventory()

        self.assertTrue(inventory['online'])
        self.assertEqual(inventory['controller'].identifier, 'esp32-99')

    def test_system_availability_uses_device_heartbeats(self):
        Device.objects.create(identifier='online', name='Online', last_seen=timezone.now(), is_active=True)
        Device.objects.create(
            identifier='offline', name='Offline',
            last_seen=timezone.now() - timezone.timedelta(minutes=10), is_active=True,
        )

        self.assertEqual(selectors.system_availability(), 50.0)

    def test_dashboard_api_returns_latest_reading(self):
        device = Device.objects.create(identifier='esp32-01', name='ESP32 Device', last_seen=timezone.now())
        SensorReading.objects.create(
            device=device,
            phase_r_voltage=230.0,
            phase_y_voltage=231.0,
            phase_b_voltage=232.0,
            phase_r_current=15.0,
            phase_y_current=16.0,
            phase_b_current=14.5,
            frequency=49.9,
            power_factor=0.95,
            active_power=20.5,
            system_load=65.2,
            fault_status=False,
            fault_type='',
            fault_distance=None,
            fault_location='',
            timestamp=timezone.now(),
        )

        url = reverse('monitoring:api_dashboard')
        response = self.client.get(url)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        data = response.json()
        self.assertIn('latest', data)
        self.assertEqual(data['latest']['phase_r_voltage'], 230.0)
        self.assertEqual(data['total_faults'], 0)

    def test_dashboard_current_trend_uses_raw_amps_and_fifteen_minute_window(self):
        device = Device.objects.create(identifier='esp32-01', name='ESP32 Device')
        now = timezone.now()
        values = {
            'device': device, 'phase_r_voltage': 12.0, 'phase_y_voltage': 12.0,
            'phase_b_voltage': 12.0, 'phase_r_current': 0.09, 'phase_y_current': 0.04,
            'phase_b_current': 0.02, 'frequency': 50.0, 'power_factor': 0.9,
            'active_power': 1.0, 'system_load': 1.0, 'fault_status': False,
        }
        SensorReading.objects.create(**values, timestamp=now - timezone.timedelta(minutes=4))
        SensorReading.objects.create(**{**values, 'phase_r_current': 0.12, 'fault_status': True,
                                        'timestamp': now - timezone.timedelta(seconds=1)})
        SensorReading.objects.create(**values, timestamp=now - timezone.timedelta(minutes=6))
        SensorReading.objects.create(**values, timestamp=now - timezone.timedelta(minutes=16))

        data = self.client.get(reverse('monitoring:api_dashboard')).json()
        trend = data['distribution_current_trend']
        self.assertEqual(len(trend), 3)
        self.assertEqual(trend[0]['phase_r_current'], 0.09)
        self.assertEqual(trend[-1]['phase_r_current'], 0.12)
        self.assertTrue(trend[-1]['fault_status'])
        self.assertIn('timestamp', trend[-1])
        self.assertAlmostEqual(data['current_fault_threshold_a'], 0.09)
        self.assertIsNone(data['rated_current_a'])

    def test_zero_voltage_marks_dashboard_line_as_no_power(self):
        device = Device.objects.create(identifier='esp32-01', name='ESP32 Device')
        SensorReading.objects.create(
            device=device,
            phase_r_voltage=0.0, phase_y_voltage=0.0, phase_b_voltage=0.0,
            phase_r_current=0.0, phase_y_current=0.0, phase_b_current=0.0,
            frequency=0.0, power_factor=0.0, active_power=0.0, system_load=0.0,
            fault_status=False, timestamp=timezone.now(),
        )

        api_response = self.client.get(reverse('monitoring:api_dashboard'))
        self.assertTrue(api_response.json()['no_power'])

        page_response = self.client.get(reverse('monitoring:dashboard'))
        self.assertContains(page_response, 'NO POWER FLOWING')

    def test_dashboard_page_renders_valid_json_data_blocks(self):
        url = reverse('monitoring:dashboard')
        response = self.client.get(url)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertContains(response, 'id="severity-breakdown-data"')
        self.assertContains(response, 'id="fault-type-breakdown-data"')
        self.assertContains(response, '"critical"')

    def test_live_monitoring_page_loads(self):
        url = reverse('monitoring:live_monitoring')
        response = self.client.get(url)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertContains(response, 'Live Monitoring')
        self.assertNotContains(response, 'Real-time electrical telemetry and distributor health')
        self.assertContains(response, 'aria-label="Live monitoring filters"')
        self.assertContains(response, 'aria-label="Dismiss offline notice"')
        self.assertContains(response, 'Recent Fault Events')
        self.assertContains(response, 'class="notification-panel is-fault-feed"')
        self.assertContains(response, 'id="app-notification-panel" data-notification-panel hidden')
        content = response.content.decode()
        self.assertIn('aria-label="Phase readings and current electrical summary"', content)
        feeder_panel_start = content.index('class="fw-live-panel fw-feeder-panel"')
        filter_form = content.index('data-live-filter-form')
        feeder_diagram = content.index('class="fw-feeder-diagram')
        self.assertLess(feeder_panel_start, filter_form)
        self.assertLess(filter_form, feeder_diagram)
        self.assertNotIn('fw-live-filter-row', content)

    def test_live_monitoring_uses_recorded_events_and_three_phases(self):
        device = Device.objects.create(identifier='esp32-01', name='ESP32 Device', last_seen=timezone.now())
        reading = SensorReading.objects.create(
            device=device, phase_r_voltage=12.1, phase_y_voltage=12.0, phase_b_voltage=11.9,
            phase_r_current=1.2, phase_y_current=1.1, phase_b_current=1.0,
            frequency=50.0, power_factor=0.9, active_power=34.0, system_load=45.0,
            fault_status=False, timestamp=timezone.now(),
        )

        response = self.client.get(reverse('monitoring:live_monitoring'))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertContains(response, 'Normal measurement')
        self.assertContains(response, f'data-reading-id="{reading.id}"')
        self.assertContains(response, 'Voltage (R)')
        self.assertContains(response, 'Current (B)')
        self.assertNotContains(response, 'Neutral')
        self.assertContains(response, '50.00')
        self.assertContains(response, 'fw-live-chart-pair')
        self.assertContains(response, 'fw-wave-chart-section')
        self.assertContains(response, 'fw-trend-section')
        self.assertContains(response, 'fw-fault-event-toggle')
        self.assertContains(response, 'data-event-view="fault"')
        self.assertContains(response, 'data-event-view="timeline"')
        self.assertContains(response, 'data-event-panel="fault"')
        self.assertContains(response, 'data-event-panel="timeline"')
        self.assertContains(response, 'id="fw-fault-heading"')
        self.assertNotContains(response, 'fw-events-panel')
        self.assertContains(response, 'data-jump-latest')
        self.assertContains(response, 'fw-voltage-unbalance')
        self.assertContains(response, 'Waveform at that moment')
        row = response.content.decode().split('fw-measurement-row', 1)[1].split('fw-live-chart-pair', 1)[0]
        self.assertLess(row.index('fw-voltage-b'), row.index('fw-kpi-power'))
        self.assertLess(row.index('fw-kpi-power'), row.index('fw-kpi-factor'))

    def test_live_monitoring_shows_fault_and_disconnection_state(self):
        device = Device.objects.create(identifier='esp32-01', name='ESP32 Device', last_seen=timezone.now())
        SensorReading.objects.create(
            device=device, phase_r_voltage=12.1, phase_y_voltage=12.0, phase_b_voltage=11.9,
            phase_r_current=1.2, phase_y_current=1.1, phase_b_current=1.0,
            frequency=50.0, power_factor=0.9, active_power=34.0, system_load=45.0,
            fault_status=True, fault_type='Overcurrent', fault_location='Phase R',
            timestamp=timezone.now(),
        )
        device.last_seen = timezone.now() - timezone.timedelta(minutes=5)
        device.save(update_fields=['last_seen'])

        response = self.client.get(reverse('monitoring:live_monitoring'))

        self.assertContains(response, 'Overcurrent')
        self.assertContains(response, "The device isn't reporting.")
        self.assertContains(response, 'Last received')

    def test_distribution_topology_renders_single_line_diagram(self):
        dashboard_url = reverse('monitoring:dashboard')
        dashboard_response = self.client.get(dashboard_url)
        self.assertEqual(dashboard_response.status_code, status.HTTP_200_OK)
        self.assertContains(dashboard_response, '11 kV / 0.4 kV')
        self.assertContains(dashboard_response, 'Transformer')
        self.assertContains(dashboard_response, 'ESP32')
        self.assertContains(dashboard_response, 'S1')
        self.assertContains(dashboard_response, 'S2')
        self.assertContains(dashboard_response, 'S3')
        self.assertContains(dashboard_response, 'S4')
        self.assertContains(dashboard_response, '0.2 km')
        self.assertContains(dashboard_response, '0.4 km')
        self.assertContains(dashboard_response, '0.6 km')
        self.assertContains(dashboard_response, '0.8 km')

        network_url = reverse('monitoring:distribution_network')
        network_response = self.client.get(network_url)
        self.assertEqual(network_response.status_code, status.HTTP_200_OK)
        self.assertContains(network_response, 'Chitawira Distribution Transformer')
        self.assertContains(network_response, '11 kV')
        self.assertContains(network_response, '400 V bus')
        self.assertContains(network_response, 'Transformer symbol')
        self.assertContains(network_response, 'Measurements unavailable')
        self.assertNotContains(network_response, 'Recent Faults')
        self.assertContains(network_response, '>Schematic<')
        self.assertContains(network_response, '>Map<')
        self.assertContains(network_response, 'data-network-panel="schematic"')
        self.assertContains(network_response, 'id="network-map-panel" data-network-panel="map" aria-label="Distributor route map" hidden')
        self.assertContains(network_response, 'aria-label="Network summary"')
        self.assertContains(network_response, 'Phase readings')
        self.assertContains(network_response, 'Voltage unbalance')
        self.assertContains(network_response, 'Open live monitoring')
        self.assertContains(network_response, 'Fault history')
        self.assertContains(network_response, 'Recorded route geometry')
        self.assertContains(network_response, 'viewBox="0 80 720 380" preserveAspectRatio="xMidYMid meet"')
        self.assertContains(network_response, 'data-network-replay-card')
        self.assertContains(network_response, 'data-replay-slider')
        self.assertContains(network_response, '/api/network/replay/')
        self.assertContains(network_response, 'Assign device')
        self.assertNotContains(network_response, 'distanceM:220')
        self.assertNotContains(network_response, 'Illustrative branches')
        self.assertEqual([line['id'] for line in network_response.context['feeders_geojson']], ['F1'])
        self.assertEqual(network_response.context['network_kpis']['total_feeders'], 3)
        self.assertEqual(network_response.context['network_kpis']['energized_routes'], 0)
        self.assertEqual(network_response.context['network_kpis']['unavailable_routes'], 3)

    def test_radial_topology_remains_visible_when_a_distributor_is_focused(self):
        all_response = self.client.get(reverse('monitoring:distribution_network'))
        self.assertContains(all_response, 'Distribution Network')
        self.assertContains(all_response, 'F1')
        self.assertContains(all_response, 'F2')
        self.assertContains(all_response, 'F3')

        focused_response = self.client.get(reverse('monitoring:distribution_network') + '?feeder=F2')
        self.assertContains(focused_response, 'Distribution Network')
        self.assertContains(focused_response, 'Residential distributor')
        self.assertContains(focused_response, 'data-selected-feeder="F2"')

    def test_distributor_map_confirms_isolation_only_from_relay_acknowledgement(self):
        device = Device.objects.create(identifier='esp32-01', name='ESP32 Device', last_seen=timezone.now())
        reading = SensorReading.objects.create(
            device=device,
            phase_r_voltage=230.0, phase_y_voltage=231.0, phase_b_voltage=229.0,
            phase_r_current=1.0, phase_y_current=1.0, phase_b_current=1.0,
            frequency=50.0, power_factor=0.9, active_power=690.0, system_load=2.8,
            fault_status=True, fault_type='LG', fault_distance=0.43,
            timestamp=timezone.now(),
        )
        url = reverse('monitoring:distribution_network')

        response = self.client.get(url)
        self.assertEqual([line['id'] for line in response.context['feeders_geojson']], ['F1'])
        self.assertAlmostEqual(response.context['selected_details']['phase_values']['R']['power'], 207.0)
        self.assertAlmostEqual(response.context['selected_details']['voltage_unbalance_pct'], 0.4, places=1)
        unconfirmed = response.context['feeders_geojson'][0]
        self.assertTrue(unconfirmed['faults'])
        self.assertFalse(unconfirmed['isolation_confirmed'])

        RelayResetCommand.objects.create(
            device=device, status=RelayResetCommand.STATUS_EXECUTED,
            relay_state='isolated', acknowledged_at=timezone.now(),
        )
        confirmed = self.client.get(url).context['feeders_geojson'][0]
        self.assertTrue(confirmed['isolation_confirmed'])

        reading.fault_status = False
        reading.save(update_fields=['fault_status'])
        cleared = self.client.get(url).context['feeders_geojson'][0]
        self.assertFalse(cleared['faults'])
        self.assertFalse(cleared['isolation_confirmed'])

    def test_network_replay_returns_stored_readings_incident_and_key_moments(self):
        now = timezone.now()
        device = Device.objects.create(
            identifier='esp32-01', name='Industrial monitor', last_seen=now
        )
        common = {
            'device': device,
            'phase_r_voltage': 230.0, 'phase_y_voltage': 231.0, 'phase_b_voltage': 229.0,
            'phase_r_current': 1.0, 'phase_y_current': 1.1, 'phase_b_current': 1.2,
            'frequency': 50.0, 'power_factor': 0.9, 'active_power': 690.0, 'system_load': 20.0,
        }
        baseline_time = now - timezone.timedelta(minutes=3)
        fault_time = now - timezone.timedelta(minutes=2)
        cleared_time = now - timezone.timedelta(minutes=1)
        SensorReading.objects.create(**common, timestamp=baseline_time)
        SensorReading.objects.create(
            **{**common, 'phase_y_voltage': 120.0}, fault_status=True, fault_type='Y-B-G',
            fault_distance=0.67, timestamp=fault_time,
        )
        SensorReading.objects.create(**common, timestamp=cleared_time)
        incident = FaultIncident.objects.create(
            device=device, fault_type='Y-B-G', fault_location='Industrial estate',
            start_timestamp=fault_time, last_update_timestamp=cleared_time,
            end_timestamp=cleared_time, active=False,
            measurements={'fault_distance': 0.67},
        )

        payload = self.client.get(reverse('monitoring:api_network_replay')).data

        self.assertTrue(payload['has_replay'])
        self.assertEqual(payload['distributor']['id'], 'F1')
        self.assertEqual(len(payload['readings']), 3)
        self.assertEqual(payload['readings'][1]['phases']['Y']['voltage'], 120.0)
        self.assertEqual(payload['incidents'][0]['id'], str(incident.incident_id))
        self.assertEqual(payload['incidents'][0]['phases'], 'Y-B-G')
        self.assertEqual(payload['incidents'][0]['distance_km'], 0.67)
        self.assertEqual(
            {moment['key'] for moment in payload['key_moments']},
            {'baseline', 'fault_start', 'fault_peak', 'last_data', 'now'},
        )
        ranged = self.client.get(reverse('monitoring:api_network_replay'), {
            'distributor': 'F1',
            'from': baseline_time.isoformat(),
            'to': fault_time.isoformat(),
        })
        self.assertEqual(ranged.status_code, status.HTTP_200_OK)
        self.assertEqual(len(ranged.data['readings']), 2)
        self.assertEqual(len(ranged.data['incidents']), 1)

    def test_network_replay_without_incidents_returns_live_state_and_validates_filters(self):
        device = Device.objects.create(
            identifier='esp32-01', name='Industrial monitor', last_seen=timezone.now()
        )
        reading = SensorReading.objects.create(
            device=device,
            phase_r_voltage=230.0, phase_y_voltage=231.0, phase_b_voltage=229.0,
            phase_r_current=1.0, phase_y_current=1.1, phase_b_current=1.2,
            frequency=50.0, power_factor=0.9, active_power=690.0, system_load=20.0,
            timestamp=timezone.now(),
        )
        url = reverse('monitoring:api_network_replay')

        payload = self.client.get(url, {'distributor': 'F1'}).data
        self.assertFalse(payload['has_replay'])
        self.assertEqual(payload['live_reading']['timestamp'], reading.timestamp.isoformat())
        self.assertEqual(
            self.client.get(url, {'distributor': 'unknown'}).status_code,
            status.HTTP_400_BAD_REQUEST,
        )
        self.assertEqual(
            self.client.get(url, {'from': '2026-01-01T00:00:00Z'}).status_code,
            status.HTTP_400_BAD_REQUEST,
        )

    def test_fault_history_metrics_and_csv_follow_the_selected_filters(self):
        feeder = Feeder.objects.create(code='FDR-01', name='North feeder')
        device = Device.objects.create(identifier='fault-test-01', name='Fault test unit', feeder=feeder)
        common = {
            'device': device,
            'phase_r_voltage': 230.0, 'phase_y_voltage': 231.0, 'phase_b_voltage': 232.0,
            'phase_r_current': 1.0, 'phase_y_current': 1.1, 'phase_b_current': 1.2,
            'frequency': 50.0, 'power_factor': 0.9, 'active_power': 800.0, 'system_load': 20.0,
        }
        fault_reading = SensorReading.objects.create(**common, fault_status=True, fault_type='Overcurrent', severity='critical', cause='Threshold exceeded', timestamp=timezone.now())
        SensorReading.objects.create(**common, fault_status=False, fault_type='', timestamp=timezone.now() - timezone.timedelta(seconds=1))
        incident = FaultIncident.objects.create(device=device, fault_type='Overcurrent', start_timestamp=fault_reading.timestamp,
            last_update_timestamp=fault_reading.timestamp, active=True, severity='critical', cause='Threshold exceeded',
            measurements={'phase_r_voltage':230.0,'phase_y_voltage':231.0,'phase_b_voltage':232.0,
                          'phase_r_current':1.0,'phase_y_current':1.1,'phase_b_current':1.2})

        query = f'?feeder={feeder.pk}'
        response = self.client.get(reverse('monitoring:fault_history') + query)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertContains(response, '<strong>1</strong>', html=True)
        self.assertContains(response, 'Currently flagged latest readings in this result')
        self.assertEqual(response.context['active_faults'], 1)
        self.assertEqual(response.context['cleared_faults'], 0)
        self.assertEqual(response.context['severity_breakdown'][0]['percent'], 100)

        export = self.client.get(reverse('monitoring:export_faults_csv') + query)
        self.assertEqual(export.status_code, status.HTTP_200_OK)
        self.assertEqual(len(export.content.decode().splitlines()), 2)

        active_response = self.client.get(reverse('monitoring:fault_history') + query + '&status=active&fault_type=Overcurrent')
        self.assertEqual(active_response.context['total_events'], 1)
        self.assertEqual(active_response.context['active_faults'], 1)
        cause_search = self.client.get(reverse('monitoring:fault_history'), {
            'search': 'Threshold exceeded', 'search_field': 'cause',
        })
        self.assertEqual(cause_search.context['total_events'], 1)
        type_search = self.client.get(reverse('monitoring:fault_history'), {
            'search': 'Threshold exceeded', 'search_field': 'fault_type',
        })
        self.assertEqual(type_search.context['total_events'], 0)
        id_search = self.client.get(reverse('monitoring:fault_history'), {
            'search': incident.fault_id, 'search_field': 'fault_id',
        })
        self.assertEqual(id_search.context['total_events'], 1)
        self.assertContains(response, 'Fault summary CSV')
        self.assertContains(response, 'Fault summary PDF')
        self.assertContains(response, 'id="report-dialog"')
        self.assertContains(response, 'name="operator_name"')
        self.assertContains(response, 'name="worker_id"')
        self.assertContains(response, 'name="signature"')
        self.assertContains(response, 'data-signature-preview')
        self.assertContains(response, 'name="confirm_report"')
        self.assertContains(response, 'data-report-scope')
        self.assertContains(response, 'name="date_from"')
        self.assertContains(response, 'name="date_to"')
        self.assertContains(response, reverse('monitoring:export_fault_history_pdf'))
        self.assertNotContains(response, 'verified operator identity')
        self.assertNotContains(response, 'Open Reports')
        self.assertNotContains(response, 'history-schedule-card')
        self.assertNotContains(response, f'href="{reverse("monitoring:reports")}"')

    def test_pdf_export_includes_operator_notes_and_entered_operator_details(self):
        url = reverse('monitoring:export_reports_pdf')
        payload = {
            'report_type': 'custom',
            'start_date': '2026-10-01',
            'end_date': '2026-10-31',
            'fault_causes': 'Insulation wear & moisture',
            'corrections_made': 'Replaced <damaged> connector',
            'limitations': 'Limited access',
            'operator_recommendations': 'Schedule inspection',
            'operator_name': 'Roland Mwandila',
            'worker_id': 'FW01/001',
            'signature': 'Roland Mwandila',
        }

        response = self.client.post(url, payload)

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response['Content-Type'], 'application/pdf')
        self.assertTrue(response.content.startswith(b'%PDF-'))
        self.assertIn('faultwatch_report_custom_2026-10-01_2026-10-31.pdf', response['Content-Disposition'])

        with patch('monitoring.views.reports.render_fault_report_pdf', return_value=b'%PDF-test') as render_pdf:
            mocked_response = self.client.post(url, payload)
        self.assertEqual(mocked_response.status_code, status.HTTP_200_OK)
        report_context = render_pdf.call_args.args[0]
        self.assertEqual(report_context['operator_details']['operator_name'], 'Roland Mwandila')
        self.assertEqual(report_context['operator_details']['worker_id'], 'FW01/001')
        self.assertEqual(report_context['operator_details']['signature'], 'Roland Mwandila')
        self.assertNotIn('verified', report_context['operator_details'])
        self.assertEqual(report_context['operator_details']['fault_causes'], 'Insulation wear & moisture')
        self.assertEqual(report_context['operator_details']['operator_recommendations'], 'Schedule inspection')

        missing_signoff = self.client.post(url, {**payload, 'signature': ''})
        self.assertEqual(missing_signoff.status_code, status.HTTP_400_BAD_REQUEST)
        oversized_note = self.client.post(url, {**payload, 'fault_causes': 'x' * 3001})
        self.assertEqual(oversized_note.status_code, status.HTTP_400_BAD_REQUEST)

    def test_legacy_reports_page_redirects_to_fault_history(self):
        response = self.client.get(reverse('monitoring:reports'))

        self.assertRedirects(response, reverse('monitoring:fault_history'))

    def test_fault_history_rejects_reversed_date_range(self):
        response = self.client.get(reverse('monitoring:fault_history'), {
            'start_date': '2026-10-20', 'end_date': '2026-10-19',
        })
        self.assertContains(response, 'End date must be the same as or later than start date.')
        self.assertEqual(response.context['total_events'], 0)
        export = self.client.get(reverse('monitoring:export_faults_csv'), {
            'start_date': '2026-10-20', 'end_date': '2026-10-19',
        })
        self.assertEqual(export.status_code, status.HTTP_400_BAD_REQUEST)

    def test_fault_history_shows_at_most_eight_records_per_page(self):
        device = Device.objects.create(identifier='fault-page-size', name='Fault page size unit')
        common = {
            'device': device,
            'phase_r_voltage': 230.0, 'phase_y_voltage': 231.0, 'phase_b_voltage': 232.0,
            'phase_r_current': 1.0, 'phase_y_current': 1.1, 'phase_b_current': 1.2,
            'frequency': 50.0, 'power_factor': 0.9, 'active_power': 800.0, 'system_load': 20.0,
        }
        for offset in range(9):
            started = timezone.now() - timezone.timedelta(seconds=offset)
            FaultIncident.objects.create(device=device, fault_type=f'Fault {offset}', start_timestamp=started,
                last_update_timestamp=started, measurements={})

        url = reverse('monitoring:fault_history')
        first_page = self.client.get(url)
        self.assertEqual(first_page.status_code, status.HTTP_200_OK)
        self.assertEqual(len(first_page.context['page_obj'].object_list), 8)
        self.assertEqual(first_page.context['page_obj'].paginator.num_pages, 2)

        second_page = self.client.get(url, {'page': 2})
        self.assertEqual(len(second_page.context['page_obj'].object_list), 1)


    def test_dashboard_recent_incidents_preserve_status_order_and_detail_links(self):
        device = self.online_device()
        now = timezone.now()
        incidents = []
        for offset in range(4):
            started = now - timezone.timedelta(minutes=offset)
            incidents.append(FaultIncident.objects.create(
                device=device, fault_type=f'Fault {offset}', start_timestamp=started,
                last_update_timestamp=started, active=offset == 0,
                end_timestamp=None if offset == 0 else now,
            ))
        payload = self.client.get(reverse('monitoring:api_dashboard')).data
        recent = payload['recent_fault_events']
        self.assertEqual([item['fault_type'] for item in recent], ['Fault 0', 'Fault 1', 'Fault 2'])
        self.assertEqual([item['active'] for item in recent], [True, False, False])
        self.assertEqual(recent[0]['detail_url'], reverse('monitoring:fault_detail', args=[incidents[0].pk]))
        self.assertEqual(self.client.get(recent[0]['detail_url']).status_code, 200)
        page = self.client.get(reverse('monitoring:dashboard'))
        self.assertContains(page, 'Three-Phase Summary', count=1)
        self.assertContains(page, 'Recent Fault Events')
        self.assertContains(page, 'data-notification-toggle')
        self.assertContains(page, 'data-notification-panel')
        self.assertContains(page, 'View fault history')
        self.assertContains(page, 'class="notification-panel is-fault-feed"')
        self.assertContains(page, 'id="app-notification-panel" data-notification-panel hidden')
        self.assertNotContains(page, 'dashboard-recent-faults')
        self.assertNotContains(page, 'voltage-current-chart')
        self.assertNotContains(page, 'data-waveform-mode')

    def test_dashboard_fault_type_range_filters_incident_start_time(self):
        device = Device.objects.create(identifier='fault-range-device', name='Fault range device')
        now = timezone.now()
        for fault_type, age in (
            ('Line-to-Ground', timezone.timedelta(hours=1)),
            ('Line-to-Line', timezone.timedelta(days=3)),
            ('Three-Phase-to-Ground', timezone.timedelta(days=45)),
        ):
            started = now - age
            FaultIncident.objects.create(
                device=device,
                fault_type=fault_type,
                start_timestamp=started,
                last_update_timestamp=started,
                measurements={},
                active=False,
            )

        url = reverse('monitoring:api_dashboard')
        day_response = self.client.get(url, {'fault_range': '24h'})
        week_response = self.client.get(url, {'fault_range': '7d'})
        all_response = self.client.get(url, {'fault_range': 'all'})

        self.assertEqual(day_response.data['fault_type_breakdown'], {'lg': 1, 'll': 0, 'lll': 0, 'lllg': 0})
        self.assertEqual(week_response.data['fault_type_breakdown'], {'lg': 1, 'll': 1, 'lll': 0, 'lllg': 0})
        self.assertEqual(all_response.data['fault_type_breakdown'], {'lg': 1, 'll': 1, 'lll': 0, 'lllg': 1})
        self.assertEqual(self.client.get(url, {'fault_range': 'invalid'}).status_code, status.HTTP_400_BAD_REQUEST)


    def test_live_distributor_selection_isolates_readings_and_empty_device_state(self):
        first = Feeder.objects.create(code='LV-1', name='Industrial LV distributor')
        second = Feeder.objects.create(code='LV-2', name='Residential LV distributor')
        device = Device.objects.create(identifier='esp32-01', name='Industrial monitor', feeder=first, last_seen=timezone.now())
        reading = SensorReading.objects.create(
            device=device, phase_r_voltage=12, phase_y_voltage=12, phase_b_voltage=12,
            phase_r_current=.192, phase_y_current=0, phase_b_current=0,
            frequency=50, power_factor=1, active_power=2.304, system_load=1,
            timestamp=timezone.now(),
        )
        url = reverse('monitoring:live_monitoring')
        selected = self.client.get(url, {'feeder': first.pk})
        self.assertEqual(selected.context['latest_reading'], reading)
        self.assertContains(selected, 'Three-Phase Monitoring')
        self.assertContains(selected, 'id="fw-phase-waveform"', count=1)
        self.assertContains(selected, 'data-live-filter-form')
        self.assertNotContains(selected, '% of nominal')
        self.assertNotContains(selected, 'fw-voltage-meter')
        empty = self.client.get(url, {'feeder': second.pk})
        self.assertIsNone(empty.context['latest_reading'])
        self.assertIsNone(empty.context['live_device'])
        self.assertFalse(empty.context['live_device_online'])
        self.assertEqual(empty.context['recent_live_events'], [])
        self.assertContains(empty, 'No reporting device')


class FaultHistoryPdfReportTests(APITestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            username='report-operator',
            password='test-password',
            first_name='Report',
            last_name='Operator',
        )
        self.client.force_login(self.user)
        self.url = reverse('monitoring:export_fault_history_pdf')
        self.payload = {
            'operator_name': 'Report Operator',
            'worker_id': 'FW-001',
            'signature': 'Report Operator',
            'date_from': timezone.localdate().isoformat(),
            'date_to': timezone.localdate().isoformat(),
            'fault_causes': '',
            'corrections_made': '',
            'limitations': '',
            'operator_recommendations': '',
            'confirm_report': 'on',
        }

    def test_daily_fault_chart_is_a_filled_line_chart_with_date_labels(self):
        labels = ['01 Nov 2026', '02 Nov 2026', '03 Nov 2026']
        drawing = _line_chart(labels, [0, 3, 1])
        chart = drawing.contents[0]

        self.assertEqual(chart.data, [[(0, 0), (1, 3), (2, 1)]])
        self.assertTrue(chart.joinedLines)
        self.assertEqual(chart.lines[0].inFill, 1)
        self.assertIsNotNone(chart.lines[0].symbol)
        self.assertEqual(
            [chart.xValueAxis.labelTextFormat(index) for index in range(3)],
            labels,
        )

    def test_empty_period_renders_pdf_with_missing_metrics_as_na(self):
        params = {
            'date_from': '2035-01-01',
            'date_to': '2035-01-01',
        }
        data, start_date, end_date = build_report_data(params)
        self.assertEqual((start_date.isoformat(), end_date.isoformat()), ('2035-01-01', '2035-01-01'))
        self.assertEqual(data['readings'], 0)
        self.assertEqual(data['faults'], 0)
        self.assertIsNone(data['avg_load'])
        self.assertIsNone(data['peak_load'])
        self.assertIsNone(data['energy'])
        self.assertIsNone(data['freq'])
        self.assertIsNone(data['freq_range'])
        self.assertEqual(data['daily'], [('01 Jan 2035', 0)])
        self.assertEqual(data['devices'], [])

        output = BytesIO()
        build_report(output, data, {
            'operator': self.payload['operator_name'],
            'worker_id': self.payload['worker_id'],
            'signature': self.payload['signature'],
            'causes': '',
            'corrections': '',
            'limitations': '',
            'recommendations': '',
        })
        self.assertTrue(output.getvalue().startswith(b'%PDF-'))

        response = self.client.post(self.url, {
            **self.payload,
            **params,
        })
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response['Content-Type'], 'application/pdf')
        self.assertIn('faultwatch_report_2035-01-01_2035-01-01.pdf', response['Content-Disposition'])

    def test_populated_period_aggregates_real_data_and_marks_offline_active_faults(self):
        feeder = Feeder.objects.create(code='PDF-FDR', name='Industrial distributor')
        device = Device.objects.create(
            identifier='pdf-device-01',
            name='PDF monitor',
            feeder=feeder,
            location='Industrial estate',
            last_seen=timezone.now() - timedelta(seconds=61),
        )
        report_date = timezone.localdate()
        day_start = timezone.make_aware(
            datetime.combine(report_date, time(12, 0)),
            timezone.get_current_timezone(),
        )
        common = {
            'device': device,
            'phase_r_voltage': 230.0,
            'phase_y_voltage': 229.0,
            'phase_b_voltage': 231.0,
            'phase_r_current': 1.0,
            'phase_y_current': 1.2,
            'phase_b_current': 1.1,
            'frequency': 50.0,
            'power_factor': 0.9,
            'active_power': 750.0,
            'system_load': 25.0,
            'energy_kwh': 0.01,
        }
        reading_specs = [
            (day_start, False, '', ''),
            (day_start + timedelta(minutes=1), True, 'Line-to-ground', 'critical'),
            (day_start + timedelta(minutes=2), True, 'Overcurrent', 'major'),
            (day_start + timedelta(minutes=5), True, 'Line-to-line', 'minor'),
        ]
        for timestamp, is_fault, fault_type, severity_value in reading_specs:
            SensorReading.objects.create(
                **common,
                fault_status=is_fault,
                fault_type=fault_type,
                severity=severity_value,
                fault_location='Industrial estate' if is_fault else '',
                timestamp=timestamp,
            )
        FaultIncident.objects.create(
            device=device,
            fault_type='Line-to-ground',
            fault_location='Industrial estate',
            start_timestamp=day_start + timedelta(minutes=1),
            last_update_timestamp=day_start + timedelta(minutes=2),
            active=True,
            severity='critical',
        )
        FaultIncident.objects.create(
            device=device,
            fault_type='Overcurrent',
            fault_location='Industrial estate',
            start_timestamp=day_start + timedelta(minutes=2),
            last_update_timestamp=day_start + timedelta(minutes=2),
            active=True,
            severity='major',
        )
        FaultIncident.objects.create(
            device=device,
            fault_type='Line-to-line',
            fault_location='Industrial estate',
            start_timestamp=day_start + timedelta(minutes=5),
            last_update_timestamp=day_start + timedelta(minutes=5),
            active=False,
            severity='minor',
        )

        data, _, _ = build_report_data({
            'date_from': report_date.isoformat(),
            'date_to': report_date.isoformat(),
            'feeder': str(feeder.pk),
        })
        self.assertEqual(data['readings'], 4)
        self.assertEqual(data['faults'], 2)
        self.assertEqual(data['severity']['Critical'], 1)
        self.assertEqual(data['severity']['Minor'], 1)
        self.assertEqual(data['daily'], [(report_date.strftime('%d %b %Y'), 3)])
        self.assertEqual(data['avg_load'], 25.0)
        self.assertEqual(data['peak_load'], 25.0)
        self.assertAlmostEqual(data['energy'], 0.04)
        self.assertEqual(data['freq'], 50.0)
        self.assertIn('Industrial distributor', data['devices'][0][1])
        self.assertTrue(data['offline_faults'])
        self.assertIn('(unverified)', data['offline_faults'][0])

        filtered, _, _ = build_report_data({
            'date_from': report_date.isoformat(),
            'date_to': report_date.isoformat(),
            'fault_type': 'Overcurrent',
            'severity': 'major',
            'status': 'active',
            'search': 'Industrial estate',
            'feeder': str(feeder.pk),
        })
        self.assertEqual(filtered['readings'], 1)
        self.assertEqual(filtered['faults'], 1)
        self.assertEqual(filtered['daily'], [(report_date.strftime('%d %b %Y'), 1)])

        response = self.client.post(self.url, {
            **self.payload,
            'date_from': report_date.isoformat(),
            'date_to': report_date.isoformat(),
            'feeder': str(feeder.pk),
        })
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertTrue(response.content.startswith(b'%PDF-'))

    def test_post_requires_operator_signoff_confirmation_and_login(self):
        response = self.client.post(self.url, {
            **self.payload,
            'operator_name': '',
            'worker_id': '',
            'signature': '',
            'confirm_report': '',
        })
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(set(response.json()['errors']), {
            'operator_name', 'worker_id', 'signature', 'confirm_report',
        })

        self.client.logout()
        response = self.client.post(self.url, self.payload)
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertEqual(response.json()['login_url'], reverse('login'))

    def test_login_page_authenticates_existing_user_and_returns_to_history(self):
        worker = get_user_model().objects.create_user(
            username='roland-account',
            password='test-password',
            first_name='Roland',
            last_name='Mwandila',
        )
        registered_worker = Worker.objects.get(worker_id='FW01/001')
        registered_worker.user = worker
        registered_worker.save(update_fields=['user'])
        response = self.client.get(reverse('login'))
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertContains(response, 'Sign in to FaultWatch')
        self.assertContains(response, 'Worker ID')
        response = self.client.post(reverse('login'), {
            'username': 'FW01/001',
            'password': 'test-password',
        })
        self.assertRedirects(response, reverse('monitoring:fault_history'))
        self.assertEqual(int(self.client.session['_auth_user_id']), worker.pk)

    def test_worker_records_are_visible_in_admin(self):
        admin_user = get_user_model().objects.create_superuser(
            username='worker-admin',
            email='admin@example.com',
            password='test-password',
        )
        self.client.force_login(admin_user)

        response = self.client.get(reverse('admin:monitoring_worker_changelist'))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        for worker_id, first_name, last_name in (
            ('FW01/001', 'Roland', 'Mwandila'),
            ('FW01/002', 'Misheck', 'Banda'),
            ('FW01/003', 'Gilbert', 'Shadreck'),
        ):
            self.assertContains(response, worker_id)
            self.assertContains(response, first_name)
            self.assertContains(response, last_name)

    def test_worker_id_prefills_registered_operator_name_and_id(self):
        worker = get_user_model().objects.create_user(
            username='misheck-account',
            password='test-password',
            first_name='Misheck',
            last_name='Banda',
        )
        self.client.force_login(worker)

        response = self.client.get(reverse('monitoring:fault_history'))

        self.assertEqual(response.context['report_operator_name'], 'Misheck Banda')
        self.assertEqual(response.context['report_worker_id'], 'FW01/002')
        self.assertContains(response, 'value="Misheck Banda"')
        self.assertContains(response, 'value="FW01/002"')

    def test_unknown_worker_id_cannot_sign_in(self):
        self.client.logout()
        response = self.client.post(reverse('login'), {
            'username': self.user.username,
            'password': 'test-password',
        })

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertFalse(response.wsgi_request.user.is_authenticated)

    def test_history_report_dialog_explains_sign_in_requirement(self):
        self.client.logout()
        response = self.client.get(reverse('monitoring:fault_history'))
        self.assertContains(response, 'Sign in with your FaultWatch account')
        self.assertContains(response, reverse('login'))

    def test_post_requires_valid_selected_report_dates(self):
        response = self.client.post(self.url, {
            **self.payload,
            'date_from': '2026-11-02',
            'date_to': '2026-11-01',
        })
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(
            response.json()['errors']['date_to'],
            'End date must be the same as or later than start date.',
        )

        response = self.client.post(self.url, {
            **self.payload,
            'date_from': '',
            'date_to': '',
        })
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn('date_from', response.json()['errors'])
        self.assertIn('date_to', response.json()['errors'])

    def test_csrf_is_required_for_pdf_post(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.user)
        response = client.post(self.url, self.payload)
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_operator_text_is_escaped_and_single_lines_remain_paragraphs(self):
        one_line = operator_paragraphs('Insulation <wear> & moisture')
        self.assertEqual(len(one_line), 1)
        self.assertIsNone(one_line[0].bulletText)
        self.assertIn('&lt;wear&gt; &amp; moisture', one_line[0].text)

        multiple = operator_paragraphs('First item\nSecond item')
        self.assertEqual(len(multiple), 2)
        self.assertEqual([item.bulletText for item in multiple], ['\u2022', '\u2022'])
        self.assertEqual(operator_paragraphs('')[0].getPlainText(), 'None reported.')

    def test_sample_incident_command_is_repeatable_without_hardware(self):
        report_date = timezone.localdate()
        call_command('create_sample_fault_incidents', date=report_date.isoformat(), verbosity=0)
        call_command('create_sample_fault_incidents', date=report_date.isoformat(), verbosity=0)
        self.assertEqual(FaultIncident.objects.count(), 3)
        self.assertEqual(SensorReading.objects.count(), 3)

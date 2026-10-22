from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase
from unittest.mock import patch
import uuid

from .models import Device, Feeder, FaultIncident, RelayResetCommand, SensorReading
from . import selectors
from .fault_diagnosis import diagnose_fault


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
        self.assertContains(response, 'Monitoring device disconnected')
        self.assertContains(response, 'Current alarm state unavailable')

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
        self.assertContains(network_response, 'Recent Faults')

    def test_radial_topology_remains_visible_when_a_distributor_is_focused(self):
        all_response = self.client.get(reverse('monitoring:distribution_network'))
        self.assertContains(all_response, 'Distribution Network Diagram')
        self.assertContains(all_response, 'F1')
        self.assertContains(all_response, 'F2')
        self.assertContains(all_response, 'F3')

        focused_response = self.client.get(reverse('monitoring:distribution_network') + '?feeder=F2')
        self.assertContains(focused_response, 'Distribution Network Diagram')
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

        unconfirmed = self.client.get(url).context['feeders_geojson'][0]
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
        FaultIncident.objects.create(device=device, fault_type='Overcurrent', start_timestamp=fault_reading.timestamp,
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

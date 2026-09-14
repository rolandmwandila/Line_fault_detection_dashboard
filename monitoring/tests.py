from django.urls import reverse
from django.utils import timezone
from rest_framework import status
from rest_framework.test import APITestCase

from .models import Device, SensorReading
from . import selectors


class SensorReadingAPITest(APITestCase):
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

    def test_dashboard_api_returns_latest_reading(self):
        device = Device.objects.create(identifier='esp32-01', name='ESP32 Device')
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
        self.assertContains(network_response, 'Source 1')
        self.assertContains(network_response, 'Endpoint')

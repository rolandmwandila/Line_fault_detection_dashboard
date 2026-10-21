# FaultWatch dashboard

## Connect an ESP32 over Wi-Fi

The ESP32 sends telemetry directly to the dashboard's `/api/readings/` endpoint over Wi-Fi. No USB serial bridge is needed for normal operation.

Start Django so it listens on the local network:

```powershell
.\.venv\Scripts\python.exe manage.py runserver 0.0.0.0:8000
```

Before uploading `firmware/dc_supply_esp32_s3/dc_supply_esp32_s3.ino`, set `WIFI_SSID`, `WIFI_PASSWORD`, and `DASHBOARD_API_URL`. The API URL must use the dashboard computer's LAN IPv4 address, not `localhost`; for example:

```cpp
constexpr char DASHBOARD_API_URL[] = "http://192.168.1.20:8000/api/readings/";
```

The ESP32, sensor modules, and relay module must remain on a separate regulated DC supply. Do **not** feed 12 VAC into the ESP32, its 5 V/VIN pin, or an ADC input.

The 12 VAC distribution lines are monitored separately. Use an isolated AC voltage sensor rated for the measured voltage (such as a suitably configured ZMPT101B); the former `VCC <25 V` voltage module is for DC and must not be used. Ensure every sensor output presented to an ESP32 ADC is limited to 0-3.3 V. The sketch calculates RMS values and begins in safe simulation mode; set `SIMULATE_SENSORS` to `0` only after wiring and calibrating each `VOLTAGE_CAL_*` constant against a trusted RMS meter.

Each accepted payload is stored as device `esp32-01` and appears live at `http://127.0.0.1:8000/live/`. Serial JSON remains enabled for diagnostics; the old `scripts/esp32_serial_bridge.py` is only needed if you intentionally return to USB transport.
 .\.venv\Scripts\python.exe scripts\mqtt_to_http.py --broker 192.168.1.151
 MQTT_Broker/start_mosquitto.bat

## Relay reset command path

Run the MQTT bridge while the dashboard is running. It continues to forward
telemetry and now also forwards ESP32 acknowledgements. The dashboard publishes
each Reset Relay request to `faultwatch/esp32-01/command`; acknowledgements are
received from `faultwatch/esp32-01/ack` and displayed only after Django records
them. Apply the new database migration before use:

```powershell
.\.venv\Scripts\python.exe manage.py migrate
```

Reset clears only the firmware trip latch after a current-fault check. It does
not change relay GPIOs, polarity, or energize any isolated relay. A technician
must verify the physical fault is cleared and restore isolation using the
existing approved procedure.

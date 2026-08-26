# FaultWatch dashboard

## Connect a USB ESP32

The connected board is available as **COM17** (`USB-Enhanced-SERIAL CH343`).
Start the dashboard, then run the serial bridge in a separate PowerShell:

```powershell
.\.venv\Scripts\python.exe manage.py runserver
```

```powershell
.\.venv\Scripts\python.exe scripts\esp32_serial_bridge.py --port COM17
```

The ESP32 must send one JSON object per line at 115200 baud. Single-phase
`voltage` and `current` values are supported, as are the full three-phase API
field names:

```json
{"voltage":229.8,"current":4.2,"frequency":50.0,"power_factor":0.96,"active_power":925,"system_load":18.5,"fault_status":false}
```

Each accepted message is stored as device `esp32-01` and appears live at
`http://127.0.0.1:8000/live/`. Use `--device-identifier esp32-02` to create a
separate device record, or `--baud` if the firmware uses a different rate.

The matching ESP32-S3 sketch is in
`firmware/dc_supply_esp32_s3/dc_supply_esp32_s3.ino`. It begins in safe
simulation mode; change `SIMULATE_SENSORS` to `0` only after sensors are
wired and their calibration values are set.

For an ACS712-5A and common `VCC <25 V` DC voltage-sensor board, use a
10 kOhm resistor from each module output to its ESP32 ADC pin and a 20 kOhm
resistor from that ADC pin to GND. This limits their possible 5 V output to
about 3.3 V. The S3 sketch already includes the resulting scaling.

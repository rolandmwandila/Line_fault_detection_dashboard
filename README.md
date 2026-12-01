# FaultWatch dashboard

## Connect an ESP32 over Wi-Fi

The ESP32 sends telemetry directly to the dashboard's `/api/readings/` endpoint over Wi-Fi. 

Start Django so it listens on the local network:

```powershell
.\.venv\Scripts\python.exe manage.py runserver 0.0.0.0:8000
```

Each accepted payload is stored as device `esp32-01` and appears live at `http://127.0.0.1:8000/live/`. Serial JSON remains enabled for diagnostics;

These two powershell codes are used to the send data from the eps32 to the djangoAPI  using a mqtt as an intermediate or mode of channel for information:

 .\.venv\Scripts\python.exe scripts\mqtt_to_http.py --broker 192.168.1.151
 MQTT_Broker/start_mosquitto.bat


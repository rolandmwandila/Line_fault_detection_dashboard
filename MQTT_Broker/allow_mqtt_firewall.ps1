# Run PowerShell as Administrator on the dashboard PC if ESP32 cannot reach MQTT.
New-NetFirewallRule -DisplayName "FaultWatch MQTT 1883" -Direction Inbound -Protocol TCP -LocalPort 1883 -Action Allow -Profile Private

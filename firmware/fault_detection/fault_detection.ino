#include <WiFi.h>
#include <WebServer.h>
#include <PubSubClient.h>
#include <Preferences.h>

// ---------------- Relays ----------------
const int relayR = 35, relayY = 37, relayB = 39, relayN = 40;
const int RELAY_ON = HIGH;
const int RELAY_OFF = LOW;
bool relayRTripped = false, relayYTripped = false, relayBTripped = false, relayNTripped = false;
bool protectionTripped = false;
const bool RESET_RECLOSES_RELAYS = true;

// ---------------- GSM ----------------
HardwareSerial GSM(2);
const int GSM_RX = 18;  // ESP32 RX <- modem TX
const int GSM_TX = 16;  // ESP32 TX -> modem RX
const char PHONE_NUMBER[] = "+265983202006";
const unsigned long GSM_BAUD = 115200;
bool gsmReady = false;

const int FAULT_CONFIRMATION_COUNT = 2;
int faultConfirmationCount = 0;

// ---------------- Network / MQTT ----------------
const char* DEFAULT_WIFI_SSID = "ZIWRATH";
const char* DEFAULT_WIFI_PASSWORD = "477011988";
const char* DEFAULT_DASHBOARD_HOST = "192.168.1.151";
const char* DEVICE_IDENTIFIER = "esp32-01";
const char* CONFIG_AP_SSID = "FaultWatch-Setup";
const char* CONFIG_AP_PASSWORD = "faultwatch";

Preferences preferences;
WebServer configServer(80);
WiFiClient mqttNetworkClient;
PubSubClient mqttClient(mqttNetworkClient);

String wifiSSID, wifiPassword, dashboardHost;

bool configPortalActive = false;
bool dashboardConnected = false;
unsigned long lastWiFiAttempt = 0;
unsigned long lastMQTTAttempt = 0;
const unsigned long WIFI_RETRY_INTERVAL = 10000;
const unsigned long MQTT_RETRY_INTERVAL = 10000;
const uint16_t MQTT_PORT = 1883;
const char* MQTT_TOPIC = "faultwatch/esp32-01/telemetry";
const char* MQTT_COMMAND_TOPIC = "faultwatch/esp32-01/command";
const char* MQTT_ACK_TOPIC = "faultwatch/esp32-01/ack";
const unsigned long RESET_SAMPLE_MAX_AGE_MS = 5000;

// current after an isolating relay has opened).
bool lastOvercurrentFaultActive = false;
unsigned long lastFaultSampleAt = 0;
String lastResetCommandId = "";
String lastResetStatus = "";
String lastResetResultCode = "";
String lastResetDetail = "";
String pendingResetId = "";   // reset command waiting for a fresh sensor sample

// Small offline queue; queued readings are sent first when MQTT returns.
const uint8_t OFFLINE_QUEUE_SIZE = 6;
String offlineQueue[OFFLINE_QUEUE_SIZE];
uint8_t offlineQueueCount = 0;

// ---------------- Sensor pins ----------------
const int currentPinR = 1, currentPinY = 2, currentPinB = 3, currentPinN = 4;
const int voltagePinR = 7, voltagePinY = 6, voltagePinB = 5;

// ---------------- ADC / sensor constants ----------------
const float ADC_REF = 3.3;
const int ADC_MAX = 4095;
const float ACS_R_TOP = 10000.0;
const float ACS_R_BOTTOM = 19900.0;
const float ACS_DIVIDER_GAIN = (ACS_R_TOP + ACS_R_BOTTOM) / ACS_R_BOTTOM;
const float ACS_SENSITIVITY = 0.066;
const float VCCK25_RATIO = 8.57;
const unsigned long CURRENT_MEASUREMENT_TIME_US = 200000;  // 10 cycles at 50 Hz
const unsigned long VOLTAGE_MEASUREMENT_TIME_US = 400000;
const int OVERSAMPLE_COUNT = 2;
const float MINIMUM_CURRENT = 0.05;

float offsetR = 0.0, offsetY = 0.0, offsetB = 0.0, offsetN = 0.0;
float noiseR = 0.0, noiseY = 0.0, noiseB = 0.0, noiseN = 0.0;

// ---------------- Fault calibration ----------------
const float TOTAL_LINE_LENGTH_KM = 0.8;

const float CAL_LG_SLOPE_OHM_PER_KM = 66.05;    // R-G
const float CAL_LG_INTERCEPT_OHM = 24.00;
const float CAL_LG_Y_SLOPE_OHM_PER_KM = 61.00;  // Y-G
const float CAL_LG_Y_INTERCEPT_OHM = 3.65;
const float CAL_LG_B_SLOPE_OHM_PER_KM = 47.50;  // B-G
const float CAL_LG_B_INTERCEPT_OHM = 16.00;
const float CAL_LL_SLOPE_OHM_PER_KM = 48.93;
const float CAL_LL_INTERCEPT_OHM = 0.0;
const float CAL_LLL_SLOPE_OHM_PER_KM = 47.19;
const float CAL_LLL_INTERCEPT_OHM = 0.0;

const float FAULT_CURRENT_THRESHOLD_MA = 90.0;
const float GROUND_CURRENT_THRESHOLD_MA = 50.0;
const float GROUND_CURRENT_RELEASE_MA = 35.0;      // hground flag clears below this
const float GROUND_TO_PHASE_RATIO = 0.30;          // N >= 30% of faulted-phase current counts as ground
const float GROUND_RATIO_MIN_MA = 25.0;
const float GROUND_PHASE_QUALIFY_RATIO = 0.75;     

enum FaultType { FAULT_NONE, FAULT_LG, FAULT_LL, FAULT_LLG, FAULT_LLL, FAULT_LLLG, FAULT_UNKNOWN };

struct FaultResult
{
    FaultType type;
    char typeName[6];
    char phaseName[8];
    bool phaseR;
    bool phaseY;
    bool phaseB;
    bool ground;
    int numPhases;
    float loopResistanceOhm;
    float distanceKm;
    bool valid;
};

// Fault captured at trip time; reported until the trip latch is reset.
FaultResult latchedFault;
bool haveLatchedFault = false;

// =====================================================
// CLASSIFY FAULT + ESTIMATE DISTANCE
// =====================================================

FaultResult classifyAndLocateFault(
    float currentR_mA, float currentY_mA, float currentB_mA, float currentN_mA,
    float voltageR, float voltageY, float voltageB)
{
    FaultResult result;
    memset(&result, 0, sizeof(result));

    result.phaseR = currentR_mA > FAULT_CURRENT_THRESHOLD_MA;
    result.phaseY = currentY_mA > FAULT_CURRENT_THRESHOLD_MA;
    result.phaseB = currentB_mA > FAULT_CURRENT_THRESHOLD_MA;

    // Strongest faulted-phase current (0 if none above threshold).
    float dominantMA = 0.0;
    if (result.phaseR && currentR_mA > dominantMA) dominantMA = currentR_mA;
    if (result.phaseY && currentY_mA > dominantMA) dominantMA = currentY_mA;
    if (result.phaseB && currentB_mA > dominantMA) dominantMA = currentB_mA;

    bool groundByRatio = (dominantMA > 0.0) &&
                         (currentN_mA >= GROUND_RATIO_MIN_MA) &&
                         (currentN_mA >= GROUND_TO_PHASE_RATIO * dominantMA);
    static bool groundActive = false;
    if (currentN_mA > GROUND_CURRENT_THRESHOLD_MA || groundByRatio) groundActive = true;
    else if (currentN_mA < GROUND_CURRENT_RELEASE_MA) groundActive = false;
    result.ground = groundActive;

    if (result.ground && dominantMA > 0.0)
    {
        float minMA = GROUND_PHASE_QUALIFY_RATIO * dominantMA;
        if (result.phaseR && currentR_mA < minMA) result.phaseR = false;
        if (result.phaseY && currentY_mA < minMA) result.phaseY = false;
        if (result.phaseB && currentB_mA < minMA) result.phaseB = false;
    }

    result.numPhases = (result.phaseR ? 1 : 0) + (result.phaseY ? 1 : 0) + (result.phaseB ? 1 : 0);

    // Sum V and I (A) across faulted phases only
    float sumV = 0.0;
    float sumI_A = 0.0;
    if (result.phaseR) { sumV += voltageR; sumI_A += currentR_mA / 1000.0; }
    if (result.phaseY) { sumV += voltageY; sumI_A += currentY_mA / 1000.0; }
    if (result.phaseB) { sumV += voltageB; sumI_A += currentB_mA / 1000.0; }

    result.loopResistanceOhm = (sumI_A > 0.0) ? (sumV / sumI_A) : 0.0;

    // Fault type from phase count + ground flag
    float slope = 0.0;
    float intercept = 0.0;
    result.valid = true;

    if (result.numPhases == 0)
    {
        result.type = FAULT_NONE;
        strcpy(result.typeName, "NONE");
        strcpy(result.phaseName, "-");
        result.valid = false;
    }
    else if (result.numPhases == 1 && result.ground)
    {
        result.type = FAULT_LG;
        strcpy(result.typeName, "LG");
        if (result.phaseR)
        {
            slope = CAL_LG_SLOPE_OHM_PER_KM;
            intercept = CAL_LG_INTERCEPT_OHM;
        }
        else if (result.phaseY)
        {
            slope = CAL_LG_Y_SLOPE_OHM_PER_KM;
            intercept = CAL_LG_Y_INTERCEPT_OHM;
        }
        else
        {
            slope = CAL_LG_B_SLOPE_OHM_PER_KM;
            intercept = CAL_LG_B_INTERCEPT_OHM;
        }
    }
    else if (result.numPhases == 1 && !result.ground)
    {
        // One phase carrying current with no ground return: abnormal, flag it.
        result.type = FAULT_UNKNOWN;
        strcpy(result.typeName, "CHK");
        result.valid = false;
    }
    else if (result.numPhases == 2)
    {
        result.type = result.ground ? FAULT_LLG : FAULT_LL;
        strcpy(result.typeName, result.ground ? "LLG" : "LL");
        slope = CAL_LL_SLOPE_OHM_PER_KM;
        intercept = CAL_LL_INTERCEPT_OHM;
    }
    else
    {
        result.type = result.ground ? FAULT_LLLG : FAULT_LLL;
        strcpy(result.typeName, result.ground ? "LLLG" : "LLL");
        slope = CAL_LLL_SLOPE_OHM_PER_KM;
        intercept = CAL_LLL_INTERCEPT_OHM;
    }

    // Phase name string
    if (result.type == FAULT_LG)
    {
        if (result.phaseR) strcpy(result.phaseName, "R-G");
        else if (result.phaseY) strcpy(result.phaseName, "Y-G");
        else strcpy(result.phaseName, "B-G");
    }
    else if (result.type == FAULT_LL || result.type == FAULT_LLG)
    {
        if (result.phaseR && result.phaseY) strcpy(result.phaseName, "R-Y");
        else if (result.phaseY && result.phaseB) strcpy(result.phaseName, "Y-B");
        else strcpy(result.phaseName, "R-B");

        if (result.type == FAULT_LLG) strcat(result.phaseName, "-G");
    }
    else if (result.type == FAULT_LLL) strcpy(result.phaseName, "R-Y-B");
    else if (result.type == FAULT_LLLG) strcpy(result.phaseName, "R-Y-B-G");
    else if (result.type == FAULT_UNKNOWN)
    {
        if (result.phaseR) strcpy(result.phaseName, "R");
        else if (result.phaseY) strcpy(result.phaseName, "Y");
        else strcpy(result.phaseName, "B");
    }

    // Distance from calibrated loop resistance
    if (result.valid)
    {
        float distance = (result.loopResistanceOhm - intercept) / slope;
        if (distance < 0.0) distance = 0.0;
        if (distance > TOTAL_LINE_LENGTH_KM) distance = TOTAL_LINE_LENGTH_KM;
        result.distanceKm = distance;
    }
    else
    {
        result.distanceKm = 0.0;
    }

    return result;
}

// =====================================================
// SENSOR MEASUREMENT
// =====================================================

float readADCVoltage(int pin)
{
    long totalADC = 0;
    for (int i = 0; i < OVERSAMPLE_COUNT; i++) totalADC += analogRead(pin);
    float adcValue = (float)totalADC / OVERSAMPLE_COUNT;
    return adcValue * (ADC_REF / ADC_MAX);
}

float readSensorVoltage(int pin)
{
    return readADCVoltage(pin) * ACS_DIVIDER_GAIN;
}

float measureRMSVoltage(int pin)
{
    double sum = 0.0;
    double sumSquare = 0.0;
    unsigned long sampleCount = 0;
    unsigned long startTime = micros();

    while ((micros() - startTime) < VOLTAGE_MEASUREMENT_TIME_US)
    {
        float voltage = readADCVoltage(pin);
        sum += voltage;
        sumSquare += voltage * voltage;
        sampleCount++;
    }

    if (sampleCount == 0) return 0.0;

    double meanVoltage = sum / sampleCount;
    double variance = (sumSquare / sampleCount) - (meanVoltage * meanVoltage);
    if (variance < 0) variance = 0;

    return sqrt(variance) * VCCK25_RATIO;
}

void calibrateSensor(int pin, float &offset, float &noise)
{
    const int CALIBRATION_SAMPLES = 2000;
    double sum = 0.0;
    double sumSquare = 0.0;

    for (int i = 0; i < CALIBRATION_SAMPLES; i++)
    {
        float voltage = readSensorVoltage(pin);
        sum += voltage;
        sumSquare += voltage * voltage;
        delayMicroseconds(200);
    }

    offset = sum / CALIBRATION_SAMPLES;

    double variance = (sumSquare / CALIBRATION_SAMPLES) - (offset * offset);
    if (variance < 0) variance = 0;

    noise = sqrt(variance) / ACS_SENSITIVITY;
}

float measureRMSCurrent(int pin, float offset, float noise)
{
    double sum = 0.0;
    double sumSquare = 0.0;
    unsigned long sampleCount = 0;
    unsigned long startTime = micros();

    while ((micros() - startTime) < CURRENT_MEASUREMENT_TIME_US)
    {
        float current = (readSensorVoltage(pin) - offset) / ACS_SENSITIVITY;
        sum += current;
        sumSquare += current * current;
        sampleCount++;
    }

    if (sampleCount == 0) return 0.0;

    double mean = sum / sampleCount;
    double variance = (sumSquare / sampleCount) - (mean * mean);   // removes DC component
    if (variance < 0) variance = 0;

    float measuredRMS = sqrt(variance);
    float actualRMS = sqrt(max(0.0f, (measuredRMS * measuredRMS) - (noise * noise)));

    if (actualRMS < MINIMUM_CURRENT) actualRMS = 0.0;

    return actualRMS * 1000.0;   // A -> mA
}

// =====================================================
// CONFIG PORTAL / NETWORK
// =====================================================

String htmlEscape(const String& value)
{
    String out = value;
    out.replace("&", "&amp;");
    out.replace("<", "&lt;");
    out.replace(">", "&gt;");
    out.replace("\"", "&quot;");
    return out;
}

void saveNetworkConfig(const String& ssid, const String& password, const String& host)
{
    preferences.begin("faultwatch", false);
    preferences.putString("ssid", ssid);
    preferences.putString("password", password);
    preferences.putString("host", host);
    preferences.end();
    wifiSSID = ssid;
    wifiPassword = password;
    dashboardHost = host;
}

void loadNetworkConfig()
{
    preferences.begin("faultwatch", true);
    wifiSSID = preferences.getString("ssid", DEFAULT_WIFI_SSID);
    wifiPassword = preferences.getString("password", DEFAULT_WIFI_PASSWORD);
    dashboardHost = preferences.getString("host", DEFAULT_DASHBOARD_HOST);
    preferences.end();
}

void startConfigPortal()
{
    configPortalActive = true;
    dashboardConnected = false;
    WiFi.disconnect(true, false);
    delay(200);
    WiFi.mode(WIFI_AP);
    WiFi.softAPConfig(IPAddress(192,168,4,1), IPAddress(192,168,4,1), IPAddress(255,255,255,0));
    WiFi.softAP(CONFIG_AP_SSID, CONFIG_AP_PASSWORD);

    configServer.on("/", HTTP_GET, []()
    {
        String page = R"HTML(
<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1">
<title>FaultWatch Setup</title><style>
body{font-family:Arial,sans-serif;max-width:520px;margin:30px auto;padding:0 18px;background:#f5f7fa;color:#17202a}
.card{background:white;padding:24px;border-radius:14px;box-shadow:0 3px 18px #0002}input{width:100%;box-sizing:border-box;padding:12px;margin:7px 0 16px;border:1px solid #bbb;border-radius:8px}button{width:100%;padding:13px;border:0;border-radius:8px;background:#1667d9;color:white;font-size:16px}small{color:#555}h1{margin-top:0}</style></head>
<body><div class="card"><h1>FaultWatch Network Setup</h1>
<p>Configure the Wi-Fi network and the computer running the FaultWatch dashboard.</p>
<form method="POST" action="/save">
<label>Wi-Fi name (SSID)</label><input name="ssid" required value=")HTML";
        page += htmlEscape(wifiSSID);
        page += R"HTML("><label>Wi-Fi password</label><input name="password" type="password" value=")HTML";
        page += htmlEscape(wifiPassword);
        page += R"HTML("><label>Dashboard PC IP or hostname</label><input name="host" required value=")HTML";
        page += htmlEscape(dashboardHost);
        page += R"HTML("><small>Example: 192.168.1.151. Do not include http:// or :8000.</small><br><br><button type="submit">Save and Connect</button></form>
<p><small>Setup Wi-Fi: FaultWatch-Setup &nbsp; Password: faultwatch</small></p></div></body></html>)HTML";
        configServer.send(200, "text/html", page);
    });

    configServer.on("/save", HTTP_POST, []()
    {
        String ssid = configServer.arg("ssid");
        String password = configServer.arg("password");
        String host = configServer.arg("host");
        ssid.trim(); password.trim(); host.trim();
        if (!ssid.length() || !host.length()) {
            configServer.send(400, "text/plain", "SSID and dashboard host are required.");
            return;
        }
        saveNetworkConfig(ssid, password, host);
        configServer.send(200, "text/html", "<html><body><h2>Saved.</h2><p>Restarting FaultWatch and connecting to the new network...</p></body></html>");
        delay(1000);
        ESP.restart();
    });

    configServer.onNotFound([](){ configServer.sendHeader("Location", "/", true); configServer.send(302, "text/plain", ""); });
    configServer.begin();
}

bool connectWiFi()
{
    loadNetworkConfig();
    WiFi.mode(WIFI_STA);
    WiFi.setAutoReconnect(true);
    WiFi.persistent(false);
    WiFi.begin(wifiSSID.c_str(), wifiPassword.c_str());

    unsigned long started = millis();
    while (WiFi.status() != WL_CONNECTED && millis() - started < 20000) delay(250);

    if (WiFi.status() == WL_CONNECTED) {
        lastWiFiAttempt = millis();
        return true;
    }

    startConfigPortal();
    return false;
}

// =====================================================
// RELAYS
// =====================================================

void allRelaysOff()
{
    digitalWrite(relayR, RELAY_OFF); digitalWrite(relayY, RELAY_OFF);
    digitalWrite(relayB, RELAY_OFF); digitalWrite(relayN, RELAY_OFF);
}

void setupRelays()
{
    pinMode(relayR, OUTPUT); pinMode(relayY, OUTPUT);
    pinMode(relayB, OUTPUT); pinMode(relayN, OUTPUT);
    allRelaysOff();
}

String relayStateForAcknowledgement()
{
    return (relayRTripped || relayYTripped || relayBTripped || relayNTripped) ? "isolated" : "not_isolated";
}

// =====================================================
// MQTT
// =====================================================

void queueOfflineReading(const String& payload)
{
    if (offlineQueueCount < OFFLINE_QUEUE_SIZE) {
        offlineQueue[offlineQueueCount++] = payload;
        return;
    }

    // Queue full: drop the oldest, keep the newest samples.
    for (uint8_t i = 1; i < OFFLINE_QUEUE_SIZE; ++i) offlineQueue[i - 1] = offlineQueue[i];
    offlineQueue[OFFLINE_QUEUE_SIZE - 1] = payload;
}

void publishResetAcknowledgement(const String &commandId, const String &status, const String &resultCode, const String &detail)
{
    if (!mqttClient.connected()) return;
    String payload = "{\"command_id\":\"" + commandId + "\",\"status\":\"" + status +
        "\",\"result_code\":\"" + resultCode + "\",\"detail\":\"" + detail +
        "\",\"relay_state\":\"" + relayStateForAcknowledgement() + "\"}";
    mqttClient.publish(MQTT_ACK_TOPIC, payload.c_str(), false);
}

// Whitespace-tolerant extraction of a top-level string field from a small JSON object.
String jsonStringField(const String &body, const char *key)
{
    String marker = String("\"") + key + "\"";
    int k = body.indexOf(marker);
    if (k < 0) return "";
    int i = k + marker.length();
    int n = body.length();
    while (i < n && (body[i] == ' ' || body[i] == '\t' || body[i] == '\r' || body[i] == '\n')) i++;
    if (i >= n || body[i] != ':') return "";
    i++;
    while (i < n && (body[i] == ' ' || body[i] == '\t' || body[i] == '\r' || body[i] == '\n')) i++;
    if (i >= n || body[i] != '"') return "";
    i++;
    int end = body.indexOf('"', i);
    if (end < 0) return "";
    return body.substring(i, end);
}

void mqttMessageReceived(char *topic, byte *payload, unsigned int length)
{
    if (String(topic) != MQTT_COMMAND_TOPIC) return;

    String body;
    for (unsigned int i = 0; i < length; ++i) body += (char)payload[i];

    String commandId = jsonStringField(body, "command_id");
    String command = jsonStringField(body, "command");
    if (commandId.length() == 0 || command != "reset_relay") return;

    // QoS 1 can redeliver: return the same completed result for an ID already handled.
    if (commandId == lastResetCommandId) {
        publishResetAcknowledgement(commandId, "accepted", "duplicate_command", "Duplicate command acknowledged.");
        publishResetAcknowledgement(commandId, lastResetStatus, lastResetResultCode, lastResetDetail);
        return;
    }
    if (commandId == pendingResetId) return;   // already queued, result will follow
    if (pendingResetId.length() > 0) {
        publishResetAcknowledgement(commandId, "rejected", "busy", "Another reset command is still being processed.");
        return;
    }

    publishResetAcknowledgement(commandId, "accepted", "command_received", "Reset command received; checking the latest fault sample.");
    pendingResetId = commandId;
}

void processPendingReset()
{
    if (pendingResetId.length() == 0) return;
    String commandId = pendingResetId;
    pendingResetId = "";
    lastResetCommandId = commandId;

    if (lastFaultSampleAt == 0 || millis() - lastFaultSampleAt > RESET_SAMPLE_MAX_AGE_MS) {
        lastResetStatus = "rejected";
        lastResetResultCode = "fault_state_stale";
        lastResetDetail = "No recent sensor sample is available to evaluate reset safety.";
        publishResetAcknowledgement(commandId, lastResetStatus, lastResetResultCode, lastResetDetail);
        return;
    }
    if (lastOvercurrentFaultActive) {
        lastResetStatus = "rejected";
        lastResetResultCode = "fault_active";
        lastResetDetail = "An overcurrent fault remains active; relay isolation is retained.";
        publishResetAcknowledgement(commandId, lastResetStatus, lastResetResultCode, lastResetDetail);
        return;
    }

    protectionTripped = false;
    haveLatchedFault = false;
    faultConfirmationCount = 0;

    if (RESET_RECLOSES_RELAYS) {
        allRelaysOff();   // RELAY_OFF = contacts closed / line energized
        relayRTripped = relayYTripped = relayBTripped = relayNTripped = false;
        lastResetResultCode = "relays_reclosed";
        lastResetDetail = "Trip latch cleared and relays re-closed; protection re-armed and will re-trip if the fault persists.";
    } else {
        lastResetResultCode = "trip_latch_cleared";
        lastResetDetail = "Trip latch cleared; existing relay isolation is retained and no relay was energized.";
    }
    lastResetStatus = "executed";
    publishResetAcknowledgement(commandId, lastResetStatus, lastResetResultCode, lastResetDetail);
}

bool connectMQTT()
{
    if (WiFi.status() != WL_CONNECTED || configPortalActive) return false;

    if (mqttClient.connected()) {
        dashboardConnected = true;
        return true;
    }

    if (millis() - lastMQTTAttempt < MQTT_RETRY_INTERVAL) return false;
    lastMQTTAttempt = millis();

    mqttClient.setServer(dashboardHost.c_str(), MQTT_PORT);
    mqttClient.setBufferSize(512);
    mqttClient.setKeepAlive(30);
    mqttClient.setSocketTimeout(2);   // seconds; keeps a dead broker from freezing sampling

    String clientId = String(DEVICE_IDENTIFIER) + "-" + String((uint32_t)(ESP.getEfuseMac() & 0xFFFFFFFF), HEX);

    if (mqttClient.connect(clientId.c_str())) {
        dashboardConnected = true;

        mqttClient.publish("faultwatch/esp32-01/status", "online", true);
        mqttClient.subscribe(MQTT_COMMAND_TOPIC, 1);

        while (offlineQueueCount > 0 && mqttClient.connected()) {
            if (!mqttClient.publish(MQTT_TOPIC, offlineQueue[0].c_str())) break;

            for (uint8_t i = 1; i < offlineQueueCount; ++i) offlineQueue[i - 1] = offlineQueue[i];
            --offlineQueueCount;
            delay(20);
        }
        return true;
    }

    dashboardConnected = false;
    return false;
}

void sendMQTTPayload(String payload)
{
    if (!mqttClient.connected()) {
        dashboardConnected = false;
        queueOfflineReading(payload);
        return;
    }

    if (!mqttClient.publish(MQTT_TOPIC, payload.c_str())) {
        dashboardConnected = false;
        queueOfflineReading(payload);
    }
}

void checkWiFi()
{
    static bool wifiWasDown = false;

    if (configPortalActive) {
        configServer.handleClient();
        return;
    }

    if (WiFi.status() == WL_CONNECTED) {
        wifiWasDown = false;
        if (lastWiFiAttempt == 0) lastWiFiAttempt = millis();

        mqttClient.loop();
        connectMQTT();
        return;
    }

    // Setup mode is only entered if the initial boot connection fails.
    // Readings keep being queued offline meanwhile.
    if (!wifiWasDown) {
        wifiWasDown = true;
        lastWiFiAttempt = millis();
    }

    dashboardConnected = false;
    if (mqttClient.connected()) mqttClient.disconnect();

    if (millis() - lastWiFiAttempt < WIFI_RETRY_INTERVAL) return;

    lastWiFiAttempt = millis();
    WiFi.reconnect();
}

void sendReadingToDashboard(
    float currentR_mA, float currentY_mA, float currentB_mA,
    float voltageR, float voltageY, float voltageB,
    const FaultResult &fault)
{
    const float currentR_A = currentR_mA / 1000.0;
    const float currentY_A = currentY_mA / 1000.0;
    const float currentB_A = currentB_mA / 1000.0;
    const float powerFactor = 1.0;
    const float activePowerW =
        (voltageR * currentR_A + voltageY * currentY_A + voltageB * currentB_A) * powerFactor;
    const bool hasFault = fault.valid && fault.type != FAULT_NONE;

    String payload = "{";
    payload += "\"type\":\"reading\",";
    payload += "\"device_identifier\":\"" + String(DEVICE_IDENTIFIER) + "\",";
    payload += "\"phase_r_voltage\":" + String(voltageR, 3) + ",";
    payload += "\"phase_y_voltage\":" + String(voltageY, 3) + ",";
    payload += "\"phase_b_voltage\":" + String(voltageB, 3) + ",";
    payload += "\"phase_r_current\":" + String(currentR_A, 3) + ",";
    payload += "\"phase_y_current\":" + String(currentY_A, 3) + ",";
    payload += "\"phase_b_current\":" + String(currentB_A, 3) + ",";
    payload += "\"frequency\":50.0,";
    payload += "\"power_factor\":" + String(powerFactor, 3) + ",";
    payload += "\"active_power\":" + String(activePowerW, 3) + ",";
    payload += "\"system_load\":" + String(activePowerW, 3) + ",";
    payload += "\"fault_status\":" + String(hasFault ? "true" : "false") + ",";
    payload += "\"fault_type\":\"" + String(hasFault ? fault.typeName : "") + "\",";
    payload += "\"fault_distance\":" + String(hasFault ? fault.distanceKm : 0.0, 3) + ",";
    payload += "\"fault_location\":\"" + String(hasFault ? fault.phaseName : "") + "\",";
    payload += "\"relay_state\":\"" + relayStateForAcknowledgement() + "\"";
    payload += "}";

    if (WiFi.status() != WL_CONNECTED) {
        queueOfflineReading(payload);
        return;
    }
    sendMQTTPayload(payload);
}

// =====================================================
// GSM + RELAY PROTECTION
// =====================================================

bool sendFaultSMS(const FaultResult &f, const String &isolated)
{
    if (!gsmReady) return false;

    String msg = "FAULTWATCH ALERT\n";
    msg += "Fault type: " + String(f.typeName) + "\n";
    msg += "Affected phases: " + String(f.phaseName) + "\n";
    msg += "Distance: ";
    if (f.valid && f.distanceKm >= 0) msg += String(f.distanceKm, 3) + " km \n from Chitawira TX-01";
    else msg += "Unavailable";
    msg += "\n";
    msg += "Lines isolated: " + isolated + "\n";
    msg += "Protection status: TRIPPED";

    while (GSM.available()) GSM.read();
    GSM.print("AT+CMGS=\"");
    GSM.print(PHONE_NUMBER);
    GSM.println("\"");

    unsigned long start = millis();
    bool prompt = false;
    while (millis() - start < 8000) {
        while (GSM.available()) { if ((char)GSM.read() == '>') prompt = true; }
        if (prompt) break;
        delay(5);
    }
    if (!prompt) return false;

    GSM.print(msg);
    GSM.write(26);   // Ctrl+Z sends the SMS
    start = millis();
    String response;
    while (millis() - start < 30000) {
        while (GSM.available()) response += (char)GSM.read();
        if (response.indexOf("+CMGS:") >= 0 && response.indexOf("OK") >= 0) return true;
        if (response.indexOf("ERROR") >= 0) return false;
        delay(5);
    }
    return false;
}

void setupGSM()
{
    GSM.begin(GSM_BAUD, SERIAL_8N1, GSM_RX, GSM_TX);
    delay(2500);
    while (GSM.available()) GSM.read();
    GSM.println("AT");
    delay(500);
    String r;
    while (GSM.available()) r += char(GSM.read());
    if (r.indexOf("OK") < 0) return;

    GSM.println("AT+CMGF=1");
    delay(500);
    r = "";
    while (GSM.available()) r += char(GSM.read());
    gsmReady = r.indexOf("OK") >= 0;
}

void applyRelayProtection(const FaultResult &f, float currentR, float currentY, float currentB, float currentN)
{
    if (protectionTripped) return;

    // Classifier supplies phase flags/type; measured current gates whether this cycle counts.
    bool currentConfirms = (currentR >= FAULT_CURRENT_THRESHOLD_MA || currentY >= FAULT_CURRENT_THRESHOLD_MA ||
                            currentB >= FAULT_CURRENT_THRESHOLD_MA || currentN >= GROUND_CURRENT_THRESHOLD_MA);
    // CHK (single phase, no ground) is abnormal on this rig and is treated as a fault.
    bool isFault = (f.type != FAULT_NONE) && currentConfirms;

    if (!isFault) { faultConfirmationCount = 0; return; }

    // Count consecutive fault cycles regardless of sub-type.
    faultConfirmationCount++;
    if (faultConfirmationCount < FAULT_CONFIRMATION_COUNT) return;

    String isolated = "";
    if (f.phaseR) { digitalWrite(relayR, RELAY_ON); relayRTripped = true; isolated += "R Phase, "; }
    if (f.phaseY) { digitalWrite(relayY, RELAY_ON); relayYTripped = true; isolated += "Y Phase, "; }
    if (f.phaseB) { digitalWrite(relayB, RELAY_ON); relayBTripped = true; isolated += "B Phase, "; }
    if (f.ground) { digitalWrite(relayN, RELAY_ON); relayNTripped = true; isolated += "Neutral, "; }
    if (isolated.length() >= 2) isolated.remove(isolated.length() - 2);

    if (isolated.length() == 0) {   // fail-safe for an unhandled/abnormal classification
        digitalWrite(relayR, RELAY_ON); digitalWrite(relayY, RELAY_ON);
        digitalWrite(relayB, RELAY_ON); digitalWrite(relayN, RELAY_ON);
        relayRTripped = relayYTripped = relayBTripped = relayNTripped = true;
        isolated = "R Phase, Y Phase, B Phase, Neutral";
    }

    // Freeze what was seen at trip time; isolated inputs may float afterwards.
    latchedFault = f;
    haveLatchedFault = true;
    protectionTripped = true;

    Serial.println("PROTECTION TRIPPED; isolated: " + isolated);

    sendFaultSMS(f, isolated);   // blocking (up to ~38 s) - relays are already open
}

// =====================================================
// SETUP
// =====================================================

void setup()
{
    Serial.begin(115200);
    delay(1000);
    mqttClient.setCallback(mqttMessageReceived);
    setupRelays();
    setupGSM();

    analogReadResolution(12);
    const int sensorPins[] = {currentPinR, currentPinY, currentPinB, currentPinN,
                              voltagePinR, voltagePinY, voltagePinB};
    for (int pin : sensorPins) analogSetPinAttenuation(pin, ADC_11db);

    connectWiFi();
    if (!configPortalActive && WiFi.status() == WL_CONNECTED) connectMQTT();

    // Current calibration: all loads must be OFF (no current through the ACS712 sensors).
    delay(3000);
    calibrateSensor(currentPinR, offsetR, noiseR);
    calibrateSensor(currentPinY, offsetY, noiseY);
    calibrateSensor(currentPinB, offsetB, noiseB);
    calibrateSensor(currentPinN, offsetN, noiseN);

    Serial.println("MONITOR READY");
}

// =====================================================
// MAIN LOOP
// =====================================================

void loop()
{
    // Wi-Fi / MQTT are serviced before and between the (slow) measurements.
    checkWiFi();

    float currentR = 0.0f, currentY = 0.0f, currentB = 0.0f, currentN = 0.0f;

    if (!relayRTripped) currentR = measureRMSCurrent(currentPinR, offsetR, noiseR);
    checkWiFi();
    if (!relayYTripped) currentY = measureRMSCurrent(currentPinY, offsetY, noiseY);
    checkWiFi();
    if (!relayBTripped) currentB = measureRMSCurrent(currentPinB, offsetB, noiseB);
    checkWiFi();
    if (!relayNTripped) currentN = measureRMSCurrent(currentPinN, offsetN, noiseN);
    checkWiFi();

    float voltageR = measureRMSVoltage(voltagePinR);
    checkWiFi();
    float voltageY = measureRMSVoltage(voltagePinY);
    checkWiFi();
    float voltageB = measureRMSVoltage(voltagePinB);
    checkWiFi();

    FaultResult live = classifyAndLocateFault(
        currentR, currentY, currentB, currentN,
        voltageR, voltageY, voltageB);

    // Reset-safety input: this cycle's sensor calculation only.
    lastOvercurrentFaultActive =
        live.valid && live.type != FAULT_NONE && live.type != FAULT_UNKNOWN &&
        (currentR >= FAULT_CURRENT_THRESHOLD_MA || currentY >= FAULT_CURRENT_THRESHOLD_MA ||
         currentB >= FAULT_CURRENT_THRESHOLD_MA || currentN >= GROUND_CURRENT_THRESHOLD_MA);
    lastFaultSampleAt = millis();

    processPendingReset();   // dashboard reset, evaluated against this fresh sample

    applyRelayProtection(live, currentR, currentY, currentB, currentN);

    // While latched, report the fault captured at trip time.
    FaultResult fault = (protectionTripped && haveLatchedFault) ? latchedFault : live;

    sendReadingToDashboard(currentR, currentY, currentB, voltageR, voltageY, voltageB, fault);

    Serial.printf("I[mA] R=%.1f Y=%.1f B=%.1f N=%.1f | V[V] R=%.1f Y=%.1f B=%.1f%s\n",
                  currentR, currentY, currentB, currentN,
                  voltageR, voltageY, voltageB,
                  protectionTripped ? " | TRIPPED" : "");

    if (fault.valid && fault.type != FAULT_NONE && fault.type != FAULT_UNKNOWN) {
        Serial.printf("FAULT %s (%s) distance = %.3f km, loop R = %.1f ohm\n",
                      fault.typeName, fault.phaseName, fault.distanceKm, fault.loopResistanceOhm);
    }
}

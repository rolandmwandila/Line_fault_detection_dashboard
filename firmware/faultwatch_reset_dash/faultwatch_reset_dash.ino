#include <WiFi.h>
#include <WebServer.h>
#include <PubSubClient.h>
#include <Preferences.h>
#include <math.h>
#include <HardwareSerial.h>

const int relayR = 10;
const int relayY = 11;
const int relayB = 12;
const int relayN = 13;
const int RELAY_ON = HIGH;
const int RELAY_OFF = LOW;

HardwareSerial GSM(2);
const int GSM_RX = 16; // ESP32 RX <- modem TX
const int GSM_TX = 17; // ESP32 TX -> modem RX
const char PHONE_NUMBER[] = "+265983202006"; // Change to recipient number
const unsigned long GSM_BAUD = 115200; // Must match modem's configured baud
bool gsmReady = false;
const int FAULT_CONFIRMATION_COUNT = 2;
int faultConfirmationCount = 0;
int lastConfirmedFaultType = -1;
bool protectionTripped = false;
bool relayRTripped=false, relayYTripped=false, relayBTripped=false, relayNTripped=false;



const char* DEFAULT_WIFI_SSID = "ZIWRATH";
const char* DEFAULT_WIFI_PASSWORD = "12125555";
const char* DEFAULT_DASHBOARD_HOST = "192.168.1.151";
const uint16_t DASHBOARD_PORT = 8000;
const char* DEVICE_IDENTIFIER = "esp32-01";

const char* CONFIG_AP_SSID = "FaultWatch-Setup";
const char* CONFIG_AP_PASSWORD = "faultwatch";
const char* CONFIG_AP_IP = "192.168.4.1";

Preferences preferences;
WebServer configServer(80);
WiFiClient mqttNetworkClient;
PubSubClient mqttClient(mqttNetworkClient);

String wifiSSID;
String wifiPassword;
String dashboardHost;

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

// These values describe the last complete, pre-command sensor calculation.
// They are never inferred from zero current after an isolating relay has opened.
bool lastOvercurrentFaultActive = false;
unsigned long lastFaultSampleAt = 0;
String lastResetCommandId = "";
String lastResetStatus = "";
String lastResetResultCode = "";
String lastResetDetail = "";
String pendingResetId = "";   // reset command waiting for a fresh sensor sample

// Small offline queue. Measurements continue locally while Wi-Fi/MQTT
// is unavailable. When the connection returns, queued readings are sent first.
const uint8_t OFFLINE_QUEUE_SIZE = 6;
String offlineQueue[OFFLINE_QUEUE_SIZE];
uint8_t offlineQueueCount = 0;

// =====================================================
// WIFI MONITORING
// =====================================================

unsigned long lastWiFiCheck = 0;

const unsigned long WIFI_CHECK_INTERVAL = 5000;
// =====================================================
// CURRENT SENSOR PINS
// =====================================================

const int currentPinR = 1;
const int currentPinY = 2;
const int currentPinB = 3;
const int currentPinN = 4;
// =====================================================
// VOLTAGE SENSOR PINS
// =====================================================

const int voltagePinR = 5;
const int voltagePinY = 6;
const int voltagePinB = 7;
// =====================================================
// ADC CONFIGURATION
// =====================================================

const float ADC_REF = 3.3;
const int ADC_MAX = 4095;
// =====================================================
// ACS712 VOLTAGE DIVIDER
// =====================================================

const float ACS_R_TOP = 10000.0;
const float ACS_R_BOTTOM = 19900.0;

const float ACS_DIVIDER_GAIN =
    (ACS_R_TOP + ACS_R_BOTTOM) /
    ACS_R_BOTTOM;

const float ACS_SENSITIVITY = 0.066;
const float VCCK25_RATIO = 8.57;


// =====================================================
// AC CONFIGURATION
// =====================================================

const float AC_FREQUENCY = 50.0;


// =====================================================
// CURRENT MEASUREMENT TIME
// =====================================================
//
// 200 ms at 50 Hz = 10 complete cycles
//
// =====================================================

const unsigned long CURRENT_MEASUREMENT_TIME_US =
    200000;
// =====================================================
// VOLTAGE RMS MEASUREMENT
// =====================================================
const unsigned long VOLTAGE_MEASUREMENT_TIME_US = 400000;
// =====================================================
// ADC OVERSAMPLING
// =====================================================

const int OVERSAMPLE_COUNT = 2;
// =====================================================
// CURRENT CALIBRATION
// =====================================================

float offsetR = 0.0;
float offsetY = 0.0;
float offsetB = 0.0;
float offsetN = 0.0;
// =====================================================
// CURRENT SENSOR NOISE
// =====================================================

float noiseR = 0.0;
float noiseY = 0.0;
float noiseB = 0.0;
float noiseN = 0.0;
const float MINIMUM_CURRENT = 0.05;

const float TOTAL_LINE_LENGTH_KM = 0.8;

const float CAL_LG_SLOPE_OHM_PER_KM = 66.05;
const float CAL_LG_INTERCEPT_OHM = 24.00;

const float CAL_LL_SLOPE_OHM_PER_KM = 48.93;
const float CAL_LL_INTERCEPT_OHM = 0.0;

const float CAL_LLL_SLOPE_OHM_PER_KM = 47.19;
const float CAL_LLL_INTERCEPT_OHM = 0.0;

const float FAULT_CURRENT_THRESHOLD_MA = 90.0;
const float GROUND_CURRENT_THRESHOLD_MA = 50.0;
const float GROUND_CURRENT_RELEASE_MA = 35.0; // hysteresis: ground flag clears below this

const bool VERBOSE_SERIAL = false; // true = print classifier block every cycle

// Dashboard "Reset Relay": true  = clear the trip latch AND close the relay
//                                  contacts again (protection re-arms and will
//                                  re-trip if the fault is still there).
//                          false = clear the latch only; relays stay isolated.
const bool RESET_RECLOSES_RELAYS = true;

// How often a NORMAL reading is sent to the dashboard / stored in its database.
// Sensing and protection still run every cycle (~2 s); only the reporting is
// throttled. Fault events are always sent immediately (see loop()).
// 10000 ms = about 6 readings per minute (was ~30). Change to taste.
const unsigned long NORMAL_REPORT_INTERVAL_MS = 10000;

// =====================================================
// FAULT RESULT STRUCTURE
// =====================================================

enum FaultType
{
    FAULT_NONE,
    FAULT_LG,
    FAULT_LL,
    FAULT_LLG,
    FAULT_LLL,
    FAULT_LLLG,
    FAULT_UNKNOWN
};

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

// Fault result captured at trip time. Reported until the trip latch is reset.
FaultResult latchedFault;
bool haveLatchedFault = false;


// =====================================================
// CLASSIFY FAULT + ESTIMATE DISTANCE
// =====================================================

FaultResult classifyAndLocateFault(
    float currentR_mA,
    float currentY_mA,
    float currentB_mA,
    float currentN_mA,
    float voltageR,
    float voltageY,
    float voltageB)
{
    FaultResult result;
    memset(&result, 0, sizeof(result));

    result.phaseR = currentR_mA > FAULT_CURRENT_THRESHOLD_MA;
    result.phaseY = currentY_mA > FAULT_CURRENT_THRESHOLD_MA;
    result.phaseB = currentB_mA > FAULT_CURRENT_THRESHOLD_MA;
    // Ground flag with hysteresis so noise around the threshold cannot flip
    // the classification (e.g. LL <-> LLG) from one cycle to the next.
    static bool groundActive = false;
    if (currentN_mA > GROUND_CURRENT_THRESHOLD_MA) groundActive = true;
    else if (currentN_mA < GROUND_CURRENT_RELEASE_MA) groundActive = false;
    result.ground = groundActive;

    result.numPhases =
        (result.phaseR ? 1 : 0) +
        (result.phaseY ? 1 : 0) +
        (result.phaseB ? 1 : 0);


    // -------------------------------------------------
    // Sum V and I (Amps) across faulted phases only
    // -------------------------------------------------

    float sumV = 0.0;
    float sumI_A = 0.0;

    if (result.phaseR)
    {
        sumV += voltageR;
        sumI_A += currentR_mA / 1000.0;
    }

    if (result.phaseY)
    {
        sumV += voltageY;
        sumI_A += currentY_mA / 1000.0;
    }

    if (result.phaseB)
    {
        sumV += voltageB;
        sumI_A += currentB_mA / 1000.0;
    }

    result.loopResistanceOhm =
        (sumI_A > 0.0) ? (sumV / sumI_A) : 0.0;


    // -------------------------------------------------
    // Decide fault type from phase count + ground flag
    // -------------------------------------------------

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
        slope = CAL_LG_SLOPE_OHM_PER_KM;
        intercept = CAL_LG_INTERCEPT_OHM;
    }
    else if (result.numPhases == 1 && !result.ground)
    {
        // Single phase carrying current with no ground
        // return is not a normal fault signature on this
        // rig (open-neutral / wiring issue) - flag it.
        result.type = FAULT_UNKNOWN;
        strcpy(result.typeName, "CHK");
        result.valid = false;
    }
    else if (result.numPhases == 2 && !result.ground)
    {
        result.type = FAULT_LL;
        strcpy(result.typeName, "LL");
        slope = CAL_LL_SLOPE_OHM_PER_KM;
        intercept = CAL_LL_INTERCEPT_OHM;
    }
    else if (result.numPhases == 2 && result.ground)
    {
        result.type = FAULT_LLG;
        strcpy(result.typeName, "LLG");
        slope = CAL_LL_SLOPE_OHM_PER_KM;
        intercept = CAL_LL_INTERCEPT_OHM;
    }
    else if (result.numPhases == 3 && !result.ground)
    {
        result.type = FAULT_LLL;
        strcpy(result.typeName, "LLL");
        slope = CAL_LLL_SLOPE_OHM_PER_KM;
        intercept = CAL_LLL_INTERCEPT_OHM;
    }
    else
    {
        result.type = FAULT_LLLG;
        strcpy(result.typeName, "LLLG");
        slope = CAL_LLL_SLOPE_OHM_PER_KM;
        intercept = CAL_LLL_INTERCEPT_OHM;
    }

    // -------------------------------------------------
    // Phase name string (for LG / LL / LLG)
    // -------------------------------------------------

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

        if (result.type == FAULT_LLG)
        {
            strcat(result.phaseName, "-G");
        }
    }
    else if (result.type == FAULT_LLL)
    {
        strcpy(result.phaseName, "R-Y-B");
    }
    else if (result.type == FAULT_LLLG)
    {
        strcpy(result.phaseName, "R-Y-B-G");
    }
    else if (result.type == FAULT_UNKNOWN)
    {
        // Single phase carrying current, no ground return.
        if (result.phaseR) strcpy(result.phaseName, "R");
        else if (result.phaseY) strcpy(result.phaseName, "Y");
        else strcpy(result.phaseName, "B");
    }
    // -------------------------------------------------
    // Distance from calibrated loop resistance
    // -------------------------------------------------

    if (result.valid)
    {
        float distance =
            (result.loopResistanceOhm - intercept) / slope;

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
// PRINT FAULT RESULT TO SERIAL
// =====================================================

void printFaultResult(const FaultResult &f)
{
    Serial.println();
    Serial.println("========== FAULT CLASSIFIER =========");

    if (f.type == FAULT_NONE)
    {
        Serial.println("STATUS: NORMAL (no fault current)");
    }
    else if (f.type == FAULT_UNKNOWN)
    {
        Serial.println("STATUS: UNRECOGNISED CURRENT PATTERN");
    }
    else
    {
        Serial.print("FAULT TYPE: ");
        Serial.println(f.typeName);

        Serial.print("AFFECTED: ");
        Serial.println(f.phaseName);

        Serial.print("LOOP RESISTANCE: ");
        Serial.print(f.loopResistanceOhm, 1);
        Serial.println(" ohm");

        Serial.print("ESTIMATED DISTANCE: ");
        Serial.print(f.distanceKm, 3);
        Serial.println(" km");
    }

    Serial.println("======================================");
}

float readSensorVoltage(int pin)
{
    long totalADC = 0;

    for (int i = 0; i < OVERSAMPLE_COUNT; i++)
    {
        totalADC += analogRead(pin);
    }

    float adcValue =
        (float)totalADC /
        OVERSAMPLE_COUNT;

    float adcVoltage =
        adcValue *
        (ADC_REF / ADC_MAX);

    float sensorVoltage =
        adcVoltage *
        ACS_DIVIDER_GAIN;

    return sensorVoltage;
}

float readVCCK25ADCVoltage(int pin)
{
    long totalADC = 0;

    for (int i = 0; i < OVERSAMPLE_COUNT; i++)
    {
        totalADC += analogRead(pin);
    }

    float adcValue =
        (float)totalADC /
        OVERSAMPLE_COUNT;

    float adcVoltage =
        adcValue *
        (ADC_REF / ADC_MAX);

    return adcVoltage;
}
float measureRMSVoltage(int pin)
{
    double sum = 0.0;
    double sumSquare = 0.0;

    unsigned long startTime =
        micros();

    unsigned long sampleCount = 0;


    // -------------------------------------------------
    // Measure the AC waveform
    // -------------------------------------------------

    while (
        (micros() - startTime)
        < VOLTAGE_MEASUREMENT_TIME_US
    )
    {
        float voltage =
            readVCCK25ADCVoltage(pin);


        sum += voltage;

        sumSquare +=
            voltage * voltage;

        sampleCount++;
    }


    // -------------------------------------------------
    // Safety check
    // -------------------------------------------------

    if (sampleCount == 0)
    {
        return 0.0;
    }

    double meanVoltage =
        sum / sampleCount;

    double meanSquare =
        sumSquare /
        sampleCount;

    double variance =
        meanSquare -
        (meanVoltage * meanVoltage);


    if (variance < 0)
    {
        variance = 0;
    }

    float rmsADCVoltage =
        sqrt(variance);


    // -------------------------------------------------
    // Recover voltage before VCCK25 divider
    // -------------------------------------------------

    float rmsInputVoltage =
        rmsADCVoltage *
        VCCK25_RATIO;


    return rmsInputVoltage;
}


// =====================================================
// CALIBRATE CURRENT SENSOR
// =====================================================

void calibrateSensor(
    int pin,
    float &offset,
    float &noise)
{
    const int CALIBRATION_SAMPLES = 2000;

    double sum = 0.0;
    double sumSquare = 0.0;


    Serial.println(
        "Calibrating sensor..."
    );


    for (
        int i = 0;
        i < CALIBRATION_SAMPLES;
        i++
    )
    {
        float voltage =
            readSensorVoltage(pin);


        sum += voltage;

        sumSquare +=
            voltage * voltage;


        delayMicroseconds(200);
    }


    // -------------------------------------------------
    // DC offset
    // -------------------------------------------------

    offset =
        sum /
        CALIBRATION_SAMPLES;


    // -------------------------------------------------
    // Variance
    // -------------------------------------------------

    double meanSquare =
        sumSquare /
        CALIBRATION_SAMPLES;

    double offsetSquare =
        offset * offset;

    double variance =
        meanSquare -
        offsetSquare;


    if (variance < 0)
    {
        variance = 0;
    }


    // -------------------------------------------------
    // RMS noise voltage
    // -------------------------------------------------

    float noiseVoltage =
        sqrt(variance);


    // -------------------------------------------------
    // Convert noise to current
    // -------------------------------------------------

    noise =
        noiseVoltage /
        ACS_SENSITIVITY;


    Serial.print("Offset = ");
    Serial.print(offset, 4);
    Serial.println(" V");


    Serial.print("Noise = ");
    Serial.print(
        noise * 1000.0,
        3
    );

    Serial.println(" mA");
}


// =====================================================
// MEASURE AC RMS CURRENT
// =====================================================

float measureRMSCurrent(
    int pin,
    float offset,
    float noise)
{
    double sum = 0.0;
    double sumSquare = 0.0;


    unsigned long startTime =
        micros();


    unsigned long sampleCount = 0;


    // -------------------------------------------------
    // Measure for 200 ms
    // -------------------------------------------------

    while (
        (micros() - startTime)
        < CURRENT_MEASUREMENT_TIME_US
    )
    {
        float voltage =
            readSensorVoltage(pin);


        // Remove ACS712 zero-current offset

        float current =
            (voltage - offset) /
            ACS_SENSITIVITY;


        sum += current;

        sumSquare +=
            current * current;


        sampleCount++;
    }


    if (sampleCount == 0)
    {
        return 0.0;
    }


    // -------------------------------------------------
    // Mean current
    // -------------------------------------------------

    double mean =
        sum /
        sampleCount;


    // -------------------------------------------------
    // Mean square current
    // -------------------------------------------------

    double meanSquare =
        sumSquare /
        sampleCount;


    // -------------------------------------------------
    // Remove DC component
    // -------------------------------------------------

    double variance =
        meanSquare -
        (mean * mean);


    if (variance < 0)
    {
        variance = 0;
    }


    // -------------------------------------------------
    // RMS current in amperes
    // -------------------------------------------------

    float measuredRMS =
        sqrt(variance);


    // -------------------------------------------------
    // Remove measured sensor noise
    // -------------------------------------------------

    float actualRMS =
        sqrt(
            max(
                0.0f,
                (measuredRMS * measuredRMS)
                -
                (noise * noise)
            )
        );


    // -------------------------------------------------
    // Remove small residual noise
    // -------------------------------------------------

    if (actualRMS < MINIMUM_CURRENT)
    {
        actualRMS = 0.0;
    }


    // -------------------------------------------------
    // Convert A -> mA
    // -------------------------------------------------

    float current_mA =
        actualRMS * 1000.0;


    return current_mA;
}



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

    Serial.println();
    Serial.println("========================================");
    Serial.println("FAULTWATCH NETWORK SETUP MODE");
    Serial.println("========================================");
    Serial.print("Connect phone/laptop to Wi-Fi: "); Serial.println(CONFIG_AP_SSID);
    Serial.print("Password: "); Serial.println(CONFIG_AP_PASSWORD);
    Serial.print("Open: http://"); Serial.println(CONFIG_AP_IP);
    Serial.println("Configure the new Wi-Fi and dashboard PC address.");

}

bool connectWiFi()
{
    loadNetworkConfig();
    WiFi.mode(WIFI_STA);
    WiFi.setAutoReconnect(true);
    WiFi.persistent(false);
    WiFi.begin(wifiSSID.c_str(), wifiPassword.c_str());

    Serial.println();
    Serial.println("========================================");
    Serial.println("WIFI CONNECTION");
    Serial.println("========================================");
    Serial.print("SSID: "); Serial.println(wifiSSID);
    Serial.print("MQTT broker: "); Serial.print(dashboardHost); Serial.print(":"); Serial.println(MQTT_PORT);


    unsigned long started = millis();
    while (WiFi.status() != WL_CONNECTED && millis() - started < 20000) {
        delay(250);
        Serial.print(".");
    }
    Serial.println();

    if (WiFi.status() == WL_CONNECTED) {
        Serial.println("WIFI: CONNECTED");
        Serial.print("ESP32 IP: "); Serial.println(WiFi.localIP());
        Serial.print("WiFi RSSI: "); Serial.println(WiFi.RSSI());
        lastWiFiAttempt = millis();
        return true;
    }

    Serial.println("WIFI: CONNECTION FAILED");
    startConfigPortal();
    return false;
}

// =====================================================
// CHECK WIFI CONNECTION
// =====================================================

void queueOfflineReading(const String& payload)
{
    if (offlineQueueCount < OFFLINE_QUEUE_SIZE) {
        offlineQueue[offlineQueueCount++] = payload;
        Serial.print("DASHBOARD: queued offline MQTT reading ");
        Serial.println(offlineQueueCount);
        return;
    }

    // Keep the newest samples if the queue is full.
    for (uint8_t i = 1; i < OFFLINE_QUEUE_SIZE; ++i) {
        offlineQueue[i - 1] = offlineQueue[i];
    }
    offlineQueue[OFFLINE_QUEUE_SIZE - 1] = payload;
    Serial.println("DASHBOARD: offline queue full; oldest reading replaced");
}

void allRelaysOff();

String relayStateForAcknowledgement()
{
    return (relayRTripped || relayYTripped || relayBTripped || relayNTripped) ? "isolated" : "not_isolated";
}

void publishResetAcknowledgement(const String &commandId, const String &status, const String &resultCode, const String &detail)
{
    if (!mqttClient.connected()) return;
    String payload = "{\"command_id\":\"" + commandId + "\",\"status\":\"" + status +
        "\",\"result_code\":\"" + resultCode + "\",\"detail\":\"" + detail +
        "\",\"relay_state\":\"" + relayStateForAcknowledgement() + "\"}";
    bool ok = mqttClient.publish(MQTT_ACK_TOPIC, payload.c_str(), false);
    Serial.print("RESET ACK ["); Serial.print(status); Serial.print("/"); Serial.print(resultCode);
    Serial.println(ok ? "] published" : "] PUBLISH FAILED");
}

// Whitespace-tolerant extraction of a top-level string field from a small
// JSON object, e.g. {"command": "reset_relay", "command_id": "abc"}.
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
    Serial.print("COMMAND RX: ");
    Serial.println(body);

    String commandId = jsonStringField(body, "command_id");
    String command = jsonStringField(body, "command");
    if (commandId.length() == 0 || command != "reset_relay") {
        Serial.println("COMMAND IGNORED: expected fields command=reset_relay and command_id");
        return;
    }

    // MQTT QoS 1 can redeliver. Return the same completed result for an ID
    // already handled; never clear the latch twice.
    if (commandId == lastResetCommandId) {
        publishResetAcknowledgement(commandId, "accepted", "duplicate_command", "Duplicate command acknowledged.");
        publishResetAcknowledgement(commandId, lastResetStatus, lastResetResultCode, lastResetDetail);
        return;
    }
    if (commandId == pendingResetId) return; // already queued, result will follow
    if (pendingResetId.length() > 0) {
        publishResetAcknowledgement(commandId, "rejected", "busy", "Another reset command is still being processed.");
        return;
    }

    // Do not decide here: this callback can run right after a slow SMS send,
    // when the last sensor sample is stale. The decision is made in
    // processPendingReset() once a fresh sample exists.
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
    lastConfirmedFaultType = -1;

    if (RESET_RECLOSES_RELAYS) {
        allRelaysOff(); // RELAY_OFF = contacts closed / line energized
        relayRTripped = relayYTripped = relayBTripped = relayNTripped = false;
        lastResetResultCode = "relays_reclosed";
        lastResetDetail = "Trip latch cleared and relays re-closed; protection re-armed and will re-trip if the fault persists.";
        Serial.println("RESET: relays re-closed, protection re-armed");
    } else {
        lastResetResultCode = "trip_latch_cleared";
        lastResetDetail = "Trip latch cleared; existing relay isolation is retained and no relay was energized.";
        Serial.println("RESET: trip latch cleared (relays kept isolated)");
    }
    lastResetStatus = "executed";
    publishResetAcknowledgement(commandId, lastResetStatus, lastResetResultCode, lastResetDetail);
}


bool connectMQTT()
{
    if (WiFi.status() != WL_CONNECTED || configPortalActive) {
        return false;
    }

    if (mqttClient.connected()) {
        dashboardConnected = true;
        return true;
    }

    if (millis() - lastMQTTAttempt < MQTT_RETRY_INTERVAL) {
        return false;
    }

    lastMQTTAttempt = millis();

    mqttClient.setServer(dashboardHost.c_str(), MQTT_PORT);
    mqttClient.setBufferSize(512);
    mqttClient.setKeepAlive(30);
    mqttClient.setSocketTimeout(2); // seconds; keeps a dead broker from freezing sampling

    String clientId = String(DEVICE_IDENTIFIER) + "-" + String((uint32_t)(ESP.getEfuseMac() & 0xFFFFFFFF), HEX);

    Serial.print("DASHBOARD: connecting to MQTT broker ");
    Serial.print(dashboardHost);
    Serial.print(":");
    Serial.println(MQTT_PORT);

    if (mqttClient.connect(clientId.c_str())) {
        dashboardConnected = true;

        Serial.println("DASHBOARD: MQTT CONNECTED");
        Serial.print("DASHBOARD MQTT TOPIC: ");
        Serial.println(MQTT_TOPIC);

        mqttClient.publish(
            "faultwatch/esp32-01/status",
            "online",
            true
        );
        mqttClient.subscribe(MQTT_COMMAND_TOPIC, 1);
        Serial.print("DASHBOARD MQTT COMMAND TOPIC: ");
        Serial.println(MQTT_COMMAND_TOPIC);

        while (offlineQueueCount > 0 && mqttClient.connected()) {
            bool sent = mqttClient.publish(
                MQTT_TOPIC,
                offlineQueue[0].c_str()
            );

            if (!sent) {
                Serial.println("DASHBOARD: failed to flush queued MQTT reading");
                break;
            }

            Serial.println("DASHBOARD: sent queued MQTT reading");

            for (uint8_t i = 1; i < offlineQueueCount; ++i) {
                offlineQueue[i - 1] = offlineQueue[i];
            }
            --offlineQueueCount;
            delay(20);
        }

        return true;
    }

    dashboardConnected = false;
    Serial.print("DASHBOARD: MQTT connection failed, state=");
    Serial.println(mqttClient.state());
    return false;
}

void sendMQTTPayload(String payload)
{
    if (!mqttClient.connected()) {
        dashboardConnected = false;
        queueOfflineReading(payload);
        return;
    }

    bool sent = mqttClient.publish(MQTT_TOPIC, payload.c_str());

    if (!sent) {
        dashboardConnected = false;
        Serial.println("DASHBOARD MQTT SEND: FAILED");
        queueOfflineReading(payload);
    }
}

void checkWiFi()
{
    static bool wifiWasDown = false;
    static uint16_t reconnectAttempts = 0;

    if (configPortalActive) {
        configServer.handleClient();
        return;
    }

    if (WiFi.status() == WL_CONNECTED) {
        if (wifiWasDown) {
            wifiWasDown = false;
            reconnectAttempts = 0;
            Serial.println("WIFI: reconnected");
        }
        if (lastWiFiAttempt == 0) {
            lastWiFiAttempt = millis();
        }

        mqttClient.loop();
        connectMQTT();
        return;
    }

    // Link is down. Never fall into setup-AP mode from here: that would drop
    // MQTT until a reboot. Setup mode is only entered if the initial boot
    // connection fails. Readings keep being queued offline meanwhile.
    if (!wifiWasDown) {
        wifiWasDown = true;
        lastWiFiAttempt = millis();
        Serial.println("WIFI: link lost - retrying");
    }

    dashboardConnected = false;
    if (mqttClient.connected()) {
        mqttClient.disconnect();
    }

    if (millis() - lastWiFiAttempt < WIFI_RETRY_INTERVAL) {
        return;
    }

    lastWiFiAttempt = millis();
    reconnectAttempts++;
    Serial.print("WIFI: reconnect attempt ");
    Serial.println(reconnectAttempts);
    WiFi.reconnect();
}

// =====================================================
// SEND READING TO FAULTWATCH DASHBOARD
// =====================================================

void sendReadingToDashboard(
    float currentR_mA,
    float currentY_mA,
    float currentB_mA,
    float voltageR,
    float voltageY,
    float voltageB,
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
// SETUP
// =====================================================


// ---------------- GSM + relay protection ----------------
void allRelaysOff() {
  digitalWrite(relayR, RELAY_OFF); digitalWrite(relayY, RELAY_OFF);
  digitalWrite(relayB, RELAY_OFF); digitalWrite(relayN, RELAY_OFF);
}
void setupRelays() {
  pinMode(relayR, OUTPUT); pinMode(relayY, OUTPUT);
  pinMode(relayB, OUTPUT); pinMode(relayN, OUTPUT); allRelaysOff();
}
bool sendFaultSMS(const FaultResult &f, const String &isolated) {
  if (!gsmReady) { Serial.println("SMS not sent: GSM not ready"); return false; }

  String msg = "FAULTWATCH ALERT\n";
  msg += "Fault type: " + String(f.typeName) + "\n";
  msg += "Affected phases: " + String(f.phaseName) + "\n";
  msg += "Distance from reference: ";
  if (f.valid && f.distanceKm >= 0) msg += String(f.distanceKm, 3) + " km";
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
    while (GSM.available()) { char c = (char)GSM.read(); Serial.write(c); if (c == '>') prompt = true; }
    if (prompt) break;
    delay(5);
  }
  if (!prompt) { Serial.println("SMS error: no modem prompt"); return false; }

  GSM.print(msg);
  GSM.write(26); // Ctrl+Z sends the SMS
  start = millis();
  String response;
  while (millis() - start < 30000) {
    while (GSM.available()) { char c = (char)GSM.read(); Serial.write(c); response += c; }
    if (response.indexOf("+CMGS:") >= 0 && response.indexOf("OK") >= 0) { Serial.println("Fault SMS sent"); return true; }
    if (response.indexOf("ERROR") >= 0) { Serial.println("SMS error: modem rejected message"); return false; }
    delay(5);
  }
  Serial.println("SMS status unknown");
  return false;
}
void setupGSM() {
  GSM.begin(GSM_BAUD, SERIAL_8N1, GSM_RX, GSM_TX); delay(2500);
  while(GSM.available()) GSM.read(); GSM.println("AT"); delay(500); String r;
  while(GSM.available()) r += char(GSM.read()); Serial.print(r);
  if(r.indexOf("OK")<0) { Serial.println("GSM warning: check power, wiring, baud"); return; }
  GSM.println("AT+CMGF=1"); delay(500); r=""; while(GSM.available()) r += char(GSM.read());
  gsmReady = r.indexOf("OK")>=0; Serial.println(gsmReady ? "GSM ready" : "GSM SMS mode failed");
}
void applyRelayProtection(const FaultResult &f, float currentR, float currentY, float currentB, float currentN) {
  if (protectionTripped) return;

  // The classifier supplies the phase flags and type; measured current gates
  // whether this cycle counts as a fault cycle.
  bool currentConfirms = (currentR >= FAULT_CURRENT_THRESHOLD_MA || currentY >= FAULT_CURRENT_THRESHOLD_MA ||
                          currentB >= FAULT_CURRENT_THRESHOLD_MA || currentN >= GROUND_CURRENT_THRESHOLD_MA);
  // CHK (single phase, no ground) is abnormal on this rig and is treated as a fault.
  bool isFault = (f.type != FAULT_NONE) && currentConfirms;

  if (!isFault) { faultConfirmationCount = 0; return; }

  // Count consecutive fault cycles regardless of sub-type, so a noisy
  // LL/LLG flip cannot keep restarting the confirmation.
  faultConfirmationCount++;
  Serial.print("Possible fault: confirmation ");
  Serial.print(faultConfirmationCount);
  Serial.print("/");
  Serial.println(FAULT_CONFIRMATION_COUNT);
  if (faultConfirmationCount < FAULT_CONFIRMATION_COUNT) return;

  String isolated = "";
  if (f.phaseR) { digitalWrite(relayR, RELAY_ON); relayRTripped = true; isolated += "R Phase, "; }
  if (f.phaseY) { digitalWrite(relayY, RELAY_ON); relayYTripped = true; isolated += "Y Phase, "; }
  if (f.phaseB) { digitalWrite(relayB, RELAY_ON); relayBTripped = true; isolated += "B Phase, "; }
  if (f.ground) { digitalWrite(relayN, RELAY_ON); relayNTripped = true; isolated += "Neutral, "; }
  if (isolated.length() >= 2) isolated.remove(isolated.length() - 2);

  if (isolated.length() == 0) { // fail-safe for an unhandled/abnormal classification
    digitalWrite(relayR, RELAY_ON); digitalWrite(relayY, RELAY_ON);
    digitalWrite(relayB, RELAY_ON); digitalWrite(relayN, RELAY_ON);
    relayRTripped = relayYTripped = relayBTripped = relayNTripped = true;
    isolated = "R Phase, Y Phase, B Phase, Neutral";
  }

  // Freeze what was seen at trip time; isolated inputs may float afterwards.
  latchedFault = f;
  haveLatchedFault = true;
  protectionTripped = true;

  Serial.println("========================================");
  Serial.println("PROTECTION TRIPPED; isolated: " + isolated);
  Serial.println("========================================");

  sendFaultSMS(f, isolated); // blocking (up to ~38 s) - relays are already open
}


void setup()
{
    // -------------------------------------------------
    // SERIAL
    // -------------------------------------------------

    Serial.begin(115200);

    delay(1000);
    mqttClient.setCallback(mqttMessageReceived);
    setupRelays();
    setupGSM();



    // -------------------------------------------------
    // ADC RESOLUTION
    // -------------------------------------------------

    analogReadResolution(12);


    // -------------------------------------------------
    // CURRENT ADC ATTENUATION
    // -------------------------------------------------

    analogSetPinAttenuation(
        currentPinR,
        ADC_11db
    );

    analogSetPinAttenuation(
        currentPinY,
        ADC_11db
    );

    analogSetPinAttenuation(
        currentPinB,
        ADC_11db
    );

    analogSetPinAttenuation(
        currentPinN,
        ADC_11db
    );


    // -------------------------------------------------
    // VOLTAGE ADC ATTENUATION
    // -------------------------------------------------

    analogSetPinAttenuation(
        voltagePinR,
        ADC_11db
    );

    analogSetPinAttenuation(
        voltagePinY,
        ADC_11db
    );

    analogSetPinAttenuation(
        voltagePinB,
        ADC_11db
    );


    // =================================================
    // SERIAL INFORMATION
    // =================================================

    Serial.println();

    Serial.println(
        "========================================"
    );

    Serial.println(
        " ESP32-S3 FAULTWATCH"
    );

    Serial.println(
        " AC RMS CURRENT + VOLTAGE"
    );

    Serial.println(
        "========================================"
    );


    Serial.println();

    Serial.println("CURRENT:");

    Serial.println("R -> GPIO 1");
    Serial.println("Y -> GPIO 2");
    Serial.println("B -> GPIO 3");
    Serial.println("N -> GPIO 4");


    Serial.println();

    Serial.println("VOLTAGE:");

    Serial.println("R -> GPIO 5");
    Serial.println("Y -> GPIO 6");
    Serial.println("B -> GPIO 7");


    Serial.println();

    Serial.println(
        "Current unit: mA"
    );

    Serial.println(
        "Voltage unit: AC RMS V"
    );

    Serial.println(
        "VCCK25 ratio: 5:1"
    );


    // =================================================
    // WIFI + MQTT (before calibration, so the ADC offsets and noise are
    // measured with the radio in the same state as during normal running)
    // =================================================

    connectWiFi();
    if (!configPortalActive && WiFi.status() == WL_CONNECTED) {
        connectMQTT();
    }

    // =================================================
    // CURRENT CALIBRATION
    // =================================================

    Serial.println();

    Serial.println(
        "========================================"
    );

    Serial.println(
        " CURRENT CALIBRATION"
    );

    Serial.println(
        "========================================"
    );


    Serial.println();

    Serial.println(
        "Turn OFF all loads."
    );

    Serial.println(
        "No current through ACS712 sensors."
    );








    delay(3000);


    // -------------------------------------------------
    // R
    // -------------------------------------------------

    calibrateSensor(
        currentPinR,
        offsetR,
        noiseR
    );


    // -------------------------------------------------
    // Y
    // -------------------------------------------------

    calibrateSensor(
        currentPinY,
        offsetY,
        noiseY
    );


    // -------------------------------------------------
    // B
    // -------------------------------------------------

    calibrateSensor(
        currentPinB,
        offsetB,
        noiseB
    );


    // -------------------------------------------------
    // N
    // -------------------------------------------------

    calibrateSensor(
        currentPinN,
        offsetN,
        noiseN
    );


    // =================================================
    // WIFI
    // =================================================



    // =================================================
    // READY
    // =================================================

    Serial.println();

    Serial.println(
        "========================================"
    );

    Serial.println(
        " MONITOR READY"
    );

    Serial.println(
        "========================================"
    );
}


// =====================================================
// MAIN LOOP
// =====================================================

void loop()
{
    static int lastPrintedType = -1;

    // Wi-Fi / MQTT are serviced before and between the (slow) measurements.
    checkWiFi();

    // Isolated conductors are NOT measured: a relay that has opened leaves the
    // ACS712 input floating, which would produce false readings.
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

    // Live classification from this cycle's readings.
    FaultResult live = classifyAndLocateFault(
        currentR, currentY, currentB, currentN,
        voltageR, voltageY, voltageB);

    // Reset-safety input: based on this cycle's sensor calculation only.
    lastOvercurrentFaultActive =
        live.valid && live.type != FAULT_NONE && live.type != FAULT_UNKNOWN &&
        (currentR >= FAULT_CURRENT_THRESHOLD_MA || currentY >= FAULT_CURRENT_THRESHOLD_MA ||
         currentB >= FAULT_CURRENT_THRESHOLD_MA || currentN >= GROUND_CURRENT_THRESHOLD_MA);
    lastFaultSampleAt = millis();

    processPendingReset(); // dashboard reset, evaluated against this fresh sample

    applyRelayProtection(live, currentR, currentY, currentB, currentN);

    // While latched, report the fault captured at trip time, not a fresh
    // classification of zeroed/isolated channels.
    FaultResult fault = (protectionTripped && haveLatchedFault) ? latchedFault : live;

    // Report on a timer, plus immediately on any event, so the dashboard
    // never misses a fault even though normal readings are sparse.
    static unsigned long lastReportAt = 0;
    static bool lastHasFault = false;
    static bool lastTripped = false;

    bool hasFault = fault.valid && fault.type != FAULT_NONE;
    bool reportDue = (lastReportAt == 0) || (millis() - lastReportAt >= NORMAL_REPORT_INTERVAL_MS);
    bool reportEvent = (hasFault != lastHasFault) ||               // fault appeared / cleared
                       (protectionTripped != lastTripped) ||       // relay tripped / reset
                       (faultConfirmationCount > 0);               // fault being confirmed

    if (reportDue || reportEvent) {
        sendReadingToDashboard(
            currentR, currentY, currentB,
            voltageR, voltageY, voltageB,
            fault);
        lastReportAt = millis();
    }
    lastHasFault = hasFault;
    lastTripped = protectionTripped;

    // One compact line per cycle.
    Serial.printf("I[mA] R=%.1f Y=%.1f B=%.1f N=%.1f | V[V] R=%.1f Y=%.1f B=%.1f%s\n",
                  currentR, currentY, currentB, currentN,
                  voltageR, voltageY, voltageB,
                  protectionTripped ? " | TRIPPED" : "");

    if (fault.valid && fault.type != FAULT_NONE && fault.type != FAULT_UNKNOWN) {
        Serial.printf("FAULT %s (%s) distance = %.3f km, loop R = %.1f ohm\n",
                      fault.typeName, fault.phaseName, fault.distanceKm, fault.loopResistanceOhm);
    }

    // Show the classifier block (type, loop resistance, ESTIMATED DISTANCE)
    // every cycle while a fault is present or latched, and once whenever the
    // status changes (e.g. back to NORMAL).
    if (VERBOSE_SERIAL || fault.type != FAULT_NONE || (int)fault.type != lastPrintedType) {
        printFaultResult(fault);
        lastPrintedType = (int)fault.type;
    }
}

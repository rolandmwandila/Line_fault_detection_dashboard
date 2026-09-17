#include <WiFi.h>
#include <WebServer.h>
#include <HTTPClient.h>
#include <ArduinoJson.h>
#include <Wire.h>
#include <LiquidCrystal_I2C.h>
#include <math.h>

// ============================================================
// WIFI CONFIGURATION
// ============================================================

// CHANGE THESE

const char* WIFI_SSID ="ZIWRATH";
const char* WIFI_PASSWORD ="12125555";
const char* DASHBOARD_API_URL = "http://192.168.1.51:8000/api/readings/";
const char* DEVICE_IDENTIFIER = "esp32-01";
// ============================================================
// WEB SERVER
// ============================================================

WebServer server(80);
// ============================================================
// I2C / LCD
// ============================================================

#define SDA_PIN 10
#define SCL_PIN 11

#define LCD_ADDRESS 0x27

LiquidCrystal_I2C lcd(LCD_ADDRESS,16,2);


// ============================================================
// CURRENT SENSOR PINS
// ============================================================

const int currentPinR = 1;
const int currentPinY = 2;
const int currentPinB = 3;
const int currentPinN = 4;


// ============================================================
// VOLTAGE SENSOR PINS
// ============================================================

const int voltagePinR = 5;
const int voltagePinY = 6;
const int voltagePinB = 7;


// ============================================================
// ADC CONFIGURATION
// ============================================================

const float ADC_REF = 3.3;

const int ADC_MAX = 4095;


// ============================================================
// ACS712 VOLTAGE DIVIDER
// ============================================================

const float ACS_R_TOP =
    10000.0;

const float ACS_R_BOTTOM =
    19900.0;


const float ACS_DIVIDER_GAIN =
    (
        ACS_R_TOP +
        ACS_R_BOTTOM
    )
    /
    ACS_R_BOTTOM;


// ============================================================
// ACS712-30A
// ============================================================

const float ACS_SENSITIVITY = 0.066;


// ============================================================
// VCCK25 VOLTAGE SENSOR
// ============================================================

const float VCCK25_RATIO =8.57;


// ============================================================
// AC CONFIGURATION
// ============================================================

const float AC_FREQUENCY =
    50.0;


// ============================================================
// MEASUREMENT TIME
// ============================================================

const unsigned long CURRENT_MEASUREMENT_TIME_US = 200000;


const unsigned long VOLTAGE_MEASUREMENT_TIME_US = 400000;


// ============================================================
// ADC OVERSAMPLING
// ============================================================

const int OVERSAMPLE_COUNT = 2;


// ============================================================
// CURRENT CALIBRATION
// ============================================================

float offsetR = 0.0;

float offsetY = 0.0;

float offsetB = 0.0;

float offsetN = 0.0;


// ============================================================
// CURRENT SENSOR NOISE
// ============================================================

float noiseR = 0.0;

float noiseY = 0.0;

float noiseB = 0.0;

float noiseN = 0.0;


// ============================================================
// MINIMUM CURRENT
// ============================================================

const float MINIMUM_CURRENT = 0.05;


// ============================================================
// FAULT CURRENT THRESHOLD
// ============================================================

const float FAULT_CURRENT_THRESHOLD_MA = 100.0;


// ============================================================
// GROUND CURRENT THRESHOLD
// ============================================================

const float GROUND_CURRENT_THRESHOLD_MA = 50.0;


// ============================================================
// NOMINAL VOLTAGE
// ============================================================

const float NOMINAL_VOLTAGE = 12.0;


// ============================================================
// LIVE VOLTAGE DATA
// ============================================================

float voltageR = 0.0;

float voltageY = 0.0;

float voltageB = 0.0;


// ============================================================
// LIVE CURRENT DATA
// ============================================================

float currentR = 0.0;

float currentY = 0.0;

float currentB = 0.0;

float currentN = 0.0;


// ============================================================
// FAULT INFORMATION
// ============================================================

String faultType = "NORMAL";

String faultPhases = "NONE";

bool faultDetected = false;


// ============================================================
// DASHBOARD CONNECTION
// ============================================================

bool dashboardConnected = false;


unsigned long lastDashboardRequest = 0;


// Dashboard considered disconnected
// if no request is received for 5 seconds.

const unsigned long DASHBOARD_TIMEOUT = 75000;


IPAddress dashboardClientIP;


// ============================================================
// MEASUREMENT TIMING
// ============================================================

unsigned long lastMeasurement =0;


const unsigned long MEASUREMENT_INTERVAL = 100;


// ============================================================
// WIFI MONITORING
// ============================================================

unsigned long lastWiFiCheck = 0;


const unsigned long WIFI_CHECK_INTERVAL = 5000;

const unsigned long DASHBOARD_POST_INTERVAL = 30000;

unsigned long lastDashboardPost = 0;

const float POWER_FACTOR = 1.0;

const float RATED_LOAD_WATTS = 500.0;


// ============================================================
// FAULT STRUCTURE
// ============================================================

struct FaultResult
{
    String type;

    String phases;
};


// ============================================================
// READ ACS712 SENSOR VOLTAGE
// ============================================================

float readSensorVoltage(
    int pin
)
{
    long totalADC = 0;


    for (
        int i = 0;
        i < OVERSAMPLE_COUNT;
        i++
    )
    {
        totalADC +=
            analogRead(pin);
    }


    float adcValue =
        (float)totalADC /
        OVERSAMPLE_COUNT;


    float adcVoltage =
        adcValue *
        (
            ADC_REF /
            ADC_MAX
        );


    float sensorVoltage =
        adcVoltage *
        ACS_DIVIDER_GAIN;


    return sensorVoltage;
}


// ============================================================
// READ VCCK25 ADC VOLTAGE
// ============================================================

float readVCCK25ADCVoltage(
    int pin
)
{
    long totalADC = 0;


    for (
        int i = 0;
        i < OVERSAMPLE_COUNT;
        i++
    )
    {
        totalADC +=
            analogRead(pin);
    }


    float adcValue =
        (float)totalADC /
        OVERSAMPLE_COUNT;


    float adcVoltage =
        adcValue *
        (
            ADC_REF /
            ADC_MAX
        );


    return adcVoltage;
}


// ============================================================
// MEASURE AC RMS VOLTAGE
// ============================================================

float measureRMSVoltage(
    int pin
)
{
    double sum = 0.0;

    double sumSquare = 0.0;


    unsigned long startTime =
        micros();


    unsigned long sampleCount =
        0;


    while (
        (
            micros() -
            startTime
        )
        <
        VOLTAGE_MEASUREMENT_TIME_US
    )
    {
        float voltage =
            readVCCK25ADCVoltage(
                pin
            );


        sum += voltage;


        sumSquare +=
            voltage *
            voltage;


        sampleCount++;
    }


    if (
        sampleCount == 0
    )
    {
        return 0.0;
    }


    double meanVoltage =
        sum /
        sampleCount;


    double meanSquare =
        sumSquare /
        sampleCount;


    double variance =
        meanSquare -
        (
            meanVoltage *
            meanVoltage
        );


    if (
        variance < 0
    )
    {
        variance = 0;
    }


    float rmsADCVoltage =
        sqrt(
            variance
        );


    float rmsInputVoltage =
        rmsADCVoltage *
        VCCK25_RATIO;


    return rmsInputVoltage;
}


// ============================================================
// CALIBRATE CURRENT SENSOR
// ============================================================

void calibrateSensor(
    int pin,
    float &offset,
    float &noise
)
{
    const int
    CALIBRATION_SAMPLES =
        2000;


    double sum = 0.0;

    double sumSquare = 0.0;


    Serial.println(
        "Calibrating sensor..."
    );


    for (
        int i = 0;
        i <
        CALIBRATION_SAMPLES;
        i++
    )
    {
        float voltage =
            readSensorVoltage(
                pin
            );


        sum += voltage;


        sumSquare +=
            voltage *
            voltage;


        delayMicroseconds(
            200
        );
    }


    offset =
        sum /
        CALIBRATION_SAMPLES;


    double meanSquare =
        sumSquare /
        CALIBRATION_SAMPLES;


    double offsetSquare =
        offset *
        offset;


    double variance =
        meanSquare -
        offsetSquare;


    if (
        variance < 0
    )
    {
        variance = 0;
    }


    float noiseVoltage =
        sqrt(
            variance
        );


    noise =
        noiseVoltage /
        ACS_SENSITIVITY;


    Serial.print(
        "Offset = "
    );

    Serial.print(
        offset,
        4
    );

    Serial.println(
        " V"
    );


    Serial.print(
        "Noise = "
    );

    Serial.print(
        noise * 1000.0,
        3
    );

    Serial.println(
        " mA"
    );
}


// ============================================================
// MEASURE AC RMS CURRENT
// ============================================================

float measureRMSCurrent(
    int pin,
    float offset,
    float noise
)
{
    double sum = 0.0;

    double sumSquare = 0.0;


    unsigned long startTime =
        micros();


    unsigned long sampleCount =
        0;


    while (
        (
            micros() -
            startTime
        )
        <
        CURRENT_MEASUREMENT_TIME_US
    )
    {
        float voltage =
            readSensorVoltage(
                pin
            );


        float current =
            (
                voltage -
                offset
            )
            /
            ACS_SENSITIVITY;


        sum += current;


        sumSquare +=
            current *
            current;


        sampleCount++;
    }


    if (
        sampleCount == 0
    )
    {
        return 0.0;
    }


    double mean =
        sum /
        sampleCount;


    double meanSquare =
        sumSquare /
        sampleCount;


    double variance =
        meanSquare -
        (
            mean *
            mean
        );


    if (
        variance < 0
    )
    {
        variance = 0;
    }


    float measuredRMS =
        sqrt(
            variance
        );


    float noiseSquared =
        noise *
        noise;


    float measuredSquared =
        measuredRMS *
        measuredRMS;


    float actualRMS =
        sqrt(
            max(
                0.0f,
                measuredSquared -
                noiseSquared
            )
        );


    if (
        actualRMS <
        MINIMUM_CURRENT
    )
    {
        actualRMS = 0.0;
    }


    float current_mA =
        actualRMS *
        1000.0;


    return current_mA;
}


// ============================================================
// CURRENT-BASED FAULT CLASSIFIER
// ============================================================

FaultResult classifyFault(
    float IR,
    float IY,
    float IB,
    float IN
)
{
    FaultResult result;


    // ========================================================
    // PHASE FAULT DETECTION
    // ========================================================

    bool R_fault =
        (
            IR >=
            FAULT_CURRENT_THRESHOLD_MA
        );


    bool Y_fault =
        (
            IY >=
            FAULT_CURRENT_THRESHOLD_MA
        );


    bool B_fault =
        (
            IB >=
            FAULT_CURRENT_THRESHOLD_MA
        );


    // ========================================================
    // GROUND DETECTION
    // ========================================================

    bool groundFault =
        (
            IN >=
            GROUND_CURRENT_THRESHOLD_MA
        );


    // ========================================================
    // COUNT FAULTED PHASES
    // ========================================================

    int faultedPhases =
        0;


    if (R_fault)
    {
        faultedPhases++;
    }


    if (Y_fault)
    {
        faultedPhases++;
    }


    if (B_fault)
    {
        faultedPhases++;
    }


    // ========================================================
    // SINGLE LINE TO GROUND
    // ========================================================

    if (
        faultedPhases == 1
    )
    {
        if (R_fault)
        {
            result.type =
                "LG";

            result.phases =
                "R-G";
        }

        else if (Y_fault)
        {
            result.type =
                "LG";

            result.phases =
                "Y-G";
        }

        else
        {
            result.type =
                "LG";

            result.phases =
                "B-G";
        }


        return result;
    }


    // ========================================================
    // TWO PHASE FAULT
    // ========================================================

    if (
        faultedPhases == 2
    )
    {
        // ----------------------------------------------------
        // R-Y
        // ----------------------------------------------------

        if (
            R_fault &&
            Y_fault
        )
        {
            if (groundFault)
            {
                result.type =
                    "LLG";

                result.phases =
                    "R-Y-G";
            }

            else
            {
                result.type =
                    "LL";

                result.phases =
                    "R-Y";
            }


            return result;
        }


        // ----------------------------------------------------
        // Y-B
        // ----------------------------------------------------

        if (
            Y_fault &&
            B_fault
        )
        {
            if (groundFault)
            {
                result.type =
                    "LLG";

                result.phases =
                    "Y-B-G";
            }

            else
            {
                result.type =
                    "LL";

                result.phases =
                    "Y-B";
            }


            return result;
        }


        // ----------------------------------------------------
        // B-R
        // ----------------------------------------------------

        if (
            B_fault &&
            R_fault
        )
        {
            if (groundFault)
            {
                result.type =
                    "LLG";

                result.phases =
                    "B-R-G";
            }

            else
            {
                result.type =
                    "LL";

                result.phases =
                    "B-R";
            }


            return result;
        }
    }


    // ========================================================
    // THREE PHASE FAULT
    // ========================================================

    if (
        faultedPhases == 3
    )
    {
        if (groundFault)
        {
            result.type =
                "LLLG";

            result.phases =
                "R-Y-B-G";
        }

        else
        {
            result.type =
                "LLL";

            result.phases =
                "R-Y-B";
        }


        return result;
    }


    // ========================================================
    // NORMAL
    // ========================================================

    result.type =
        "NORMAL";

    result.phases =
        "NONE";


    return result;
}


// ============================================================
// UPDATE FAULT CLASSIFICATION
// ============================================================

void updateFaultClassification()
{
    FaultResult result =
        classifyFault(
            currentR,
            currentY,
            currentB,
            currentN
        );


    faultType =
        result.type;


    faultPhases =
        result.phases;


    if (
        faultType ==
        "NORMAL"
    )
    {
        faultDetected =
            false;
    }

    else
    {
        faultDetected =
            true;
    }
}


// ============================================================
// LCD CURRENT DISPLAY
// ============================================================

void displayCurrents()
{
    lcd.clear();


    lcd.setCursor(
        0,
        0
    );

    lcd.print(
        "R:"
    );

    lcd.print(
        currentR,
        0
    );

    lcd.print(
        "mA"
    );


    lcd.setCursor(
        9,
        0
    );

    lcd.print(
        "Y:"
    );

    lcd.print(
        currentY,
        0
    );

    lcd.print(
        "mA"
    );


    lcd.setCursor(
        0,
        1
    );

    lcd.print(
        "B:"
    );

    lcd.print(
        currentB,
        0
    );

    lcd.print(
        "mA"
    );


    lcd.setCursor(
        9,
        1
    );

    lcd.print(
        "N:"
    );

    lcd.print(
        currentN,
        0
    );

    lcd.print(
        "mA"
    );
}


// ============================================================
// LCD VOLTAGE DISPLAY
// ============================================================

void displayVoltages()
{
    lcd.clear();


    lcd.setCursor(
        0,
        0
    );

    lcd.print(
        "VR:"
    );

    lcd.print(
        voltageR,
        1
    );

    lcd.print(
        "V"
    );


    lcd.setCursor(
        0,
        1
    );

    lcd.print(
        "VY:"
    );

    lcd.print(
        voltageY,
        1
    );

    lcd.print(
        "V"
    );


    delay(
        1200
    );


    lcd.clear();


    lcd.setCursor(
        0,
        0
    );

    lcd.print(
        "VB:"
    );

    lcd.print(
        voltageB,
        1
    );

    lcd.print(
        "V"
    );


    delay(
        1200
    );
}


// ============================================================
// LCD FAULT DISPLAY
// ============================================================

void displayFault()
{
    lcd.clear();


    lcd.setCursor(
        0,
        0
    );

    lcd.print(
        "FAULT:"
    );

    lcd.print(
        faultType
    );


    lcd.setCursor(
        0,
        1
    );

    lcd.print(
        faultPhases
    );


    delay(
        2000
    );
}


// ============================================================
// WIFI CONNECTION
// ============================================================

void connectWiFi()
{
    Serial.println();

    Serial.println(
        "========================================"
    );

    Serial.println(
        "              WIFI"
    );

    Serial.println(
        "========================================"
    );


    WiFi.mode(
        WIFI_STA
    );


    WiFi.begin(
        WIFI_SSID,
        WIFI_PASSWORD
    );


    Serial.print(
        "Connecting to: "
    );

    Serial.println(
        WIFI_SSID
    );


    lcd.clear();

    lcd.setCursor(
        0,
        0
    );

    lcd.print(
        "WIFI"
    );

    lcd.setCursor(
        0,
        1
    );

    lcd.print(
        "CONNECTING..."
    );


    int attempts =
        0;


    while (
        WiFi.status() !=
        WL_CONNECTED &&
        attempts < 30
    )
    {
        delay(
            500
        );


        Serial.print(
            "."
        );


        attempts++;
    }


    Serial.println();


    if (
        WiFi.status() ==
        WL_CONNECTED
    )
    {
        Serial.println(
            "WIFI: CONNECTED"
        );


        Serial.print(
            "ESP32 IP: "
        );

        Serial.println(
            WiFi.localIP()
        );


        Serial.print(
            "WiFi RSSI: "
        );

        Serial.print(
            WiFi.RSSI()
        );

        Serial.println(
            " dBm"
        );


        Serial.println();

        Serial.println(
            "DASHBOARD: NOT CONNECTED"
        );


        lcd.clear();

        lcd.setCursor(
            0,
            0
        );

        lcd.print(
            "WIFI CONNECTED"
        );

        lcd.setCursor(
            0,
            1
        );

        lcd.print(
            WiFi.localIP()
        );


        delay(
            2500
        );
    }

    else
    {
        Serial.println(
            "WIFI: CONNECTION FAILED"
        );


        lcd.clear();

        lcd.setCursor(
            0,
            0
        );

        lcd.print(
            "WIFI FAILED"
        );

        lcd.setCursor(
            0,
            1
        );

        lcd.print(
            "CHECK NETWORK"
        );


        delay(
            2000
        );
    }
}


// ============================================================
// CHECK WIFI CONNECTION
// ============================================================

void checkWiFi()
{
    if (
        millis() -
        lastWiFiCheck <
        WIFI_CHECK_INTERVAL
    )
    {
        return;
    }


    lastWiFiCheck =
        millis();


    if (
        WiFi.status() !=
        WL_CONNECTED
    )
    {
        Serial.println();

        Serial.println(
            "WIFI: DISCONNECTED"
        );


        dashboardConnected =
            false;


        WiFi.disconnect();


        WiFi.begin(
            WIFI_SSID,
            WIFI_PASSWORD
        );


        return;
    }


    // --------------------------------------------------------
    // If Wi-Fi was restored
    // --------------------------------------------------------

    static bool previousWiFiState =
        true;


    if (
        !previousWiFiState
    )
    {
        Serial.println();

        Serial.println(
            "WIFI: RECONNECTED"
        );


        Serial.print(
            "ESP32 IP: "
        );

        Serial.println(
            WiFi.localIP()
        );
    }


    previousWiFiState =
        true;
}


// ============================================================
// CHECK DASHBOARD CONNECTION
// ============================================================

void checkDashboardConnection()
{
    if (
        dashboardConnected &&
        (
            millis() -
            lastDashboardRequest
        ) >
        DASHBOARD_TIMEOUT
    )
    {
        dashboardConnected =
            false;


        Serial.println();

        Serial.println(
            "----------------------------------------"
        );

        Serial.println(
            "DASHBOARD: DISCONNECTED"
        );

        Serial.println(
            "No data request received for 5 seconds."
        );

        Serial.println(
            "----------------------------------------"
        );
    }
}


// ============================================================
// POST READING TO DASHBOARD
// ============================================================

void postReadingToDashboard()
{
    if (
        WiFi.status() !=
        WL_CONNECTED
    )
    {
        return;
    }


    float currentRA = currentR / 1000.0;
    float currentYA = currentY / 1000.0;
    float currentBA = currentB / 1000.0;
    float activePower =
        (
            voltageR * currentRA +
            voltageY * currentYA +
            voltageB * currentBA
        ) *
        POWER_FACTOR;


    StaticJsonDocument<768> payload;
    payload["device_identifier"] = DEVICE_IDENTIFIER;
    payload["phase_r_voltage"] = voltageR;
    payload["phase_y_voltage"] = voltageY;
    payload["phase_b_voltage"] = voltageB;
    payload["phase_r_current"] = currentRA;
    payload["phase_y_current"] = currentYA;
    payload["phase_b_current"] = currentBA;
    payload["frequency"] = AC_FREQUENCY;
    payload["power_factor"] = POWER_FACTOR;
    payload["active_power"] = activePower;
    payload["system_load"] = constrain(
        activePower / RATED_LOAD_WATTS * 100.0,
        0.0,
        100.0
    );
    payload["fault_status"] = faultDetected;
    payload["fault_type"] = faultDetected ? faultType : "";
    payload["fault_distance"] = nullptr;
    payload["fault_location"] = faultDetected ? faultPhases : "";


    String body;
    serializeJson(payload, body);

    HTTPClient http;
    http.setTimeout(5000);
    http.begin(DASHBOARD_API_URL);
    http.addHeader("Content-Type", "application/json");
    int statusCode = http.POST(body);

    Serial.print("Dashboard HTTP: ");
    Serial.println(statusCode);
    if (statusCode > 0) {
        dashboardConnected = statusCode >= 200 && statusCode < 300;
        if (dashboardConnected) {
            lastDashboardRequest = millis();
        }
    } else {
        dashboardConnected = false;
        Serial.print("Dashboard error: ");
        Serial.println(http.errorToString(statusCode).c_str());
    }

    http.end();
}


// ============================================================
// ROOT WEB PAGE
// ============================================================

void handleRoot()
{
    String html = "";


    html +=
        "<!DOCTYPE html>";

    html +=
        "<html>";

    html +=
        "<head>";

    html +=
        "<title>FaultWatch ESP32-S3</title>";

    html +=
        "</head>";

    html +=
        "<body>";

    html +=
        "<h1>FaultWatch ESP32-S3</h1>";

    html +=
        "<p>Fault detection system is running.</p>";

    html +=
        "<p>API:</p>";

    html +=
        "<p><a href='/data'>/data</a></p>";

    html +=
        "<p><a href='/status'>/status</a></p>";

    html +=
        "</body>";

    html +=
        "</html>";


    server.send(
        200,
        "text/html",
        html
    );
}


// ============================================================
// JSON DATA ENDPOINT
// ============================================================

void handleData()
{
    // ========================================================
    // DASHBOARD CONNECTION DETECTION
    // ========================================================

    lastDashboardRequest =
        millis();


    IPAddress clientIP =
        server.client().remoteIP();


    bool newConnection =
        !dashboardConnected;


    dashboardConnected =
        true;


    dashboardClientIP =
        clientIP;


    if (
        newConnection
    )
    {
        Serial.println();

        Serial.println(
            "========================================"
        );

        Serial.println(
            "DASHBOARD: CONNECTED"
        );

        Serial.print(
            "CLIENT IP: "
        );

        Serial.println(
            dashboardClientIP
        );

        Serial.println(
            "========================================"
        );
    }


    // ========================================================
    // BUILD JSON
    // ========================================================

    String json = "{";


    // --------------------------------------------------------
    // VOLTAGES
    // --------------------------------------------------------

    json +=
        "\"voltageR\":";

    json +=
        String(
            voltageR,
            2
        );


    json += ",";


    json +=
        "\"voltageY\":";

    json +=
        String(
            voltageY,
            2
        );


    json += ",";


    json +=
        "\"voltageB\":";

    json +=
        String(
            voltageB,
            2
        );


    // --------------------------------------------------------
    // CURRENTS
    // --------------------------------------------------------

    json += ",";


    json +=
        "\"currentR\":";

    json +=
        String(
            currentR,
            1
        );


    json += ",";


    json +=
        "\"currentY\":";

    json +=
        String(
            currentY,
            1
        );


    json += ",";


    json +=
        "\"currentB\":";

    json +=
        String(
            currentB,
            1
        );


    json += ",";


    json +=
        "\"currentN\":";

    json +=
        String(
            currentN,
            1
        );


    // --------------------------------------------------------
    // FAULT
    // --------------------------------------------------------

    json += ",";


    json +=
        "\"faultType\":\"";

    json +=
        faultType;

    json +=
        "\"";


    json += ",";


    json +=
        "\"faultPhases\":\"";

    json +=
        faultPhases;

    json +=
        "\"";


    json += ",";


    json +=
        "\"faultDetected\":";

    json +=
        (
            faultDetected
            ? "true"
            : "false"
        );


    // --------------------------------------------------------
    // WIFI
    // --------------------------------------------------------

    json += ",";


    json +=
        "\"wifiConnected\":";

    json +=
        (
            WiFi.status() ==
            WL_CONNECTED
            ? "true"
            : "false"
        );


    json += ",";


    json +=
        "\"wifiRSSI\":";

    json +=
        String(
            WiFi.RSSI()
        );


    json += ",";


    json +=
        "\"ipAddress\":\"";

    json +=
        WiFi.localIP().toString();

    json +=
        "\"";


    // --------------------------------------------------------
    // DASHBOARD
    // --------------------------------------------------------

    json += ",";


    json +=
        "\"dashboardConnected\":";

    json +=
        (
            dashboardConnected
            ? "true"
            : "false"
        );


    json += ",";


    json +=
        "\"dashboardClientIP\":\"";

    json +=
        dashboardClientIP.toString();

    json +=
        "\"";


    // --------------------------------------------------------
    // UPTIME
    // --------------------------------------------------------

    json += ",";


    json +=
        "\"uptime\":";

    json +=
        String(
            millis() /
            1000
        );


    json +=
        "}";


    // ========================================================
    // CORS
    // ========================================================

    server.sendHeader(
        "Access-Control-Allow-Origin",
        "*"
    );


    server.sendHeader(
        "Access-Control-Allow-Methods",
        "GET,OPTIONS"
    );


    server.sendHeader(
        "Access-Control-Allow-Headers",
        "*"
    );


    // ========================================================
    // SEND JSON
    // ========================================================

    server.send(
        200,
        "application/json",
        json
    );
}


// ============================================================
// STATUS ENDPOINT
// ============================================================

void handleStatus()
{
    String json = "{";


    json +=
        "\"device\":\"ESP32-S3\"";


    json += ",";


    json +=
        "\"system\":\"FaultWatch\"";


    json += ",";


    json +=
        "\"wifiConnected\":";


    json +=
        (
            WiFi.status() ==
            WL_CONNECTED
            ? "true"
            : "false"
        );


    json += ",";


    json +=
        "\"dashboardConnected\":";


    json +=
        (
            dashboardConnected
            ? "true"
            : "false"
        );


    json += ",";


    json +=
        "\"ip\":\"";


    json +=
        WiFi.localIP().toString();


    json +=
        "\"";


    json += ",";


    json +=
        "\"faultType\":\"";


    json +=
        faultType;


    json +=
        "\"";


    json += "}";


    server.sendHeader(
        "Access-Control-Allow-Origin",
        "*"
    );


    server.send(
        200,
        "application/json",
        json
    );
}


// ============================================================
// OPTIONS REQUEST
// ============================================================

void handleOptions()
{
    server.sendHeader(
        "Access-Control-Allow-Origin",
        "*"
    );


    server.sendHeader(
        "Access-Control-Allow-Methods",
        "GET,OPTIONS"
    );


    server.sendHeader(
        "Access-Control-Allow-Headers",
        "*"
    );


    server.send(
        204
    );
}


// ============================================================
// START WEB SERVER
// ============================================================

void startWebServer()
{
    // --------------------------------------------------------
    // ROOT
    // --------------------------------------------------------

    server.on(
        "/",
        HTTP_GET,
        handleRoot
    );


    // --------------------------------------------------------
    // DATA
    // --------------------------------------------------------

    server.on(
        "/data",
        HTTP_GET,
        handleData
    );


    // --------------------------------------------------------
    // STATUS
    // --------------------------------------------------------

    server.on(
        "/status",
        HTTP_GET,
        handleStatus
    );


    // --------------------------------------------------------
    // OPTIONS
    // --------------------------------------------------------

    server.on(
        "/data",
        HTTP_OPTIONS,
        handleOptions
    );


    server.on(
        "/status",
        HTTP_OPTIONS,
        handleOptions
    );


    // --------------------------------------------------------
    // START
    // --------------------------------------------------------

    server.begin();


    Serial.println();

    Serial.println(
        "========================================"
    );

    Serial.println(
        "HTTP SERVER STARTED"
    );

    Serial.println(
        "========================================"
    );


    Serial.print(
        "DATA URL: http://"
    );

    Serial.print(
        WiFi.localIP()
    );

    Serial.println(
        "/data"
    );


    Serial.print(
        "STATUS URL: http://"
    );

    Serial.print(
        WiFi.localIP()
    );

    Serial.println(
        "/status"
    );


    Serial.println();

    Serial.println(
        "DASHBOARD: NOT CONNECTED"
    );
}


// ============================================================
// SETUP
// ============================================================

void setup()
{
    // ========================================================
    // SERIAL
    // ========================================================

    Serial.begin(
        115200
    );


    delay(
        1000
    );


    // ========================================================
    // I2C
    // ========================================================

    Wire.begin(
        SDA_PIN,
        SCL_PIN
    );


    // ========================================================
    // LCD
    // ========================================================

    lcd.init();

    lcd.backlight();

    lcd.clear();


    lcd.setCursor(
        0,
        0
    );

    lcd.print(
        "FAULTWATCH"
    );


    lcd.setCursor(
        0,
        1
    );

    lcd.print(
        "STARTING..."
    );


    delay(
        1500
    );


    // ========================================================
    // ADC
    // ========================================================

    analogReadResolution(
        12
    );


    // ========================================================
    // CURRENT ADC ATTENUATION
    // ========================================================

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


    // ========================================================
    // VOLTAGE ADC ATTENUATION
    // ========================================================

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


    // ========================================================
    // SERIAL INFORMATION
    // ========================================================

    Serial.println();

    Serial.println(
        "========================================"
    );

    Serial.println(
        "       ESP32-S3 FAULTWATCH"
    );

    Serial.println(
        "========================================"
    );


    Serial.println();

    Serial.println(
        "CURRENT SENSORS:"
    );

    Serial.println(
        "IR -> GPIO 1"
    );

    Serial.println(
        "IY -> GPIO 2"
    );

    Serial.println(
        "IB -> GPIO 3"
    );

    Serial.println(
        "IN -> GPIO 4"
    );


    Serial.println();

    Serial.println(
        "VOLTAGE SENSORS:"
    );

    Serial.println(
        "VR -> GPIO 5"
    );

    Serial.println(
        "VY -> GPIO 6"
    );

    Serial.println(
        "VB -> GPIO 7"
    );


    Serial.println();

    Serial.println(
        "LCD:"
    );

    Serial.println(
        "SDA -> GPIO 10"
    );

    Serial.println(
        "SCL -> GPIO 11"
    );


    // ========================================================
    // CALIBRATION
    // ========================================================

    Serial.println();

    Serial.println(
        "========================================"
    );

    Serial.println(
        "       CURRENT CALIBRATION"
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


    lcd.clear();


    lcd.setCursor(
        0,
        0
    );

    lcd.print(
        "CALIBRATION"
    );


    lcd.setCursor(
        0,
        1
    );

    lcd.print(
        "LOADS OFF"
    );


    delay(
        3000
    );


    // --------------------------------------------------------
    // R
    // --------------------------------------------------------

    calibrateSensor(
        currentPinR,
        offsetR,
        noiseR
    );


    // --------------------------------------------------------
    // Y
    // --------------------------------------------------------

    calibrateSensor(
        currentPinY,
        offsetY,
        noiseY
    );


    // --------------------------------------------------------
    // B
    // --------------------------------------------------------

    calibrateSensor(
        currentPinB,
        offsetB,
        noiseB
    );


    // --------------------------------------------------------
    // N
    // --------------------------------------------------------

    calibrateSensor(
        currentPinN,
        offsetN,
        noiseN
    );


    // ========================================================
    // WIFI
    // ========================================================

    connectWiFi();


    // ========================================================
    // START SERVER
    // ========================================================

    if (
        WiFi.status() ==
        WL_CONNECTED
    )
    {
        startWebServer();
    }


    // ========================================================
    // SYSTEM READY
    // ========================================================

    Serial.println();

    Serial.println(
        "========================================"
    );

    Serial.println(
        "          SYSTEM READY"
    );

    Serial.println(
        "========================================"
    );


    if (
        WiFi.status() ==
        WL_CONNECTED
    )
    {
        Serial.print(
            "ESP32 IP: "
        );

        Serial.println(
            WiFi.localIP()
        );


        Serial.println();

        Serial.println(
            "Waiting for FaultWatch dashboard..."
        );
    }


    lcd.clear();


    lcd.setCursor(
        0,
        0
    );

    lcd.print(
        "FAULTWATCH"
    );


    lcd.setCursor(
        0,
        1
    );

    lcd.print(
        "READY"
    );


    delay(
        1500
    );
}


// ============================================================
// MAIN LOOP
// ============================================================

void loop()
{
    // ========================================================
    // PROCESS WEB REQUESTS
    // ========================================================

    server.handleClient();


    // ========================================================
    // CHECK WIFI
    // ========================================================

    checkWiFi();


    // ========================================================
    // CHECK DASHBOARD
    // ========================================================

    checkDashboardConnection();


    // ========================================================
    // MEASUREMENT TIMING
    // ========================================================

    if (
        millis() -
        lastMeasurement <
        MEASUREMENT_INTERVAL
    )
    {
        return;
    }


    lastMeasurement =
        millis();


    // ========================================================
    // CURRENT MEASUREMENTS
    // ========================================================

    currentR =
        measureRMSCurrent(
            currentPinR,
            offsetR,
            noiseR
        );


    currentY =
        measureRMSCurrent(
            currentPinY,
            offsetY,
            noiseY
        );


    currentB =
        measureRMSCurrent(
            currentPinB,
            offsetB,
            noiseB
        );


    currentN =
        measureRMSCurrent(
            currentPinN,
            offsetN,
            noiseN
        );


    // ========================================================
    // VOLTAGE MEASUREMENTS
    // ========================================================

    voltageR =
        measureRMSVoltage(
            voltagePinR
        );


    voltageY =
        measureRMSVoltage(
            voltagePinY
        );


    voltageB =
        measureRMSVoltage(
            voltagePinB
        );


    // ========================================================
    // FAULT CLASSIFICATION
    // ========================================================

    updateFaultClassification();


    // ========================================================
    // DASHBOARD TELEMETRY
    // ========================================================

    if (
        millis() -
        lastDashboardPost >=
        DASHBOARD_POST_INTERVAL
    )
    {
        lastDashboardPost = millis();
        postReadingToDashboard();
    }


    // ========================================================
    // SERIAL MEASUREMENTS
    // ========================================================

    Serial.println();

    Serial.println(
        "========== FAULTWATCH =========="
    );


    Serial.print(
        "VR: "
    );

    Serial.print(
        voltageR,
        2
    );

    Serial.println(
        " V"
    );


    Serial.print(
        "VY: "
    );

    Serial.print(
        voltageY,
        2
    );

    Serial.println(
        " V"
    );


    Serial.print(
        "VB: "
    );

    Serial.print(
        voltageB,
        2
    );

    Serial.println(
        " V"
    );


    Serial.println();


    Serial.print(
        "IR: "
    );

    Serial.print(
        currentR,
        1
    );

    Serial.println(
        " mA"
    );


    Serial.print(
        "IY: "
    );

    Serial.print(
        currentY,
        1
    );

    Serial.println(
        " mA"
    );


    Serial.print(
        "IB: "
    );

    Serial.print(
        currentB,
        1
    );

    Serial.println(
        " mA"
    );


    Serial.print(
        "IN: "
    );

    Serial.print(
        currentN,
        1
    );

    Serial.println(
        " mA"
    );


    Serial.println();


    Serial.print(
        "FAULT TYPE: "
    );

    Serial.println(
        faultType
    );


    Serial.print(
        "PHASES: "
    );

    Serial.println(
        faultPhases
    );


    // ========================================================
    // CONNECTION STATUS
    // ========================================================

    Serial.println();


    if (
        WiFi.status() ==
        WL_CONNECTED
    )
    {
        Serial.println(
            "WIFI: CONNECTED"
        );


        Serial.print(
            "IP: "
        );

        Serial.println(
            WiFi.localIP()
        );
    }

    else
    {
        Serial.println("WIFI: DISCONNECTED");
    }
    if (
        dashboardConnected
    )
    {
        Serial.println("DASHBOARD: CONNECTED");

        Serial.print("DASHBOARD IP: ");

        Serial.println(dashboardClientIP);
    }

    else
    {
        Serial.println(
            "DASHBOARD: NOT CONNECTED"
        );
    }
    Serial.println(
        "===============================");
    // ========================================================
    // LCD
    // ========================================================

    displayCurrents();
    delay(1000);
    displayVoltages();
    displayFault();
    delay(500);
}
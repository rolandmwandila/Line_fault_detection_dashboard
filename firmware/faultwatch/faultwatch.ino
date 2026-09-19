
#include <Wire.h>
#include <LiquidCrystal_I2C.h>
#include <WiFi.h>
#include <HTTPClient.h>
#include <ArduinoJson.h>
#include <WiFiManager.h>
#include <math.h>

// =====================================================
// WIFI / DASHBOARD CONFIGURATION
// =====================================================

const char* DEVICE_IDENTIFIER = "esp32-01";
// Keep this equal to the dashboard PC's LAN IPv4 address.
const char* DASHBOARD_API_URL = "http://192.168.1.151:8000/api/readings/";
const float POWER_FACTOR = 1.0;
const float RATED_LOAD_WATTS = 500.0;
const unsigned long DASHBOARD_POST_INTERVAL_MS = 30000;
const unsigned long WIFI_RECONNECT_INTERVAL_MS = 10000;

unsigned long lastDashboardPost = 0;
unsigned long lastWiFiReconnect = 0;

#define SDA_PIN 8
#define SCL_PIN 9

#define LCD_ADDRESS 0x27

LiquidCrystal_I2C lcd(LCD_ADDRESS,20,4);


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


// =====================================================
// ACS712-30A
// =====================================================
//
// Sensitivity = 66 mV/A
//              = 0.066 V/A
//
// =====================================================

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
//
// We measure several complete AC cycles.
//
// 400 ms at 50 Hz = 20 cycles
//
// =====================================================

const unsigned long VOLTAGE_MEASUREMENT_TIME_US =
    400000;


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


// =====================================================
// MINIMUM CURRENT
// =====================================================
//
// 50 mA
//
// Internally this is 0.05 A.
//
// =====================================================

const float MINIMUM_CURRENT = 0.05;


// =====================================================
// FAULT LOCATION MODEL
// =====================================================
//
// Line layout:
//   4 lines (R, Y, B, N), each built from 4 x 10 ohm
//   resistors in series -> 40 ohm per line over the
//   full 0.8 km feeder.
//
//   Each resistor therefore represents 0.2 km, i.e.
//   50 ohm/km of line resistance.
//
// Calibration:
//   For each fault type we sum the RMS voltage and RMS
//   current of the faulted phase(s) and take
//
//       R_loop = (sum of faulted-phase V) /
//                (sum of faulted-phase I)
//
//   Plotting R_loop against known injected distance
//   (0.2 / 0.4 / 0.6 / 0.8 km bench tests) gives a
//   straight line for every fault family:
//
//       R_loop = SLOPE * distance_km + INTERCEPT
//
//   so distance_km = (R_loop - INTERCEPT) / SLOPE
//
//   LG faults return through ground/neutral, which adds
//   a fixed offset resistance (~24 ohm) on top of the
//   line resistance climb, so LG gets its own
//   slope/intercept. LL and LLL faults return through
//   another line, so their intercept is ~0.
//
//   LLG re-uses the LL calibration (same current loop,
//   ground current is only used for classification) and
//   LLLG re-uses the LLL calibration for the same reason.
//
//   Re-run the 0.2/0.4/0.6/0.8 km bench tests and update
//   these four constants if the resistors, wiring, or
//   source impedance change.
// =====================================================

const float TOTAL_LINE_LENGTH_KM = 0.8;

const float CAL_LG_SLOPE_OHM_PER_KM = 66.05;
const float CAL_LG_INTERCEPT_OHM = 24.00;

const float CAL_LL_SLOPE_OHM_PER_KM = 48.93;
const float CAL_LL_INTERCEPT_OHM = 0.0;

const float CAL_LLL_SLOPE_OHM_PER_KM = 47.19;
const float CAL_LLL_INTERCEPT_OHM = 0.0;


// =====================================================
// CLASSIFICATION THRESHOLDS
// =====================================================
//
// A phase counts as "carrying fault current" above this
// level. Kept independent from MINIMUM_CURRENT so the
// two concerns (sensor noise floor vs. fault decision)
// can be tuned separately.
// =====================================================

const float FAULT_CURRENT_THRESHOLD_MA = 30.0;
const float GROUND_CURRENT_THRESHOLD_MA = 30.0;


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

    result.phaseR = currentR_mA > FAULT_CURRENT_THRESHOLD_MA;
    result.phaseY = currentY_mA > FAULT_CURRENT_THRESHOLD_MA;
    result.phaseB = currentB_mA > FAULT_CURRENT_THRESHOLD_MA;
    result.ground = currentN_mA > GROUND_CURRENT_THRESHOLD_MA;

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


// =====================================================
// DISPLAY FAULT RESULT ON LCD
// =====================================================

void displayFaultResult(const FaultResult &f)
{
    lcd.clear();
    lcd.setCursor(0, 0);

    if (f.type == FAULT_NONE)
    {
        lcd.print("STATUS: NORMAL");
        return;
    }

    if (f.type == FAULT_UNKNOWN)
    {
        lcd.print("CHECK WIRING");
        return;
    }

    lcd.print(f.typeName);
    lcd.print(" ");
    lcd.print(f.phaseName);

    lcd.setCursor(0, 1);
    lcd.print("Dist:");
    lcd.print(f.distanceKm, 2);
    lcd.print("km");
}


// =====================================================
// READ ACS712 SENSOR VOLTAGE
// =====================================================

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


// =====================================================
// READ VCCK25 ADC VOLTAGE
// =====================================================
//
// This returns the voltage actually seen by the ESP32
// ADC before applying the 5:1 VCCK25 ratio.
//
// =====================================================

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


    // -------------------------------------------------
    // Calculate mean voltage
    //
    // This represents the DC bias/offset.
    // -------------------------------------------------

    double meanVoltage =
        sum / sampleCount;


    // -------------------------------------------------
    // Calculate mean square
    // -------------------------------------------------

    double meanSquare =
        sumSquare /
        sampleCount;


    // -------------------------------------------------
    // Remove DC component
    //
    // Variance = mean(x²) - mean(x)²
    // -------------------------------------------------

    double variance =
        meanSquare -
        (meanVoltage * meanVoltage);


    if (variance < 0)
    {
        variance = 0;
    }


    // -------------------------------------------------
    // RMS voltage at ESP32 ADC
    // -------------------------------------------------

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


// =====================================================
// DISPLAY CURRENT
// =====================================================

void displayCurrents(
    float currentR,
    float currentY,
    float currentB,
    float currentN)
{
    lcd.clear();


    lcd.setCursor(0, 0);

    lcd.print("R:");
    lcd.print(currentR, 0);
    lcd.print("mA");


    lcd.setCursor(9, 0);

    lcd.print("Y:");
    lcd.print(currentY, 0);
    lcd.print("mA");


    lcd.setCursor(0, 1);

    lcd.print("B:");
    lcd.print(currentB, 0);
    lcd.print("mA");


    lcd.setCursor(9, 1);

    lcd.print("N:");
    lcd.print(currentN, 0);
    lcd.print("mA");
}


// =====================================================
// DISPLAY RMS VOLTAGES
// =====================================================

void displayVoltages(
    float voltageR,
    float voltageY,
    float voltageB)
{
    // -------------------------------------------------
    // R and Y
    // -------------------------------------------------

    lcd.clear();


    lcd.setCursor(0, 0);

    lcd.print("VR:");
    lcd.print(voltageR, 1);
    lcd.print("V");


    lcd.setCursor(0, 1);

    lcd.print("VY:");
    lcd.print(voltageY, 1);
    lcd.print("V");


    delay(1500);


    // -------------------------------------------------
    // B
    // -------------------------------------------------

    lcd.clear();


    lcd.setCursor(0, 0);

    lcd.print("VB:");
    lcd.print(voltageB, 1);
    lcd.print("V");


    delay(1500);
}


// =====================================================
// WIFI AND DASHBOARD TELEMETRY
// =====================================================

void connectWiFi()
{
    WiFi.mode(WIFI_STA);
    WiFi.setHostname("faultwatch");

    Serial.println("Connecting to local Wi-Fi...");

    WiFiManager wifiManager;
    wifiManager.setConfigPortalTimeout(180);
    wifiManager.setConnectTimeout(20);

    if (!wifiManager.autoConnect("FaultWatch-Setup"))
    {
        Serial.println("Wi-Fi setup timed out.");
        return;
    }

    Serial.print("Wi-Fi connected. ESP32 IP: ");
    Serial.println(WiFi.localIP());
    Serial.print("Wi-Fi gateway: ");
    Serial.println(WiFi.gatewayIP());
    Serial.print("Wi-Fi RSSI: ");
    Serial.print(WiFi.RSSI());
    Serial.println(" dBm");
    Serial.print("Dashboard API: ");
    Serial.println(DASHBOARD_API_URL);
}


void maintainWiFi()
{
    if (WiFi.status() == WL_CONNECTED)
    {
        return;
    }

    if (millis() - lastWiFiReconnect < WIFI_RECONNECT_INTERVAL_MS)
    {
        return;
    }

    lastWiFiReconnect = millis();
    Serial.println("Wi-Fi disconnected; retrying...");
    WiFi.disconnect();
    WiFi.reconnect();
}


void postReadingToDashboard(
    float currentR_mA,
    float currentY_mA,
    float currentB_mA,
    float voltageR,
    float voltageY,
    float voltageB,
    const FaultResult &fault)
{
    if (WiFi.status() != WL_CONNECTED)
    {
        return;
    }

    float currentRA = currentR_mA / 1000.0;
    float currentYA = currentY_mA / 1000.0;
    float currentBA = currentB_mA / 1000.0;
    float activePower = (
        voltageR * currentRA +
        voltageY * currentYA +
        voltageB * currentBA
    ) * POWER_FACTOR;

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
    payload["fault_status"] = fault.valid;
    payload["fault_type"] = fault.valid ? fault.typeName : "";
    payload["fault_distance"] = fault.valid ? fault.distanceKm : 0.0;
    payload["fault_location"] = fault.valid ? fault.phaseName : "";

    String body;
    serializeJson(payload, body);

    WiFiClient client;
    IPAddress dashboardIP;
    if (!dashboardIP.fromString("192.168.1.151"))
    {
        Serial.println("Dashboard IP is invalid.");
        return;
    }

    Serial.print("Testing dashboard TCP port 8000 at ");
    Serial.println(dashboardIP);
    if (!client.connect(dashboardIP, 8000))
    {
        Serial.println("TCP connection failed: check dashboard IP, server binding, and firewall.");
        client.stop();
        return;
    }
    client.stop();
    Serial.println("Dashboard TCP port is reachable.");

    HTTPClient http;
    http.setTimeout(5000);
    if (!http.begin(client, DASHBOARD_API_URL))
    {
        Serial.println("Dashboard connection setup failed.");
        http.end();
        return;
    }

    http.addHeader("Content-Type", "application/json");
    int statusCode = http.POST(body);

    Serial.print("Dashboard HTTP status: ");
    Serial.println(statusCode);
    if (statusCode < 200 || statusCode >= 300)
    {
        Serial.print("Dashboard error: ");
        Serial.println(http.errorToString(statusCode).c_str());
    }

    http.end();
}


// =====================================================
// SETUP
// =====================================================

void setup()
{
    // -------------------------------------------------
    // SERIAL
    // -------------------------------------------------

    Serial.begin(115200);

    delay(1000);


    // -------------------------------------------------
    // I2C
    // -------------------------------------------------

    Wire.begin(
        SDA_PIN,
        SCL_PIN
    );


    // -------------------------------------------------
    // LCD
    // -------------------------------------------------

    lcd.init();

    lcd.backlight();

    lcd.clear();


    lcd.setCursor(0, 0);

    lcd.print("FAULTWATCH");


    lcd.setCursor(0, 1);

    lcd.print("STARTING...");


    delay(1500);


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

    Serial.println("LCD:");

    Serial.println("SDA -> GPIO 8");
    Serial.println("SCL -> GPIO 9");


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


    lcd.clear();

    lcd.setCursor(0, 0);

    lcd.print("CALIBRATION");

    lcd.setCursor(0, 1);

    lcd.print("LOADS OFF");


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


    connectWiFi();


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


    lcd.clear();

    lcd.setCursor(0, 0);

    lcd.print("MONITOR");

    lcd.setCursor(0, 1);

    lcd.print("READY");


    delay(1500);
}


// =====================================================
// MAIN LOOP
// =====================================================

void loop()
{
    maintainWiFi();

    // =================================================
    // CURRENT RMS
    // =================================================

    float currentR =
        measureRMSCurrent(
            currentPinR,
            offsetR,
            noiseR
        );


    float currentY =
        measureRMSCurrent(
            currentPinY,
            offsetY,
            noiseY
        );


    float currentB =
        measureRMSCurrent(
            currentPinB,
            offsetB,
            noiseB
        );


    float currentN =
        measureRMSCurrent(
            currentPinN,
            offsetN,
            noiseN
        );


    // =================================================
    // AC VOLTAGE RMS
    // =================================================

    float voltageR =
        measureRMSVoltage(
            voltagePinR
        );


    float voltageY =
        measureRMSVoltage(
            voltagePinY
        );


    float voltageB =
        measureRMSVoltage(
            voltagePinB
        );


    // =================================================
    // SERIAL CURRENT
    // =================================================

    Serial.println();

    Serial.println(
        "========== AC RMS CURRENT =========="
    );


    Serial.print("R = ");
    Serial.print(currentR, 1);
    Serial.println(" mA");


    Serial.print("Y = ");
    Serial.print(currentY, 1);
    Serial.println(" mA");


    Serial.print("B = ");
    Serial.print(currentB, 1);
    Serial.println(" mA");


    Serial.print("N = ");
    Serial.print(currentN, 1);
    Serial.println(" mA");


    Serial.println(
        "===================================="
    );


    // =================================================
    // SERIAL VOLTAGE
    // =================================================

    Serial.println();

    Serial.println(
        "========== AC RMS VOLTAGE =========="
    );


    Serial.print("R = ");
    Serial.print(voltageR, 2);
    Serial.println(" V RMS");


    Serial.print("Y = ");
    Serial.print(voltageY, 2);
    Serial.println(" V RMS");


    Serial.print("B = ");
    Serial.print(voltageB, 2);
    Serial.println(" V RMS");


    Serial.println(
        "===================================="
    );


    // =================================================
    // FAULT CLASSIFICATION + DISTANCE ESTIMATE
    // =================================================

    FaultResult fault =
        classifyAndLocateFault(
            currentR,
            currentY,
            currentB,
            currentN,
            voltageR,
            voltageY,
            voltageB
        );

    if (millis() - lastDashboardPost >= DASHBOARD_POST_INTERVAL_MS)
    {
        lastDashboardPost = millis();
        postReadingToDashboard(
            currentR,
            currentY,
            currentB,
            voltageR,
            voltageY,
            voltageB,
            fault
        );
    }

    printFaultResult(fault);


    // =================================================
    // LCD CURRENT
    // =================================================

    displayCurrents(
        currentR,
        currentY,
        currentB,
        currentN
    );


    delay(1500);


    // =================================================
    // LCD RMS VOLTAGE
    // =================================================

    displayVoltages(
        voltageR,
        voltageY,
        voltageB
    );


    delay(1500);


    // =================================================
    // LCD FAULT RESULT
    // =================================================

    displayFaultResult(fault);


    delay(1500);
}
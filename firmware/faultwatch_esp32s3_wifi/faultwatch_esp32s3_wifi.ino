#include <ArduinoJson.h>
#include <HTTPClient.h>
#include <WiFi.h>
#include <math.h>

// -------------------------- Network / API ---------------------------------
// Use the LAN IP address of the computer running Django, never localhost.
constexpr char WIFI_SSID[] = "ZIWRATH";
constexpr char WIFI_PASSWORD[] = "12123434";
constexpr char DASHBOARD_API_URL[] = "http://192.168.1.151:8000/api/readings/";
constexpr char DEVICE_IDENTIFIER[] = "esp32-01";

// -------------------------- ESP32-S3 pins ---------------------------------
// GPIO 1-10 are ADC-capable on the ESP32-S3. Change only to match your board.
constexpr int PIN_NEUTRAL_CURRENT = 1;
constexpr int PIN_R_CURRENT = 2;
constexpr int PIN_Y_CURRENT = 3;
constexpr int PIN_B_CURRENT = 4;
constexpr int PIN_R_VOLTAGE = 5;
constexpr int PIN_Y_VOLTAGE = 6;
constexpr int PIN_B_VOLTAGE = 7;
constexpr int PIN_STATUS_LED = 15;

// -------------------------- Sensor calibration ----------------------------
// ACS712-30A sensitivity is 66 mV/A. The 10 k / 20 k divider used by the
// original test sketch reduces the sensor output to two thirds at the ADC.
constexpr float ACS712_MV_PER_AMP = 66.0f;
constexpr float CURRENT_DIVIDER_GAIN = 1.5f;
constexpr uint16_t CALIBRATION_SAMPLES = 1200;
constexpr uint16_t RMS_SAMPLES = 300;
constexpr float CURRENT_NOISE_MULTIPLIER = 1.25f;

// Set each value after comparing a safe, isolated voltage-sensor output with
// a trusted RMS meter. These values convert ADC RMS volts to line RMS volts.
constexpr float VOLTAGE_CAL_R = 1.0f;
constexpr float VOLTAGE_CAL_Y = 1.0f;
constexpr float VOLTAGE_CAL_B = 1.0f;
constexpr float POWER_FACTOR = 0.95f;
constexpr float RATED_LOAD_WATTS = 30000.0f;
constexpr float LINE_LENGTH_KM = 0.8f;

// Tune these with recorded normal/fault measurements; do not use them as a
// replacement for a certified protection system.
constexpr float PHASE_FAULT_PICKUP_A = 3.0f;
constexpr float GROUND_FAULT_PICKUP_A = 1.0f;
constexpr float SOURCE_LOOP_IMPEDANCE_OHM = 0.25f;
constexpr float FAULT_LOOP_OHM_PER_KM = 1.70f;
constexpr uint32_t POST_INTERVAL_MS = 2000;
constexpr uint32_t WIFI_RETRY_INTERVAL_MS = 10000;

struct ChannelCalibration {
  float offsetVolts;
  float noiseAmps;
};

struct Reading {
  float rVoltage, yVoltage, bVoltage;
  float rCurrent, yCurrent, bCurrent, neutralCurrent;
  float activePower, systemLoad;
  bool fault;
  const char* faultType;
  float faultDistanceKm;
};

ChannelCalibration neutralCal = {0, 0};
ChannelCalibration rCal = {0, 0};
ChannelCalibration yCal = {0, 0};
ChannelCalibration bCal = {0, 0};
uint32_t lastWifiAttemptMs = 0;

float adcVolts(int pin) {
  return analogReadMilliVolts(pin) / 1000.0f;
}

float currentSensorVolts(int pin) {
  return adcVolts(pin) * CURRENT_DIVIDER_GAIN;
}

void calibrateCurrent(int pin, ChannelCalibration& cal, const char* name) {
  double sum = 0;
  double sumSquares = 0;
  for (uint16_t i = 0; i < CALIBRATION_SAMPLES; ++i) {
    const float volts = currentSensorVolts(pin);
    sum += volts;
    sumSquares += volts * volts;
    delayMicroseconds(250);
  }
  cal.offsetVolts = sum / CALIBRATION_SAMPLES;
  const double variance = max(0.0, sumSquares / CALIBRATION_SAMPLES - cal.offsetVolts * cal.offsetVolts);
  cal.noiseAmps = sqrt(variance) * 1000.0f / ACS712_MV_PER_AMP;
  Serial.printf("%s offset %.4f V, noise %.3f A\n", name, cal.offsetVolts, cal.noiseAmps);
}

// Sample all current channels in the same window so their RMS readings are
// comparable. Each channel has its DC offset removed before RMS calculation.
void measureCurrents(Reading& reading) {
  double sumR2 = 0, sumY2 = 0, sumB2 = 0, sumN2 = 0;
  for (uint16_t i = 0; i < RMS_SAMPLES; ++i) {
    const float r = (currentSensorVolts(PIN_R_CURRENT) - rCal.offsetVolts) * 1000.0f / ACS712_MV_PER_AMP;
    const float y = (currentSensorVolts(PIN_Y_CURRENT) - yCal.offsetVolts) * 1000.0f / ACS712_MV_PER_AMP;
    const float b = (currentSensorVolts(PIN_B_CURRENT) - bCal.offsetVolts) * 1000.0f / ACS712_MV_PER_AMP;
    const float n = (currentSensorVolts(PIN_NEUTRAL_CURRENT) - neutralCal.offsetVolts) * 1000.0f / ACS712_MV_PER_AMP;
    sumR2 += r * r; sumY2 += y * y; sumB2 += b * b; sumN2 += n * n;
    delayMicroseconds(500);
  }
  reading.rCurrent = sqrt(sumR2 / RMS_SAMPLES);
  reading.yCurrent = sqrt(sumY2 / RMS_SAMPLES);
  reading.bCurrent = sqrt(sumB2 / RMS_SAMPLES);
  reading.neutralCurrent = sqrt(sumN2 / RMS_SAMPLES);
  if (reading.rCurrent < rCal.noiseAmps * CURRENT_NOISE_MULTIPLIER) reading.rCurrent = 0;
  if (reading.yCurrent < yCal.noiseAmps * CURRENT_NOISE_MULTIPLIER) reading.yCurrent = 0;
  if (reading.bCurrent < bCal.noiseAmps * CURRENT_NOISE_MULTIPLIER) reading.bCurrent = 0;
  if (reading.neutralCurrent < neutralCal.noiseAmps * CURRENT_NOISE_MULTIPLIER) reading.neutralCurrent = 0;
}

float measureVoltageRms(int pin, float calibration) {
  double sum = 0, sumSquares = 0;
  for (uint16_t i = 0; i < RMS_SAMPLES; ++i) {
    const float volts = adcVolts(pin);
    sum += volts;
    sumSquares += volts * volts;
    delayMicroseconds(500);
  }
  const double mean = sum / RMS_SAMPLES;
  return sqrt(max(0.0, sumSquares / RMS_SAMPLES - mean * mean)) * calibration;
}

float estimateDistanceKm(float voltage, float current) {
  if (current <= 0.01f) return 0.0f;
  const float loopImpedance = voltage / current;
  const float distance = (loopImpedance - SOURCE_LOOP_IMPEDANCE_OHM) / FAULT_LOOP_OHM_PER_KM;
  return constrain(distance, 0.0f, LINE_LENGTH_KM);
}

void classifyFault(Reading& reading) {
  const bool r = reading.rCurrent >= PHASE_FAULT_PICKUP_A;
  const bool y = reading.yCurrent >= PHASE_FAULT_PICKUP_A;
  const bool b = reading.bCurrent >= PHASE_FAULT_PICKUP_A;
  const bool ground = reading.neutralCurrent >= GROUND_FAULT_PICKUP_A;
  const uint8_t phaseCount = r + y + b;
  reading.fault = phaseCount > 0;
  reading.faultType = "";
  reading.faultDistanceKm = 0;
  if (!reading.fault) return;

  float faultVoltage = 0, faultCurrent = 0;
  if (phaseCount == 3) {
    reading.faultType = ground ? "LLLG" : "LLL";
    faultVoltage = (reading.rVoltage + reading.yVoltage + reading.bVoltage) / 3.0f;
    faultCurrent = (reading.rCurrent + reading.yCurrent + reading.bCurrent) / 3.0f;
  } else if (phaseCount == 2) {
    reading.faultType = ground ? "LLG" : "LL";
    if (r) { faultVoltage += reading.rVoltage; faultCurrent += reading.rCurrent; }
    if (y) { faultVoltage += reading.yVoltage; faultCurrent += reading.yCurrent; }
    if (b) { faultVoltage += reading.bVoltage; faultCurrent += reading.bCurrent; }
    faultVoltage /= 2.0f; faultCurrent /= 2.0f;
  } else {
    reading.faultType = "SLG";
    faultVoltage = r ? reading.rVoltage : (y ? reading.yVoltage : reading.bVoltage);
    faultCurrent = r ? reading.rCurrent : (y ? reading.yCurrent : reading.bCurrent);
  }
  reading.faultDistanceKm = estimateDistanceKm(faultVoltage, faultCurrent);
}

Reading takeReading() {
  Reading reading = {};
  measureCurrents(reading);
  reading.rVoltage = measureVoltageRms(PIN_R_VOLTAGE, VOLTAGE_CAL_R);
  reading.yVoltage = measureVoltageRms(PIN_Y_VOLTAGE, VOLTAGE_CAL_Y);
  reading.bVoltage = measureVoltageRms(PIN_B_VOLTAGE, VOLTAGE_CAL_B);
  reading.activePower = (reading.rVoltage * reading.rCurrent + reading.yVoltage * reading.yCurrent + reading.bVoltage * reading.bCurrent) * POWER_FACTOR;
  reading.systemLoad = constrain(reading.activePower / RATED_LOAD_WATTS * 100.0f, 0.0f, 100.0f);
  classifyFault(reading);
  return reading;
}

void ensureWiFi() {
  if (WiFi.status() == WL_CONNECTED) return;
  if (millis() - lastWifiAttemptMs < WIFI_RETRY_INTERVAL_MS) return;
  lastWifiAttemptMs = millis();
  WiFi.disconnect();
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
}

void postReading(const Reading& reading) {
  StaticJsonDocument<768> payload;
  payload["device_identifier"] = DEVICE_IDENTIFIER;
  payload["phase_r_voltage"] = reading.rVoltage;
  payload["phase_y_voltage"] = reading.yVoltage;
  payload["phase_b_voltage"] = reading.bVoltage;
  payload["phase_r_current"] = reading.rCurrent;
  payload["phase_y_current"] = reading.yCurrent;
  payload["phase_b_current"] = reading.bCurrent;
  payload["frequency"] = 50.0;
  payload["power_factor"] = POWER_FACTOR;
  payload["active_power"] = reading.activePower;
  payload["system_load"] = reading.systemLoad;
  payload["fault_status"] = reading.fault;
  payload["fault_type"] = reading.faultType;

  // NOTE: a ternary (cond ? floatValue : nullptr) fails to compile because
  // the two branches have different C++ types (float vs std::nullptr_t) and
  // the compiler can't find a common type between them. Use if/else instead
  // so each branch calls ArduinoJson's operator[]= with a single, consistent
  // type.
  if (reading.fault) {
    payload["fault_distance"] = reading.faultDistanceKm;
  } else {
    payload["fault_distance"] = nullptr;
  }
  payload["fault_location"] = reading.fault ? "F1 400 V line from TX-01" : "";

  String body;
  serializeJson(payload, body);
  Serial.println(body);
  ensureWiFi();
  if (WiFi.status() != WL_CONNECTED) return;
  HTTPClient http;
  http.setTimeout(5000);
  http.begin(DASHBOARD_API_URL);
  http.addHeader("Content-Type", "application/json");
  const int statusCode = http.POST(body);
  Serial.printf("FaultWatch HTTP: %d\n", statusCode);
  http.end();
}

void setup() {
  Serial.begin(115200);
  delay(500);
  pinMode(PIN_STATUS_LED, OUTPUT);
  analogReadResolution(12);
  for (int pin : {PIN_NEUTRAL_CURRENT, PIN_R_CURRENT, PIN_Y_CURRENT, PIN_B_CURRENT,
                  PIN_R_VOLTAGE, PIN_Y_VOLTAGE, PIN_B_VOLTAGE}) {
    analogSetPinAttenuation(pin, ADC_11db);
  }
  Serial.println("Keep all monitored loads OFF while current sensors calibrate.");
  calibrateCurrent(PIN_NEUTRAL_CURRENT, neutralCal, "Neutral");
  calibrateCurrent(PIN_R_CURRENT, rCal, "R");
  calibrateCurrent(PIN_Y_CURRENT, yCal, "Y");
  calibrateCurrent(PIN_B_CURRENT, bCal, "B");
  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
}

void loop() {
  const Reading reading = takeReading();
  digitalWrite(PIN_STATUS_LED, reading.fault ? HIGH : LOW);
  postReading(reading);
  delay(POST_INTERVAL_MS);
}

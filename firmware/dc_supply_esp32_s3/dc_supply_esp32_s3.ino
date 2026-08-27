#include <ArduinoJson.h>
#include <Wire.h>
#include <LiquidCrystal_I2C.h>

#define DEBUG_SERIAL 0
// Leave enabled until every sensor is fitted and calibrated. This lets you
// prove the ESP32 -> USB -> FaultWatch connection with harmless sample data.
#define SIMULATE_SENSORS 1
// Leave disabled for a sensor-free/dashboard test. Set to 1 only after the
// I2C LCD is wired to the SDA/SCL pins declared below.
#define USE_LCD 0

// ----- Pin assignment: change only if your particular ESP32-S3 board needs it.
// GPIO 1--7 are ADC-capable on standard ESP32-S3 boards.
constexpr int PIN_NEUTRAL_CURRENT = 1;
constexpr int PIN_R_CURRENT = 2;
constexpr int PIN_Y_CURRENT = 3;
constexpr int PIN_B_CURRENT = 4;
constexpr int PIN_R_VOLTAGE = 5;  // planned voltage sensor, red/R line
constexpr int PIN_Y_VOLTAGE = 6;  // planned voltage sensor, yellow/Y line
constexpr int PIN_B_VOLTAGE = 7;  // planned voltage sensor, blue/B line
constexpr int PIN_FAULT_LED = 15;
constexpr int PIN_I2C_SDA = 8;
constexpr int PIN_I2C_SCL = 9;

LiquidCrystal_I2C lcd(0x38, 16, 2);
constexpr float CURRENT_OUTPUT_TO_ADC_RATIO = 2.0f / 3.0f;
constexpr float CURRENT_SENSOR_MV_PER_AMP = 185.0f * CURRENT_OUTPUT_TO_ADC_RATIO;
constexpr float CURRENT_CAL_R = 1.0f;
constexpr float CURRENT_CAL_Y = 1.0f;
constexpr float CURRENT_CAL_B = 1.0f;

constexpr float VOLTAGE_SENSOR_DIVIDER_RATIO = 5.0f;
constexpr float VOLTAGE_OUTPUT_TO_ADC_RATIO = 2.0f / 3.0f;
constexpr float VOLTAGE_CAL_R = VOLTAGE_SENSOR_DIVIDER_RATIO / VOLTAGE_OUTPUT_TO_ADC_RATIO;
constexpr float VOLTAGE_CAL_Y = VOLTAGE_SENSOR_DIVIDER_RATIO / VOLTAGE_OUTPUT_TO_ADC_RATIO;
constexpr float VOLTAGE_CAL_B = VOLTAGE_SENSOR_DIVIDER_RATIO / VOLTAGE_OUTPUT_TO_ADC_RATIO;

// ----- 12 V DC test bench profile -------------------------------------------
constexpr float NOMINAL_SUPPLY_VOLTAGE = 12.0f;
// Assumes four 10-ohm resistors in SERIES on each line: 40 ohm total,
// therefore 12 / 40 = 0.30 A of normal line current.
// Change this if your physical resistor wiring is different.
constexpr float NORMAL_LINE_RESISTANCE_OHM = 40.0f;
constexpr float NORMAL_LINE_CURRENT_A = NOMINAL_SUPPLY_VOLTAGE / NORMAL_LINE_RESISTANCE_OHM;
constexpr int POLE_COUNT = 4;
constexpr float POLE_SPACING_M = 100.0f;
constexpr float RESISTANCE_PER_POLE_OHM = 10.0f;
// A fault current leaves on one conductor and returns on another (normally N),
// so it crosses two 10-ohm resistors at each pole: 20 ohm per 100 m.
constexpr float FAULT_LOOP_RESISTANCE_PER_POLE_OHM = 2.0f * RESISTANCE_PER_POLE_OHM;
// Fault pickup must be above normal load current; tune after measurements.
// At the first pole, a phase-to-neutral fault produces 12 V / 20 ohm = 0.60 A.
constexpr float PICKUP_CURRENT_A = 0.45f;
constexpr float PICKUP_GROUND_A = 0.50f;
constexpr float POWER_FACTOR = 1.0f;  // DC; retained for API compatibility.
constexpr float RATED_LOAD_WATTS = 15.0f;
constexpr uint32_t SAMPLE_INTERVAL_MS = 1000;

float zeroNeutral = 0, zeroR = 0, zeroY = 0, zeroB = 0;

struct Reading {
  float neutral, rCurrent, yCurrent, bCurrent;
  float rVoltage, yVoltage, bVoltage;
  bool fault;
  const char* faultType;
  float distanceKm;
};

float readAverageVolts(int pin, int samples = 200) {
  uint32_t total = 0;
  for (int i = 0; i < samples; ++i) {
    total += analogReadMilliVolts(pin);
    delay(2);
  }
  return (total / static_cast<float>(samples)) / 1000.0f;
}

float readDCCurrent(int pin, float zeroVolts) {
  const float measured = readAverageVolts(pin, 30);
  return fabsf((measured - zeroVolts) * 1000.0f / CURRENT_SENSOR_MV_PER_AMP);
}

// The VCC <25 V module is for DC. Average samples to smooth ADC noise.
float readDCVoltage(int pin, float scale) {
  return readAverageVolts(pin, 50) * scale;
}

// Estimates fault distance from the loop resistance measured as V / I.
// The result is snapped to the nearest 100 m pole position and returned in km.
float calculateFaultDistanceKm(float faultCurrent) {
  const float safeCurrent = max(faultCurrent, 0.001f);
  const float loopResistance = NOMINAL_SUPPLY_VOLTAGE / safeCurrent;
  const int pole = constrain(
      static_cast<int>(roundf(loopResistance / FAULT_LOOP_RESISTANCE_PER_POLE_OHM)),
      1,
      POLE_COUNT);
  return (pole * POLE_SPACING_M) / 1000.0f;
}

void classifyFault(Reading &reading) {
  const bool r = reading.rCurrent > PICKUP_CURRENT_A;
  const bool y = reading.yCurrent > PICKUP_CURRENT_A;
  const bool b = reading.bCurrent > PICKUP_CURRENT_A;
  const bool ground = reading.neutral > PICKUP_GROUND_A;
  const int phases = r + y + b;
  reading.fault = phases > 0;
  reading.faultType = "";
  reading.distanceKm = 0;
  if (!reading.fault) return;

  if (phases == 3) {
    reading.faultType = ground ? "LLLG" : "LLL";
    reading.distanceKm = calculateFaultDistanceKm(
        (reading.rCurrent + reading.yCurrent + reading.bCurrent) / 3.0f);
  } else if (phases == 2) {
    reading.faultType = ground ? "LLG" : "LL";
    const float total = (r ? reading.rCurrent : 0) + (y ? reading.yCurrent : 0) + (b ? reading.bCurrent : 0);
    reading.distanceKm = calculateFaultDistanceKm(total / 2.0f);
  } else {
    reading.faultType = "SLG";
    reading.distanceKm = calculateFaultDistanceKm(
        r ? reading.rCurrent : (y ? reading.yCurrent : reading.bCurrent));
  }
}

Reading takeReading() {
  Reading reading;
#if SIMULATE_SENSORS
  reading.neutral = 0.0f;
  reading.rCurrent = NORMAL_LINE_CURRENT_A;
  reading.yCurrent = NORMAL_LINE_CURRENT_A;
  reading.bCurrent = NORMAL_LINE_CURRENT_A;
  reading.rVoltage = NOMINAL_SUPPLY_VOLTAGE;
  reading.yVoltage = NOMINAL_SUPPLY_VOLTAGE;
  reading.bVoltage = NOMINAL_SUPPLY_VOLTAGE;
#else
  reading.neutral = readDCCurrent(PIN_NEUTRAL_CURRENT, zeroNeutral);
  reading.rCurrent = readDCCurrent(PIN_R_CURRENT, zeroR) * CURRENT_CAL_R;
  reading.yCurrent = readDCCurrent(PIN_Y_CURRENT, zeroY) * CURRENT_CAL_Y;
  reading.bCurrent = readDCCurrent(PIN_B_CURRENT, zeroB) * CURRENT_CAL_B;
  reading.rVoltage = readDCVoltage(PIN_R_VOLTAGE, VOLTAGE_CAL_R);
  reading.yVoltage = readDCVoltage(PIN_Y_VOLTAGE, VOLTAGE_CAL_Y);
  reading.bVoltage = readDCVoltage(PIN_B_VOLTAGE, VOLTAGE_CAL_B);
#endif
  classifyFault(reading);
  return reading;
}

void sendStatus(const Reading &r) {
  const float activePower = (r.rVoltage * r.rCurrent + r.yVoltage * r.yCurrent + r.bVoltage * r.bCurrent) * POWER_FACTOR;
  const float systemLoad = min(100.0f, activePower / RATED_LOAD_WATTS * 100.0f);
  StaticJsonDocument<512> data;
  data["phase_r_voltage"] = r.rVoltage;
  data["phase_y_voltage"] = r.yVoltage;
  data["phase_b_voltage"] = r.bVoltage;
  data["phase_r_current"] = r.rCurrent;
  data["phase_y_current"] = r.yCurrent;
  data["phase_b_current"] = r.bCurrent;
  data["frequency"] = 0.0;  // DC supply: frequency is not applicable.
  data["power_factor"] = POWER_FACTOR;
  data["active_power"] = activePower;
  data["system_load"] = systemLoad;
  data["fault_status"] = r.fault;
  data["fault_type"] = r.faultType;
  data["fault_distance"] = r.distanceKm;
  data["fault_location"] = r.fault ? "Estimated from monitor" : "";
  serializeJson(data, Serial);
  Serial.println();
}

void updateLcd(const Reading &r) {
#if USE_LCD
  lcd.clear();
  if (r.fault) {
    lcd.setCursor(0, 0); lcd.print("FAULT "); lcd.print(r.faultType);
    lcd.setCursor(0, 1); lcd.print("Distance "); lcd.print(r.distanceKm); lcd.print("km");
  } else {
    lcd.setCursor(0, 0); lcd.printf("R %.1f Y %.1f", r.rVoltage, r.yVoltage);
    lcd.setCursor(0, 1); lcd.printf("B %.1f I %.1f", r.bVoltage, r.rCurrent);
  }
#endif
}

void setup() {
  Serial.begin(115200);
  delay(500);
  pinMode(PIN_FAULT_LED, OUTPUT);
  analogReadResolution(12);
  const int analoguePins[] = {PIN_NEUTRAL_CURRENT, PIN_R_CURRENT, PIN_Y_CURRENT, PIN_B_CURRENT,
                              PIN_R_VOLTAGE, PIN_Y_VOLTAGE, PIN_B_VOLTAGE};
  for (int pin : analoguePins) analogSetPinAttenuation(pin, ADC_11db);

#if USE_LCD
  Wire.begin(PIN_I2C_SDA, PIN_I2C_SCL);
  lcd.init();
  lcd.backlight();
  lcd.print("FaultWatch S3");
#endif

#if !SIMULATE_SENSORS
  // Power up with no current flowing so these offsets are correct.
  zeroNeutral = readAverageVolts(PIN_NEUTRAL_CURRENT);
  zeroR = readAverageVolts(PIN_R_CURRENT);
  zeroY = readAverageVolts(PIN_Y_CURRENT);
  zeroB = readAverageVolts(PIN_B_CURRENT);
#endif
}

void loop() {
  const Reading reading = takeReading();
  digitalWrite(PIN_FAULT_LED, reading.fault ? HIGH : LOW);
  updateLcd(reading);
  sendStatus(reading);
  delay(SAMPLE_INTERVAL_MS);
}

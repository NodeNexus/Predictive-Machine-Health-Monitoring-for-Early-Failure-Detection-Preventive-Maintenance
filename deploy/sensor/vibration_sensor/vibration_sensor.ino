// Vibration sensor for Live mode: ESP32 or Arduino + MPU6050 accelerometer, over USB serial at 115200 baud.
// Wiring (I2C): VCC-3V3, GND-GND, SDA-SDA (ESP32: GPIO21, Uno: A4), SCL-SCL (ESP32: GPIO22, Uno: A5).
// Uses only the built-in Wire library. Sends one "x,y,z" line per sample in g, and "# rate=500" every half second.
// Fix the sensor firmly to the machine (screw or hard glue); tape or foam damps the vibration.
#include <Wire.h>

const uint8_t MPU = 0x68;
const unsigned long PERIOD_US = 2000;  // 500 samples per second
unsigned long nextSample;
int samplesSinceHeader = 0;
bool sensorReady = false;

void writeRegister(uint8_t reg, uint8_t value) {
  Wire.beginTransmission(MPU);
  Wire.write(reg);
  Wire.write(value);
  Wire.endTransmission();
}

// The sensor starts asleep and forgets its settings without power, so this also runs again after a loose wire.
void startSensor() {
  writeRegister(0x6B, 0x00);  // wake up
  writeRegister(0x1A, 0x01);  // 184 Hz low-pass filter, below half the sample rate
  writeRegister(0x1C, 0x08);  // +/- 4 g range
  delay(100);
  nextSample = micros();
  sensorReady = true;
}

void setup() {
  Serial.begin(115200);
  Wire.begin();
  Wire.setClock(400000);
}

void loop() {
  if (!sensorReady) startSensor();
  if ((long)(micros() - nextSample) < 0) return;
  nextSample += PERIOD_US;

  Wire.beginTransmission(MPU);
  Wire.write(0x3B);
  // Sensor unplugged: send nothing, the dashboard reports it.
  if (Wire.endTransmission(false) != 0 || Wire.requestFrom((int)MPU, 6) != 6) {
    sensorReady = false;
    return;
  }
  float value[3];
  for (int i = 0; i < 3; i++) {
    uint8_t high = Wire.read();
    value[i] = (int16_t)((high << 8) | Wire.read()) / 8192.0;
  }
  if (samplesSinceHeader++ % 250 == 0) Serial.println("# rate=500");
  if (samplesSinceHeader == 250) samplesSinceHeader = 0;
  Serial.print(value[0], 3); Serial.print(',');
  Serial.print(value[1], 3); Serial.print(',');
  Serial.println(value[2], 3);
}

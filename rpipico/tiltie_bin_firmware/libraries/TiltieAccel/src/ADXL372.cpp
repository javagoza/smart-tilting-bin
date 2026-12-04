#include "ADXL372.h"

namespace tiltie {

ADXL372::ADXL372(Adxl372Spi& spi, uint8_t csPin, uint8_t int1Pin, uint32_t spiHz)
    : spi_(spi), csPin_(csPin), int1Pin_(int1Pin), settings_(spiHz, MSBFIRST, SPI_MODE0) {}

float ADXL372::odrToHz(Adxl372Odr odr) {
  switch (odr) {
    case Adxl372Odr::Hz400: return 400.0f;
    case Adxl372Odr::Hz800: return 800.0f;
    case Adxl372Odr::Hz1600: return 1600.0f;
    case Adxl372Odr::Hz3200: return 3200.0f;
    case Adxl372Odr::Hz6400: return 6400.0f;
  }
  return 400.0f;
}

void ADXL372::writeRegister(uint8_t reg, uint8_t value) {
  uint8_t buf[2] = {(uint8_t)(reg << 1), value};           // R/W bit = 0
  spi_.beginTransaction(settings_);
  digitalWrite(csPin_, LOW);
  spi_.transfer(buf, 2);
  digitalWrite(csPin_, HIGH);
  spi_.endTransaction();
}

uint8_t ADXL372::readRegister(uint8_t reg) {
  uint8_t buf[2] = {(uint8_t)((reg << 1) | 1), 0};          // R/W bit = 1
  spi_.beginTransaction(settings_);
  digitalWrite(csPin_, LOW);
  spi_.transfer(buf, 2);
  digitalWrite(csPin_, HIGH);
  spi_.endTransaction();
  return buf[1];
}

void ADXL372::readSample(int16_t& x, int16_t& y, int16_t& z) {
  // One burst: command byte + XDATA_H, XDATA_L, YDATA_H, YDATA_L, ZDATA_H, ZDATA_L.
  // Data is 12 bits, left-justified, two's complement.
  uint8_t b[7] = {(uint8_t)((kRegXDataH << 1) | 1), 0, 0, 0, 0, 0, 0};
  spi_.beginTransaction(settings_);
  digitalWrite(csPin_, LOW);
  spi_.transfer(b, 7);
  digitalWrite(csPin_, HIGH);
  spi_.endTransaction();
  x = (int16_t)(((uint16_t)b[1] << 8) | b[2]) >> 4;
  y = (int16_t)(((uint16_t)b[3] << 8) | b[4]) >> 4;
  z = (int16_t)(((uint16_t)b[5] << 8) | b[6]) >> 4;
}

uint8_t ADXL372::powerCtlValue() const {
  uint8_t v = 0x03;                                         // MODE = full bandwidth measurement
  if (!config_.highPassEnabled) v |= 0x04;                  // HPF_DISABLE
  if (!config_.lowPassActivityFilterEnabled) v |= 0x08;     // LPF_DISABLE
  if (config_.fastFilterSettle) v |= 0x10;                  // FILTER_SETTLE = 16 ms
  return v;
}

bool ADXL372::begin(const Adxl372Config& config) {
  config_ = config;
  pinMode(csPin_, OUTPUT);
  digitalWrite(csPin_, HIGH);
  pinMode(int1Pin_, INPUT);

  for (int attempt = 0; attempt < 3; attempt++) {
    writeRegister(kRegReset, 0x52);
    delay(100);
    ids_[0] = readRegister(kRegDevIdAd);
    ids_[1] = readRegister(kRegDevIdMst);
    ids_[2] = readRegister(kRegPartId);
    if (ids_[0] == 0xAD && ids_[1] == 0x1D && ids_[2] == 0xFA) {
      ids_[3] = readRegister(kRegRevId);
      startMeasurement();
      return true;
    }
    delay(100);
  }
  return false;
}

void ADXL372::standby() { writeRegister(kRegPowerCtl, 0x00); }

void ADXL372::startMeasurement() {
  // Configuration registers must be written in standby (the chip is in standby after reset).
  standby();
  writeRegister(kRegTiming, (uint8_t)((uint8_t)config_.odr << 5));
  writeRegister(kRegMeasure,
                (uint8_t)((config_.lowNoise ? 0x08 : 0x00) | (uint8_t)config_.bandwidth));
  writeRegister(kRegInt1Map, 0x01);                         // DATA_RDY on INT1
  writeRegister(kRegPowerCtl, powerCtlValue());
  delay(50);
}

}  // namespace tiltie

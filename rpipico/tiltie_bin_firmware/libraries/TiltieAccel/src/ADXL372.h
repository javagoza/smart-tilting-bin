/**
 * @file ADXL372.h
 * @brief Minimal SPI driver for the Analog Devices ADXL372 (+-200 g, 12-bit, 3-axis).
 *
 * Only what the impact recorder needs: reset, identification, ODR / bandwidth / noise / filter
 * configuration, DATA_RDY on INT1 and a burst read of X, Y, Z. The chip is left in full
 * bandwidth measurement mode after begin().
 *
 * The SPI pins must be selected by the sketch before begin()
 * (SPI.setRX / setTX / setSCK on the RP2040 core). Chip select is driven manually.
 */
#pragma once

#include <Arduino.h>
#include <SPI.h>
#include <stdint.h>

namespace tiltie {

/// Type of the core's SPI object (SPIClassRP2040 on the RP2040 core); avoids depending on its name.
using Adxl372Spi = decltype(SPI);

/**
 * @brief Anything that produces 3-axis samples at a fixed rate.
 *
 * ImpactRecorder only depends on this interface, so it can be tested with a fake source or
 * reused with another sensor.
 */
class SampleSource {
 public:
  virtual ~SampleSource() {}
  /// True when a new sample is available (ADXL372: DATA_RDY on INT1).
  virtual bool sampleReady() = 0;
  /// Reads the three axes in one transaction. Values are signed raw counts.
  virtual void readSample(int16_t& x, int16_t& y, int16_t& z) = 0;
};

/// Output data rate setting (value written to TIMING[7:5]).
enum class Adxl372Odr : uint8_t { Hz400 = 0, Hz800 = 1, Hz1600 = 2, Hz3200 = 3, Hz6400 = 4 };

/// Anti-aliasing filter bandwidth (value written to MEASURE[2:0]). Must be <= ODR / 2.
enum class Adxl372Bandwidth : uint8_t { Hz200 = 0, Hz400 = 1, Hz800 = 2, Hz1600 = 3, Hz3200 = 4 };

/// Sensor configuration. The defaults are the ones used by the Tiltie bin firmware.
struct Adxl372Config {
  Adxl372Odr odr = Adxl372Odr::Hz6400;
  Adxl372Bandwidth bandwidth = Adxl372Bandwidth::Hz1600;
  bool lowNoise = true;                          ///< ~1/3 lower noise, +11 uA.
  bool highPassEnabled = false;                  ///< Internal high-pass filter on the output.
  bool lowPassActivityFilterEnabled = false;     ///< ~10 Hz averaging filter (destroys transients).
  bool fastFilterSettle = true;                  ///< 16 ms settling (valid when both filters are off).
};

/// Register-level driver. Implements SampleSource for ImpactRecorder.
class ADXL372 : public SampleSource {
 public:
  /// Scale factor of the 12-bit output: 100 mg per LSB.
  static constexpr float kGPerLsb = 0.1f;

  // Register addresses used by the driver
  static constexpr uint8_t kRegDevIdAd = 0x00;
  static constexpr uint8_t kRegDevIdMst = 0x01;
  static constexpr uint8_t kRegPartId = 0x02;
  static constexpr uint8_t kRegRevId = 0x03;
  static constexpr uint8_t kRegXDataH = 0x08;
  static constexpr uint8_t kRegInt1Map = 0x3B;
  static constexpr uint8_t kRegTiming = 0x3D;
  static constexpr uint8_t kRegMeasure = 0x3E;
  static constexpr uint8_t kRegPowerCtl = 0x3F;
  static constexpr uint8_t kRegReset = 0x41;

  /**
   * @param spi     SPI bus (already configured with the right pins).
   * @param csPin   Chip-select GPIO (driven manually).
   * @param int1Pin GPIO wired to INT1 (DATA_RDY).
   * @param spiHz   SPI clock; the chip supports up to 10 MHz.
   */
  ADXL372(Adxl372Spi& spi, uint8_t csPin, uint8_t int1Pin, uint32_t spiHz = 5000000);

  /**
   * @brief Resets the chip, checks the identification registers (0xAD, 0x1D, 0xFA) and applies
   *        @p config. Retries the identification three times.
   * @return true when the chip answered correctly and is measuring.
   */
  bool begin(const Adxl372Config& config = Adxl372Config());

  /// Puts the chip in standby (no measurements, interrupts cleared).
  void standby();
  /// Returns to full bandwidth measurement mode with the configuration given to begin().
  void startMeasurement();

  uint8_t readRegister(uint8_t reg);
  void writeRegister(uint8_t reg, uint8_t value);

  bool sampleReady() override { return digitalRead(int1Pin_) != 0; }
  void readSample(int16_t& x, int16_t& y, int16_t& z) override;

  /// Identification bytes read during begin(): DEVID_AD, DEVID_MST, PARTID, REVID.
  const uint8_t* ids() const { return ids_; }
  /// Configured output data rate in Hz.
  float sampleRateHz() const { return odrToHz(config_.odr); }

  /// Converts an ODR setting to Hz.
  static float odrToHz(Adxl372Odr odr);

 private:
  uint8_t powerCtlValue() const;

  Adxl372Spi& spi_;
  uint8_t csPin_;
  uint8_t int1Pin_;
  SPISettings settings_;
  Adxl372Config config_;
  uint8_t ids_[4] = {0, 0, 0, 0};
};

}  // namespace tiltie

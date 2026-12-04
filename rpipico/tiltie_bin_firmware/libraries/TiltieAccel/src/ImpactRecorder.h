/**
 * @file ImpactRecorder.h
 * @brief Non-blocking impact detector and recorder.
 *
 * Workflow: arm() -> settle -> baseline -> armed -> (impact) capturing -> hold.
 *
 *  - SETTLING : waits settleMs after the last disturbance (the application reports motion
 *               by passing systemIdle=false to update()).
 *  - BASELINE : averages kBaselineSamples samples (the resting vector, i.e. gravity + offsets).
 *  - ARMED    : keeps a circular pre-trigger buffer; triggers when the deviation magnitude stays
 *               above the threshold for N consecutive samples.
 *  - CAPTURING: stores kPostSamples more samples.
 *  - HOLD     : the capture and its features are kept until arm() or disarm().
 *
 * update() must be called on every loop() pass; at 6400 Hz a sample arrives every 156 us,
 * so keep loop() free of blocking calls while the recorder is armed.
 */
#pragma once

#include <Arduino.h>
#include <stdint.h>

#include "ADXL372.h"

#ifndef TILTIE_IMPACT_PRE_SAMPLES
#define TILTIE_IMPACT_PRE_SAMPLES 64      ///< Samples kept before the trigger (compile-time).
#endif
#ifndef TILTIE_IMPACT_POST_SAMPLES
#define TILTIE_IMPACT_POST_SAMPLES 2000   ///< Samples captured after the trigger (compile-time).
#endif

namespace tiltie {

/// Recorder state.
enum class ImpactState : uint8_t { Off = 0, Settling, Baseline, Armed, Capturing, Hold };

/// Features of the last completed capture.
struct ImpactResult {
  uint32_t id = 0;               ///< Increments on every completed capture since boot.
  float peakG = 0;               ///< Peak of the 3-D deviation from the baseline (g).
  float timeToPeakMs = 0;        ///< Trigger -> peak (ms).
  float decayMs = 0;             ///< Peak -> last sample above 20 % of the peak (ms).
  float energyG2s = 0;           ///< Sum of squared deviation / sample rate (g^2 * s).
  char dominantAxis = 'X';       ///< 'X', 'Y' or 'Z'.
  float zeroCrossFreqHz = 0;     ///< Rough dominant frequency from zero crossings (Hz).
  uint32_t missedSamples = 0;    ///< Samples lost while capturing (loop too slow).
  bool disturbed = false;        ///< The system was not idle during the capture.
  bool truncated = false;        ///< The decay did not finish inside the capture window.
};

/// Result of measureNoise().
struct NoiseStats {
  uint32_t samples = 0;
  float meanG[3] = {0, 0, 0};
  float rmsG[3] = {0, 0, 0};
  float magnitudeRmsG = 0;       ///< sqrt(rmsX^2 + rmsY^2 + rmsZ^2)
  float suggestedThresholdG = 0; ///< 3 x magnitudeRmsG
};

class ImpactRecorder {
 public:
  static constexpr int kPreSamples = TILTIE_IMPACT_PRE_SAMPLES;
  static constexpr int kPostSamples = TILTIE_IMPACT_POST_SAMPLES;
  static constexpr int kCaptureSamples = kPreSamples + kPostSamples;
  static constexpr int kBaselineSamples = 512;

  using ArmedCallback = void (*)(void* user);
  using ImpactCallback = void (*)(const ImpactResult& result, void* user);

  /**
   * @param source       Sample provider (e.g. an ADXL372).
   * @param sampleRateHz Real sample rate of the source.
   * @param gPerLsb      Scale factor of the raw counts.
   */
  ImpactRecorder(SampleSource& source, float sampleRateHz, float gPerLsb);

  // ---- configuration -------------------------------------------------------
  /// Trigger threshold above the baseline (g). Default 1.5 g, valid range 0.2..150.
  bool setThresholdG(float g);
  float thresholdG() const { return thresholdG_; }
  /// Quiet time required after any motion before the baseline is measured (default 500 ms).
  void setSettleMs(uint32_t ms) { settleMs_ = ms; }
  /// Consecutive over-threshold samples needed to trigger (default 2, minimum 1).
  void setConsecutiveSamples(uint8_t n) { consecutive_ = n ? n : 1; }

  // ---- callbacks (invoked from update()) -----------------------------------
  void onArmed(ArmedCallback callback, void* user = nullptr);
  void onImpact(ImpactCallback callback, void* user = nullptr);

  // ---- control -------------------------------------------------------------
  /// Discards the previous capture and starts SETTLING.
  void arm();
  /// Stops monitoring. The last capture (if any) stays readable.
  void disarm();
  /**
   * @brief Advances the state machine. Call on every loop() pass.
   * @param systemIdle false while anything that shakes the sensor is moving (motors, servo).
   *                   Any non-idle moment restarts SETTLING and marks a running capture as disturbed.
   */
  void update(bool systemIdle);

  /**
   * @brief Blocking noise measurement (blocks for @p durationMs).
   * Only allowed while the recorder is Off. Returns false when armed or when too few samples arrived.
   */
  bool measureNoise(uint32_t durationMs, NoiseStats& out);

  // ---- state and capture access ---------------------------------------------
  ImpactState state() const { return state_; }
  static const char* stateName(ImpactState state);
  bool hasCapture() const { return haveCapture_ && state_ != ImpactState::Capturing; }
  const ImpactResult& result() const { return result_; }
  uint32_t captureId() const { return result_.id; }
  int captureLength() const { return captureLen_; }
  int triggerIndex() const { return triggerIdx_; }
  /// Raw samples of axis 0 (X), 1 (Y) or 2 (Z). Valid for captureLength() entries.
  const int16_t* axisData(uint8_t axis) const { return axisBuf(axis); }
  /// Baseline of the capture in raw counts.
  float baseline(uint8_t axis) const { return captureBase_[axis < 3 ? axis : 0]; }
  float sampleRateHz() const { return sampleRateHz_; }
  float gPerLsb() const { return gPerLsb_; }
  uint32_t missedSamples() const { return missed_; }

 private:
  const int16_t* axisBuf(uint8_t axis) const;
  void pushPre(int16_t x, int16_t y, int16_t z);
  float deviationSq(int i) const;
  void startCapture();
  void finishCapture();
  void computeFeatures();

  SampleSource& source_;
  float sampleRateHz_;
  float gPerLsb_;
  uint32_t missUs_;

  float thresholdG_ = 1.5f;
  float thresholdLsbSq_;
  uint32_t settleMs_ = 500;
  uint8_t consecutive_ = 2;

  ImpactState state_ = ImpactState::Off;
  uint32_t settleUntil_ = 0;
  uint32_t lastSampleUs_ = 0;
  uint32_t missed_ = 0;

  float base_[3] = {0, 0, 0};
  int32_t baseSum_[3] = {0, 0, 0};
  int baseCount_ = 0;
  int overCount_ = 0;

  int16_t preX_[kPreSamples], preY_[kPreSamples], preZ_[kPreSamples];
  int preHead_ = 0;

  int16_t capX_[kCaptureSamples], capY_[kCaptureSamples], capZ_[kCaptureSamples];
  int captureLen_ = 0;
  int triggerIdx_ = 0;
  float captureBase_[3] = {0, 0, 0};
  bool disturbed_ = false;
  bool haveCapture_ = false;
  ImpactResult result_;

  ArmedCallback armedCb_ = nullptr;
  void* armedUser_ = nullptr;
  ImpactCallback impactCb_ = nullptr;
  void* impactUser_ = nullptr;
};

}  // namespace tiltie

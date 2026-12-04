#include "ImpactRecorder.h"

#include <math.h>

namespace tiltie {

ImpactRecorder::ImpactRecorder(SampleSource& source, float sampleRateHz, float gPerLsb)
    : source_(source), sampleRateHz_(sampleRateHz), gPerLsb_(gPerLsb) {
  missUs_ = (uint32_t)(1.5e6f / sampleRateHz_);          // gap > 1.5 periods => a sample was lost
  setThresholdG(thresholdG_);
}

bool ImpactRecorder::setThresholdG(float g) {
  if (g < 0.2f || g > 150.0f) return false;
  thresholdG_ = g;
  float lsb = g / gPerLsb_;
  thresholdLsbSq_ = lsb * lsb;
  return true;
}

void ImpactRecorder::onArmed(ArmedCallback callback, void* user) {
  armedCb_ = callback;
  armedUser_ = user;
}

void ImpactRecorder::onImpact(ImpactCallback callback, void* user) {
  impactCb_ = callback;
  impactUser_ = user;
}

const char* ImpactRecorder::stateName(ImpactState state) {
  switch (state) {
    case ImpactState::Off: return "OFF";
    case ImpactState::Settling: return "SETTLING";
    case ImpactState::Baseline: return "BASELINE";
    case ImpactState::Armed: return "ARMED";
    case ImpactState::Capturing: return "CAPTURING";
    case ImpactState::Hold: return "HOLD";
  }
  return "?";
}

const int16_t* ImpactRecorder::axisBuf(uint8_t axis) const {
  switch (axis) {
    case 1: return capY_;
    case 2: return capZ_;
    default: return capX_;
  }
}

void ImpactRecorder::arm() {
  haveCapture_ = false;
  result_.peakG = 0;                 // keeps result_.id so ids stay unique across captures
  state_ = ImpactState::Settling;
  settleUntil_ = 0;
}

void ImpactRecorder::disarm() { state_ = ImpactState::Off; }

void ImpactRecorder::pushPre(int16_t x, int16_t y, int16_t z) {
  preX_[preHead_] = x;
  preY_[preHead_] = y;
  preZ_[preHead_] = z;
  preHead_ = (preHead_ + 1) % kPreSamples;
}

float ImpactRecorder::deviationSq(int i) const {
  float dx = capX_[i] - captureBase_[0];
  float dy = capY_[i] - captureBase_[1];
  float dz = capZ_[i] - captureBase_[2];
  return dx * dx + dy * dy + dz * dz;
}

void ImpactRecorder::startCapture() {
  for (int k = 0; k < kPreSamples; k++) {
    int idx = (preHead_ + k) % kPreSamples;               // oldest sample sits at preHead_
    capX_[k] = preX_[idx];
    capY_[k] = preY_[idx];
    capZ_[k] = preZ_[idx];
  }
  captureLen_ = kPreSamples;
  triggerIdx_ = kPreSamples - 1;
  for (int k = 0; k < 3; k++) captureBase_[k] = base_[k];
  disturbed_ = false;
  missed_ = 0;
  state_ = ImpactState::Capturing;
}

void ImpactRecorder::computeFeatures() {
  const int16_t* ax[3] = {capX_, capY_, capZ_};

  // Peak of the 3-D deviation and per-axis peaks
  float peakSq = 0;
  int peakIdx = 0;
  float axisPeak[3] = {0, 0, 0};
  for (int i = 0; i < captureLen_; i++) {
    float m2 = deviationSq(i);
    if (m2 > peakSq) {
      peakSq = m2;
      peakIdx = i;
    }
    for (int k = 0; k < 3; k++) {
      float a = fabsf(ax[k][i] - captureBase_[k]);
      if (a > axisPeak[k]) axisPeak[k] = a;
    }
  }
  float peakLsb = sqrtf(peakSq);

  // Energy and end of decay: last sample above 20 % of the peak, with a floor at half the threshold
  float decayThr = fmaxf(0.2f * peakLsb, 0.5f * sqrtf(thresholdLsbSq_));
  float decayThrSq = decayThr * decayThr;
  int endIdx = peakIdx;
  float energySq = 0;
  for (int i = 0; i < captureLen_; i++) {
    float m2 = deviationSq(i);
    energySq += m2;
    if (i > peakIdx && m2 > decayThrSq) endIdx = i;
  }

  // Dominant axis and rough frequency from zero crossings between the peak and the end of decay
  int a = 0;
  if (axisPeak[1] > axisPeak[a]) a = 1;
  if (axisPeak[2] > axisPeak[a]) a = 2;
  float hysteresis = 0.15f * axisPeak[a];
  int crossings = 0, lastSign = 0;
  for (int i = peakIdx; i <= endIdx; i++) {
    float v = ax[a][i] - captureBase_[a];
    int s = (v > hysteresis) ? 1 : ((v < -hysteresis) ? -1 : 0);
    if (s != 0) {
      if (lastSign != 0 && s != lastSign) crossings++;
      lastSign = s;
    }
  }
  float spanS = (endIdx - peakIdx) / sampleRateHz_;

  result_.peakG = peakLsb * gPerLsb_;
  result_.timeToPeakMs = (peakIdx - triggerIdx_) * 1000.0f / sampleRateHz_;
  result_.decayMs = (endIdx - peakIdx) * 1000.0f / sampleRateHz_;
  result_.energyG2s = energySq * gPerLsb_ * gPerLsb_ / sampleRateHz_;
  result_.dominantAxis = "XYZ"[a];
  result_.zeroCrossFreqHz = (crossings >= 2 && spanS > 0) ? crossings / (2.0f * spanS) : 0;
  result_.missedSamples = missed_;
  result_.disturbed = disturbed_;
  result_.truncated = (endIdx >= captureLen_ - 8);
}

void ImpactRecorder::finishCapture() {
  computeFeatures();
  result_.id++;
  haveCapture_ = true;
  state_ = ImpactState::Hold;
  if (impactCb_) impactCb_(result_, impactUser_);
}

void ImpactRecorder::update(bool systemIdle) {
  if (state_ == ImpactState::Off || state_ == ImpactState::Hold) return;

  if (state_ == ImpactState::Capturing) {
    if (!systemIdle) disturbed_ = true;
  } else if (!systemIdle) {
    state_ = ImpactState::Settling;         // something moved: restart the quiet period
    settleUntil_ = 0;
    return;
  }

  if (state_ == ImpactState::Settling) {
    uint32_t now = millis();
    if (settleUntil_ == 0) settleUntil_ = now + settleMs_;
    if ((int32_t)(now - settleUntil_) >= 0) {
      baseCount_ = 0;
      baseSum_[0] = baseSum_[1] = baseSum_[2] = 0;
      lastSampleUs_ = 0;
      state_ = ImpactState::Baseline;
    }
    return;
  }

  if (!source_.sampleReady()) return;

  uint32_t t = micros();
  int16_t x, y, z;
  source_.readSample(x, y, z);
  if (lastSampleUs_ && (t - lastSampleUs_) > missUs_) missed_++;
  lastSampleUs_ = t;

  switch (state_) {
    case ImpactState::Baseline:
      pushPre(x, y, z);
      baseSum_[0] += x;
      baseSum_[1] += y;
      baseSum_[2] += z;
      if (++baseCount_ >= kBaselineSamples) {
        for (int k = 0; k < 3; k++) base_[k] = (float)baseSum_[k] / kBaselineSamples;
        overCount_ = 0;
        missed_ = 0;
        state_ = ImpactState::Armed;
        if (armedCb_) armedCb_(armedUser_);
      }
      break;

    case ImpactState::Armed: {
      pushPre(x, y, z);
      float dx = x - base_[0], dy = y - base_[1], dz = z - base_[2];
      float m2 = dx * dx + dy * dy + dz * dz;
      if (m2 > thresholdLsbSq_) {
        if (++overCount_ >= consecutive_) startCapture();
      } else {
        overCount_ = 0;
        const float alpha = 1.0f / 1024.0f;               // follow slow drift (temperature, ...)
        base_[0] += (x - base_[0]) * alpha;
        base_[1] += (y - base_[1]) * alpha;
        base_[2] += (z - base_[2]) * alpha;
      }
      break;
    }

    case ImpactState::Capturing:
      capX_[captureLen_] = x;
      capY_[captureLen_] = y;
      capZ_[captureLen_] = z;
      if (++captureLen_ >= kCaptureSamples) finishCapture();
      break;

    default:
      break;
  }
}

bool ImpactRecorder::measureNoise(uint32_t durationMs, NoiseStats& out) {
  if (state_ != ImpactState::Off) return false;

  int64_t sum[3] = {0, 0, 0}, sumSq[3] = {0, 0, 0};
  uint32_t n = 0;
  uint32_t t0 = millis();
  while ((uint32_t)(millis() - t0) < durationMs) {
    if (!source_.sampleReady()) continue;
    int16_t v[3];
    source_.readSample(v[0], v[1], v[2]);
    for (int k = 0; k < 3; k++) {
      sum[k] += v[k];
      sumSq[k] += (int64_t)v[k] * v[k];
    }
    n++;
  }
  if (n < 100) return false;

  float magSq = 0;
  for (int k = 0; k < 3; k++) {
    float mean = (float)sum[k] / n;
    float var = (float)sumSq[k] / n - mean * mean;
    if (var < 0) var = 0;
    out.meanG[k] = mean * gPerLsb_;
    out.rmsG[k] = sqrtf(var) * gPerLsb_;
    magSq += out.rmsG[k] * out.rmsG[k];
  }
  out.samples = n;
  out.magnitudeRmsG = sqrtf(magSq);
  out.suggestedThresholdG = 3.0f * out.magnitudeRmsG;
  return true;
}

}  // namespace tiltie

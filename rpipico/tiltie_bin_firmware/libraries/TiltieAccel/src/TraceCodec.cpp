#include "TraceCodec.h"

#include <stdio.h>

namespace tiltie {
namespace TraceCodec {

uint32_t crc32Update(uint32_t crc, const uint8_t* data, size_t length) {
  crc = ~crc;
  while (length--) {
    crc ^= *data++;
    for (int k = 0; k < 8; k++) crc = (crc >> 1) ^ (0xEDB88320u & (0u - (crc & 1u)));
  }
  return ~crc;
}

size_t base64Encode(const uint8_t* in, size_t length, char* out) {
  static const char kTable[] = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
  size_t o = 0;
  for (size_t i = 0; i < length; i += 3) {
    uint32_t v = (uint32_t)in[i] << 16;
    if (i + 1 < length) v |= (uint32_t)in[i + 1] << 8;
    if (i + 2 < length) v |= in[i + 2];
    out[o++] = kTable[(v >> 18) & 63];
    out[o++] = kTable[(v >> 12) & 63];
    out[o++] = (i + 1 < length) ? kTable[(v >> 6) & 63] : '=';
    out[o++] = (i + 2 < length) ? kTable[v & 63] : '=';
  }
  return o;
}

size_t packSamples(const ImpactRecorder& recorder, int first, int count, uint8_t* out) {
  const int16_t* ax[3] = {recorder.axisData(0), recorder.axisData(1), recorder.axisData(2)};
  size_t o = 0;
  for (int i = first; i < first + count; i++) {
    for (int k = 0; k < 3; k++) {
      int16_t v = ax[k][i];
      out[o++] = (uint8_t)(v & 0xFF);
      out[o++] = (uint8_t)((v >> 8) & 0xFF);
    }
  }
  return o;
}

uint32_t payloadCrc32(const ImpactRecorder& recorder) {
  uint8_t raw[kSamplesPerLine * 6];
  uint32_t crc = 0;
  const int n = recorder.captureLength();
  for (int i = 0; i < n; i += kSamplesPerLine) {
    int cnt = (n - i < kSamplesPerLine) ? (n - i) : kSamplesPerLine;
    crc = crc32Update(crc, raw, packSamples(recorder, i, cnt, raw));
  }
  return crc;
}

bool writeTrace(Print& out, const ImpactRecorder& recorder) {
  if (!recorder.hasCapture()) return false;

  const int n = recorder.captureLength();
  const int lines = (n + kSamplesPerLine - 1) / kSamplesPerLine;
  const ImpactResult& r = recorder.result();

  char header[320];
  int h = snprintf(header, sizeof(header),
                   "OK trace id=%u n=%d ch=XYZ fmt=i16le odr=%d scale_g=%.1f trig=%d "
                   "base=%.2f,%.2f,%.2f axis=%c miss=%u dist=%d bytes=%d crc32=%08X lines=%d\r\n",
                   (unsigned)r.id, n, (int)recorder.sampleRateHz(), (double)recorder.gPerLsb(),
                   recorder.triggerIndex(), (double)recorder.baseline(0), (double)recorder.baseline(1),
                   (double)recorder.baseline(2), r.dominantAxis, (unsigned)r.missedSamples,
                   r.disturbed ? 1 : 0, n * 6, (unsigned)payloadCrc32(recorder), lines);
  if (h > 0) out.write((const uint8_t*)header, (size_t)h);

  // Data lines. Nothing else is written between the header and END.
  uint8_t raw[kSamplesPerLine * 6];
  char line[176];
  int k = 0;
  for (int i = 0; i < n; i += kSamplesPerLine, k++) {
    int cnt = (n - i < kSamplesPerLine) ? (n - i) : kSamplesPerLine;
    size_t nb = packSamples(recorder, i, cnt, raw);
    int len = snprintf(line, sizeof(line), "D %d ", k);
    len += (int)base64Encode(raw, nb, line + len);
    line[len++] = '\r';
    line[len++] = '\n';
    out.write((const uint8_t*)line, (size_t)len);
  }
  out.print("END\r\n");
  return true;
}

bool writeCsv(Print& out, const ImpactRecorder& recorder) {
  if (!recorder.hasCapture()) return false;

  const int n = recorder.captureLength();
  const ImpactResult& r = recorder.result();
  const int16_t* x = recorder.axisData(0);
  const int16_t* y = recorder.axisData(1);
  const int16_t* z = recorder.axisData(2);

  char buf[128];
  int len = snprintf(buf, sizeof(buf),
                     "OK dump id=%u n=%d trig=%d odr=%d base=%.2f,%.2f,%.2f cols=i,x,y,z lines=%d\r\n",
                     (unsigned)r.id, n, recorder.triggerIndex(), (int)recorder.sampleRateHz(),
                     (double)recorder.baseline(0), (double)recorder.baseline(1),
                     (double)recorder.baseline(2), n);
  if (len > 0) out.write((const uint8_t*)buf, (size_t)len);
  for (int i = 0; i < n; i++) {
    len = snprintf(buf, sizeof(buf), "%d,%d,%d,%d\r\n", i, x[i], y[i], z[i]);
    out.write((const uint8_t*)buf, (size_t)len);
  }
  out.print("END\r\n");
  return true;
}

}  // namespace TraceCodec
}  // namespace tiltie

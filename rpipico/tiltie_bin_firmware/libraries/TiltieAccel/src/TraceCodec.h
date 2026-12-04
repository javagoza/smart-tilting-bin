/**
 * @file TraceCodec.h
 * @brief Serialisation of an ImpactRecorder capture (Tiltie serial protocol v2, "TRACE").
 *
 * Wire format of writeTrace():
 * @code
 *   OK trace id=7 n=2064 ch=XYZ fmt=i16le odr=6400 scale_g=0.1 trig=63 base=1.00,-2.00,10.00
 *      axis=Z miss=0 dist=0 bytes=12384 crc32=1DA313A6 lines=129
 *   D 0 <128 base64 characters>
 *   ...
 *   END
 * @endcode
 * The payload is interleaved little-endian int16: X0 Y0 Z0 X1 Y1 Z1 ... (6 bytes per sample),
 * CRC32 is the zlib/IEEE one over the decoded payload. Acceleration in g is
 * (raw - base) * scale_g.
 */
#pragma once

#include <Arduino.h>
#include <stddef.h>
#include <stdint.h>

#include "ImpactRecorder.h"

namespace tiltie {
namespace TraceCodec {

/// Samples per "D" line: 16 samples * 6 bytes = 96 bytes = 128 base64 characters.
constexpr int kSamplesPerLine = 16;

/// zlib-compatible CRC32. Start with crc = 0 and chain calls.
uint32_t crc32Update(uint32_t crc, const uint8_t* data, size_t length);

/// Standard base64 with padding. @p out needs 4 * ceil(length / 3) bytes (no terminator is written).
size_t base64Encode(const uint8_t* in, size_t length, char* out);

/// Packs samples [first, first + count) as interleaved little-endian int16. Returns the byte count.
size_t packSamples(const ImpactRecorder& recorder, int first, int count, uint8_t* out);

/// CRC32 of the full packed payload of the capture.
uint32_t payloadCrc32(const ImpactRecorder& recorder);

/**
 * @brief Writes header, data lines and END to @p out (see the format above).
 * @return false when the recorder has no capture (nothing is written).
 */
bool writeTrace(Print& out, const ImpactRecorder& recorder);

/**
 * @brief Writes the capture as CSV (debug): header "OK dump ... lines=N", rows "i,x,y,z", "END".
 * @return false when the recorder has no capture.
 */
bool writeCsv(Print& out, const ImpactRecorder& recorder);

}  // namespace TraceCodec
}  // namespace tiltie

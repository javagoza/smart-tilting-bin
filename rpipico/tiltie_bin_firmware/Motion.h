#pragma once

// Stepper motion, homing and limit switches for the bin's yaw axis.
//
// Threading model (RP2040):
//   core 1 : begin() once from setup1(), service() on every loop1() pass
//   core 0 : request*/stop/take* functions, called from the command handlers and loop()
// Communication between the cores uses volatile flags, as in the original sketch.

namespace motion {

enum class YawResult : unsigned char { Started, AlreadyThere, NotHomed, Busy, BadArg };

// ---- core 1 ----
void begin();
void service();

// ---- core 0: queries ----
bool busy();
bool homed();
int yawDeg();
bool switchA();
bool switchB();
bool hasError();
bool isHoming();

// ---- core 0: requests ----
bool requestHome();                 // false when busy
YawResult requestYaw(int degrees);  // 0 or 90
void stop();                        // abort the current move and release the coils

// ---- core 0: events (each returns true once per event) ----
bool takeHomedEvent();
bool takeFinishedEvent();
bool takeError(const char*& code);

}  // namespace motion

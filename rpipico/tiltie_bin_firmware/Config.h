#pragma once

// Board wiring and project configuration (Raspberry Pi Pico).
// Everything hardware-specific lives here; the libraries know nothing about these pins.

#include <stdint.h>

// ---- stepper (28BYJ-48 + ULN2003) ----
constexpr int PIN_IN1 = 2;
constexpr int PIN_IN2 = 3;
constexpr int PIN_IN3 = 4;
constexpr int PIN_IN4 = 5;

// ---- limit switches (NC, internal pull-up; HIGH = open/triggered) ----
constexpr int PIN_SW_A = 7;        // preventive home switch
constexpr int PIN_SW_B = 8;        // 90 degree switch
constexpr bool USE_SW_B = false;   // set to true once Switch B is wired

// ---- tilt servo ----
constexpr uint8_t PIN_SERVO = 6;
// Detach the servo (stop its PWM) when the impact recorder is armed, to check whether the
// holding servo adds noise. The servo re-attaches automatically on the next TILT command.
constexpr bool DETACH_SERVO_WHEN_ARMED = false;

// ---- LED panel: two columns of 3 (top to bottom red, amber, green) ----
//   GP9 /GP10/GP11 = left column,  GP12/GP13/GP14 = right column
constexpr uint8_t LED_PINS[6] = {9, 10, 11, 12, 13, 14};

// ---- ADXL372 on SPI0 ----
constexpr uint8_t PIN_ACC_MISO = 16;
constexpr uint8_t PIN_ACC_CS   = 17;
constexpr uint8_t PIN_ACC_SCK  = 18;
constexpr uint8_t PIN_ACC_MOSI = 19;
constexpr uint8_t PIN_ACC_INT1 = 20;

// ---- host link ----
constexpr int PIN_UART_TX = 0;              // GP0 -> client RX
constexpr int PIN_UART_RX = 1;              // GP1 <- client TX
constexpr uint32_t UART_BAUD = 921600;      // 8N1, no flow control (USB CDC ignores the baud rate)

// ---- identification ----
#define FW_VERSION "0.5"
constexpr int PROTO_VERSION = 2;

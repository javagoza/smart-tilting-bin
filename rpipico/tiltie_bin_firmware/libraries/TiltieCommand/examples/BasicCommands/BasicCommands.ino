// TiltieCommand example: two ports, built-in PING/HELP, two custom commands and an event.
//
// Try from a serial terminal (line ending: newline):
//   PING            -> OK PONG
//   HELP            -> list of commands
//   ADD 2 3         -> OK sum=5
//   TEMP            -> OK temp_c=...
// Every 10 s the sketch broadcasts "! UPTIME s=<seconds>" to the ports that have talked to it.
#include <TiltieCommand.h>

tiltie::CommandProcessor cmd;

static void onAdd(tiltie::CommandContext& ctx, void*) {
  long a, b;
  if (!ctx.argLong(0, a) || !ctx.argLong(1, b)) {
    ctx.err("BAD_ARG");
    return;
  }
  ctx.okf("sum=%ld", a + b);
}

static void onTemp(tiltie::CommandContext& ctx, void*) {
  ctx.okf("temp_c=%.1f", (double)analogReadTemp());   // RP2040 internal sensor
}

void setup() {
  Serial.begin(115200);                  // USB CDC
  Serial1.begin(115200);                 // hardware UART (GP0/GP1 by default)

  cmd.addPort(Serial);
  cmd.addPort(Serial1);
  cmd.addBuiltins();                     // PING, HELP
  cmd.on("ADD", onAdd);
  cmd.on("TEMP", onTemp);
}

void loop() {
  cmd.poll();                            // never blocks

  static uint32_t last = 0;
  if (millis() - last >= 10000) {
    last = millis();
    cmd.eventf("UPTIME s=%lu", (unsigned long)(millis() / 1000));
  }
}

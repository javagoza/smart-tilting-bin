# TiltieCommand

Line-oriented command processor for the Tiltie smart bin (RP2040 / arduino-pico).

It reads ASCII command lines from **several streams at once** (USB CDC and a hardware UART),
dispatches them to **callbacks** you register, answers on the **port that sent the command**, and
broadcasts asynchronous **events** to every port that is talking to the device.

The library knows nothing about servos, LEDs or sensors: all behaviour lives in the handlers
the application registers. No dynamic memory and no `String` class are used.

## Installation

Copy the `TiltieCommand` folder into your Arduino `libraries` folder
(`Documents\Arduino\libraries` on Windows) and restart the IDE. Target: `rp2040`.

## Quick start

```cpp
#include <TiltieCommand.h>

tiltie::CommandProcessor cmd;

static void onAdd(tiltie::CommandContext& ctx, void* user) {
  long a, b;
  if (!ctx.argLong(0, a) || !ctx.argLong(1, b)) { ctx.err("BAD_ARG"); return; }
  ctx.okf("sum=%ld", a + b);                       // -> "OK sum=5"
}

void setup() {
  Serial.begin(115200);
  Serial1.begin(921600);
  cmd.addPort(Serial);
  cmd.addPort(Serial1);
  cmd.addBuiltins();                               // PING, HELP
  cmd.on("ADD", onAdd);
}

void loop() {
  cmd.poll();                                      // never blocks on input
  // somewhere else: cmd.eventf("DONE");           // -> "! DONE"
}
```

## Protocol framing

| Direction | Form | Meaning |
|---|---|---|
| client → device | `NAME arg1 arg2 ...` + LF or CRLF | command, max **63** characters per line |
| device → client | `OK ...` | success |
| device → client | `ERR <CODE>` | failure |
| device → client | `OK lines=N`, N body lines, `END` | multi-line reply |
| device → client | `! NAME key=value ...` | asynchronous event |

Device lines end with CRLF. Command names are case-insensitive. Empty lines are ignored.
Built-in error replies: `ERR BAD_CMD` (unknown command) and `ERR LINE_TOO_LONG`.

## API

### `CommandProcessor`

| Member | Description |
|---|---|
| `bool addPort(Stream&)` | Adds a port (up to 4). The stream must already be started. |
| `bool on(const char* name, CommandHandler, void* user = nullptr)` | Registers a handler (up to 48). `name` must be a string literal. Returns false when full or duplicated. |
| `void addBuiltins()` | Registers `PING` (`OK PONG`) and `HELP` (lists registered commands as a multi-line reply). |
| `void poll()` | Reads pending bytes and runs handlers. Call on every `loop()` pass. |
| `void eventf(fmt, ...)` | Sends `! <text>` to every **active** port. |
| `void setEventsToAllPorts(bool)` | `true`: events reach every registered port (use it for a boot banner). |
| `size_t commandCount()` / `const char* commandName(i)` | Introspection. |

A port becomes **active** the first time it sends a line, so nothing is written to a port nobody
listens on (this also prevents a UART TX buffer from filling with nobody attached).

### `CommandHandler`

```cpp
using CommandHandler = void (*)(tiltie::CommandContext& ctx, void* user);
```

Plain function pointers (non-capturing lambdas work too). `user` is the pointer given to `on()`.
Handlers run inside `poll()`: keep them short, or use them only to *start* work and report the
result later with `eventf()`.

### `CommandContext` (valid only during the handler call)

| Member | Description |
|---|---|
| `name()` | Upper-cased command name. |
| `argc()`, `arg(i)` | Argument count (max 6) and text of argument `i` (`nullptr` if missing). |
| `argEquals(i, "TEXT")` | Case-insensitive comparison. |
| `argLong(i, long&)`, `argFloat(i, float&)` | Strict parsing; return false if missing or malformed. |
| `ok()` | Sends `OK`. |
| `okf(fmt, ...)` | Sends `OK ` + formatted text (max 255 chars). |
| `err("CODE")` | Sends `ERR CODE`. |
| `line(fmt, ...)`, `end()` | Body lines and the `END` terminator of a multi-line reply. |
| `out()` | `Print&` reaching only the requesting port, for custom bodies (e.g. large binary-as-text payloads). |

### Multi-line replies

```cpp
ctx.okf("lines=2");        // the header MUST carry lines=N
ctx.line("first");
ctx.line("second=%d", 7);
ctx.end();                 // "END"
```

Nothing else is emitted between the header and `END` while the handler runs, because events are
only sent from your own code. Do not call `eventf()` inside a multi-line reply.

## Design notes

- **Decoupling.** The application owns the objects (servo, LEDs, ...) and passes them through
  the `user` pointer or globals; the processor only calls back.
- **Timing.** `poll()` never waits for input. A handler that takes long (e.g. a 1 s measurement)
  delays everything else in `loop()`, including sample-rate-critical code.
- **Buffers.** One 64-byte line buffer per port. UART RX relies on the core's FIFO: call
  `Serial1.setFIFOSize(512)` before `begin()` if the host sends bursts.
- **One master.** Replies are per port but events are broadcast, so two clients commanding the
  device at once will see each other's events.

## Example

`examples/BasicCommands`: two ports, built-ins, custom commands and a periodic event.

/**
 * @file TiltieCommand.h
 * @brief Line-oriented command processor with callbacks (Tiltie serial protocol, v2 framing).
 *
 * The processor knows nothing about servos, LEDs or sensors. The application registers
 * handlers (plain function pointers) and the processor calls them when a matching line
 * arrives on any registered port.
 *
 * Framing (see README.md):
 *   - client -> device : "NAME arg1 arg2 ...\n"   (LF or CRLF, max 63 characters)
 *   - device -> client : "OK ...", "ERR <CODE>", multi-line replies ("OK lines=N" ... "END")
 *                        and asynchronous events ("! NAME key=value ...").
 */
#pragma once

#include <Arduino.h>
#include <stddef.h>
#include <stdint.h>

namespace tiltie {

/// Maximum number of whitespace-separated arguments after the command name.
constexpr size_t kMaxArgs = 6;

class CommandProcessor;

/**
 * @brief A Print that fans out to a subset of the processor's ports.
 *
 * Used internally for replies (one port) and events (all active ports).
 */
class PortSet : public Print {
 public:
  PortSet(Stream* const* ports, const uint8_t* count) : ports_(ports), count_(count) {}
  using Print::write;
  size_t write(uint8_t c) override;
  size_t write(const uint8_t* buffer, size_t size) override;
  /// Bit i selects port i.
  void setMask(uint8_t mask) { mask_ = mask; }
  uint8_t mask() const { return mask_; }

 private:
  Stream* const* ports_;
  const uint8_t* count_;
  uint8_t mask_ = 0;
};

/**
 * @brief Everything a command handler needs: parsed arguments and reply helpers.
 *
 * The context is only valid during the handler call. Do not store it.
 */
class CommandContext {
 public:
  /// Upper-cased command name (first token of the line).
  const char* name() const { return name_; }
  /// Number of arguments after the command name.
  int argc() const { return argc_; }
  /// Argument @p i as text, or nullptr when missing.
  const char* arg(int i) const { return (i >= 0 && i < argc_) ? argv_[i] : nullptr; }
  /// True when argument @p i exists and equals @p text (case-insensitive).
  bool argEquals(int i, const char* text) const;
  /// Parses argument @p i as a base-10 integer. Returns false if missing or malformed.
  bool argLong(int i, long& value) const;
  /// Parses argument @p i as a floating point number. Returns false if missing or malformed.
  bool argFloat(int i, float& value) const;

  /// Stream that reaches only the port that sent the command. Use for custom bodies.
  Print& out() { return *out_; }

  /// Sends "OK".
  void ok();
  /// Sends "OK " followed by formatted text (max 255 characters).
  void okf(const char* fmt, ...) __attribute__((format(printf, 2, 3)));
  /// Sends "ERR <code>". Codes are upper-case words such as BUSY, BAD_ARG, NO_DATA.
  void err(const char* code);
  /// Sends one formatted body line followed by CRLF (multi-line replies).
  void line(const char* fmt, ...) __attribute__((format(printf, 2, 3)));
  /// Sends the "END" terminator of a multi-line reply.
  void end();

 private:
  friend class CommandProcessor;
  Print* out_ = nullptr;
  char* name_ = nullptr;
  char* argv_[kMaxArgs] = {nullptr};
  int argc_ = 0;
};

/// Command callback. @p user is the pointer given to CommandProcessor::on().
using CommandHandler = void (*)(CommandContext& ctx, void* user);

/**
 * @brief Reads lines from several ports, dispatches commands and broadcasts events.
 *
 * Typical use:
 * @code
 *   tiltie::CommandProcessor cmd;
 *   cmd.addPort(Serial);
 *   cmd.addPort(Serial1);
 *   cmd.addBuiltins();                        // PING, HELP
 *   cmd.on("VERSION", onVersion);
 *   void loop() { cmd.poll(); }               // never blocks on input
 *   cmd.eventf("DONE");                       // -> "! DONE"
 * @endcode
 */
class CommandProcessor {
 public:
  static constexpr size_t kMaxPorts = 4;
  static constexpr size_t kMaxCommands = 48;
  /// Longest accepted line, excluding the line terminator.
  static constexpr size_t kMaxLine = 63;

  CommandProcessor();

  /**
   * @brief Registers a port to read commands from.
   * @return false when kMaxPorts is exceeded.
   * The stream must already be started (Serial.begin / Serial1.begin).
   */
  bool addPort(Stream& port);

  /**
   * @brief Registers a handler for a command name (matched case-insensitively).
   * @param name    Command name; must outlive the processor (use a string literal).
   * @param handler Callback invoked from poll().
   * @param user    Opaque pointer handed back to the callback.
   * @return false when the table is full or the name is already registered.
   */
  bool on(const char* name, CommandHandler handler, void* user = nullptr);

  /// Registers PING ("OK PONG") and HELP (lists the registered commands).
  void addBuiltins();

  /**
   * @brief Reads pending bytes and dispatches complete lines. Never blocks on input.
   * Handlers run inside this call, so a slow handler delays other work in loop().
   */
  void poll();

  /**
   * @brief Broadcasts "! <text>" to every active port.
   *
   * A port becomes active the first time it sends a line, so nothing is written to a port
   * nobody is listening on. Use setEventsToAllPorts(true) for a boot banner.
   */
  void eventf(const char* fmt, ...) __attribute__((format(printf, 2, 3)));

  /// When true, events reach every registered port, not only the active ones.
  void setEventsToAllPorts(bool enable);

  size_t commandCount() const { return commandCount_; }
  const char* commandName(size_t index) const;

 private:
  struct Entry {
    const char* name;
    CommandHandler handler;
    void* user;
  };

  void handleChar(uint8_t portIndex, char c);
  void dispatch(uint8_t portIndex);
  static void builtinPing(CommandContext& ctx, void* user);
  static void builtinHelp(CommandContext& ctx, void* user);

  Stream* ports_[kMaxPorts];
  uint8_t portCount_ = 0;
  PortSet reply_;
  PortSet events_;
  uint8_t activeMask_ = 0;
  bool eventsToAll_ = false;

  Entry commands_[kMaxCommands];
  size_t commandCount_ = 0;

  char lineBuf_[kMaxPorts][kMaxLine + 1];
  uint8_t lineLen_[kMaxPorts];
  bool overflow_[kMaxPorts];
};

}  // namespace tiltie

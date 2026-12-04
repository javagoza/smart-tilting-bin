#include "TiltieCommand.h"

#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

namespace tiltie {

namespace {

constexpr size_t kReplyBuffer = 256;

char upperChar(char c) { return (c >= 'a' && c <= 'z') ? (char)(c - 'a' + 'A') : c; }

bool equalsIgnoreCase(const char* a, const char* b) {
  while (*a && *b) {
    if (upperChar(*a) != upperChar(*b)) return false;
    ++a;
    ++b;
  }
  return *a == *b;
}

bool isSpace(char c) { return c == ' ' || c == '\t'; }

}  // namespace

// ---------------------------------------------------------------------------
// PortSet
// ---------------------------------------------------------------------------
size_t PortSet::write(uint8_t c) {
  for (uint8_t i = 0; i < *count_; i++) {
    if (mask_ & (1u << i)) ports_[i]->write(c);
  }
  return 1;
}

size_t PortSet::write(const uint8_t* buffer, size_t size) {
  for (uint8_t i = 0; i < *count_; i++) {
    if (mask_ & (1u << i)) ports_[i]->write(buffer, size);
  }
  return size;
}

// ---------------------------------------------------------------------------
// CommandContext
// ---------------------------------------------------------------------------
bool CommandContext::argEquals(int i, const char* text) const {
  const char* a = arg(i);
  return a != nullptr && equalsIgnoreCase(a, text);
}

bool CommandContext::argLong(int i, long& value) const {
  const char* a = arg(i);
  if (!a) return false;
  char* end = nullptr;
  long v = strtol(a, &end, 10);
  if (end == a || *end != '\0') return false;
  value = v;
  return true;
}

bool CommandContext::argFloat(int i, float& value) const {
  const char* a = arg(i);
  if (!a) return false;
  char* end = nullptr;
  float v = strtof(a, &end);
  if (end == a || *end != '\0') return false;
  value = v;
  return true;
}

void CommandContext::ok() { out_->print("OK\r\n"); }

void CommandContext::okf(const char* fmt, ...) {
  char buf[kReplyBuffer];
  size_t n = (size_t)snprintf(buf, sizeof(buf), "OK ");
  va_list ap;
  va_start(ap, fmt);
  int m = vsnprintf(buf + n, sizeof(buf) - n, fmt, ap);
  va_end(ap);
  if (m > 0) n += (size_t)m;
  if (n > sizeof(buf) - 3) n = sizeof(buf) - 3;   // keep room for CRLF
  buf[n++] = '\r';
  buf[n++] = '\n';
  out_->write((const uint8_t*)buf, n);
}

void CommandContext::err(const char* code) {
  out_->print("ERR ");
  out_->print(code);
  out_->print("\r\n");
}

void CommandContext::line(const char* fmt, ...) {
  char buf[kReplyBuffer];
  va_list ap;
  va_start(ap, fmt);
  int m = vsnprintf(buf, sizeof(buf) - 2, fmt, ap);
  va_end(ap);
  size_t n = (m < 0) ? 0 : (size_t)m;
  if (n > sizeof(buf) - 3) n = sizeof(buf) - 3;
  buf[n++] = '\r';
  buf[n++] = '\n';
  out_->write((const uint8_t*)buf, n);
}

void CommandContext::end() { out_->print("END\r\n"); }

// ---------------------------------------------------------------------------
// CommandProcessor
// ---------------------------------------------------------------------------
CommandProcessor::CommandProcessor() : reply_(ports_, &portCount_), events_(ports_, &portCount_) {
  for (size_t i = 0; i < kMaxPorts; i++) {
    ports_[i] = nullptr;
    lineLen_[i] = 0;
    overflow_[i] = false;
    lineBuf_[i][0] = '\0';
  }
}

bool CommandProcessor::addPort(Stream& port) {
  if (portCount_ >= kMaxPorts) return false;
  ports_[portCount_++] = &port;
  return true;
}

bool CommandProcessor::on(const char* name, CommandHandler handler, void* user) {
  if (!name || !handler || commandCount_ >= kMaxCommands) return false;
  for (size_t i = 0; i < commandCount_; i++) {
    if (equalsIgnoreCase(commands_[i].name, name)) return false;
  }
  commands_[commandCount_++] = Entry{name, handler, user};
  return true;
}

void CommandProcessor::addBuiltins() {
  on("PING", &CommandProcessor::builtinPing, this);
  on("HELP", &CommandProcessor::builtinHelp, this);
}

void CommandProcessor::builtinPing(CommandContext& ctx, void*) { ctx.okf("PONG"); }

void CommandProcessor::builtinHelp(CommandContext& ctx, void* user) {
  CommandProcessor* self = static_cast<CommandProcessor*>(user);
  ctx.okf("lines=%u", (unsigned)self->commandCount_);
  for (size_t i = 0; i < self->commandCount_; i++) ctx.line("%s", self->commands_[i].name);
  ctx.end();
}

const char* CommandProcessor::commandName(size_t index) const {
  return index < commandCount_ ? commands_[index].name : nullptr;
}

void CommandProcessor::setEventsToAllPorts(bool enable) { eventsToAll_ = enable; }

void CommandProcessor::eventf(const char* fmt, ...) {
  uint8_t mask = eventsToAll_ ? (uint8_t)((1u << portCount_) - 1u) : activeMask_;
  if (mask == 0) return;

  char buf[kReplyBuffer];
  size_t n = 0;
  buf[n++] = '!';
  buf[n++] = ' ';
  va_list ap;
  va_start(ap, fmt);
  int m = vsnprintf(buf + n, sizeof(buf) - n - 2, fmt, ap);
  va_end(ap);
  if (m > 0) n += (size_t)m;
  if (n > sizeof(buf) - 3) n = sizeof(buf) - 3;
  buf[n++] = '\r';
  buf[n++] = '\n';

  events_.setMask(mask);
  events_.write((const uint8_t*)buf, n);
}

void CommandProcessor::poll() {
  for (uint8_t p = 0; p < portCount_; p++) {
    Stream* s = ports_[p];
    while (s->available() > 0) {
      int c = s->read();
      if (c < 0) break;
      handleChar(p, (char)c);
    }
  }
}

void CommandProcessor::handleChar(uint8_t p, char c) {
  if (c == '\r') return;
  if (c == '\n') {
    lineBuf_[p][lineLen_[p]] = '\0';
    dispatch(p);
    lineLen_[p] = 0;
    overflow_[p] = false;
    return;
  }
  if (lineLen_[p] < kMaxLine) {
    lineBuf_[p][lineLen_[p]++] = c;
  } else {
    overflow_[p] = true;
  }
}

void CommandProcessor::dispatch(uint8_t p) {
  reply_.setMask((uint8_t)(1u << p));

  if (overflow_[p]) {
    activeMask_ |= (uint8_t)(1u << p);
    CommandContext ctx;
    ctx.out_ = &reply_;
    ctx.err("LINE_TOO_LONG");
    return;
  }

  // Tokenise in place: split on blanks, upper-case the command name.
  char* s = lineBuf_[p];
  CommandContext ctx;
  ctx.out_ = &reply_;

  while (*s && isSpace(*s)) ++s;
  if (*s == '\0') return;                      // empty line: ignore silently

  activeMask_ |= (uint8_t)(1u << p);

  ctx.name_ = s;
  while (*s && !isSpace(*s)) {
    *s = upperChar(*s);
    ++s;
  }
  while (*s) {
    if (isSpace(*s)) {
      *s++ = '\0';
      while (*s && isSpace(*s)) ++s;
      if (*s == '\0') break;
      if ((size_t)ctx.argc_ < kMaxArgs) ctx.argv_[ctx.argc_++] = s;
    } else {
      ++s;
    }
  }

  for (size_t i = 0; i < commandCount_; i++) {
    if (equalsIgnoreCase(commands_[i].name, ctx.name_)) {
      commands_[i].handler(ctx, commands_[i].user);
      return;
    }
  }
  ctx.err("BAD_CMD");
}

}  // namespace tiltie

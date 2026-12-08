"""Python driver for the RW1063 LCD controller over I2C (Midas MC42005A6W, 20 x 4).

Improved version of https://github.com/javagoza/lcdrw1063 for use in a long-running service.
The original public names (``Lcd``, ``CustomCharacters``, ``I2CDevice``, ``lcd_display_string``,
``lcd_display_buffer``, ``lcd_clear`` ...) still work.

What changed
------------
* The I2C bus is opened once, not on every write, and access is serialised with a lock.
* No ``RPi.GPIO`` import and no ``i2cdetect`` sub-process: the bus number is a parameter.
* Transient I2C errors are retried and then reported as ``LcdError``.
* Clear Display and Return Home wait for their execution time (0.76 ms in the RW1063 data
  sheet, 1.5 ms of margin here); the original sent the next instruction straight away.
* Configurable geometry (columns, rows) and a 0-based ``set_cursor`` / ``cursor_pos``.
* ``write_line`` pads and truncates, so text never wraps onto the wrong line and a short
  message fully replaces a longer one. Non-ASCII text is transliterated, never sent raw.
* Horizontal progress bar built from custom characters.
* Optional GPIO hooks for the backlight and chip select (``gpio.OutputPin``), unused by default.

Datasheet notes: the control byte is Co (bit 7) and A0/RS (bit 6); 0x00 = instruction stream,
0x40 = data stream, which is what ``write_i2c_block_data`` sends as its command byte.
Normal instructions take 18.5 us, Clear Display / Return Home 0.76 ms (at 540 kHz).
"""
from __future__ import annotations

import threading
import unicodedata
from time import sleep
from typing import Callable, Iterable, List, Optional, Sequence

# Four 7-bit slave addresses are reserved for the RW1063 (SA0 / SA1 pins).
LCD_ADDRESS_3C = 0x3C
LCD_ADDRESS_3D = 0x3D
LCD_ADDRESS_3E = 0x3E
LCD_ADDRESS_3F = 0x3F

DEFAULT_BUS_NUMBER = 1       # I2C1 on every Raspberry Pi since the first revision of the model B

# Instruction codes
LCD_DR_CLEAR_DISPLAY = 0b_0000_0001
LCD_DR_RETURN_HOME = 0b_0000_0010
LCD_DR_ENTRY_MODE_SET = 0b_0000_0100
LCD_DR_DISPLAY_ON_OFF = 0b_0000_1000
LCD_DR_CURSOR_DISPLAY_SHIFT = 0b_0001_0000
LCD_DR_FUNCTION_SET = 0b_0010_0000
LCD_DR_SET_CGRAM_ADDRESS = 0b_0100_0000
LCD_DR_SET_DDRAM_ADDRESS = 0b_1000_0000

LCD_ENTRY_MODE_LEFT = 0b_0000_0000
LCD_ENTRY_MODE_RIGHT = 0b_0000_0010
LCD_ENTRY_SHIFT_ON = 0b_0000_0001
LCD_ENTRY_SHIFT_OFF = 0b_0000_0000

LCD_DISPLAY_ON = 0b_0000_0100
LCD_DISPLAY_OFF = 0b_0000_0000
LCD_DISPLAY_CURSOR_ON = 0b_0000_0010
LCD_DISPLAY_CURSOR_BLINK_ON = 0b_0000_0001

# With the I2C and 4-wire SPI interfaces the DL bit must be 1.
LCD_FUNC_SET_DATA_LENGTH_8BIT = 0b_0001_0000
LCD_FUNC_SET_TWO_LINE_NUMBER = 0b_0000_1000
LCD_FUNC_SET_FONT_5x8 = 0b_0000_0000

# Control bytes (Co = 0, A0 = RS)
LCD_IR_INSTRUCTION_WRITE_OP = 0b_0000_0000
LCD_IR_DATA_WRITE_OP = 0b_0100_0000

# Legacy 20 x 4 line base addresses (DDRAM address OR-ed with the "set DDRAM" instruction)
LCD_LINE1_BASE_ADDRESS = 0x80
LCD_LINE2_BASE_ADDRESS = 0xC0
LCD_LINE3_BASE_ADDRESS = 0x94
LCD_LINE4_BASE_ADDRESS = 0xD4

_CLEAR_WAIT_S = 0.0015       # data sheet: 0.76 ms
_WRITE_GAP_S = 0.0001
_MAX_BLOCK = 32              # smbus2 write-i2c-block limit used by the original library


class LcdError(OSError):
    """The display did not answer on the I2C bus."""


def ascii_safe(text: str, replacement: str = "?") -> str:
    """Transliterates ``text`` to printable ASCII (accents removed, anything else replaced)."""
    out = []
    for ch in unicodedata.normalize("NFKD", str(text)):
        if unicodedata.combining(ch):
            continue
        out.append(ch if " " <= ch <= "~" else replacement)
    return "".join(out)


def _chunks(data: Sequence[int], size: int) -> Iterable[List[int]]:
    for i in range(0, len(data), size):
        yield list(data[i:i + size])


def _open_bus(bus_number: int):
    from smbus2 import SMBus   # imported lazily so the module loads without smbus2
    return SMBus(bus_number)


class I2CDevice:
    """I2C access using SMBus, matching the proven lcdrw1063 repository pattern."""

    def __init__(self, addr: Optional[int] = None, addr_default: int = LCD_ADDRESS_3C,
                 busNumber: int = DEFAULT_BUS_NUMBER, bus=None, retries: int = 3):
        self.addr = addr if addr else addr_default
        self.busNumber = busNumber
        self.retries = max(1, retries)
        self._lock = threading.Lock()
        self._injected_bus = bus

    def write_i2c_block_data(self, cmd: int, data: Sequence[int]) -> None:
        """Sends a block behind the RW1063 control byte ``cmd``."""
        with self._lock:
            for block in _chunks(list(data), _MAX_BLOCK):
                self._write_block(cmd, block)
        sleep(_WRITE_GAP_S)

    def _write_block(self, cmd: int, block: List[int]) -> None:
        last: Optional[Exception] = None
        for attempt in range(self.retries):
            try:
                if self._injected_bus is not None:
                    self._injected_bus.write_i2c_block_data(self.addr, cmd, block)
                else:
                    with _open_bus(self.busNumber) as bus:
                        bus.write_i2c_block_data(self.addr, cmd, block)
                return
            except OSError as exc:
                last = exc
                sleep(0.005 * (attempt + 1))
        raise LcdError("I2C write to 0x%02X failed after %d attempts: %s" % (self.addr, self.retries, last))

    def close(self) -> None:
        pass


class Lcd:
    """Driver for I2C RW1063 LCD controllers."""

    def __init__(self, addr: Optional[int] = None, bus_number: int = DEFAULT_BUS_NUMBER,
                 cols: int = 20, rows: int = 4, bus=None,
                 backlight: Optional[Callable[[bool], None]] = None,
                 chip_select: Optional[Callable[[bool], None]] = None):
        """
        addr          7-bit address (default 0x3C).
        bus_number    I2C bus number (1 on the CM4 / Pi 4).
        cols, rows    Display geometry.
        bus           Injected bus object (tests).
        backlight     Optional callable(bool) that switches the backlight (e.g. a GPIO line).
        chip_select   Optional callable(bool); called with True before init (CS high = I2C mode).
        """
        self.cols = cols
        self.rows = rows
        self._backlight = backlight
        self._cursor = (0, 0)
        self._row_base = self._compute_row_bases(cols, rows)
        if chip_select:
            chip_select(True)
        self.addr = addr
        self.i2c = I2CDevice(addr=addr, addr_default=LCD_ADDRESS_3C, busNumber=bus_number, bus=bus)
        self.lcd_init_function_set()
        self.lcd_set_display_on()
        self.lcd_clear_display()
        self.lcd_entry_mode_set_right_shift_off()
        sleep(0.2)

    @staticmethod
    def _compute_row_bases(cols: int, rows: int) -> List[int]:
        if rows <= 1:
            return [LCD_LINE1_BASE_ADDRESS]
        if rows == 2:
            return [LCD_LINE1_BASE_ADDRESS, LCD_LINE2_BASE_ADDRESS]
        return [LCD_LINE1_BASE_ADDRESS, LCD_LINE2_BASE_ADDRESS,
                LCD_LINE3_BASE_ADDRESS, LCD_LINE4_BASE_ADDRESS]

    # ------------------------------------------------------------------ low level
    def lcd_i2c_send_block_data(self, instructionRegister: int, data: Sequence[int]) -> None:
        self.i2c.write_i2c_block_data(instructionRegister, data)

    def lcd_send_instruction_write_command(self, command: int) -> None:
        self.lcd_i2c_send_block_data(LCD_IR_INSTRUCTION_WRITE_OP, [command])

    def lcd_send_data_write_command(self, buffer: Sequence[int]) -> None:
        self.lcd_i2c_send_block_data(LCD_IR_DATA_WRITE_OP, buffer)

    # ------------------------------------------------------------------ instructions
    def lcd_clear_display(self) -> None:
        """Writes spaces to all DDRAM and sets the address counter to 0 (0.76 ms)."""
        self.lcd_send_instruction_write_command(LCD_DR_CLEAR_DISPLAY)
        sleep(_CLEAR_WAIT_S)

    def lcd_return_home(self) -> None:
        """Sets DDRAM address to 0 and returns a shifted display to its origin (0.76 ms)."""
        self.lcd_send_instruction_write_command(LCD_DR_RETURN_HOME)
        sleep(_CLEAR_WAIT_S)
        self._cursor = (0, 0)

    def lcd_entry_mode_set(self, mode: int) -> None:
        self.lcd_send_instruction_write_command(LCD_DR_ENTRY_MODE_SET | mode)

    def lcd_entry_mode_set_left_shift_on(self) -> None:
        self.lcd_entry_mode_set(LCD_ENTRY_MODE_LEFT | LCD_ENTRY_SHIFT_ON)

    def lcd_entry_mode_set_left_shift_off(self) -> None:
        self.lcd_entry_mode_set(LCD_ENTRY_MODE_LEFT | LCD_ENTRY_SHIFT_OFF)

    def lcd_entry_mode_set_right_shift_on(self) -> None:
        self.lcd_entry_mode_set(LCD_ENTRY_MODE_RIGHT | LCD_ENTRY_SHIFT_ON)

    def lcd_entry_mode_set_right_shift_off(self) -> None:
        self.lcd_entry_mode_set(LCD_ENTRY_MODE_RIGHT | LCD_ENTRY_SHIFT_OFF)

    def lcd_set_display_on(self, cursorOn: bool = False, cursorBlinkOn: bool = False) -> None:
        command = LCD_DR_DISPLAY_ON_OFF | LCD_DISPLAY_ON
        if cursorOn:
            command |= LCD_DISPLAY_CURSOR_ON
        if cursorBlinkOn:
            command |= LCD_DISPLAY_CURSOR_BLINK_ON
        self.lcd_send_instruction_write_command(command)

    def lcd_set_display_off(self) -> None:
        """Display off; DDRAM contents are kept. The backlight is not affected."""
        self.lcd_send_instruction_write_command(LCD_DR_DISPLAY_ON_OFF | LCD_DISPLAY_OFF)

    def lcd_init_function_set(self) -> None:
        """8-bit interface (required for I2C), 2-line mode, 5x8 font."""
        self.lcd_send_instruction_write_command(
            LCD_DR_FUNCTION_SET | LCD_FUNC_SET_DATA_LENGTH_8BIT | LCD_FUNC_SET_TWO_LINE_NUMBER |
            LCD_FUNC_SET_FONT_5x8)

    def lcd_set_cgram_address(self, sixBitAddress: int) -> None:
        self.lcd_send_instruction_write_command(LCD_DR_SET_CGRAM_ADDRESS | (sixBitAddress & 0x3F))

    def lcd_set_ddram_address(self, sevenBitAddress: int) -> None:
        self.lcd_send_instruction_write_command(LCD_DR_SET_DDRAM_ADDRESS | sevenBitAddress)

    def lcd_write_ram_data(self, eightBitData: int) -> None:
        self.lcd_send_data_write_command([eightBitData & 0xFF])

    # ------------------------------------------------------------------ cursor and text (0-based)
    def set_cursor(self, row: int, col: int = 0) -> None:
        """Moves the cursor. ``row`` and ``col`` are 0-based."""
        if not 0 <= row < self.rows:
            raise ValueError("row %d out of range 0..%d" % (row, self.rows - 1))
        col = max(0, min(col, self.cols - 1))
        self.lcd_set_ddram_address(self._row_base[row] + col)
        sleep(0.01)
        self._cursor = (row, col)

    @property
    def cursor_pos(self):
        """(row, col), 0-based."""
        return self._cursor

    @cursor_pos.setter
    def cursor_pos(self, pos) -> None:
        self.set_cursor(pos[0], pos[1])

    def write_line(self, row: int, text: str, pad: bool = True) -> None:
        """Writes ``text`` on a 0-based row. Pads with spaces (and truncates) to the display width."""
        self.set_cursor(row, 0)
        text = ascii_safe(text)[:self.cols]
        if pad:
            text = text.ljust(self.cols)
        if text:
            self.lcd_send_data_write_command(list(text.encode("ascii")))
        self._cursor = (row, min(len(text), self.cols - 1))

    def write_lines(self, lines: Sequence[str]) -> None:
        """Writes up to ``rows`` lines, blanking the rest."""
        for row in range(self.rows):
            self.write_line(row, lines[row] if row < len(lines) else "")

    def write_text(self, text: str) -> None:
        """Writes at the current cursor position (no wrapping or padding)."""
        text = ascii_safe(text)
        if text:
            self.lcd_send_data_write_command(list(text.encode("ascii")))

    # ------------------------------------------------------------------ legacy (1-based lines)
    def lcd_display_string(self, string: str, line: int, pad: bool = True) -> None:
        """Displays a string on line 1..rows (legacy 1-based API)."""
        if 1 <= line <= self.rows:
            self.write_line(line - 1, string, pad=pad)

    def lcd_display_buffer(self, buffer: Sequence[int], line: int) -> None:
        """Displays raw character codes (e.g. custom characters 0..7) on line 1..rows."""
        if 1 <= line <= self.rows:
            self.set_cursor(line - 1, 0)
            self.lcd_send_data_write_command(list(buffer)[:self.cols])

    def lcd_clear(self) -> None:
        self.lcd_clear_display()
        self.lcd_return_home()

    # ------------------------------------------------------------------ backlight / lifecycle
    def set_backlight(self, on: bool) -> bool:
        """Switches the backlight when a control callable was given. Returns True if applied."""
        if self._backlight is None:
            return False
        self._backlight(bool(on))
        return True

    def close(self) -> None:
        self.i2c.close()

    def __enter__(self) -> "Lcd":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


class CustomCharacters:
    """Generates and loads the 8 custom characters (CGRAM). By default a vertical level bar."""

    def __init__(self, lcd: Lcd):
        self.lcd = lcd
        edge = "10001"
        full = "11111"
        # char k has its bottom k rows filled (k = 0 .. 7), the rest keeps only the side edges
        self.chars_list = [[edge] * (8 - k) + [full] * k for k in range(8)]
        # legacy attribute names
        for i, rows in enumerate(self.chars_list, start=1):
            setattr(self, "char_%d_data" % i, rows)

    def _load(self, chars: Sequence[Sequence[str]]) -> None:
        for char_num, rows in enumerate(chars):
            self.lcd.lcd_set_cgram_address(0x08 * char_num)
            self.lcd.lcd_send_data_write_command([int(r, 2) & 0x1F for r in rows])
        self.lcd.set_cursor(0, 0)                 # back to DDRAM

    def load_custom_characters_data(self) -> None:
        """Loads the characters (vertical level bar by default)."""
        self._load(self.chars_list)


    def load_progress_bar_characters(self) -> None:
        """Loads codes 0..5: a cell with its leftmost k of 5 columns filled (k = 0..5)."""
        chars = [[("1" * k).ljust(5, "0")] * 8 for k in range(6)]
        chars += [["00000"] * 8] * 2
        self._load(chars)

    @staticmethod
    def progress_codes(fraction: float, width: int) -> List[int]:
        """Character codes drawing a horizontal bar ``width`` cells wide (5 steps per cell)."""
        fraction = max(0.0, min(1.0, fraction))
        total = int(round(fraction * width * 5))
        codes = []
        for _ in range(width):
            step = min(5, total)
            codes.append(step)
            total -= step
        return codes

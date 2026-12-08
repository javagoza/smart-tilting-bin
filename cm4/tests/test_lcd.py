import pytest

from tiltie.drivers import lcdrw1063 as L
from tiltie.testing.fakes import FakeI2CBus


def make(bus=None, **kw):
    bus = bus or FakeI2CBus()
    return L.Lcd(bus=bus, **kw), bus


def instructions(bus):
    return [d[0] for a, c, d in bus.writes if c == L.LCD_IR_INSTRUCTION_WRITE_OP]


def data_text(bus):
    return "".join(chr(b) for a, c, d in bus.writes if c == L.LCD_IR_DATA_WRITE_OP for b in d)


def test_init_sequence_and_default_address():
    lcd, bus = make()
    assert bus.writes[0][0] == 0x3C
    ins = instructions(bus)
    assert ins[0] == L.LCD_DR_FUNCTION_SET | 0x10 | 0x08            # 8-bit, 2-line, 5x8
    assert L.LCD_DR_DISPLAY_ON_OFF | L.LCD_DISPLAY_ON in ins
    assert L.LCD_DR_CLEAR_DISPLAY in ins
    assert L.LCD_DR_ENTRY_MODE_SET | L.LCD_ENTRY_MODE_RIGHT | L.LCD_ENTRY_SHIFT_OFF in ins


def test_row_addresses_20x4():
    lcd, bus = make()
    bus.writes.clear()
    for row, expect in enumerate([0x80, 0xC0, 0x94, 0xD4]):         # the original LCD_LINEn_BASE_ADDRESS values
        lcd.set_cursor(row, 0)
        assert instructions(bus)[-1] == expect
    lcd.set_cursor(2, 5)
    assert instructions(bus)[-1] == 0x80 | (0x14 + 5)
    assert lcd.cursor_pos == (2, 5)
    with pytest.raises(ValueError):
        lcd.set_cursor(4, 0)


def test_row_addresses_16x2():
    lcd, bus = make(cols=16, rows=2)
    bus.writes.clear()
    lcd.set_cursor(1, 3)
    assert instructions(bus)[-1] == 0x80 | (0x40 + 3)


def test_write_line_pads_truncates_and_transliterates():
    lcd, bus = make()
    bus.writes.clear()
    lcd.write_line(0, "Hi")
    assert data_text(bus) == "Hi" + " " * 18                       # padded to 20
    bus.writes.clear()
    lcd.write_line(1, "x" * 50)
    assert data_text(bus) == "x" * 20                               # truncated, no wrap
    bus.writes.clear()
    lcd.write_line(2, "Pa\u00f1uelo \u00e1\u00e9 \u20ac \u2603", pad=False)
    assert data_text(bus) == "Panuelo ae ? ?"                       # accents removed, others '?'
    assert L.ascii_safe("caf\u00e9") == "cafe"


def test_write_lines_blanks_the_rest():
    lcd, bus = make()
    bus.writes.clear()
    lcd.write_lines(["a", "b"])
    text = data_text(bus)
    assert len(text) == 80 and text.startswith("a" + " " * 19 + "b")


def test_legacy_api():
    lcd, bus = make()
    bus.writes.clear()
    lcd.lcd_display_string("legacy", 3)
    assert 0x94 in instructions(bus) and data_text(bus).startswith("legacy")
    bus.writes.clear()
    lcd.lcd_display_string("ignored", 9)                           # invalid line: nothing happens
    assert not bus.writes
    lcd.lcd_clear()
    assert L.LCD_DR_CLEAR_DISPLAY in instructions(bus) and L.LCD_DR_RETURN_HOME in instructions(bus)


def test_long_data_is_split_for_i2c_blocks():
    lcd, bus = make(cols=80, rows=4)
    bus.writes.clear()
    lcd.lcd_send_data_write_command(list(range(70)))
    sizes = [len(d) for a, c, d in bus.writes]
    assert sizes == [32, 32, 6] and all(c == L.LCD_IR_DATA_WRITE_OP for a, c, d in bus.writes)


def test_transient_errors_are_retried_then_reported():
    bus = FakeI2CBus()
    lcd = L.Lcd(bus=bus)
    bus.fail_times = 2
    lcd.write_line(0, "retry")                                      # 3 attempts: succeeds on the third
    assert "retry" in data_text(bus)
    bus.fail_times = 99
    with pytest.raises(L.LcdError):
        lcd.write_line(0, "dead")


def test_bus_is_opened_once_and_closed_by_the_owner_only():
    bus = FakeI2CBus()
    with L.Lcd(bus=bus) as lcd:
        lcd.write_line(0, "x")
    assert bus.closed is False                                      # injected bus belongs to the caller


def test_backlight_hook():
    seen = []
    lcd, _ = make(backlight=seen.append)
    assert lcd.set_backlight(True) and lcd.set_backlight(False)
    assert seen == [True, False]
    lcd2, _ = make()
    assert lcd2.set_backlight(True) is False


def test_chip_select_goes_high_before_init():
    order = []
    bus = FakeI2CBus()
    orig = bus.write_i2c_block_data
    bus.write_i2c_block_data = lambda *a: (order.append("i2c"), orig(*a))
    L.Lcd(bus=bus, chip_select=lambda v: order.append("cs=%s" % v))
    assert order[0] == "cs=True" and order[1] == "i2c"


def test_custom_characters_load_into_cgram():
    lcd, bus = make()
    bus.writes.clear()
    L.CustomCharacters(lcd).load_custom_characters_data()
    ins = instructions(bus)
    cg = [i for i in ins if i & 0xC0 == L.LCD_DR_SET_CGRAM_ADDRESS]
    assert cg == [0x40 | (8 * k) for k in range(8)]                 # 8 characters, 8 bytes each
    blocks = [d for a, c, d in bus.writes if c == L.LCD_IR_DATA_WRITE_OP]
    assert [len(b) for b in blocks] == [8] * 8
    assert blocks[0] == [0b10001] * 8 and blocks[7] == [0b10001] + [0b11111] * 7   # the original bar shapes


def test_progress_bar_codes():
    codes = L.CustomCharacters.progress_codes
    assert codes(0.0, 4) == [0, 0, 0, 0]
    assert codes(1.0, 4) == [5, 5, 5, 5]
    assert codes(0.5, 4) == [5, 5, 0, 0]
    assert codes(0.3, 4) == [5, 1, 0, 0]                            # 0.3 * 20 = 6 steps
    assert sum(codes(2.0, 3)) == 15 and sum(codes(-1, 3)) == 0
    lcd, bus = make()
    bus.writes.clear()
    L.CustomCharacters(lcd).load_progress_bar_characters()
    blocks = [d for a, c, d in bus.writes if c == L.LCD_IR_DATA_WRITE_OP]
    assert blocks[3] == [0b11100] * 8                               # char 3 = three leftmost columns

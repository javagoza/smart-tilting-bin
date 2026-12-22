import pytest

from tiltie import config


def test_defaults():
    cfg = config.Config()
    assert cfg.pico.baudrate == 921600
    assert cfg.lcd.address == 0x3C and cfg.lcd.cols == 20 and cfg.lcd.rows == 4
    assert cfg.actuation.enabled is False            # safe default: show the decision, do not move


def test_load_toml_with_steps(tmp_path):
    f = tmp_path / "t.toml"
    f.write_text('''
[pico]
port = "/dev/ttyACM0"
[lcd]
address = 0x3D
backlight_gpio = 12
[actuation]
enabled = true
[actuation.steps]
1 = ["YAW 0", "TILT -30", "TILT 0"]
4 = ["YAW 90", "WAIT 200"]
''')
    cfg = config.load(str(f))
    assert cfg.pico.port == "/dev/ttyACM0"
    assert cfg.lcd.address == 0x3D and cfg.lcd.backlight_gpio == 12
    assert cfg.actuation.steps == {1: ["YAW 0", "TILT -30", "TILT 0"], 4: ["YAW 90", "WAIT 200"]}
    assert cfg.api.model == "gemini-3.1-flash-lite"   # untouched sections keep their defaults


def test_unknown_key_is_reported(tmp_path):
    f = tmp_path / "t.toml"
    f.write_text('[pico]\nbaudrat = 9600\n')
    with pytest.raises(ValueError, match="pico.baudrat"):
        config.load(str(f))


def test_shipped_config_loads():
    import os
    path = os.path.join(os.path.dirname(__file__), "..", "config", "tiltie.toml")
    cfg = config.load(path)
    assert cfg.pico.port


# ------------------------------------------------------------------------------------ detection
def test_detection_defaults():
    d = config.Config().detection
    assert d.mode == "presence_impact" and d.uses_impact and d.uses_presence
    assert d.impact_latency_ms == 320.0                  # the Pico's 2000-sample capture at 6400 Hz is ~312 ms


@pytest.mark.parametrize("mode, impact, presence", [("impact", True, False), ("presence", False, True),
                                                    ("presence_impact", True, True)])
def test_detection_modes_from_toml(tmp_path, mode, impact, presence):
    f = tmp_path / "t.toml"
    f.write_text('[detection]\nmode = "%s"\npresence_window_ms = 250\n' % mode)
    d = config.load(str(f)).detection
    assert (d.mode, d.uses_impact, d.uses_presence, d.presence_window_ms) == (mode, impact, presence, 250)


def test_unknown_detection_mode_is_reported(tmp_path):
    f = tmp_path / "t.toml"
    f.write_text('[detection]\nmode = "gestures"\n')
    with pytest.raises(ValueError, match="detection.mode"):
        config.load(str(f))


def test_presence_modes_need_the_gesture_sensor(tmp_path):
    f = tmp_path / "t.toml"
    f.write_text('[gesture]\nenabled = false\n[detection]\nmode = "presence_impact"\n')
    with pytest.raises(ValueError, match="gesture.enabled"):
        config.load(str(f))
    f.write_text('[gesture]\nenabled = false\n[detection]\nmode = "impact"\n')
    assert config.load(str(f)).detection.mode == "impact"     # impact only works without the sensor


def test_negative_times_are_rejected(tmp_path):
    f = tmp_path / "t.toml"
    f.write_text('[detection]\npresence_window_ms = -1\n')
    with pytest.raises(ValueError, match="presence_window_ms"):
        config.load(str(f))


def test_detection_typo_is_reported(tmp_path):
    f = tmp_path / "t.toml"
    f.write_text('[detection]\nmod = "impact"\n')
    with pytest.raises(ValueError, match="detection.mod"):
        config.load(str(f))


def test_shipped_configs_use_presence_impact():
    import os
    here = os.path.join(os.path.dirname(__file__), "..")
    for rel in ("config/tiltie.toml", "tiltie.toml"):
        assert config.load(os.path.join(here, rel)).detection.mode == "presence_impact"


# ------------------------------------------------------------------------------------ [leds] mirror panel
def _leds_toml(tmp_path, body):
    f = tmp_path / "t.toml"
    f.write_text(body)
    return str(f)


def test_leds_are_off_by_default_and_the_default_pins_are_valid_when_enabled():
    c = config.Config()
    assert c.leds.enabled is False and c.leds.pins == [13, 19, 16, 26, 20, 21]
    assert c.leds.active_high and (c.leds.chase_ms, c.leds.flash_ms, c.leds.play_ms) == (120, 250, 100)
    c.leds.enabled = True
    c.validate()                                         # does not raise


def test_leds_from_toml(tmp_path):
    f = _leds_toml(tmp_path, '[leds]\nenabled = true\npins = [4, 5, 6, 7, 8, 9]\nactive_high = false\n'
                             'gpio_chip = "/dev/gpiochip4"\nflash_ms = 300\n')
    l = config.load(f).leds
    assert (l.enabled, l.pins, l.active_high, l.gpio_chip, l.flash_ms) == (True, [4, 5, 6, 7, 8, 9], False,
                                                                           "/dev/gpiochip4", 300)


@pytest.mark.parametrize("pins, message", [
    ("[13, 19, 16]", "exactly 6"),
    ("[13, 19, 16, 26, 20, 21, 12]", "exactly 6"),
    ("[13, 19, 16, 26, 20, 20]", "different"),
    ("[13, 19, 16, 26, 20, 40]", "not on the 40-pin header"),
    ("[13, 19, 16, 26, 20, -1]", "not on the 40-pin header"),
    ("[13, 19, 16, 26, 20, 2]", "I2C1 SDA"),             # GPIO2: the LCD bus
    ("[13, 19, 16, 26, 20, 15]", "UART0 RX"),            # GPIO15: the Pico link
    ("[13, 19, 16, 26, 20, 17]", "I2C3 SDA"),            # GPIO17: the gesture sensor bus
    ("[13, 19, 16, 26, 20, 1]", "HAT ID EEPROM"),
    ("[13, 19, 16, 26, 20, true]", "exactly 6"),         # a bool is not a pin number
    ('[13, 19, 16, 26, 20, "21"]', "exactly 6"),
])
def test_bad_led_pins_are_reported_with_the_reason(tmp_path, pins, message):
    f = _leds_toml(tmp_path, "[leds]\nenabled = true\npins = %s\n" % pins)
    with pytest.raises(ValueError, match=message):
        config.load(f)


@pytest.mark.parametrize("section, key, pin", [("lcd", "backlight_gpio", 13), ("lcd", "cs_gpio", 19),
                                               ("gesture", "int_gpio", 16)])
def test_led_pins_cannot_take_a_gpio_already_configured_elsewhere(tmp_path, section, key, pin):
    f = _leds_toml(tmp_path, "[%s]\n%s = %d\n[leds]\nenabled = true\n" % (section, key, pin))
    with pytest.raises(ValueError, match="%s.%s" % (section, key)):
        config.load(f)


def test_the_suggested_optional_gpio_do_not_clash_with_the_default_led_pins(tmp_path):
    f = _leds_toml(tmp_path, "[lcd]\nbacklight_gpio = 18\ncs_gpio = 25\n[gesture]\nint_gpio = 24\n"
                             "[leds]\nenabled = true\n")
    assert config.load(f).leds.enabled


def test_a_disabled_panel_is_not_validated(tmp_path):
    f = _leds_toml(tmp_path, "[leds]\nenabled = false\npins = [2, 3]\n")      # nonsense, but unused
    assert config.load(f).leds.enabled is False


@pytest.mark.parametrize("key", ["chase_ms", "flash_ms", "play_ms"])
def test_led_intervals_must_be_positive(tmp_path, key):
    f = _leds_toml(tmp_path, "[leds]\nenabled = true\n%s = 0\n" % key)
    with pytest.raises(ValueError, match=key):
        config.load(f)


def test_led_option_typo_is_reported(tmp_path):
    f = _leds_toml(tmp_path, "[leds]\nenable = true\n")
    with pytest.raises(ValueError, match="leds.enable"):
        config.load(f)


def test_shipped_configs_declare_the_mirror_panel_disabled():
    import os
    here = os.path.join(os.path.dirname(__file__), "..")
    for rel in ("config/tiltie.toml", "tiltie.toml"):
        l = config.load(os.path.join(here, rel)).leds
        assert l.enabled is False and l.pins == [13, 19, 16, 26, 20, 21]

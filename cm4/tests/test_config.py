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

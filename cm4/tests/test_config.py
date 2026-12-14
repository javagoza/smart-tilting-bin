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

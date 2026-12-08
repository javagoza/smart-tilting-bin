from tiltie.services.classifier import Classification
from tiltie.services.display import TiltieDisplay
from tiltie.testing.fakes import ConsoleLcd, make_result


class CountingLcd(ConsoleLcd):
    def __init__(self):
        super().__init__()
        self.writes = []

    def write_line(self, row, text, pad=True):
        self.writes.append(row)
        super().write_line(row, text, pad)


def test_only_changed_rows_are_rewritten():
    lcd = CountingLcd()
    d = TiltieDisplay(lcd)
    d.show(["one", "two", "three", "four"])
    assert lcd.writes == [0, 1, 2, 3]
    lcd.writes.clear()
    d.show(["one", "TWO", "three", "four"])
    assert lcd.writes == [1]
    lcd.writes.clear()
    d.show(["one", "TWO", "three", "four"])
    assert lcd.writes == []
    d.invalidate()
    d.show(["one", "TWO", "three", "four"])
    assert lcd.writes == [0, 1, 2, 3]


def test_lines_are_fitted_to_the_display():
    lcd = ConsoleLcd()
    d = TiltieDisplay(lcd)
    d.show(["x" * 50])
    assert lcd.screens[-1][0] == "x" * 20 and lcd.screens[-1][1] == " " * 20


def test_classification_uses_the_api_text():
    lcd = ConsoleLcd()
    d = TiltieDisplay(lcd)
    d.classification(make_result("Packaging", item="plastic cap", confidence=0.95))
    assert lcd.screens[-1][0].startswith("C02:Packaging")


def test_classification_fallback_without_api_text():
    lcd = ConsoleLcd()
    d = TiltieDisplay(lcd)
    d.classification(Classification.from_response({"compartment": "Paper", "action": "ACTUATE_COMPARTMENT",
                                                   "confidence": 0.9, "identified_item": "paper"}))
    assert lcd.screens[-1][0].startswith("C01:Paper") and " 90%" in lcd.screens[-1][0]


def test_manual_screen_and_backlight():
    lcd = ConsoleLcd()
    d = TiltieDisplay(lcd)
    d.manual_select("Organic Waste", 14.2, suggested=True)
    s = lcd.screens[-1]
    assert "< Organic Waste >*" in s[1] and s[3].startswith("down = cancel  14")
    assert d.set_backlight(False) and lcd.backlight is False

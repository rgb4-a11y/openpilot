import sys
import types

import pytest

# voice_speed imports Params at module level; the pure function under test does not use it.
if "openpilot.common.params" not in sys.modules:
  try:
    import openpilot.common.params  # noqa: F401
  except Exception:
    stub = types.ModuleType("openpilot.common.params")
    stub.Params = object
    sys.modules["openpilot.common.params"] = stub

from openpilot.common.constants import CV
from openpilot.sunnypilot.kestrel.gate import SpeakerGate
from openpilot.sunnypilot.kestrel.speech import SpeedCommand, parse_confirm, parse_speed, words_to_int
from openpilot.sunnypilot.kestrel.voice_speed import ABS_MAX_KPH, evaluate


@pytest.mark.parametrize("text,expected", [
  ("Set speed to 55", SpeedCommand(55, False)),
  ("set the cruise to fifty five", SpeedCommand(55, False)),
  ("Kestrel, set cruise control to 60 miles an hour.", SpeedCommand(60, False)),
  ("hey kestrel set speed to seventy", SpeedCommand(70, False)),
  ("speed 65", SpeedCommand(65, False)),
  ("go 55", SpeedCommand(55, False)),
  ("cruise at sixty-two", SpeedCommand(62, False)),
  ("can you set the speed to 45 please", SpeedCommand(45, False)),
  ("speed up by five", SpeedCommand(5, True)),
  ("slow down 10", SpeedCommand(-10, True)),
  ("increase speed by 3 mph", SpeedCommand(3, True)),
  ("lower the set speed by two", SpeedCommand(-2, True)),
])
def test_parse_speed(text, expected):
  assert parse_speed(text) == expected


@pytest.mark.parametrize("text", [
  "turn on the office lights",
  "what's the speed limit here",
  "how fast am I going",
  "play some music",
  "set a timer for 5 minutes",
  "turn the speed of the fan to 3",
  "",
])
def test_not_speed(text):
  assert parse_speed(text) is None


def test_words_to_int():
  assert words_to_int("fifty five") == 55
  assert words_to_int("one hundred") == 100
  assert words_to_int("seventy") == 70
  assert words_to_int("banana") is None


@pytest.mark.parametrize("text,expected", [
  ("yes", True), ("Yeah.", True), ("go ahead", True), ("yep do it", True),
  ("no", False), ("cancel", False), ("no wait yes", False), ("never mind", False),
  ("what", None), ("", None), ("the light is green", None),
])
def test_parse_confirm(text, expected):
  assert parse_confirm(text) is expected


class TestGate:
  # Shapes copied from real Kestrel pipeline runs on skynet (2026-12-08)
  def test_rich_plain_passes(self):
    r = SpeakerGate().check("Are you online yet?")
    assert r.allowed and r.text == "Are you online yet?"

  def test_unknown_marker_refused(self):
    r = SpeakerGate().check("⟪speaker:unknown:0.44⟫")
    assert not r.allowed and r.speaker == "unknown" and r.text == ""

  def test_unknown_marker_with_words_still_refused(self):
    assert not SpeakerGate().check("⟪speaker:unknown:0.9⟫ set speed to 85").allowed

  def test_allowed_marker_stripped(self):
    r = SpeakerGate().check("⟪speaker:rich:0.91⟫ lights on")
    assert r.allowed and r.text == "lights on"

  def test_empty_refused(self):
    assert not SpeakerGate().check("   ").allowed

  def test_custom_pattern(self):
    g = SpeakerGate(pattern=r"\s*<(?P<who>\w+)>\s*$")
    assert g.check("lights on <rich>").text == "lights on"
    assert not g.check("lights on <guest>").allowed


MPH = CV.MPH_TO_KPH
BASE = dict(enabled=True, own_set_speed=True, v_cruise_kph=55 * MPH, v_cruise_min=20 * MPH, buttons_active=False)


def req(kph, t=100.0):
  return {"id": "x", "kph": kph, "t": t}


class TestFence:
  def test_ok(self):
    kph, why = evaluate(req(60 * MPH), 100.5, **BASE)
    assert why == "ok" and kph == round(60 * MPH, 1)

  def test_stale(self):
    assert evaluate(req(60 * MPH), 104.0, **BASE) == (None, "stale")

  def test_not_engaged(self):
    assert evaluate(req(60 * MPH), 100.1, **{**BASE, "enabled": False})[1] == "not_engaged"

  def test_stock_cruise_refused(self):
    assert evaluate(req(60 * MPH), 100.1, **{**BASE, "own_set_speed": False})[1] == "not_openpilot_long"

  def test_buttons_win(self):
    assert evaluate(req(60 * MPH), 100.1, **{**BASE, "buttons_active": True})[1] == "driver_buttons"

  def test_step_limit(self):
    assert evaluate(req(75 * MPH), 100.1, **BASE)[0] is not None          # exactly +20 allowed
    assert evaluate(req(76 * MPH), 100.1, **BASE)[1] == "step_too_big"

  def test_abs_max(self):
    assert evaluate(req(ABS_MAX_KPH + 1), 100.1, **{**BASE, "v_cruise_kph": ABS_MAX_KPH})[1] == "out_of_range"

  def test_below_min(self):
    assert evaluate(req(5), 100.1, **BASE)[1] == "out_of_range"

  def test_garbage(self):
    assert evaluate({"id": "x"}, 100.1, **BASE)[1] == "bad_request"

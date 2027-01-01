""""You drive": the speed follows the signs the car reads, through the same rules as a spoken speed."""
import threading
import time
import types

import pytest

from openpilot.sunnypilot.kestrel.tests.test_kestrel_safety import MPH, Car, make_driving, quick, wav  # noqa: F401
from openpilot.common.constants import CV
from openpilot.sunnypilot.kestrel import kestreld as kd, phrases, speech, you_drive
from openpilot.sunnypilot.kestrel.you_drive import SCHOOL, YOURS, YouDrive

NO_NUMBER = "Okay, I've got the speed. I'll change it at the next sign."


# --- what he says ------------------------------------------------------------------
@pytest.mark.parametrize("text,want", [
  ("You drive.", "on"), ("Hey K, you drive", "on"), ("Kestrel, you drive for a while", "on"), ("okay you can drive now", "on"),
  ("you take the speed", "on"), ("Follow the speed limit signs.", "on"), ("follow the speed limit", "on"),
  ("I'll drive", "off"), ("Let me drive now", "off"), ("I've got it", "off"), ("stop driving", "off"), ("I'll take the speed", "off"),
  ("I'm driving", "off"), ("are you driving?", "ask"), ("who's driving", "ask"),
])
def test_parse_drive(text, want):
  assert speech.parse_drive(text) == want
  assert speech.parse_speed(text) is None and speech.parse_personality(text) is None


@pytest.mark.parametrize("text", [
  "", "you drive me crazy", "how do you drive", "how long is the drive", "drive me home", "navigate to Dan", "set speed to 55",
  "what's the speed limit", "follow closer", "back off", "don't drive", "do you drive", "who drove the car", "I've got it on the list",
])
def test_not_drive(text):
  assert speech.parse_drive(text) is None


@pytest.mark.parametrize("text,want", [
  ("", speech.FINE), ("okay thanks", speech.FINE), ("yes", speech.FINE), ("no", speech.NO), ("I'll drive", speech.NO),
  ("stop", speech.NO), ("the cat is on the roof", speech.UNCLEAR),
])
def test_parse_drive_objection(text, want):
  assert speech.parse_drive_objection(text) == want


# --- when she acts -----------------------------------------------------------------
def on(limit=0):
  d = YouDrive()
  d.start(limit)
  return d


def step(d, t, limit=0, set_speed=45, source=None, engaged=True, free=True, alarm=False):
  d.update(t, engaged, source or ("sign" if limit else "none"))
  return d.next(t, free, alarm, limit, set_speed)


def test_off_until_asked():
  assert step(YouDrive(), 0, 55) is None


def test_each_sign_once_and_his_own_speed_stands():
  d = on()
  assert step(d, 0) is None
  assert step(d, 1, 55).limit == 55
  assert step(d, 2, 55, set_speed=60) is None          # he raised it himself
  assert step(d, 3, 0, source="map") is None           # only the map changed: hold
  assert step(d, 4, 55, set_speed=60) is None          # the same sign again changes nothing
  assert step(d, 5, 45, set_speed=60).limit == 45      # a different one does


@pytest.mark.parametrize("limit", [5, 10, 15, 90])
def test_parking_lot_and_odd_signs_are_ignored(limit):
  d = on()
  assert step(d, 0, limit) is None and d.last is None


def test_same_as_set_speed_is_quiet_but_passing_it_is_not():
  assert step(on(), 0, 45) is None
  d = on(65)
  assert step(d, 0, 55, set_speed=55).limit == 55      # on the way to 65 she is at 55 for a second


def test_waits_while_busy_or_an_alarm_sounds():
  d = on()
  assert step(d, 0, 55, free=False) is None and step(d, 1, 55, alarm=True) is None
  assert step(d, 2, 55).limit == 55


def test_school_zone_is_only_spoken():
  d = on(45)
  m = step(d, 0, 0, source="school")
  assert (m.line, m.limit) == (SCHOOL, None)
  assert step(d, 1, 0, source="school") is None
  assert step(d, 2, 0, source="unclear") is None and step(d, 3, 0, source="school") is None   # flicker: one sign
  assert step(d, 30, 45, set_speed=25).limit == 45     # after it the old number counts again
  assert step(d, 200, 0, source="school").line == SCHOOL


def test_school_zone_waits_for_her_but_not_past_it():
  d = on(45)
  assert step(d, 0, source="school", free=False) is None
  assert step(d, 9, source="school").line == SCHOOL
  d = on(45)
  assert step(d, 0, source="school", free=False) is None
  assert step(d, 9, source="sign") is None


def test_brake_ends_it_for_good_and_she_says_so():
  d = on(45)
  assert step(d, 0, 45, engaged=False, free=False) is None and not d.on
  assert step(d, 5, 45, engaged=False).line == YOURS
  assert step(d, 6, 55, engaged=True) is None
  d = on(45)
  step(d, 0, 45, engaged=False, free=False)
  assert step(d, 60, 45, engaged=False) is None        # too late to be news


def test_every_line_is_kept_on_the_comma():
  for n in range(20, 86, 5):
    assert phrases.LINES[you_drive.limit_line(n)] == f"Speed limit {n}."
  assert {YOURS, SCHOOL} <= set(phrases.LINES)


# --- with the real car side ----------------------------------------------------------
def sign(k, mph, source=None):
  k.sign_limit = mph * CV.MPH_TO_MS
  k.limit_source = source or ("sign" if mph else "none")


def driving(monkeypatch, answers=("",), mph=45, limit=0):
  monkeypatch.setattr(phrases, "load", lambda name: None)   # so k.spoken has every line
  k = make_driving(answers)
  sign(k, limit)
  return k, Car(k, mph)


def run_moves(k, seconds=0.6):
  """The main loop's part: act on a move, then look again."""
  end = time.monotonic() + seconds
  while time.monotonic() < end:
    m = k.drive_step(time.monotonic(), True)
    if m is not None:
      k.drive_move(m)
    time.sleep(0.005)


def test_on_with_a_sign_in_force(quick, monkeypatch):   # noqa: F811
  k, car = driving(monkeypatch, limit=55)
  k.drive_turn("on")
  assert car.done(0.3) == [50, 55]
  assert k.spoken == ["Okay, I've got the speed. The sign says 55."] and k.you_drive.on


def test_on_without_a_sign_then_signs(quick, monkeypatch):   # noqa: F811
  k, car = driving(monkeypatch)
  k.drive_turn("on")
  sign(k, 0, "map")
  run_moves(k, 0.1)
  assert car.steps == []
  sign(k, 55)
  run_moves(k)
  sign(k, 0, "map")
  run_moves(k, 0.1)
  sign(k, 35)
  run_moves(k)
  assert car.done() == [50, 55, 50, 45, 40, 35]
  assert k.spoken == [NO_NUMBER, "Speed limit 55.", "Speed limit 35."]


def test_new_sign_stops_a_climb(monkeypatch):
  k, car = driving(monkeypatch, limit=70)
  from openpilot.sunnypilot.kestrel import voice_speed as vs
  monkeypatch.setattr(vs, "RAMP_EVERY_S", 0.3)
  k.drive_turn("on")
  sign(k, 50)                                           # she is at 50 now, climbing to 70
  run_moves(k, 1.0)
  assert car.done() == [50, 50] and k.spoken[-1] == "Speed limit 50."


def test_school_zone_stops_a_climb_and_never_slows(monkeypatch):
  k, car = driving(monkeypatch, limit=70)
  from openpilot.sunnypilot.kestrel import voice_speed as vs
  monkeypatch.setattr(vs, "RAMP_EVERY_S", 0.3)
  k.drive_turn("on")
  sign(k, 0, "school")
  run_moves(k, 1.0)
  assert car.done() == [50] and k.spoken[-1] == you_drive.LINES[SCHOOL] and k.you_drive.on


@pytest.mark.parametrize("answer,said", [("no", "Okay, it's yours. Back to 45."), ("the cat is on the roof", "I heard something, so it's yours. Back to 45.")])
def test_no_puts_it_back(quick, monkeypatch, answer, said):   # noqa: F811
  k, car = driving(monkeypatch, [answer], limit=55)
  k.drive_turn("on")
  assert car.done(0.2)[-1] == 45 and k.spoken[-1] == said and not k.you_drive.on


def test_cant_hear_a_no_means_she_stops(quick, monkeypatch):   # noqa: F811
  k, car = driving(monkeypatch, limit=70)
  def deaf(*a, **kw):
    raise OSError("no network")
  k.listen = deaf
  with pytest.raises(OSError):
    k.drive_turn("on")
  car.done()
  assert not k.you_drive.on


@pytest.mark.parametrize("change,said", [
  (lambda k: setattr(k, "engaged", False), "Cruise isn't engaged, so I can't take the speed."),
  (lambda k: setattr(k, "onroad", False), "The car's off, so I won't touch it. That would have worked on the road."),
  (lambda k: setattr(k, "op_long", lambda: False), "I can only do that when openpilot is driving the speed."),
  (lambda k: setattr(k, "limit_source", "unknown"), "I can't see the speed limit signs right now."),
  (lambda k: k.you_drive.start(), "I already have the speed."),
])
def test_refusals(monkeypatch, change, said):
  k, car = driving(monkeypatch, limit=55)
  change(k)
  k.drive_turn("on")
  assert car.done(0.05) == [] and k.spoken == [said]


def test_off_and_ask(monkeypatch):
  k, car = driving(monkeypatch)
  k.drive_turn("ask")
  k.you_drive.start()
  k.drive_turn("ask")
  k.drive_turn("off")
  sign(k, 55)
  run_moves(k, 0.1)
  assert car.done() == [] and not k.you_drive.on
  assert k.spoken == ["No, the speed is yours.", "Yes, I'm setting the speed from the signs.", "Okay, it's yours. The speed stays at 45."]


def during(k, what):
  """Something happens while she is saying the number."""
  play = k.play
  def p(clip):
    play(clip)
    what()
  k.play = p


@pytest.mark.parametrize("what", ["brake", "button", "sign gone", "alarm"])
def test_things_that_change_while_she_speaks(monkeypatch, what):
  k, car = driving(monkeypatch)
  k.you_drive.start()
  sign(k, 55)
  def button():
    car.kph = k.v_cruise_kph = 47 * MPH
  during(k, {"brake": lambda: setattr(k, "engaged", False), "button": button, "sign gone": lambda: sign(k, 0, "map"),
             "alarm": lambda: k.callouts.alert(time.monotonic(), "steerSaturated", True)}[what])
  k.drive_move(k.drive_step(time.monotonic(), True))
  assert car.done(0.05) == [] and k.spoken == ["Speed limit 55."]


def test_alarm_first_then_the_sign(quick, monkeypatch):   # noqa: F811
  k, car = driving(monkeypatch)
  k.you_drive.start()
  sign(k, 55)
  speak = k.ha.speak_wav
  def alarm_starts(text):
    k.callouts.alert(time.monotonic(), "steerSaturated", True)
    return wav(0.5)
  k.ha.speak_wav = alarm_starts
  k.drive_move(k.drive_step(time.monotonic(), True))
  assert car.steps == []
  k.ha.speak_wav = speak
  k.callouts.alert(time.monotonic(), "", False)
  run_moves(k)
  assert car.done() == [50, 55]


def test_no_voice_no_change(monkeypatch):
  k, car = driving(monkeypatch)
  k.you_drive.start()
  sign(k, 55)
  def down(text):
    raise OSError("tts down")
  k.ha.speak_wav = down
  run_moves(k, 0.2)
  assert car.done() == [] and k.tones == [kd.EARCON_OFFLINE]


def test_pressing_a_button_as_she_sets_it_wins(monkeypatch):
  k, car = driving(monkeypatch)
  k.you_drive.start()
  sign(k, 55)
  car.buttons = True
  run_moves(k, 0.2)
  assert car.done() == [] and k.spoken == ["Speed limit 55."]


# --- through her turn, the feed and the real main loop ----------------------------------
def test_turn_needs_speaker_gate_and_the_speed_setting(monkeypatch):
  from openpilot.sunnypilot.kestrel.tests.test_kestrel_drive import make_kestrel
  for gate, speed, want in ((True, True, ["on"]), (False, True, []), (True, False, [])):
    k, _ = make_kestrel(["hey k, you drive"])
    k.gate = types.SimpleNamespace(enabled=gate, check=k.gate.check)
    k.speed_enabled, got = speed, []
    k.drive_turn = got.append
    k.turn()
    assert got == want and bool(k.ha.conversed) == (not want)


def test_feed_reads_the_sign():
  from openpilot.sunnypilot.kestrel.tests.test_kestrel_drive import make_kestrel
  k, _ = make_kestrel([])
  class SM(dict):
    updated = {n: n == "carStateSP" for n in ("carState", "carStateSP", "carControl", "selfdriveState", "gpsLocation", "gpsLocationExternal")}
  k.feed(SM(carStateSP=types.SimpleNamespace(signLimit=45 * CV.MPH_TO_MS, limitSource="sign")), [], 1.0)
  assert k.signed_limit() == 45 and k.limit_source == "sign"


def test_main_loop_sets_it(monkeypatch):
  from openpilot.sunnypilot.kestrel import wakeword
  k, car = driving(monkeypatch)
  k.you_drive.start()
  loops = [0]
  def drain(sock, wait_for_one=False):
    loops[0] += 1
    time.sleep(0.002)
    if loops[0] == 20:
      sign(k, 50)
    if loops[0] > 250:
      raise KeyboardInterrupt
    return []
  monkeypatch.setattr(wakeword, "WakeWord", lambda: types.SimpleNamespace(name="t", reset=lambda: None))
  monkeypatch.setattr(kd, "messaging", types.SimpleNamespace(
    drain_sock=drain, sub_sock=lambda *a, **kw: None, SubMaster=lambda s: types.SimpleNamespace(update=lambda t: None)))
  k.set_state = lambda s: setattr(k, "state", s)
  k.state, k.audio_q, k.callouts_enabled, k.need_wake_reset = "idle", None, False, False
  k.fetch_phrases, k.homecoming_enabled, k.feed = lambda: None, False, lambda *a: None
  with pytest.raises(KeyboardInterrupt):
    k.run()
  for t in threading.enumerate():
    if getattr(t, "_target", None) == k.drive_move:
      t.join(1)
  assert car.done() == [50] and k.spoken == ["Speed limit 50."]

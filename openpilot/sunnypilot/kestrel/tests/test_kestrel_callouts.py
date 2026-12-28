"""What Kestrel says on her own while driving, the trip answer, and ducking under alerts."""
import ast
import types
from pathlib import Path

import pytest

from openpilot.sunnypilot.kestrel.tests.test_kestrel_drive import make_kestrel
from openpilot.sunnypilot.kestrel import callouts, phrases
from openpilot.sunnypilot.kestrel.callouts import Callouts, Trip
from openpilot.sunnypilot.kestrel.speech import (parse_audio, parse_explain, parse_mark, parse_personality, parse_speed,
                                                 parse_speed_question, parse_trip)


def play(c, steps, free=True, t=100.0, dt=0.05):
  """steps: (seconds, feed function). Returns what she said, with the time of each line."""
  said = []
  for seconds, feed in steps:
    for _ in range(round(seconds / dt)):
      feed(c, t)
      out = c.next(t, free)
      if out:
        said.append((out.text, round(t - 100.0, 2)))
      t += dt
  return said


def quiet(c, t):
  c.alert(t, "", False)
def saturated(c, t):
  c.alert(t, "steerSaturated", True)
def blocked(c, t):
  c.alert(t, "laneChangeBlocked", False)


# --- moments ---------------------------------------------------------------------------------
@pytest.mark.parametrize("line", ["green_light", "lead_moving"])
def test_one_frame_moment_is_said_after_the_chime(line):
  c = Callouts()
  c.moment(100.0, line, True)
  c.moment(100.05, line, False)
  said = play(c, [(3, quiet)])
  assert len(said) == 1 and said[0][0] == callouts.LINES[line] and callouts.CHIME_S <= said[0][1] < 1.0


def test_blind_spot_said_once_while_it_lasts():
  assert [s for s, _ in play(Callouts(), [(15, blocked)])] == ["Car in your blind spot."]


def test_flicker_does_not_repeat():
  assert len(play(Callouts(), [(1, blocked), (0.1, quiet)] * 8)) == 1


def test_busy_drops_it_instead_of_queueing():
  c = Callouts()
  c.moment(100.0, "green_light", True)
  assert play(c, [(3, quiet)], free=False) == []
  assert play(c, [(3, quiet)], t=103.0) == []


# --- alarms ----------------------------------------------------------------------------------
def test_never_speaks_during_an_alarm():
  c = Callouts()
  c.moment(100.0, "lead_moving", True)
  assert play(c, [(20, saturated)]) == []


def test_reason_after_the_alarm_stops():
  said = play(Callouts(), [(2, quiet), (4, saturated), (5, quiet)])
  assert [s for s, _ in said] == ["The turn needed more steering than the car lets it use."]
  assert said[0][1] >= 6 + callouts.ALARM_QUIET_S - 0.1


def test_same_reason_not_repeated_within_five_minutes_but_counted():
  c = Callouts()
  assert len(play(c, [(3, saturated), (5, quiet), (3, saturated), (5, quiet)])) == 1
  assert c.alarms == 2


@pytest.mark.parametrize("name", ["driverDistracted2", "fcw", "somethingNew"])
def test_no_reason_for_these(name):
  assert play(Callouts(), [(3, lambda c, t: c.alert(t, name, True)), (5, quiet)]) == []


def test_every_line_is_kept_on_the_comma():
  assert all(phrases.LINES[k] == v for k, v in callouts.LINES.items())


def test_kept_line_never_uses_the_network(monkeypatch):
  k, kd = make_kestrel([])
  monkeypatch.setattr(kd.phrases, "load", lambda name: None)   # not saved yet
  k.call_out(callouts.Callout("Light's green.", "green_light"))
  assert k.played == [] and k.need_wake_reset   # FakeHA has no speak_wav: silence, no error tone


# --- trip --------------------------------------------------------------------------------------
@pytest.mark.parametrize("text", ["How's the drive going?", "how is the trip going so far", "how far have we gone",
                                  "Kestrel, how far have I driven?", "how long have we been driving", "trip report",
                                  "give me a trip summary", "how was the drive"])
def test_parse_trip(text):
  assert parse_trip(text)
  assert not any((parse_speed(text), parse_personality(text), parse_mark(text), parse_explain(text),
                  parse_audio(text), parse_speed_question(text)))


@pytest.mark.parametrize("text", ["how far is the airport", "how long will the drive take", "how far have the Bills gone",
                                  "how's traffic", "how far is it to work", "plan a trip"])
def test_other_questions_go_home(text):
  assert not parse_trip(text)


def drive(seconds, v, steering_share):
  t = Trip()
  for i in range(int(seconds) + 1):
    t.update(1000.0 + i, v, i < seconds * steering_share)
  return t


def test_trip_summary():
  t = drive(1920, 11.735, 0.8)   # 32 minutes at 26.25 mph
  assert t.summary(2920.0, False, 1) == "14 miles in 32 minutes. Openpilot steered 80 percent of it. 1 take-over alarm."
  assert drive(3660, 26.8224, 0).summary(4660.0, False, 0) == "61 miles in 1 hour and 1 minute. You've done all the steering."
  assert drive(20, 0.0, 0).summary(1020.0, False, 0) == "We've barely moved yet."


def test_trip_ignores_gaps_and_standstill():
  t = Trip()
  t.update(0.0, 20.0, True)
  t.update(500.0, 20.0, True)   # messages stopped: at most one second is counted
  assert t.meters == 20.0
  t.update(501.0, 0.0, True)
  assert t.meters == 20.0 and t.moving_s == 1.0


def test_turn_trip():
  k, _ = make_kestrel(["how's the drive going"])
  k.turn()
  assert k.said == ["We've barely moved yet."] and k.ha.conversed == []
  k, _ = make_kestrel(["how's the drive going"], onroad=False)
  k.turn()
  assert k.ha.conversed == ["[from the car] how's the drive going"]


# --- soundd: when she is turned down ------------------------------------------------------------
def test_ducked_while_an_alert_makes_sound():
  src = (Path(__file__).parents[3] / "selfdrive/ui/soundd.py").read_text(encoding="utf-8")
  fn = next(n for n in ast.walk(ast.parse(src)) if isinstance(n, ast.FunctionDef) and n.name == "alert_sounding")
  ns = {"AudibleAlert": types.SimpleNamespace(none=0), "sound_list": {6: ("chime", 1, 1.0), 4: ("alarm", None, 1.0)}}
  exec(compile(ast.Module([fn], []), "soundd", "exec"), ns)

  def sounding(alert, frame):
    return ns["alert_sounding"](types.SimpleNamespace(current_alert=alert, current_sound_frame=frame, loaded_sounds={6: [0] * 100, 4: [0] * 100}))
  assert not sounding(0, 0)
  assert sounding(6, 0) and sounding(6, 99) and not sounding(6, 100)   # chime over: her full voice
  assert sounding(4, 0) and sounding(4, 5000)                           # an alarm keeps her down until it stops


# --- the real main loop --------------------------------------------------------------------------
@pytest.mark.parametrize("enabled,onroad,said", [(True, True, ["green_light"]), (False, True, []), (True, False, [])])
def test_main_loop_calls_out(monkeypatch, enabled, onroad, said):
  from openpilot.sunnypilot.kestrel import kestreld as kd, wakeword
  k, _ = make_kestrel([])
  clock, loops, loaded = [100.0], [0], []

  def drain(sock, wait_for_one=False):
    loops[0] += 1
    clock[0] += 0.05
    kd.time.sleep(0.001)   # let the worker thread run
    if loops[0] > 60:
      raise KeyboardInterrupt
    return []
  monkeypatch.setattr(wakeword, "WakeWord", lambda: types.SimpleNamespace(name="t", reset=lambda: None))
  monkeypatch.setattr(kd, "messaging", types.SimpleNamespace(
    drain_sock=drain, sub_sock=lambda *a, **kw: None, SubMaster=lambda s: types.SimpleNamespace(update=lambda t: None)))
  monkeypatch.setattr(kd.time, "monotonic", lambda: clock[0])
  monkeypatch.setattr(kd.phrases, "load", lambda name: loaded.append(name) or b"wav")
  monkeypatch.setattr(kd, "wav_seconds", lambda w: 1.0)
  k.set_state = lambda s: setattr(k, "state", s)
  k.state, k.audio_q, k.callouts_enabled = "idle", None, enabled
  k.params = types.SimpleNamespace(get_bool=lambda key: key == "IsOffroad" and not onroad)
  k.fetch_phrases, k.homecoming_enabled = lambda: None, False
  k.feed = lambda *a: k.callouts.moment(clock[0], "green_light", loops[0] == 5)
  with pytest.raises(KeyboardInterrupt):
    k.run()
  assert loaded == said and k.played == [b"wav"] * len(said) and k.state == "idle"

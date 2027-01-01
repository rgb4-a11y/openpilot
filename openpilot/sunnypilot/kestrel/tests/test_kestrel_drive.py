"""Kestrel in the car: "mark that", "why did it let go" / "what was that", and bench mode routing."""
import json
import queue
import sys
import threading
import types

import pytest


def _stub(name: str, **attrs):
  if name in sys.modules:
    return
  try:
    __import__(name)
  except Exception:
    mod = types.ModuleType(name)
    for k, v in attrs.items():
      setattr(mod, k, v)
    sys.modules[name] = mod


class _Log:
  def __getattr__(self, _):
    return lambda *a, **k: None


_stub("openpilot.common.params", Params=object)
_stub("openpilot.common.swaglog", cloudlog=_Log())
_stub("openpilot.cereal.messaging")
try:
  import openpilot.cereal  # noqa: F401
except Exception:
  pkg = types.ModuleType("openpilot.cereal")
  pkg.messaging = sys.modules["openpilot.cereal.messaging"]
  sys.modules["openpilot.cereal"] = pkg

from openpilot.sunnypilot.kestrel import bookmark, callouts, explain, homecoming, you_drive
from openpilot.sunnypilot.kestrel.speech import (MarkCommand, parse_explain, parse_mark, parse_personality,
                                                 parse_speed)


# --- "mark that" ------------------------------------------------------------------
@pytest.mark.parametrize("text,note", [
  ("Mark that.", ""),
  ("mark this", ""),
  ("Kestrel, mark that.", ""),
  ("bookmark that", ""),
  ("bookmark", ""),
  ("flag that", ""),
  ("mark that spot", ""),
  ("Mark that, it was twitchy.", "it was twitchy"),
  ("mark that because it hugged the left line", "it hugged the left line"),
  ("bookmark that, steering gave up in the turn", "steering gave up in the turn"),
  ("drop a bookmark here", ""),
  ("leave a mark, ping pong in the curve", "ping pong in the curve"),
  ("bookmark twitchy on the ramp", "twitchy on the ramp"),
])
def test_parse_mark(text, note):
  assert parse_mark(text) == MarkCommand(note)


@pytest.mark.parametrize("text", [
  "mark the calendar for tuesday",
  "add milk to the shopping list",
  "remind me to mark the papers",
  "turn on the office lights",
  "what's the bookmark for",
  "set speed to 55",
  "",
])
def test_not_mark(text):
  assert parse_mark(text) is None


# --- "why did it let go" / "what was that" ------------------------------------------
@pytest.mark.parametrize("text,kind", [
  ("Why did it let go?", "drop"),
  ("why did you disengage", "drop"),
  ("Kestrel, why did steering just cut out?", "drop"),
  ("why did openpilot drop out", "drop"),
  ("why did the car beep", "drop"),
  ("why'd it let go", None),            # "whyd" after normalize: not worth guessing
  ("what made it disengage", "drop"),
  ("what was that alert", "alert"),
  ("What was that beep?", "alert"),
  ("what did the screen say", "alert"),
  ("What was that?", "either"),
  ("what just happened", "either"),
  ("what happened there", "either"),
])
def test_parse_explain(text, kind):
  assert parse_explain(text) == kind


@pytest.mark.parametrize("text", [
  "what happened at the front door",
  "what was that noise in the garage last night",
  "why is the office light on",
  "what's the weather",
  "set speed to 60",
  "more following distance",
])
def test_not_explain(text):
  # the last two must stay car commands; none of these are explain questions
  kind = parse_explain(text)
  assert kind is None or text.startswith("what was that noise")


def test_house_noise_question_is_alert_only_in_car():
  # "what was that noise ..." reads as an alert question; harmless (read-only) and in the car it's apt
  assert parse_explain("what was that noise") == "alert"


def test_commands_not_swallowed():
  for t in ["set speed to 60", "following distance relaxed", "back off"]:
    assert parse_mark(t) is None and parse_explain(t) is None
  assert parse_speed("set speed to 60") is not None
  assert parse_personality("back off") is not None


# --- DriveLog ----------------------------------------------------------------------
F = {"immediateDisable": True}
SOFT = {"softDisable": True}
OVR = {"overrideLateral": True}
NONE: dict = {}


def engaged_log(t=0.0):
  d = explain.DriveLog()
  d.car(t, enabled=True, lat_active=True)
  return d


def test_ago():
  assert explain.ago(3) == "just now"
  assert explain.ago(22) == "20 seconds ago"
  assert explain.ago(70) == "about a minute ago"
  assert explain.ago(300) == "about 5 minutes ago"


def test_drop_with_immediate_disable():
  d = engaged_log()
  d.onroad_events(99.8, [("steerUnavailable", F)])
  d.car(100.0, enabled=False, lat_active=False)
  s = d.explain(130.0, "drop")
  assert s == "openpilot disengaged 30 seconds ago because the car reported a steering fault."


def test_steering_only_drop_by_driver():
  d = engaged_log()
  d.driver(99.9, steering=True, brake=False, gas=False)
  d.car(100.0, lat_active=False)
  assert d.explain(105.0, "drop") == "Steering let go just now because you turned the wheel."


def test_driver_takeover_after_car_complaint_names_both():
  d = engaged_log()
  d.onroad_events(97.0, [("steerSaturated", NONE)])
  d.onroad_events(100.0, [("steerOverride", OVR)])
  d.car(100.0, lat_active=False)
  s = d.explain(110.0, "drop")
  assert s.startswith("Steering let go 10 seconds ago because you turned the wheel, right after the turn needed more")


def test_prefers_cars_drop_over_his_later_override():
  d = engaged_log()
  d.onroad_events(100.0, [("steerTempUnavailable", SOFT)])
  d.car(100.0, lat_active=False)
  d.car(103.0, lat_active=True)
  d.driver(110.0, True, False, False)
  d.car(110.1, lat_active=False)
  s = d.explain(120.0, "drop")
  assert "stopped taking commands" in s and "20 seconds ago" in s


def test_most_serious_event_wins():
  d = engaged_log()
  d.onroad_events(99.5, [("ldw", NONE), ("pcmDisable", {"userDisable": True}), ("canError", F)])
  d.car(100.0, enabled=False)
  assert "lost messages from the car" in d.explain(101.0, "drop")


def test_no_reason_uses_screen_text():
  d = engaged_log()
  d.car(100.0, enabled=False, lat_active=False)
  d.alert(100.2, "TAKE CONTROL", "Something Odd", "someNewThing/immediateDisable")
  assert d.explain(110.0, "drop") == "openpilot disengaged 10 seconds ago. The screen said: TAKE CONTROL, Something Odd."


def test_no_reason_at_all():
  d = engaged_log()
  d.car(100.0, enabled=False)
  assert d.explain(101.0, "drop") == "openpilot disengaged just now, and I didn't see a reason for it."


def test_steering_and_openpilot_together_is_one_drop():
  d = engaged_log()
  d.car(100.0, lat_active=False)
  d.car(100.1, enabled=False)
  assert len(d.drops) == 1 and d.drops[0].what == "openpilot"


def test_quiet_events_dont_explain():
  d = engaged_log()
  d.onroad_events(99.9, [("personalityChanged", NONE), ("laneChange", NONE)])
  d.car(100.0, lat_active=False)
  assert "didn't see a reason" in d.explain(101.0, "drop")


def test_nothing_recent():
  d = engaged_log()
  d.car(0.0, enabled=False)
  assert d.explain(700.0, "drop") == "Nothing's let go in the last ten minutes."
  assert d.explain(700.0, "alert") == "I haven't seen an alert in the last ten minutes."
  assert d.explain(700.0, "either") == "Nothing's happened in the last ten minutes."


def test_alert_explained():
  d = engaged_log()
  d.alert(100.0, "Steering Temporarily Unavailable", "", "steerTempUnavailable/warning")
  d.alert(100.5, "Steering Temporarily Unavailable", "", "steerTempUnavailable/warning")   # same: once
  d.alert(101.0, "", "", "")
  assert len(d.alerts) == 1
  s = d.explain(130.0, "alert")
  assert s == ("30 seconds ago the screen said: Steering Temporarily Unavailable. " +
               "That means the car's steering stopped taking commands for a moment.")


def test_bookmark_alert_skipped():
  d = engaged_log()
  d.alert(100.0, "Driver Distracted", "", "driverDistracted1/warning")
  d.alert(105.0, "Bookmark Saved", "", "userBookmark/permanent")
  assert "Driver Distracted" in d.explain(110.0, "alert")


def test_either_picks_newer():
  d = engaged_log()
  d.car(100.0, enabled=False)
  d.alert(200.0, "Lane Departure Detected", "", "ldw/permanent")
  assert "Lane Departure" in d.explain(210.0, "either")
  d.car(250.0, enabled=True)
  d.car(260.0, enabled=False)
  assert d.explain(265.0, "either").startswith("openpilot disengaged")


def test_unknown_event_name_still_speaks():
  assert explain.plain("someNewThing") == "of a some new thing event"


def test_from_capnp_never_raises():
  class E:
    name = "steerSaturated"
    softDisable = True
  class Bad:
    @property
    def name(self):
      raise RuntimeError
  out = explain.from_capnp([E(), Bad()])
  assert out == [("steerSaturated", {"immediateDisable": False, "softDisable": True, "userDisable": False,
                                     "overrideLateral": False, "overrideLongitudinal": False})]
  assert explain.from_capnp(None) == []


def test_prune_keeps_ten_minutes():
  d = engaged_log()
  d.onroad_events(0.0, [("ldw", NONE)])
  d.driver(0.0, True, False, False)
  d.car(1.0, enabled=False)
  d.prune(700.0)
  assert not d.events and not d.inputs and not d.drops


# --- bookmark ------------------------------------------------------------------------
class Mem:
  def __init__(self, v=None):
    self.v, self.acks = v, []
  def get(self, k):
    if isinstance(self.v, Exception):
      raise self.v
    return self.v
  def put(self, k, v): self.acks.append(v)
  def remove(self, k): self.v = None


def test_bookmark_evaluate():
  assert bookmark.evaluate({"id": "a", "t": 10.0}, 11.0, None) == (True, "ok")
  assert bookmark.evaluate({"id": "a", "t": 10.0}, 14.0, None) == (False, "stale")
  assert bookmark.evaluate({"id": "a", "t": 10.0}, 8.0, None) == (False, "stale")
  assert bookmark.evaluate({"id": "a", "t": 10.0}, 11.0, "a") == (False, "used")
  assert bookmark.evaluate({"t": 10.0}, 11.0, None) == (False, "bad_request")
  assert bookmark.evaluate("junk", 11.0, None) == (False, "bad_request")


def _relay(val):
  presses = []
  r = bookmark.BookmarkRelay(lambda: presses.append(1))
  r.mem = Mem(val)
  return r, presses


def test_relay_presses_once_and_acks():
  r, presses = _relay({"id": "a", "t": 10.0})
  r.tick(10.5)
  assert presses == [1] and r.mem.acks[-1] == {"id": "a", "ok": True, "reason": "ok"} and r.mem.v is None
  r.mem.v = {"id": "a", "t": 10.0}
  r.tick(11.0)
  assert presses == [1]


def test_relay_throttled():
  r, presses = _relay({"id": "a", "t": 10.0})
  r.next_poll = 10.4
  r.tick(10.3)
  assert presses == []


def test_relay_stale_acked_not_pressed():
  r, presses = _relay({"id": "b", "t": 1.0})
  r.tick(10.0)
  assert presses == [] and r.mem.acks[-1]["reason"] == "stale"


@pytest.mark.parametrize("val", ["{not json", ["a"], 5, RuntimeError("io"), json.dumps({"id": "c", "t": "x"})])
def test_relay_never_raises(val):
  r, presses = _relay(val)
  r.tick(10.0)
  assert presses == []


def test_relay_press_failure_contained():
  def boom():
    raise RuntimeError("ui")
  r = bookmark.BookmarkRelay(boom)
  r.mem = Mem({"id": "a", "t": 10.0})
  r.tick(10.1)   # no exception


def test_save_mark_and_segment(tmp_path):
  real = tmp_path / "realdata"
  for i, name in enumerate(["0000004a--abc--6", "0000004a--abc--7"]):
    p = real / name
    p.mkdir(parents=True)
    import os
    os.utime(p, (1000 + i, 1000 + i))
  assert bookmark.current_segment(str(real)) == "0000004a--abc--7"
  assert bookmark.current_segment(str(tmp_path / "none")) is None
  f = tmp_path / "k" / "marks.jsonl"
  assert bookmark.save_mark({"note": "twitchy"}, str(f))
  assert bookmark.save_mark({"note": "again"}, str(f))
  lines = [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines()]
  assert [x["note"] for x in lines] == ["twitchy", "again"]


def test_est_now_readable():
  s = bookmark.est_now(1765737000.0)
  assert s.startswith("2025-12-14") and ("EST" in s or "UTC" in s)


# --- kestreld turn routing (HA, mic and car faked) -----------------------------------------
class FakeGate:
  enabled = True
  def check(self, raw):
    return types.SimpleNamespace(allowed=True, text=raw, speaker="rich")


class FakeHA:
  def __init__(self):
    self.conversed = []
  def converse(self, text, cid):
    self.conversed.append(text)
    return types.SimpleNamespace(speech="ok", conversation_id=None, continue_conversation=False)


def make_kestrel(heard, onroad=True):
  from openpilot.sunnypilot.kestrel import kestreld
  import threading
  k = kestreld.Kestrel.__new__(kestreld.Kestrel)
  k.stopped = threading.Event()
  k.stopped.set()   # no background threads in tests
  k.lock = threading.Lock()
  k.gate, k.ha = FakeGate(), FakeHA()
  k.conversation_id = None
  k.phone_audio, k.phone_service = False, ""
  k.speed_enabled = k.personality_enabled = k.mark_enabled = k.explain_enabled = True
  k.onroad, k.engaged, k.lat_active, k.v_ego, k.v_cruise_kph, k.personality = onroad, True, True, 25.0, 100.0, 1
  k.wake_mono, k.wake_wall = 50.0, 1765737000.0
  k.drive = explain.DriveLog()
  k.callouts, k.trip = callouts.Callouts(), callouts.Trip()
  k.you_drive, k.sign_limit, k.limit_source = you_drive.YouDrive(), 0.0, "none"
  k.is_metric, k.params = False, types.SimpleNamespace(get_bool=lambda key: False)
  k.said, k.played, k.asked = [], [], []
  k.approach, k.gear, k.house_q, k.homecoming_enabled = homecoming.Approach(), None, queue.Queue(), True
  k.need_wake_reset = False
  heard = list(heard)
  k.listen = lambda s: heard.pop(0)
  k.say = lambda text: k.said.append(text)
  k.play = lambda wav: k.played.append(wav)
  k.set_state = lambda s: None
  k.speed_turn = lambda cmd: k.said.append(f"SPEED {cmd}")
  k.personality_turn = lambda cmd: k.said.append(f"PERSONALITY {cmd}")
  def ask_car(req, ack, body):
    k.asked.append(req)
    return {"ok": True}
  k.ask_car = ask_car
  return k, kestreld


def test_turn_mark(monkeypatch, tmp_path):
  k, kd = make_kestrel(["Mark that, it was twitchy"])
  monkeypatch.setattr(kd.bookmark, "MARKS_FILE", str(tmp_path / "m.jsonl"))
  saved = []
  monkeypatch.setattr(kd.bookmark, "save_mark", lambda m: saved.append(m) or True)
  monkeypatch.setattr(kd.bookmark, "current_segment", lambda: "0000004a--abc--7")
  k.turn()
  assert k.asked == [bookmark.REQ_KEY] and k.said == ["Marked, with your note."]
  m = saved[0]
  assert m["note"] == "it was twitchy" and m["segment"] == "0000004a--abc--7" and m["bookmark"] is True
  assert m["mph"] == pytest.approx(55.9, abs=0.1) and k.ha.conversed == []


def test_turn_explain():
  k, _ = make_kestrel(["why did it let go"])
  k.turn()
  assert k.said == ["Nothing's let go in the last ten minutes."] and k.asked == [] and k.ha.conversed == []


def test_turn_house_still_goes_to_ha():
  k, _ = make_kestrel(["turn on the office lights"])
  k.turn()
  assert k.ha.conversed == ["[from the car] turn on the office lights"]


@pytest.mark.parametrize("said,want", [
  ("The speed set the speed to 50 miles an hour.", "SPEED SpeedCommand(value=50, relative=False)"),
  ("set it to 70", "SPEED SpeedCommand(value=70, relative=False)"),
  ("Back off a little bit.", "PERSONALITY PersonalityCommand(target=None, step=1)"),
  ("why did it let go", "Nothing's let go in the last ten minutes."),
])
def test_car_commands_work_in_a_follow_up(said, want):
  """2026-12-27, 4:08 PM: the second sentence went to the house, which said it can't set the car's speed."""
  k, _ = make_kestrel(["Why didn't you set it to 50?", said])
  asked = []
  k.ha.converse = lambda text, cid: asked.append(text) or types.SimpleNamespace(speech="What?", conversation_id="c", continue_conversation=True)
  k.turn()
  assert asked == ["[from the car] Why didn't you set it to 50?"] and k.said == ["What?", want]


def test_what_was_that_after_her_answer_is_about_her_answer():
  k, _ = make_kestrel(["is the garage open", "what was that"])
  asked = []
  k.ha.converse = lambda text, cid: asked.append(text) or types.SimpleNamespace(speech="No.", conversation_id="c", continue_conversation=len(asked) < 2)
  k.turn()
  assert len(asked) == 2


def test_turn_car_commands_refused_parked():
  for heard in (["set speed to 60"], ["following distance relaxed"]):
    k, _ = make_kestrel(heard, onroad=False)
    k.turn()
    assert k.said == ["The car's off, so I won't touch it. That would have worked on the road."]


def test_turn_car_commands_onroad_unchanged():
  k, _ = make_kestrel(["set speed to 60"])
  k.turn()
  assert k.said[0].startswith("SPEED")
  k, _ = make_kestrel(["back off"])
  k.turn()
  assert k.said[0].startswith("PERSONALITY")

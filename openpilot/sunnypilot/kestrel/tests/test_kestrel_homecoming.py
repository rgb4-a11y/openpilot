"""Coming home: the drive report, and that nothing else leaves the comma."""
import json
import math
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

from openpilot.sunnypilot.kestrel import callouts, homecoming
from openpilot.sunnypilot.kestrel.ha_client import HAClient
from openpilot.sunnypilot.kestrel.homecoming import Approach

HOME = (10.0, 20.0)   # made up


def at(m: float) -> tuple[float, float]:
  return HOME[0] + m / 111195.0, HOME[1]


def drive(a: Approach, dists, t0=0.0, dt=1.0, acc=1.0):
  return [(t0 + i * dt, r) for i, d in enumerate(dists) if (r := a.update(t0 + i * dt, at(d), acc))]


def test_distance():
  assert homecoming.distance_m(HOME, at(1609)) == pytest.approx(1609, abs=2)


def test_arrival_is_once_at_the_house():
  a = Approach(HOME)
  said = drive(a, range(6000, 0, -20))
  assert [r for _, r in said] == ["arrived"]
  assert 6000 - 20 * said[0][0] == pytest.approx(140, abs=20)


def test_leaving_home_or_moving_the_car_says_nothing():
  a = Approach(HOME)
  assert drive(a, [*range(0, 1600, 20), *range(1600, 0, -20)]) == []
  assert drive(Approach(HOME), range(0, 9000, 20)) == []


def test_driving_away_from_inside_the_mile_never_counts():
  a = Approach(HOME)
  drive(a, [3000])
  assert drive(a, range(800, 2300, 20)) == []   # GPS only came back when already leaving


def test_driving_past_home_is_not_an_arrival():
  assert drive(Approach(HOME), [*range(3000, 900, -20), *range(900, 3000, 20)]) == []


def test_bad_fixes_and_no_home():
  assert drive(Approach(None), range(6000, 0, -20)) == []
  assert drive(Approach(HOME), range(6000, 0, -20), acc=200.0) == []
  assert drive(Approach(HOME), range(6000, 0, -20), acc=0.0) == []
  assert Approach(HOME).update(0.0, (math.nan, 1.0), 1.0) is None


class House:
  def __init__(self, answer=None, fail=0):
    self.answer, self.fail, self.calls = answer, fail, []

  def run_script(self, name, data=None):
    self.calls.append((name, data))
    if self.fail:
      self.fail -= 1
      raise OSError("no network")
    return {} if self.answer is None else self.answer


@pytest.fixture
def k(monkeypatch, tmp_path):
  from openpilot.sunnypilot.kestrel import kestreld
  monkeypatch.setattr(homecoming, "REPORT_FILE", str(tmp_path / "r.json"))
  monkeypatch.setattr(homecoming, "HOME_FILE", str(tmp_path / "h.json"))
  monkeypatch.setattr(kestreld.time, "sleep", lambda s: None)
  k = kestreld.Kestrel.__new__(kestreld.Kestrel)
  k.lock, k.house_q = threading.Lock(), queue.Queue()
  k.callouts, k.trip, k.approach, k.gear = callouts.Callouts(), callouts.Trip(), Approach(HOME), None
  k.is_metric, k.onroad, k.homecoming_enabled, k.lat_active = False, True, True, True
  k.drive = types.SimpleNamespace(driver=lambda *a: None)
  k.ha = House()
  return k


def go(k, miles=10.0):
  for i in range(int(miles * 1609.344 / 25) + 1):
    k.trip.update(float(i), 25.0, True)


def test_report_carries_numbers_only(k):
  go(k)
  k.report_drive()
  (name, data), = k.ha.calls
  assert name == "kestrel_drive_report"
  assert set(data) == {"summary", "miles", "minutes", "steered_percent", "alarms", "ended"}
  assert data["miles"] == pytest.approx(10, abs=0.1) and data["steered_percent"] == 100
  assert homecoming.load_report() is None


def test_report_survives_a_power_cut(k):
  go(k)
  k.ha = House(fail=99)
  k.report_drive()
  kept = homecoming.load_report()
  assert kept and len(k.ha.calls) == 3
  k.ha = House()
  k.send_report((0.0,))
  assert k.ha.calls == [("kestrel_drive_report", kept)] and homecoming.load_report() is None
  k.send_report((0.0,))
  assert len(k.ha.calls) == 1


def test_parking_shuffle_is_not_a_drive(k):
  go(k, 0.3)
  k.report_drive()
  assert k.ha.calls == [] and homecoming.load_report() is None


def test_clear_keeps_a_newer_report(k):
  homecoming.save_report({"a": 2})
  homecoming.clear_report({"a": 1})
  assert homecoming.load_report() == {"a": 2}


def test_home_file(k):
  assert homecoming.load_home() is None
  homecoming.save_home(HOME)
  assert homecoming.load_home() == HOME
  with open(homecoming.HOME_FILE, "w") as f:
    json.dump([1], f)
  assert homecoming.load_home() is None


class SM(dict):
  def __init__(self, **kw):
    super().__init__(kw)
    self.updated = {s: s in kw for s in ("carState", "carStateSP", "selfdriveState", "carControl", "gpsLocation", "gpsLocationExternal")}


def car(gear):
  return types.SimpleNamespace(vCruise=100.0, vEgo=1.0, vEgoCluster=1.0, steeringPressed=False, brakePressed=False,
                               gasPressed=False, gearShifter=gear)


def gps(m, fix=True):
  return types.SimpleNamespace(latitude=at(m)[0], longitude=at(m)[1], horizontalAccuracy=1.0, hasFix=fix)


def asked(k):
  out = []
  while not k.house_q.empty():
    out.append(k.house_q.get())
  return out


def test_feed_park_and_approach(k):
  k.feed(SM(carState=car("park")), [], 0.0)
  assert asked(k) == []                          # started in Park
  for i, g in enumerate(("drive", "park", "park", "reverse", "park")):
    k.feed(SM(carState=car(g)), [], 1.0 + i)
  assert asked(k) == ["report", "report"]
  for i, m in enumerate(range(3000, 100, -20)):
    k.feed(SM(gpsLocationExternal=gps(m)), [], 10.0 + i)
  assert asked(k) == ["report"]   # and nothing on the way in: Home Assistant has its own home zone


def test_feed_ignores_no_fix_and_off(k):
  for i, m in enumerate(range(3000, 100, -20)):
    k.feed(SM(gpsLocation=gps(m, fix=False)), [], 10.0 + i)
  assert asked(k) == []
  k.homecoming_enabled = False
  for i, m in enumerate(range(3000, 100, -20)):
    k.feed(SM(gpsLocation=gps(m)), [], 10.0 + i)
  assert asked(k) == []


def test_ha_calls(monkeypatch):
  from openpilot.sunnypilot.kestrel import ha_client
  seen = []

  def answer(body):
    return types.SimpleNamespace(raise_for_status=lambda: None, json=lambda: body)
  monkeypatch.setattr(ha_client.requests, "post", lambda url, **kw: seen.append((url, kw["json"])) or answer({"service_response": {"say": "hi"}}))
  monkeypatch.setattr(ha_client.requests, "get", lambda url, **kw: answer({"attributes": {"latitude": 1, "longitude": 2}}))
  ha = HAClient("https://h", "t")
  assert ha.run_script("kestrel_drive_report") == {"say": "hi"}
  assert seen == [("https://h/api/services/script/kestrel_drive_report?return_response", {})]
  assert ha.home_position() == (1.0, 2.0)

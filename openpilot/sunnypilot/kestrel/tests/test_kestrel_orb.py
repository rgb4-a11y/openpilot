"""Kestrel's screen reskin: the orb's state reading and drawing, with raylib stubbed (no window)."""
import importlib
import sys
import time
import types
from collections import namedtuple

import pytest

Color = namedtuple("Color", "r g b a")
Vector2 = namedtuple("Vector2", "x y")
Rectangle = namedtuple("Rectangle", "x y width height")


class FakeRl(types.ModuleType):
  def __init__(self):
    super().__init__("raylib_nb")
    self.Color, self.Vector2, self.Rectangle = Color, Vector2, Rectangle
    self.calls: list = []

  def draw_circle_v(self, center, radius, color):
    self.calls.append(("circle", center, radius, color))

  def draw_ring(self, center, inner, outer, start, end, segments, color):
    self.calls.append(("ring", center, inner, color))


@pytest.fixture
def orb(monkeypatch):
  rl = FakeRl()
  monkeypatch.setitem(sys.modules, "raylib_nb", rl)
  sys.modules.pop("openpilot.selfdrive.ui.sunnypilot.mici.onroad.kestrel_orb", None)
  kestrel_orb = importlib.import_module("openpilot.selfdrive.ui.sunnypilot.mici.onroad.kestrel_orb")  # fresh, bound to this fake
  kestrel_orb.rl_fake = rl
  yield kestrel_orb
  sys.modules.pop("openpilot.selfdrive.ui.sunnypilot.mici.onroad.kestrel_orb", None)


class FakeMem:
  def __init__(self, value=None, boom=False):
    self.value, self.boom = value, boom

  def get(self, key):
    if self.boom:
      raise RuntimeError("no shm")
    return self.value


def reader(orb, mem):
  s = orb.KestrelState(True)
  s._mem = mem
  return s


class TestState:
  def test_fresh_states_pass_through(self, orb):
    for st in ("listening", "thinking", "speaking"):
      assert reader(orb, FakeMem({"state": st, "t": time.monotonic()})).update(100.0) == st

  def test_stale_state_is_idle(self, orb):
    # kestreld died mid-turn: its last state must not hold the orb up forever
    assert reader(orb, FakeMem({"state": "listening", "t": time.monotonic() - 200})).update(100.0) == "idle"

  def test_unknown_missing_and_errors_are_idle(self, orb):
    assert reader(orb, FakeMem({"state": "dancing", "t": time.monotonic()})).update(1.0) == "idle"
    assert reader(orb, FakeMem(None)).update(1.0) == "idle"
    assert reader(orb, FakeMem({"state": "listening", "t": "bad"})).update(1.0) == "idle"
    assert reader(orb, FakeMem(boom=True)).update(1.0) == "idle"

  def test_polls_at_10hz(self, orb):
    mem = FakeMem({"state": "thinking", "t": time.monotonic()})
    s = reader(orb, mem)
    assert s.update(10.0) == "thinking"
    mem.value = {"state": "speaking", "t": time.monotonic()}
    assert s.update(10.05) == "thinking"  # not yet
    assert s.update(10.11) == "speaking"


class TestLook:
  def test_eases_toward_target(self, orb):
    look = orb.OrbLook()
    look.update("listening", 0.0)
    look.update("listening", 0.05)
    ripple = look.values[2]
    assert 0 < ripple < 1
    for i in range(2, 40):
      look.update("listening", i * 0.05)
    assert look.values[2] == pytest.approx(1.0, abs=0.01)

  def test_unknown_state_eases_to_idle(self, orb):
    look = orb.OrbLook()
    for i in range(40):
      look.update("nope", i * 0.05)
    assert look.values == pytest.approx(list(orb.OrbLook.TARGETS["idle"]), abs=0.01)


class TestDraw:
  def test_draws_only_valid_colors(self, orb):
    for st in orb.STATES:
      look = orb.OrbLook()
      for i in range(30):
        look.update(st, i * 0.05)
      orb.rl_fake.calls.clear()
      orb.draw_orb(100, 40, 17, look, 12.3, 0.7)
      assert orb.rl_fake.calls
      for call in orb.rl_fake.calls:
        assert all(0 <= v <= 255 and isinstance(v, int) for v in call[-1])

  def test_invisible_draws_nothing(self, orb):
    orb.rl_fake.calls.clear()
    orb.draw_orb(100, 40, 17, orb.OrbLook(), 1.0, 0.0)
    assert not orb.rl_fake.calls

  def test_onroad_hidden_while_idle_and_under_alerts(self, orb, monkeypatch):
    ov = orb.KestrelOrbOverlay(skin=True, voice=True)
    ov.status._mem = FakeMem({"state": "listening", "t": time.monotonic()})
    rect = Rectangle(72, 0, 464, 240)
    t = [1000.0]
    monkeypatch.setattr(orb.time, "monotonic", lambda: t[0])
    ov.status._mem.value["t"] = t[0]
    for _ in range(20):
      t[0] += 0.05
      ov.render_onroad(rect, hidden=False)
    assert ov._alpha > 0.95
    for _ in range(10):  # an alert arrives: she gets out of the way within half a second
      t[0] += 0.05
      ov.render_onroad(rect, hidden=True)
    assert ov._alpha < 0.01
    ov.status._mem.value = {"state": "idle", "t": t[0]}
    ov.status._next = 0
    for _ in range(30):
      t[0] += 0.05
      ov.render_onroad(rect, hidden=False)
    assert ov._alpha < 0.01

  def test_render_never_raises(self, orb, monkeypatch):
    ov = orb.KestrelOrbOverlay(skin=True, voice=True)
    monkeypatch.setattr(orb, "draw_orb", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("draw")))
    ov.render_onroad(Rectangle(0, 0, 10, 10), hidden=False)
    ov.render_offroad(5, 5, 5)

  def test_offroad_orb_only_with_skin(self, orb):
    orb.rl_fake.calls.clear()
    orb.KestrelOrbOverlay(skin=False, voice=True).render_offroad(400, 130, 50)
    assert not orb.rl_fake.calls
    orb.KestrelOrbOverlay(skin=True, voice=False).render_offroad(400, 130, 50)
    assert orb.rl_fake.calls


class TestColors:
  def test_engaged_color(self, orb):
    stock = Color(0, 255, 64, 200)
    assert orb.engaged_color(stock, False) == stock
    rose = orb.engaged_color(stock, True)
    assert (rose.r, rose.g, rose.b, rose.a) == (*orb.ENGAGED_ROSE, 200)

  def test_rose_is_clear_of_alert_colors(self, orb):
    # engaged must never be mistaken for a prompt (orange) or critical (red) alert
    def dist(a, b):
      return sum((x - y) ** 2 for x, y in zip(a, b, strict=True)) ** 0.5
    for alert in ((255, 115, 0), (255, 0, 21), (255, 200, 0)):
      assert dist(orb.ENGAGED_ROSE, alert) > 120

  def test_skin_flag_fails_off(self, orb, monkeypatch):
    stub = types.ModuleType("openpilot.common.params")

    class Boom:
      def __init__(self, *a):
        raise RuntimeError("no params")
    stub.Params = Boom
    monkeypatch.setitem(sys.modules, "openpilot.common.params", stub)
    assert orb.kestrel_skin() is False
    assert orb.kestrel_voice() is False

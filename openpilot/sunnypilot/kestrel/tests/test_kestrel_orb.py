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

  def draw_rectangle_rec(self, rect, color):
    self.calls.append(("rect", rect, color))


@pytest.fixture
def orb(monkeypatch):
  rl = FakeRl()
  monkeypatch.setitem(sys.modules, "raylib_nb", rl)
  for m in ("kestrel_orb", "kestrel_kitt"):
    sys.modules.pop(f"openpilot.selfdrive.ui.sunnypilot.mici.onroad.{m}", None)
  kestrel_orb = importlib.import_module("openpilot.selfdrive.ui.sunnypilot.mici.onroad.kestrel_orb")  # fresh, bound to this fake
  kestrel_orb.rl_fake = rl
  yield kestrel_orb
  for m in ("kestrel_orb", "kestrel_kitt"):
    sys.modules.pop(f"openpilot.selfdrive.ui.sunnypilot.mici.onroad.{m}", None)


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
    red = orb.engaged_color(stock, True)
    assert (red.r, red.g, red.b, red.a) == (*orb.ENGAGED_RED, 200)

  def test_engaged_red_is_clear_of_prompt_colors(self, orb):
    # still not the orange or yellow of a prompt. Close to critical red is Rich's choice (2026-12-27)
    def dist(a, b):
      return sum((x - y) ** 2 for x, y in zip(a, b, strict=True)) ** 0.5
    for alert in ((255, 115, 0), (255, 200, 0)):
      assert dist(orb.ENGAGED_RED, alert) > 80

  def test_skin_flag_fails_off(self, orb, monkeypatch):
    stub = types.ModuleType("openpilot.common.params")

    class Boom:
      def __init__(self, *a):
        raise RuntimeError("no params")
    stub.Params = Boom
    monkeypatch.setitem(sys.modules, "openpilot.common.params", stub)
    assert orb.kestrel_skin() is False
    assert orb.kestrel_voice() is False


def kitt_module():
  return sys.modules["openpilot.selfdrive.ui.sunnypilot.mici.onroad.kestrel_kitt"]


class TestKitt:
  RECT = Rectangle(72, 0, 464, 240)

  @pytest.fixture
  def drive(self, orb, monkeypatch):
    """An overlay on a fake clock; run(state) plays it for a while and returns the last frame's draw calls."""
    ov = orb.KestrelKittOverlay(skin=True, voice=True)
    ov.status._mem = FakeMem()
    t = [1000.0]
    monkeypatch.setattr(orb.time, "monotonic", lambda: t[0])

    def run(state, frames=40, hidden=False):
      for _ in range(frames):
        t[0] += 0.05
        ov.status._mem.value = {"state": state, "t": t[0]}
        orb.rl_fake.calls.clear()
        ov.render_onroad(self.RECT, hidden=hidden)
      return list(orb.rl_fake.calls)
    return ov, run

  def test_scanner_listens_voice_box_speaks(self, drive):
    ov, run = drive
    assert run("listening") and ov.kitt.voice < 0.01
    assert run("speaking") and ov.kitt.voice > 0.99

  def test_nothing_while_idle_or_under_an_alert(self, drive):
    _, run = drive
    assert not run("idle")
    for state in ("listening", "thinking", "speaking"):
      assert run(state)
      assert not run(state, frames=10, hidden=True)  # red must be gone within half a second of an alert

  def test_stays_clear_of_set_speed_and_confidence_ball(self, drive):
    _, run = drive
    for state in ("listening", "thinking", "speaking"):
      for _, r, _ in run(state):
        assert r.x >= self.RECT.x + 140 and r.x + r.width <= self.RECT.x + self.RECT.width - 42
        assert r.y >= 0 and r.y + r.height <= (70 if state != "speaking" else self.RECT.height)

  def test_voice_box_fills_the_height(self, drive):
    _, run = drive
    housing = max((r for _, r, _ in run("speaking")), key=lambda r: r.height)
    assert housing.height > 0.95 * self.RECT.height

  def test_valid_colors(self, drive):
    _, run = drive
    for state in ("listening", "thinking", "speaking"):
      for _, _, c in run(state):
        assert all(0 <= v <= 255 and isinstance(v, int) for v in c)

  def test_thinking_sweeps_faster(self, drive):
    ov, run = drive
    run("listening")
    a = ov.kitt.phase
    run("listening", frames=1)
    slow = (ov.kitt.phase - a) % 2
    run("thinking")
    a = ov.kitt.phase
    run("thinking", frames=1)
    assert (ov.kitt.phase - a) % 2 > 1.5 * slow

  def test_eye_goes_there_and_back(self, orb):
    level = kitt_module().lamp_level
    for phase, u in ((0.0, 0.0), (0.5, 0.5), (1.0, 1.0), (1.5, 0.5)):
      assert level(u, phase) == pytest.approx(1.0)
    assert level(0.3, 0.5) > level(0.1, 0.5)  # trail behind
    assert level(0.7, 0.5) < 0.05  # dark ahead

  def test_offroad_leaves_room_for_the_text(self, orb):
    area = Rectangle(72, 0, 464, 240)
    left = orb.KestrelKittOverlay(skin=True, voice=False).render_offroad_area(area)
    assert orb.rl_fake.calls and 300 < left.width < area.width
    for _, r, _ in orb.rl_fake.calls:
      assert r.x >= area.x and r.x + r.width <= area.x + area.width and r.y + r.height <= area.height
    assert orb.KestrelKittOverlay(skin=False, voice=True).render_offroad_area(area) == area

  def test_never_raises(self, orb, monkeypatch):
    ov = orb.KestrelKittOverlay(skin=True, voice=True)
    monkeypatch.setattr(orb, "draw_scanner", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("draw")))
    ov.render_onroad(self.RECT, hidden=False)
    ov.render_offroad_area(self.RECT)

  @pytest.mark.parametrize("skin, kitt, expected", [(True, True, "KestrelKittOverlay"), (True, False, "KestrelOrbOverlay"),
                                                    (False, True, "KestrelOrbOverlay")])
  def test_toggle(self, orb, monkeypatch, skin, kitt, expected):
    flags = {"KestrelSkin": skin, "KestrelKitt": kitt, "KestrelEnabled": True}
    monkeypatch.setattr(orb, "_param_bool", flags.get)
    assert type(orb.kestrel_overlay()).__name__ == expected

  def test_boot_flag_reads_files(self, orb, monkeypatch, tmp_path):
    kitt = kitt_module()
    monkeypatch.setattr(kitt, "PARAMS_DIR", str(tmp_path))
    assert kitt.boot_kitt()  # nothing written yet: on
    (tmp_path / "KestrelKitt").write_bytes(b"0")
    assert not kitt.boot_kitt()

"""Kestrel's look on the comma 4 screen: her amber/red orb and the colors of her reskin.

The orb is drawn from plain filled circles and rings: the device UI renders on the CPU, so it stays a
few small fills per frame. Everything here is display only and never raises into the UI.

States come from kestreld through the memory param KestrelState ({"state", "t"}):
  idle       breathing slowly (offroad only; onroad she is hidden while idle)
  listening  brighter, with ripples going out
  thinking   a bright spark circling inside her
  speaking   pulsing like speech
"""
import math
import time

import raylib_nb as rl

from openpilot.selfdrive.ui.sunnypilot.mici.onroad.kestrel_kitt import LAMP_RED, KittLook, draw_scanner, draw_voice_box, speech_level

# Kestrel's palette
AMBER = (255, 190, 96)
RED = LAMP_RED
RED_DEEP = (96, 10, 8)
# engaged color in the reskin (stock is green): the scanner's red, to go with the car's black and red. Rich asked for it
# instead of the rose (2026-12-27), knowing red is close to a critical alert's: those bring their own box, words and sound.
ENGAGED_RED = LAMP_RED

STATES = ("idle", "listening", "thinking", "speaking")
STATE_POLL_S = 0.1
STATE_STALE_S = 90.0  # a turn never lasts this long; a stuck state is treated as idle


def _param_bool(key: str) -> bool:
  try:
    from openpilot.common.params import Params
    return Params().get_bool(key)
  except Exception:
    return False


def kestrel_skin() -> bool:
  """KestrelSkin (default on): her colors and offroad orb. Read once when the UI starts."""
  return _param_bool("KestrelSkin")


def kestrel_voice() -> bool:
  """KestrelEnabled: kestreld runs, so the onroad orb has states to show."""
  return _param_bool("KestrelEnabled")


def kestrel_kitt() -> bool:
  """KestrelKitt (default on): the KITT scanner and voice box instead of her orb. Needs KestrelSkin."""
  return _param_bool("KestrelKitt")


def engaged_color(stock: rl.Color, skin: bool) -> rl.Color:
  return rl.Color(*ENGAGED_RED, stock.a) if skin else stock


def _lerp(a: float, b: float, t: float) -> float:
  return a + (b - a) * t


def _mix(c1: tuple, c2: tuple, t: float, alpha: float) -> rl.Color:
  t = min(max(t, 0.0), 1.0)
  return rl.Color(round(_lerp(c1[0], c2[0], t)), round(_lerp(c1[1], c2[1], t)), round(_lerp(c1[2], c2[2], t)),
                  round(255 * min(max(alpha, 0.0), 1.0)))


class OrbLook:
  """Per-state animation targets, eased so a state change flows instead of snapping."""
  TARGETS = {  # size, glow, ripple, spark, talk
    "idle": (1.00, 0.55, 0.0, 0.0, 0.0),
    "listening": (1.12, 1.00, 1.0, 0.0, 0.0),
    "thinking": (1.02, 0.75, 0.0, 1.0, 0.0),
    "speaking": (1.06, 0.90, 0.0, 0.0, 1.0),
  }

  def __init__(self):
    self.values = list(self.TARGETS["idle"])
    self._last = None

  def update(self, state: str, now: float) -> None:
    dt = 0.0 if self._last is None else min(now - self._last, 0.2)
    self._last = now
    k = 1.0 - math.exp(-dt / 0.18)
    target = self.TARGETS.get(state, self.TARGETS["idle"])
    self.values = [v + (t - v) * k for v, t in zip(self.values, target, strict=True)]


def draw_orb(cx: float, cy: float, radius: float, look: OrbLook, now: float, alpha: float = 1.0) -> None:
  if alpha <= 0.01 or radius <= 1:
    return
  size, glow, ripple, spark, talk = look.values

  breath = 0.5 + 0.5 * math.sin(now * 2 * math.pi / 4.0)
  speech = abs(math.sin(now * 7.3) * math.sin(now * 2.9 + 1.0))
  r = radius * size * (1.0 + 0.035 * breath * (1 - talk) + 0.14 * speech * talk)
  center = rl.Vector2(cx, cy)

  # glow: many faint red halos, so they add up to a soft falloff instead of visible rings
  g = glow * (0.75 + 0.25 * breath)
  halos = 10
  for i in range(halos):
    t = i / (halos - 1)  # 0 = outermost
    rl.draw_circle_v(center, r * (1.9 - 0.85 * t), _mix(RED_DEEP, RED, 0.35 + 0.65 * t, 0.06 * g * alpha))

  # listening: two ripples going out
  if ripple > 0.01:
    for k in range(2):
      p = (now / 1.3 + k / 2) % 1.0
      rr = r * (1.05 + 0.9 * p)
      width = max(1.5, radius * 0.08)
      rl.draw_ring(center, rr, rr + width, 0, 360, 48, _mix(RED, AMBER, 0.4, ripple * (1 - p) * 0.8 * alpha))

  # body: red rim to amber heart, as stacked discs
  layers = 14 if radius > 30 else 9
  for i in range(layers):
    t = i / (layers - 1)
    rl.draw_circle_v(center, r * (1 - 0.85 * t), _mix(RED, AMBER, t ** 0.8, alpha))

  # thinking: a bright spark with a short tail circling inside her
  if spark > 0.01:
    for k in range(5):
      ang = now * 2 * math.pi / 1.1 - k * 0.32
      p = rl.Vector2(cx + math.cos(ang) * r * 0.58, cy + math.sin(ang) * r * 0.58)
      rl.draw_circle_v(p, max(1.6, r * (0.22 - 0.035 * k)), rl.Color(255, 248, 232, round(255 * spark * alpha * (1 - 0.18 * k))))

  # glassy highlight, top left
  for k, (s, a) in enumerate(((0.30, 14), (0.24, 16), (0.18, 18), (0.12, 22))):
    rl.draw_circle_v(rl.Vector2(cx - r * (0.30 + 0.02 * k), cy - r * (0.34 + 0.02 * k)), r * s, rl.Color(255, 255, 255, round(a * alpha)))


class KestrelState:
  """kestreld's state, read from memory params at 10 Hz. Any failure reads as idle."""
  def __init__(self, enabled: bool):
    self.enabled = enabled
    self.state = "idle"
    self._mem = None
    self._next = 0.0

  def update(self, now: float) -> str:
    if not self.enabled or now < self._next:
      return self.state
    self._next = now + STATE_POLL_S
    try:
      if self._mem is None:
        from openpilot.common.params import Params
        self._mem = Params("/dev/shm/params")
      s = self._mem.get("KestrelState") or {}
      state = s.get("state", "idle")
      fresh = time.monotonic() - float(s.get("t", 0.0)) < STATE_STALE_S
      self.state = state if state in STATES and fresh else "idle"
    except Exception:
      self.state = "idle"
    return self.state


class KestrelOrbOverlay:
  """The orb as the mici road view draws it: small at the top center while she is active, large offroad."""
  ONROAD_RADIUS = 17
  ONROAD_TOP = 34

  def __init__(self, skin: bool, voice: bool):
    self.skin = skin
    self.voice = voice
    self.status = KestrelState(True)  # no kestreld = no state = idle, so always safe to read
    self.look = OrbLook()
    self._alpha = 0.0
    self._last = None

  def _fade(self, target: float, now: float, rc: float) -> float:
    dt = 0.0 if self._last is None else min(now - self._last, 0.2)
    self._last = now
    self._alpha += (target - self._alpha) * (1.0 - math.exp(-dt / rc))
    return self._alpha

  def render_onroad(self, rect: rl.Rectangle, hidden: bool) -> None:
    """Shown only while she is listening, thinking or speaking. Alerts always win: hidden fades her out fast."""
    try:
      now = time.monotonic()
      state = self.status.update(now)
      self.look.update(state, now)
      active = state != "idle" and not hidden
      alpha = self._fade(1.0 if active else 0.0, now, 0.08 if hidden else 0.15)
      draw_orb(rect.x + rect.width / 2, rect.y + self.ONROAD_TOP, self.ONROAD_RADIUS, self.look, now, alpha)
    except Exception:
      pass

  def render_offroad(self, cx: float, cy: float, radius: float) -> None:
    if not self.skin:
      return
    try:
      now = time.monotonic()
      self.look.update("idle", now)
      draw_orb(cx, cy, radius, self.look, now, 1.0)
    except Exception:
      pass

  def render_offroad_area(self, area: rl.Rectangle) -> rl.Rectangle:
    """Draws her resting look in the offroad screen and returns what is left for the text."""
    if not self.skin:
      return area
    # the orb rests on the right; the text keeps the left
    orb_r = min(area.height * 0.24, area.width * 0.14)
    self.render_offroad(area.x + area.width - orb_r * 2.1, area.y + area.height * 0.55, orb_r)
    return rl.Rectangle(area.x, area.y, area.width - orb_r * 3.6, area.height)


class KestrelKittOverlay(KestrelOrbOverlay):
  """The KITT look: scanner while she listens and thinks, a voice box as tall as the view while she speaks."""
  SCANNER = (132, 11, 11)  # width, height, lamps
  SCANNER_TOP = 24
  VOICE_BOX_FILL = 0.84  # of the view's height; with its housing that is nearly all of it (Rich, 2026-12-27: as big as it can be)
  CLEAR_LEFT, CLEAR_RIGHT = 140, 42  # the set speed and the confidence ball: the tall voice box sits between them

  def __init__(self, skin: bool, voice: bool):
    super().__init__(skin, voice)
    self.kitt = KittLook()

  def render_onroad(self, rect: rl.Rectangle, hidden: bool) -> None:
    """Same rules as the orb: only while she is active, and alerts always win."""
    try:
      now = time.monotonic()
      state = self.status.update(now)
      active = state != "idle" and not hidden
      alpha = self._fade(1.0 if active else 0.0, now, 0.08 if hidden else 0.15)
      # keep the last look while fading out, so the voice box doesn't flash back to the scanner
      self.kitt.update(state if state != "idle" else ("speaking" if self.kitt.voice > 0.5 else "listening"), now)
      cx = rect.x + rect.width / 2
      w, h, lamps = self.SCANNER
      draw_scanner(cx - w / 2, rect.y + self.SCANNER_TOP - h / 2, w, h, lamps, self.kitt.phase, alpha * (1 - self.kitt.voice))
      box_cx = rect.x + (self.CLEAR_LEFT + rect.width - self.CLEAR_RIGHT) / 2
      draw_voice_box(box_cx, rect.y + rect.height / 2, rect.height * self.VOICE_BOX_FILL, speech_level(now), alpha * self.kitt.voice)
    except Exception:
      pass

  def render_offroad_area(self, area: rl.Rectangle) -> rl.Rectangle:
    if not self.skin:
      return area
    try:
      now = time.monotonic()
      self.kitt.update("idle", now)
      draw_scanner(area.x + 14, area.y + area.height - 38, area.width - 34, 16, 20, self.kitt.phase)
      # at rest only the middle bars breathe
      draw_voice_box(area.x + area.width - 76, area.y + 86, 124, 0.10 + 0.08 * math.sin(now * math.pi / 2))
    except Exception:
      pass
    return rl.Rectangle(area.x, area.y, area.width - 140, area.height)


def kestrel_overlay() -> KestrelOrbOverlay:
  skin = kestrel_skin()
  return (KestrelKittOverlay if skin and kestrel_kitt() else KestrelOrbOverlay)(skin, kestrel_voice())

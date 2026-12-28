"""Kestrel's KITT look: the red scanner and the three-column voice box, with Kestrel behind them.

Only drawing and math here: the boot spinner uses this before params are built. The states and the on-screen
overlay live in kestrel_orb.py. Everything is plain rectangles, because the device UI renders on the CPU.

Red is also the critical alert color, so onroad this only shows while she is active and any alert hides it. The
engaged lane lines and wheel are the same red (Rich, 2026-12-27; they were her rose).
"""
import math

import raylib_nb as rl

LAMP_RED = (232, 28, 12)
LAMP_OFF = (52, 8, 8)
LAMP_HOT = (255, 190, 96)  # Kestrel's amber: the eye of the scanner is hers
HOUSING = (8, 4, 4)

TRAIL = 0.30  # how long a lamp glows after the eye passes, in sweeps
SWEEP_S = {"idle": 2.2, "listening": 1.1, "thinking": 0.5, "speaking": 1.1}  # seconds for one pass

PARAMS_DIR = "/data/params/d"


def boot_kitt() -> bool:
  """For the boot spinner: on unless KestrelSkin or KestrelKitt was turned off. Reads the files directly, since the
  params library may still be compiling."""
  for key in ("KestrelSkin", "KestrelKitt"):
    try:
      with open(f"{PARAMS_DIR}/{key}", "rb") as f:
        if f.read().strip() == b"0":
          return False
    except OSError:
      pass
  return True


def _color(c1: tuple, c2: tuple, t: float, alpha: float) -> rl.Color:
  t = min(max(t, 0.0), 1.0)
  r, g, b = (round(a + (z - a) * t) for a, z in zip(c1, c2, strict=True))
  return rl.Color(r, g, b, round(255 * min(max(alpha, 0.0), 1.0)))


def _lamp(level: float, alpha: float) -> rl.Color:
  """Dark, then red, then her amber at the very top."""
  if level < 0.75:
    return _color(LAMP_OFF, LAMP_RED, level / 0.75, alpha)
  return _color(LAMP_RED, LAMP_HOT, (level - 0.75) / 0.25, alpha)


def lamp_level(u: float, phase: float) -> float:
  """Brightness of the lamp at u (0..1). The eye goes 0 -> 1 -> 0 as phase goes 0 -> 2, leaving a fading trail."""
  age = min((phase - u) % 2.0, (phase + u) % 2.0)
  return math.exp(-age / TRAIL)


def draw_scanner(x: float, y: float, w: float, h: float, lamps: int, phase: float, alpha: float = 1.0) -> None:
  if alpha <= 0.01 or lamps < 2:
    return
  pad = max(2.0, h * 0.25)
  rl.draw_rectangle_rec(rl.Rectangle(x - pad, y - pad, w + 2 * pad, h + 2 * pad), _color(HOUSING, HOUSING, 0, 0.75 * alpha))
  pitch = w / lamps
  gap = max(1.0, pitch * 0.14)
  for i in range(lamps):
    level = lamp_level(i / (lamps - 1), phase)
    lx = x + i * pitch + gap / 2
    if level > 0.25:  # glow spilling past the housing
      rl.draw_rectangle_rec(rl.Rectangle(lx - gap, y - pad * 1.8, pitch + gap, h + pad * 3.6), _color(LAMP_RED, LAMP_RED, 0, 0.22 * level * alpha))
    rl.draw_rectangle_rec(rl.Rectangle(lx, y, pitch - gap, h), _lamp(level, alpha))


def speech_level(now: float) -> float:
  """A speech-like rise and fall, 0..1. It follows the clock, not her real loudness."""
  return min(1.0, 0.25 + 0.9 * abs(math.sin(now * 7.3) * math.sin(now * 2.9 + 1.0)))


def draw_voice_box(cx: float, cy: float, h: float, level: float, alpha: float = 1.0) -> None:
  """KITT's voice display: bars light from the middle out, the center column tallest."""
  if alpha <= 0.01 or h < 10:
    return
  rows = 15
  pitch = h / rows
  col_w = h * 0.24
  col_gap = h * 0.09
  pad = h * 0.09
  w = 3 * col_w + 2 * col_gap
  rl.draw_rectangle_rec(rl.Rectangle(cx - w / 2 - pad, cy - h / 2 - pad, w + 2 * pad, h + 2 * pad), _color(HOUSING, HOUSING, 0, 0.75 * alpha))
  for col, (half, gain) in enumerate(((4, 0.8), (7, 1.0), (4, 0.8))):
    x = cx - w / 2 + col * (col_w + col_gap)
    lit = level * gain * half
    for row in range(-half, half + 1):
      on = level > 0.01 and abs(row) <= lit
      # red bars with her amber in the middle one
      c = _lamp(1.0 if row == 0 else 0.8 - 0.25 * abs(row) / half, alpha) if on else _color(LAMP_OFF, LAMP_OFF, 0, alpha)
      rl.draw_rectangle_rec(rl.Rectangle(x, cy + row * pitch - pitch * 0.36, col_w, pitch * 0.72), c)


class KittLook:
  """Eases between the scanner and the voice box, and keeps the sweep smooth when its speed changes."""
  def __init__(self):
    self.phase = 0.0
    self.voice = 0.0  # 0 = scanner, 1 = voice box
    self._period = SWEEP_S["idle"]
    self._last: float | None = None

  def update(self, state: str, now: float) -> None:
    dt = 0.0 if self._last is None else min(max(now - self._last, 0.0), 0.2)
    self._last = now
    k = 1.0 - math.exp(-dt / 0.12)
    self.voice += ((1.0 if state == "speaking" else 0.0) - self.voice) * k
    self._period += (SWEEP_S.get(state, SWEEP_S["idle"]) - self._period) * k
    self.phase = (self.phase + dt / self._period) % 2.0

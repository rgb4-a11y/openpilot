"""Coming home: tell the house when he is under a mile out, and hand over the drive when he parks. Decisions are pure, so tested offline.

Privacy: where the car is never leaves the comma. The house hears "almost home", and the trip in numbers and words.
Home's coordinates are read from Home Assistant's own home zone and kept on the comma, never in the code or the logs.
"""
import json
import math
import os
from dataclasses import dataclass

HOME_FILE = "/data/media/0/kestrel/home.json"
REPORT_FILE = "/data/media/0/kestrel/drive_report.json"

NEAR_M = 1200.0         # straight line, a minute or so out; not more, one real drive passes 0.79 miles from home and goes on
AWAY_M = 2400.0         # he has to have been this far out first, so moving the car around never counts
ARRIVED_M = 150.0
MAX_ACCURACY_M = 50.0
CLOSING_M = 60.0        # this much nearer than the farthest point of the last stretch: heading in, not a stray fix
AGAIN_S = 600.0         # drove past home and came back: at most every ten minutes
REPORT_MIN_M = 800.0    # shorter than this is parking, not a drive


def distance_m(a: tuple[float, float], b: tuple[float, float]) -> float:
  la1, lo1, la2, lo2 = map(math.radians, (*a, *b))
  h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
  return 2 * 6371000.0 * math.asin(math.sqrt(min(1.0, h)))


@dataclass
class Approach:
  home: tuple[float, float] | None = None
  _been_away: bool = False
  _edge: float | None = None       # farthest since coming inside the circle
  _told_at: float = -1e9
  _inbound: bool = False           # told the house, not there yet

  def update(self, now: float, pos: tuple[float, float], accuracy: float) -> str | None:
    """One GPS fix. "near" once on the way in, "arrived" once at the house, else None."""
    if self.home is None or not all(map(math.isfinite, (*pos, accuracy))) or not 0 < accuracy <= MAX_ACCURACY_M:
      return None
    d = distance_m(pos, self.home)
    if d >= AWAY_M:
      self._been_away, self._edge, self._inbound = True, None, False
      return None
    if self._inbound and d <= ARRIVED_M:
      self._inbound = False
      return "arrived"
    if not self._been_away or d > NEAR_M:
      return None
    self._edge = d if self._edge is None else max(self._edge, d)
    if self._edge - d < CLOSING_M:
      return None
    self._been_away, self._edge, self._inbound = False, None, True
    if now - self._told_at < AGAIN_S:
      return None
    self._told_at = now
    return "near"


def spoken(answer: dict | None) -> str | None:
  """News from the house (someone in the carport, a stuck vacuum), or None. The script opens with "Almost home.",
  which he knows and doesn't want to hear (2026-12-27)."""
  text = (answer or {}).get("say")
  text = " ".join(text.split()) if isinstance(text, str) else ""
  return text.removeprefix("Almost home.").strip()[:300] or None


def _write(path: str, data: dict) -> None:
  os.makedirs(os.path.dirname(path), exist_ok=True)
  tmp = f"{path}.tmp"
  with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
    json.dump(data, f)
    f.flush()
    os.fsync(f.fileno())   # the comma loses power the moment the car goes off
  os.replace(tmp, path)


def _read(path: str) -> dict | None:
  try:
    with open(path) as f:
      data = json.load(f)
    return data if isinstance(data, dict) else None
  except (OSError, ValueError):
    return None


def load_home() -> tuple[float, float] | None:
  try:
    d = _read(HOME_FILE) or {}
    return float(d["lat"]), float(d["lon"])
  except (KeyError, TypeError, ValueError):
    return None


def save_home(home: tuple[float, float]) -> None:
  _write(HOME_FILE, {"lat": home[0], "lon": home[1]})


def save_report(report: dict) -> None:
  _write(REPORT_FILE, report)


def load_report() -> dict | None:
  return _read(REPORT_FILE)


def clear_report(sent: dict) -> None:
  """Forget a delivered report, unless a newer one has replaced it."""
  if load_report() == sent:
    try:
      os.remove(REPORT_FILE)
    except OSError:
      pass

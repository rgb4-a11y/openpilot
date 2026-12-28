"""Coming home: hand the drive over to the house when he gets there or parks. Decisions are pure, so tested offline.

It does nothing about his arrival itself: Home Assistant already reacts to its home zone, and Rich doesn't want it twice
(2026-12-27; until then the comma told the house "almost home" 0.7 miles out, for the lights).

Privacy: where the car is never leaves the comma. The house gets the trip in numbers and words.
Home's coordinates are read from Home Assistant's own home zone and kept on the comma, never in the code or the logs.
"""
import json
import math
import os
from dataclasses import dataclass

HOME_FILE = "/data/media/0/kestrel/home.json"
REPORT_FILE = "/data/media/0/kestrel/drive_report.json"

AWAY_M = 2400.0         # he has to have been this far out first, so moving the car around never counts
ARRIVED_M = 150.0
MAX_ACCURACY_M = 50.0
REPORT_MIN_M = 800.0    # shorter than this is parking, not a drive


def distance_m(a: tuple[float, float], b: tuple[float, float]) -> float:
  la1, lo1, la2, lo2 = map(math.radians, (*a, *b))
  h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
  return 2 * 6371000.0 * math.asin(math.sqrt(min(1.0, h)))


@dataclass
class Approach:
  home: tuple[float, float] | None = None
  _been_away: bool = False

  def update(self, now: float, pos: tuple[float, float], accuracy: float) -> str | None:
    """One GPS fix. "arrived" once at the house after having been away, else None."""
    if self.home is None or not all(map(math.isfinite, (*pos, accuracy))) or not 0 < accuracy <= MAX_ACCURACY_M:
      return None
    d = distance_m(pos, self.home)
    if d >= AWAY_M:
      self._been_away = True
    elif self._been_away and d <= ARRIVED_M:
      self._been_away = False
      return "arrived"
    return None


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

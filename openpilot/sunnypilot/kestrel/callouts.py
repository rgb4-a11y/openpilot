"""What she says on her own while driving, and the trip so far. Pure (no messaging), so it is tested offline.

Her voice is an extra. openpilot's own chimes and alarms are untouched, and she never talks over an alarm:
  - a light turning green, the car ahead moving off, a car in the blind spot: right after openpilot's chime,
    from lines kept on the comma, so they don't wait for the network
  - an alarm that asked him to take over: why, once it has stopped
Anything she can't say in time is dropped, never queued.
"""
from dataclasses import dataclass, field

from openpilot.sunnypilot.kestrel.explain import PLAIN

LINES = {
  "almost_home": "Almost home.",
  "green_light": "Light's green.",
  "lead_moving": "The car ahead is moving.",
  "blind_spot": "Car in your blind spot.",
}
CHIME_S = 0.8                # let openpilot's chime finish first
FRESH_S = 2.0                # older than this and the moment has passed
COOLDOWN_S = {"green_light": 10.0, "lead_moving": 10.0, "blind_spot": 20.0}

NEWS_FRESH_S = 30.0          # something from the house waits this long for a quiet moment

ALARM_QUIET_S = 1.5          # the alarm has to stay off this long before she explains it
ALARM_COOLDOWN_S = 300.0     # the same reason at most every five minutes
# Alarms that say it all themselves, or are about him rather than the car.
NO_REASON = {"fcw", "stockFcw", "aeb", "stockAeb", "driverDistracted1", "driverDistracted2", "driverDistracted3",
             "driverUnresponsive1", "driverUnresponsive2", "driverUnresponsive3", "tooDistracted", "sleepWarning"}


@dataclass(frozen=True)
class Callout:
  text: str
  line: str | None = None    # name of the kept line, or None when the text has to be fetched


@dataclass
class Callouts:
  alarms: int = 0            # take-over alarms this drive
  _spoken: dict = field(default_factory=dict)
  _due: tuple | None = None  # (line, when seen)
  _news: tuple | None = None # (callout, when it came)
  _seen: set = field(default_factory=set)
  _alarm: str | None = None  # event name of the alarm sounding, or just over
  _alarm_on: bool = False
  _alarm_end: float = 0.0

  @property
  def alarm_on(self) -> bool:
    return self._alarm_on

  def moment(self, now: float, line: str, on: bool) -> None:
    """A moment worth a kept line. Only its start counts."""
    if on and line not in self._seen:
      self._due = (line, now)
    (self._seen.add if on else self._seen.discard)(line)

  def alert(self, now: float, name: str, looping: bool) -> None:
    """The alert on screen now. looping: it carries a sound that repeats until it is dealt with."""
    self.moment(now, "blind_spot", name == "laneChangeBlocked")
    if looping:
      if not self._alarm_on and name not in NO_REASON:
        self.alarms += 1
      self._alarm, self._alarm_on = name, True
      self._due = None       # an alarm beats anything she was about to say
    elif self._alarm_on:
      self._alarm_on, self._alarm_end = False, now

  def news(self, now: float, c: Callout) -> None:
    """Word from the house. It waits its turn behind alarms and moments."""
    self._news = (c, now)

  def _ready(self, now: float, key: str, cooldown: float) -> bool:
    if now - self._spoken.get(key, -1e9) < cooldown:
      return False
    self._spoken[key] = now
    return True

  def next(self, now: float, free: bool) -> Callout | None:
    """The thing to say now, if any. free: she isn't listening, thinking or speaking."""
    if self._alarm_on:
      return None
    if self._due is not None:
      line, t = self._due
      if now - t > FRESH_S:
        self._due = None
      elif now - t >= CHIME_S and free:
        self._due = None
        if self._ready(now, line, COOLDOWN_S[line]):
          return Callout(LINES[line], line)
    if self._alarm is not None and now - self._alarm_end >= ALARM_QUIET_S:
      name, self._alarm = self._alarm, None
      if free and name in PLAIN and name not in NO_REASON and self._ready(now, name, ALARM_COOLDOWN_S):
        why = PLAIN[name]
        return Callout(f"{why[0].upper()}{why[1:]}.")
    if self._news is not None:
      c, t = self._news
      if now - t > NEWS_FRESH_S:
        self._news = None
      elif free and self._due is None and self._alarm is None:
        self._news = None
        return c
    return None


@dataclass
class Trip:
  """This drive so far, from the car's own speed."""
  start: float | None = None
  meters: float = 0.0
  moving_s: float = 0.0
  steered_s: float = 0.0     # moving with openpilot steering
  _last: float | None = None

  def update(self, now: float, v: float, steering: bool) -> None:
    if self.start is None:
      self.start = now
    dt = 0.0 if self._last is None else min(max(now - self._last, 0.0), 1.0)
    self._last = now
    if v > 0.3:
      self.meters += v * dt
      self.moving_s += dt
      self.steered_s += dt if steering else 0.0

  def report(self, now: float, metric: bool, alarms: int) -> dict:
    """The drive for the house: numbers and the sentence she'd say. Nothing about where."""
    return {"summary": self.summary(now, metric, alarms),
            "miles": round(self.meters / 1609.344, 1),
            "minutes": 0 if self.start is None else max(1, round((now - self.start) / 60)),
            "steered_percent": round(100 * self.steered_s / self.moving_s) if self.moving_s else 0,
            "alarms": alarms}

  def summary(self, now: float, metric: bool, alarms: int) -> str:
    if self.start is None or self.meters < 160:
      return "We've barely moved yet."
    dist = self.meters / (1000.0 if metric else 1609.344)
    shown = f"{dist:.1f}" if dist < 9.95 else f"{dist:.0f}"
    unit = ("kilometer" if metric else "mile") + ("" if shown == "1.0" else "s")
    minutes = max(1, round((now - self.start) / 60))
    hours, rest = divmod(minutes, 60)
    parts = [f"{hours} hour{'s' if hours != 1 else ''}"] if hours else []
    if rest or not hours:
      parts.append(f"{rest} minute{'s' if rest != 1 else ''}")
    text = f"{shown.removesuffix('.0')} {unit} in {' and '.join(parts)}."
    share = round(100 * self.steered_s / self.moving_s) if self.moving_s else 0
    text += f" Openpilot steered {share} percent of it." if share else " You've done all the steering."
    if alarms:
      text += f" {alarms} take-over alarm{'s' if alarms != 1 else ''}."
    return text

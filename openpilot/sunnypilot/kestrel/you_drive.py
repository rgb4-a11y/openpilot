""""Hey Kestrel, you drive": she sets the cruise speed from the speed limit signs the car reads (Rich, 2027-01-01).

Pure (no messaging), so it is tested offline. It only decides WHEN to ask for WHICH speed. Each change still goes
to card as an ordinary KestrelSpeedRequest, so every rule in voice_speed.py holds for it too.
  - only limits read from a sign (carStateSP.signLimit), never the map's: no sign means the speed stays as it is
  - she says the number first, then sets it. What she can't say, she doesn't do
  - his own speed (button or voice) stands until a sign shows a different number
  - a school zone sign is only spoken: the car reads "25 when flashing" at any hour, so slowing down is his
  - brake or cancel ends it, and she says so. It never comes back on by itself
"""
from dataclasses import dataclass

MIN_LIMIT = 20            # below this it is a parking lot sign, in the car's display unit
MAX_LIMIT = 85            # voice_speed.ABS_MAX_KPH
YOURS_FRESH_S = 15.0      # if she was busy when it ended, she still says so this much later
SCHOOL_AGAIN_S = 60.0     # the same school zone sign coming and going is one sign
YOURS = "drive_yours"
SCHOOL = "drive_school"


def limit_line(limit: int) -> str:
  return f"drive_{limit}"


def limit_text(limit: int) -> str:
  return f"Speed limit {limit}."


# kept on the comma, so a sign doesn't wait for the network
LINES = {
  YOURS: "The speed is yours.",
  SCHOOL: "School zone sign. I'm not slowing down for it, that's yours.",
  **{limit_line(n): limit_text(n) for n in range(MIN_LIMIT, MAX_LIMIT + 1, 5)},
}


@dataclass(frozen=True)
class Move:
  text: str
  line: str
  limit: int | None = None   # the speed to set after saying it, in the car's display unit


class YouDrive:
  def __init__(self):
    self.on = False
    self.last: int | None = None   # the last sign she has dealt with
    self._source = None
    self._due: tuple[str, float] | None = None   # (line, when)
    self._school_t = -1e9

  def start(self, limit: int = 0) -> None:
    """limit: the sign in force that her answer already covers."""
    self.on, self.last, self._due, self._source = True, limit or None, None, None

  def stop(self) -> None:
    self.on, self.last, self._due = False, None, None

  @staticmethod
  def usable(limit: int) -> bool:
    return MIN_LIMIT <= limit <= MAX_LIMIT

  def wants(self, limit: int) -> bool:
    return self.on and self.usable(limit)

  def update(self, now: float, engaged: bool, source: str) -> None:
    """Every loop, also while she is busy, so nothing that ends it is missed."""
    if not self.on:
      return
    if not engaged:
      self.stop()
      self._due = (YOURS, now)
      return
    if source == "school":
      if self._source != "school" and now - self._school_t > SCHOOL_AGAIN_S:
        self._due = (SCHOOL, now)
      self._school_t = now
      self.last = None   # he slows for it himself, so the next sign counts even if it is the same number as before
    elif self._due is not None and self._due[0] == SCHOOL:
      self._due = None   # passed it while she was busy
    self._source = source

  def next(self, now: float, free: bool, alarm: bool, limit: int, set_speed: int) -> Move | None:
    """What to do now, if anything. free: she isn't listening, thinking or speaking. alarm: openpilot's is sounding.
    limit: read from a sign, 0 for none. Both speeds in the car's display unit."""
    if self._due is not None and self._due[0] == YOURS and now - self._due[1] > YOURS_FRESH_S:
      self._due = None
    if not free or alarm:
      return None
    if self._due is not None:
      line, self._due = self._due[0], None
      return Move(LINES[line], line)
    if not self.wants(limit) or limit == self.last:
      return None
    last, self.last = self.last, limit
    if limit == set_speed and last in (None, limit):
      return None        # already there. After another sign she may only be passing it on the way to that one
    return Move(limit_text(limit), limit_line(limit), limit)

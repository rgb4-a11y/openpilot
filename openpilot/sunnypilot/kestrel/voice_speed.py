"""The car side of a Kestrel speed change. Runs inside card's VCruiseHelper, not in kestreld.

kestreld can only ASK by writing KestrelSpeedRequest to memory params. Every rule that decides
whether the car actually changes speed lives here, next to the cruise logic:
  - only set speed, only with openpilot longitudinal engaged on its own set speed (non-PCM)
  - request must be fresh (under REQUEST_MAX_AGE_S) and is used at most once
  - target within [v_cruise_min, ABS_MAX_KPH]
  - ignored on any frame where the driver is touching a cruise button
An accepted target is reached in RAMP_STEP steps (35, 40, 45 ... 70), one every RAMP_EVERY_S, like
presses of the cruise button (Rich, 2026-12-27; before that one request could move it 20 mph at most). The
climb ends for good, wherever it is, the moment the driver touches a cruise button, openpilot disengages
(brake, cancel), or anything else changes the set speed.
A request can also be a "hold" (stop climbing, stay here) or an "undo" (back to the speed before, refused if
the driver has set his own since).
The result is written back to KestrelSpeedAck so she can say whether it happened.
"""
import json
import platform
import time

from openpilot.common.constants import CV
from openpilot.common.params import Params

REQUEST_MAX_AGE_S = 3.0
RAMP_STEP = 5                         # mph or kph, in the car's display unit
RAMP_EVERY_S = 1.0                    # the first step is at once: 35 to 70 takes 6 s
SAME_KPH = 0.05
RAMP_LOST_S = 1.0                     # a step this overdue means the climb was interrupted: drop it
ABS_MAX_KPH = 85 * CV.MPH_TO_KPH      # never above 85 mph by voice
POLL_EVERY = 10                       # card runs at 100 Hz; check the request at 10 Hz

REQ_KEY = "KestrelSpeedRequest"
ACK_KEY = "KestrelSpeedAck"


def evaluate(req: dict, now: float, enabled: bool, own_set_speed: bool, v_cruise_min: float,
             buttons_active: bool) -> tuple[float | None, str]:
  """Return (new_v_cruise_kph or None, reason). Pure, so it is tested offline."""
  try:
    target = float(req["kph"])
    t = float(req["t"])
  except (KeyError, TypeError, ValueError):
    return None, "bad_request"
  if now - t > REQUEST_MAX_AGE_S or now < t - 1.0:
    return None, "stale"
  if not own_set_speed:
    return None, "not_openpilot_long"
  if not enabled:
    return None, "not_engaged"
  if buttons_active:
    return None, "driver_buttons"
  if not (v_cruise_min <= target <= ABS_MAX_KPH):
    return None, "out_of_range"
  return round(target, 1), "ok"


def next_step(v_cruise_kph: float, target_kph: float, is_metric: bool) -> float:
  """The next set speed on the way to target: the next multiple of RAMP_STEP, never past the target. Pure."""
  unit = 1.0 if is_metric else CV.MPH_TO_KPH
  now, goal = round(v_cruise_kph / unit), round(target_kph / unit)
  if goal > now:
    step = (now // RAMP_STEP + 1) * RAMP_STEP
    done = step >= goal
  else:
    step = ((now - 1) // RAMP_STEP) * RAMP_STEP
    done = step <= goal
  return target_kph if done else round(step * unit, 1)


class VoiceSpeed:
  def __init__(self):
    self.mem = Params("/dev/shm/params") if platform.system() != "Darwin" else Params()
    self.frame = 0
    self.last_id = None
    self.target = None   # kph she is stepping toward, None when she isn't
    self.left_at = None  # the set speed her last step left behind
    self.step_t = 0.0

  def step(self, new_kph: float) -> float:
    self.left_at, self.step_t = new_kph, time.monotonic()
    if new_kph == self.target:
      self.target = None
    return new_kph

  def climb(self, v_cruise_kph: float, enabled: bool, own_set_speed: bool, buttons_active: bool, is_metric: bool) -> float | None:
    """Every frame while she is stepping, so a cruise button or the brake ends it at once."""
    since = time.monotonic() - self.step_t
    if not enabled or not own_set_speed or buttons_active or abs(v_cruise_kph - self.left_at) > SAME_KPH or \
       since > RAMP_EVERY_S + RAMP_LOST_S:
      self.target = None
      return None
    return self.step(next_step(v_cruise_kph, self.target, is_metric)) if since >= RAMP_EVERY_S else None

  def answer(self, req: dict, v_cruise_kph: float, v_cruise_min: float, enabled: bool, own_set_speed: bool,
             buttons_active: bool, is_metric: bool) -> tuple[float | None, bool, str]:
    """A new request: (set speed for this frame or None, accepted, reason)."""
    if req.get("hold"):   # stop where it is. Changes nothing, so it is never refused
      self.target = None
      return None, True, "held"
    undo = bool(req.get("undo"))
    if undo and (self.left_at is None or abs(v_cruise_kph - self.left_at) > SAME_KPH):
      self.target = None
      return None, False, "driver_changed"   # he has set his own speed since: that one stands
    self.target, reason = evaluate(req, time.monotonic(), enabled, own_set_speed, v_cruise_min, buttons_active)
    if self.target is None:
      return None, False, reason
    if undo and self.target < v_cruise_kph:
      return self.step(self.target), True, reason   # taking back a climb: down at once
    return self.step(next_step(v_cruise_kph, self.target, is_metric)), True, reason

  def update(self, v_cruise_kph: float, v_cruise_min: float, enabled: bool, own_set_speed: bool,
             buttons_active: bool, is_metric: bool = False) -> float | None:
    """Called every card frame. Never raises: anything unexpected means no change."""
    new_kph = None
    try:
      if self.target is not None:
        new_kph = self.climb(v_cruise_kph, enabled, own_set_speed, buttons_active, is_metric)
        if new_kph is not None:
          v_cruise_kph = new_kph
      self.frame += 1
      if self.frame % POLL_EVERY:
        return new_kph
      req = self.mem.get(REQ_KEY)
      if isinstance(req, (str, bytes)):
        req = json.loads(req)
      if not isinstance(req, dict):
        return new_kph
      rid = req.get("id")
      if rid is None or rid == self.last_id:
        return new_kph
      self.last_id = rid
      asked_kph, ok, reason = self.answer(req, v_cruise_kph, v_cruise_min, enabled, own_set_speed, buttons_active, is_metric)
    except Exception:
      self.target = None
      return new_kph
    if asked_kph is not None:
      new_kph = v_cruise_kph = asked_kph
    try:
      self.mem.put(ACK_KEY, {"id": rid, "ok": ok, "reason": reason, "kph": v_cruise_kph})
      self.mem.remove(REQ_KEY)
    except Exception:
      pass
    return new_kph

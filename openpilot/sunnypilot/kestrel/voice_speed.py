"""The car side of a Kestrel speed change. Runs inside card's VCruiseHelper, not in kestreld.

kestreld can only ASK by writing KestrelSpeedRequest to memory params. Every rule that decides
whether the car actually changes speed lives here, next to the cruise logic:
  - only set speed, only with openpilot longitudinal engaged on its own set speed (non-PCM)
  - request must be fresh (under REQUEST_MAX_AGE_S) and is used at most once
  - target within [v_cruise_min, ABS_MAX_KPH] and no more than MAX_STEP_KPH from the current set speed
  - ignored on any frame where the driver is touching a cruise button
The result is written back to KestrelSpeedAck so she can say whether it happened.
"""
import json
import platform
import time

from openpilot.common.constants import CV
from openpilot.common.params import Params

REQUEST_MAX_AGE_S = 3.0
MAX_STEP_KPH = 20 * CV.MPH_TO_KPH     # one request moves set speed by at most 20 mph
ABS_MAX_KPH = 85 * CV.MPH_TO_KPH      # never above 85 mph by voice
POLL_EVERY = 10                       # card runs at 100 Hz; check the request at 10 Hz

REQ_KEY = "KestrelSpeedRequest"
ACK_KEY = "KestrelSpeedAck"


def evaluate(req: dict, now: float, enabled: bool, own_set_speed: bool, v_cruise_kph: float,
             v_cruise_min: float, buttons_active: bool) -> tuple[float | None, str]:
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
  if abs(target - v_cruise_kph) > MAX_STEP_KPH + 0.05:
    return None, "step_too_big"
  return round(target, 1), "ok"


class VoiceSpeed:
  def __init__(self):
    self.mem = Params("/dev/shm/params") if platform.system() != "Darwin" else Params()
    self.frame = 0
    self.last_id = None

  def update(self, v_cruise_kph: float, v_cruise_min: float, enabled: bool, own_set_speed: bool,
             buttons_active: bool) -> float | None:
    """Called every card frame. Never raises: anything unexpected means no change."""
    self.frame += 1
    if self.frame % POLL_EVERY:
      return None
    try:
      req = self.mem.get(REQ_KEY)
      if isinstance(req, (str, bytes)):
        req = json.loads(req)
      if not isinstance(req, dict):
        return None
      rid = req.get("id")
      if rid is None or rid == self.last_id:
        return None
      self.last_id = rid
      new_kph, reason = evaluate(req, time.monotonic(), enabled, own_set_speed, v_cruise_kph, v_cruise_min, buttons_active)
    except Exception:
      return None
    try:
      self.mem.put(ACK_KEY, {"id": rid, "ok": new_kph is not None, "reason": reason, "kph": new_kph})
      self.mem.remove(REQ_KEY)
    except Exception:
      pass
    return new_kph

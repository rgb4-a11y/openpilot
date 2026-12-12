"""The car side of a Kestrel following-distance change. Runs inside selfdrived, next to the distance button.

kestreld can only ASK by writing KestrelPersonalityRequest to memory params. Every rule that decides
whether the car actually changes following distance lives here:
  - only with openpilot longitudinal (the same condition the distance button has)
  - request must be fresh (under REQUEST_MAX_AGE_S) and is used at most once
  - target must be one of aggressive / standard / relaxed
  - ignored on any frame where the driver is pressing the distance button
Engagement is not required: the distance button works disengaged too, and the setting only shapes how
the planner follows a lead car. The result is written back to KestrelPersonalityAck.
"""
import json
import platform
import time

from openpilot.common.params import Params

REQUEST_MAX_AGE_S = 3.0
POLL_EVERY = 10                       # selfdrived runs at 100 Hz; check the request at 10 Hz

REQ_KEY = "KestrelPersonalityRequest"
ACK_KEY = "KestrelPersonalityAck"

# log.LongitudinalPersonality: aggressive @0, standard @1, relaxed @2
AGGRESSIVE, STANDARD, RELAXED = 0, 1, 2
NAMES = {AGGRESSIVE: "aggressive", STANDARD: "standard", RELAXED: "relaxed"}


def evaluate(req: dict, now: float, op_long: bool, buttons_active: bool) -> tuple[int | None, str]:
  """Return (new_personality or None, reason). Pure, so it is tested offline."""
  try:
    target = req["personality"]
    t = float(req["t"])
  except (KeyError, TypeError, ValueError):
    return None, "bad_request"
  if isinstance(target, bool) or not isinstance(target, int) or target not in NAMES:
    return None, "bad_request"
  if now - t > REQUEST_MAX_AGE_S or now < t - 1.0:
    return None, "stale"
  if not op_long:
    return None, "not_openpilot_long"
  if buttons_active:
    return None, "driver_buttons"
  return target, "ok"


class VoicePersonality:
  def __init__(self):
    self.mem = Params("/dev/shm/params") if platform.system() != "Darwin" else Params()
    self.frame = 0
    self.last_id = None

  def update(self, op_long: bool, buttons_active: bool) -> int | None:
    """Called every selfdrived frame. Never raises: anything unexpected means no change."""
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
      new, reason = evaluate(req, time.monotonic(), op_long, buttons_active)
    except Exception:
      return None
    try:
      self.mem.put(ACK_KEY, {"id": rid, "ok": new is not None, "reason": reason, "personality": new})
      self.mem.remove(REQ_KEY)
    except Exception:
      pass
    return new

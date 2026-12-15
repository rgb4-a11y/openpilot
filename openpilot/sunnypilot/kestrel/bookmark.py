"""'Hey Kestrel, mark that': a hands-free bookmark, plus her own note of what was said.

The UI owns the userBookmark publisher (one publisher per service), so kestreld cannot publish it.
kestreld ASKS by writing KestrelBookmarkRequest to memory params; BookmarkRelay, ticked from the mici
main layout, presses the same bookmark the screen's swipe does and writes KestrelBookmarkAck. loggerd
then keeps that segment and selfdrived shows "Bookmark Saved". A bookmark never touches driving.

kestreld also appends one line per mark to MARKS_FILE (route, time, speed, steering state, last alert and
his spoken note), so drive reviews can find the moment and what he thought of it.
"""
import datetime
import glob
import json
import os
import platform
import time

from openpilot.common.params import Params

REQ_KEY = "KestrelBookmarkRequest"
ACK_KEY = "KestrelBookmarkAck"
REQUEST_MAX_AGE_S = 3.0
POLL_S = 0.25

MARKS_FILE = "/data/media/0/kestrel/marks.jsonl"
REALDATA = "/data/media/0/realdata"


def evaluate(req, now: float, last_id) -> tuple[bool, str]:
  """Should the UI press the bookmark for this request? Pure, so it is tested offline."""
  if not isinstance(req, dict):
    return False, "bad_request"
  rid = req.get("id")
  try:
    t = float(req["t"])
  except (KeyError, TypeError, ValueError):
    return False, "bad_request"
  if rid is None:
    return False, "bad_request"
  if rid == last_id:
    return False, "used"
  if now - t > REQUEST_MAX_AGE_S or now < t - 1.0:
    return False, "stale"
  return True, "ok"


class BookmarkRelay:
  """Lives in the UI process. tick() is called every frame and is cheap and exception-safe."""

  def __init__(self, press):
    self.press = press
    self.mem = None
    self.next_poll = 0.0
    self.last_id = None

  def tick(self, now: float | None = None) -> None:
    now = time.monotonic() if now is None else now
    if now < self.next_poll:
      return
    self.next_poll = now + POLL_S
    try:
      if self.mem is None:
        self.mem = Params("/dev/shm/params") if platform.system() != "Darwin" else Params()
      req = self.mem.get(REQ_KEY)
      if req is None:
        return
      if isinstance(req, (str, bytes)):
        req = json.loads(req)
      ok, reason = evaluate(req, now, self.last_id)
      if reason == "used":
        return
      rid = req.get("id") if isinstance(req, dict) else None
      self.last_id = rid
      if ok:
        self.press()
      self.mem.put(ACK_KEY, {"id": rid, "ok": ok, "reason": reason})
      self.mem.remove(REQ_KEY)
    except Exception:
      pass


def current_segment(realdata: str = REALDATA) -> str | None:
  """Newest route segment folder loggerd is writing, e.g. '0000004a--3f2c1b9e0d--7'."""
  try:
    dirs = [d for d in glob.glob(os.path.join(realdata, "*--*")) if os.path.isdir(d)]
    if not dirs:
      return None
    return os.path.basename(max(dirs, key=os.path.getmtime))
  except OSError:
    return None


def est_now(t_wall: float) -> str:
  """Rich reads times in Eastern; fall back to UTC if the device has no zone data."""
  try:
    from zoneinfo import ZoneInfo
    return datetime.datetime.fromtimestamp(t_wall, ZoneInfo("America/New_York")).strftime("%Y-%m-%d %I:%M:%S %p %Z")
  except Exception:
    return datetime.datetime.fromtimestamp(t_wall, datetime.UTC).strftime("%Y-%m-%d %H:%M:%S UTC")


def save_mark(mark: dict, path: str = MARKS_FILE) -> bool:
  try:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
      f.write(json.dumps(mark, ensure_ascii=False) + "\n")
    return True
  except OSError:
    return False

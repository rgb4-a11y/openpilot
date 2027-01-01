"""Her voice for when she can't reach home or can't wait for it: a few lines fetched while online and kept on the comma."""
import os
import ssl

from websocket import WebSocketConnectionClosedException, WebSocketTimeoutException

from openpilot.common.swaglog import cloudlog
from openpilot.sunnypilot.kestrel import callouts, you_drive

PHRASE_DIR = "/data/media/0/kestrel/phrases"
LINES = {
  "offline": "I'm not online yet. Try me again in a minute.",
  "clock": "My clock isn't set yet. Try me again in a minute.",
  **callouts.LINES,   # said the moment they happen, so they can't wait for the network either
  **you_drive.LINES,
}


def problem(e: BaseException) -> str | None:
  """Which line fits this failure, or None when it isn't a connection problem."""
  if isinstance(e, ssl.SSLCertVerificationError) and "not yet valid" in str(e):
    return "clock"   # just booted: the clock is still in the past, so HA's certificate looks too new
  if isinstance(e, (WebSocketConnectionClosedException, WebSocketTimeoutException)):   # dropped or stalled mid-turn
    return "offline"
  if isinstance(e, OSError):   # DNS, refused, timeouts, TLS, and everything requests raises
    return "offline"
  return None


def load(name: str) -> bytes | None:
  try:
    with open(os.path.join(PHRASE_DIR, f"{name}.wav"), "rb") as f:
      return f.read() or None
  except OSError:
    return None


def fetch_missing(ha) -> bool:
  """Save any line not on disk yet. True once all of them are there."""
  for name, text in LINES.items():
    if load(name) is not None:
      continue
    try:
      wav = ha.speak_wav(text)
      os.makedirs(PHRASE_DIR, exist_ok=True)
      path = os.path.join(PHRASE_DIR, f"{name}.wav")
      with open(path + ".tmp", "wb") as f:
        f.write(wav)
      os.replace(path + ".tmp", path)
    except Exception as e:
      cloudlog.info(f"kestrel phrase {name} not saved yet: {e}")
      return False
  return True

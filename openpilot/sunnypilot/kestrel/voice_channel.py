"""Kestrel's voice as an extra channel mixed into soundd's single output stream.

kestreld writes a 16 kHz mono 16-bit WAV to /dev/shm and posts KestrelSay {"id", "path"} in memory
params. soundd polls it and mixes the audio under its alerts. Safety alerts always win: while one
is playing, Kestrel is ducked to DUCK_GAIN.

soundd's stream runs at 48 kHz, so every clip is resampled to the stream rate when it is loaded (in
the main loop, never in the audio callback). `mix` runs in the sounddevice callback thread and `poll`
in soundd's main loop; the clip and its play position are swapped together under a lock.
"""
import platform
import threading
import wave

import numpy as np

from openpilot.common.params import Params

KESTREL_GAIN = 0.9
DUCK_GAIN = 0.25
MAX_SECONDS = 60.0     # never hold more than a minute of her voice in soundd


def load_wav_mono(path: str, out_rate: int) -> np.ndarray | None:
  """Read a mono 16-bit WAV and resample it to out_rate. None on anything unexpected."""
  try:
    with wave.open(path, "rb") as w:
      if w.getnchannels() != 1 or w.getsampwidth() != 2:
        return None
      rate = w.getframerate()
      if rate <= 0 or w.getnframes() > rate * MAX_SECONDS:
        return None
      data = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
  except Exception:
    return None
  if rate != out_rate and len(data):
    n = int(len(data) * out_rate / rate)
    data = np.interp(np.linspace(0, len(data) - 1, n), np.arange(len(data)), data).astype(np.float32)
  return data


class VoiceChannel:
  def __init__(self, out_rate: int):
    self.out_rate = out_rate
    self.mem = Params("/dev/shm/params") if platform.system() != "Darwin" else Params()
    self.lock = threading.Lock()
    self.audio: np.ndarray | None = None
    self.pos = 0
    self.last_id = None

  @property
  def active(self) -> bool:
    return self.audio is not None

  def poll(self) -> None:
    """Main loop only. Never raises: a bad request is ignored."""
    try:
      req = self.mem.get("KestrelSay")
      if not isinstance(req, dict) or req.get("id") == self.last_id:
        return
      self.last_id = req.get("id")
      audio = None if req.get("stop") else load_wav_mono(str(req.get("path", "")), self.out_rate)
      if audio is None and not req.get("stop"):
        return
      with self.lock:
        self.audio, self.pos = audio, 0
    except Exception:
      return

  def mix(self, frames: int, alert_active: bool) -> np.ndarray:
    out = np.zeros(frames, dtype=np.float32)
    with self.lock:
      audio, pos = self.audio, self.pos
      if audio is None:
        return out
      n = max(0, min(frames, len(audio) - pos))
      if n:
        out[:n] = audio[pos:pos + n] * (DUCK_GAIN if alert_active else KESTREL_GAIN)
      self.pos = pos + n
      if self.pos >= len(audio):
        self.audio = None
    return out

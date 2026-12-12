"""Kestrel's voice as an extra channel mixed into soundd's single output stream.

kestreld writes a mono 16-bit WAV to /dev/shm and posts KestrelSay {"id", "path"} in memory params.
soundd polls it and mixes the audio under its alerts. Safety alerts always win:
  - her voice follows soundd's alert volume (current_volume) and is never louder than an alert would be
  - the moment any alert plays, her clip is dropped, so the alert is the only thing in the cabin

kestreld resamples to VOICE_RATE (soundd's stream rate) before writing, so loading a clip here is a
plain read. Any other rate is still accepted but only for short clips, so soundd's main loop never
spends long resampling. `mix` runs in the sounddevice callback thread and `poll` in soundd's main
loop; the clip and its play position are swapped together under a lock.
"""
import io
import platform
import threading
import wave

import numpy as np

from openpilot.common.params import Params

VOICE_RATE = 48000      # soundd's stream rate; kestreld writes her voice at this rate
KESTREL_GAIN = 0.8      # times soundd's current alert volume, so she sits just under an alert
MAX_SECONDS = 60.0      # never hold more than a minute of her voice in soundd
MAX_RESAMPLE_SECONDS = 5.0  # off-rate clips are resampled in soundd only if they are this short


def resample(data: np.ndarray, rate: int, out_rate: int) -> np.ndarray:
  if rate == out_rate or not len(data):
    return data.astype(np.float32)
  n = int(len(data) * out_rate / rate)
  return np.interp(np.linspace(0, len(data) - 1, n), np.arange(len(data)), data).astype(np.float32)


def wav_to_rate(wav: bytes, out_rate: int = VOICE_RATE) -> bytes:
  """kestreld side: rewrite a mono 16-bit WAV at out_rate. Anything else is returned unchanged."""
  with wave.open(io.BytesIO(wav), "rb") as w:
    if w.getnchannels() != 1 or w.getsampwidth() != 2 or w.getframerate() == out_rate:
      return wav
    rate = w.getframerate()
    data = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32)
  out = np.clip(resample(data, rate, out_rate), -32768, 32767).astype(np.int16)
  buf = io.BytesIO()
  with wave.open(buf, "wb") as w:
    w.setnchannels(1)
    w.setsampwidth(2)
    w.setframerate(out_rate)
    w.writeframes(out.tobytes())
  return buf.getvalue()


def load_wav_mono(path: str, out_rate: int) -> np.ndarray | None:
  """Read a mono 16-bit WAV at out_rate (or a short one at another rate). None on anything unexpected."""
  try:
    with wave.open(path, "rb") as w:
      if w.getnchannels() != 1 or w.getsampwidth() != 2:
        return None
      rate = w.getframerate()
      limit = MAX_SECONDS if rate == out_rate else MAX_RESAMPLE_SECONDS
      if rate <= 0 or w.getnframes() > rate * limit:
        return None
      data = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
  except Exception:
    return None
  return resample(data, rate, out_rate)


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

  def mix(self, frames: int, alert_active: bool, volume: float = 1.0) -> np.ndarray:
    out = np.zeros(frames, dtype=np.float32)
    with self.lock:
      if alert_active:
        self.audio = None   # an alert cuts her off; she does not talk over or after it
        return out
      audio, pos = self.audio, self.pos
      if audio is None:
        return out
      n = max(0, min(frames, len(audio) - pos))
      if n:
        out[:n] = audio[pos:pos + n] * (KESTREL_GAIN * min(max(volume, 0.0), 1.0))
      self.pos = pos + n
      if self.pos >= len(audio):
        self.audio = None
    return out

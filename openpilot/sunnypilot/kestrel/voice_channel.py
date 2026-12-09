"""Kestrel's voice as an extra channel mixed into soundd's single output stream.

kestreld writes a 16 kHz mono 16-bit WAV to /dev/shm and posts KestrelSay {"id", "path"} in memory
params. soundd polls it and mixes the audio under its alerts. Safety alerts always win: while one
is playing, Kestrel is ducked to DUCK_GAIN.
"""
import platform
import wave

import numpy as np

from openpilot.common.params import Params

KESTREL_GAIN = 0.9
DUCK_GAIN = 0.25
SAMPLE_RATE = 16000


def load_wav_16k_mono(path: str) -> np.ndarray | None:
  try:
    with wave.open(path, "rb") as w:
      if w.getnchannels() != 1 or w.getsampwidth() != 2:
        return None
      rate = w.getframerate()
      data = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
  except Exception:
    return None
  if rate != SAMPLE_RATE and len(data):
    # Linear resample; HA is asked for 16 kHz so this is only a fallback.
    n = int(len(data) * SAMPLE_RATE / rate)
    data = np.interp(np.linspace(0, len(data) - 1, n), np.arange(len(data)), data).astype(np.float32)
  return data


class VoiceChannel:
  def __init__(self):
    self.mem = Params("/dev/shm/params") if platform.system() != "Darwin" else Params()
    self.audio: np.ndarray | None = None
    self.pos = 0
    self.last_id = None

  def poll(self) -> None:
    try:
      req = self.mem.get("KestrelSay")
    except Exception:
      return
    if not req or req.get("id") == self.last_id:
      return
    self.last_id = req.get("id")
    if req.get("stop"):
      self.audio = None
      return
    audio = load_wav_16k_mono(req.get("path", ""))
    if audio is not None:
      self.pos = 0
      self.audio = audio

  def mix(self, frames: int, alert_active: bool) -> np.ndarray:
    out = np.zeros(frames, dtype=np.float32)
    audio = self.audio
    if audio is None:
      return out
    n = min(frames, len(audio) - self.pos)
    if n > 0:
      out[:n] = audio[self.pos:self.pos + n] * (DUCK_GAIN if alert_active else KESTREL_GAIN)
      self.pos += n
    if self.pos >= len(audio):
      self.audio = None
    return out

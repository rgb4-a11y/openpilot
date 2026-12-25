"""Kestrel's voice as an extra channel mixed into soundd's single output stream.

kestreld writes a 16 kHz mono 16-bit WAV to /dev/shm and posts KestrelSay {"id", "path"} in memory
params. soundd polls it and mixes the audio under its alerts. Safety alerts always win: while one
is playing, Kestrel is ducked to DUCK_GAIN.

soundd's stream runs at 48 kHz, so every clip is leveled and resampled to the stream rate when it is loaded.
That takes a quarter second for a long reply, so it has its own thread: soundd's main loop is what starts
alarms, and it must never wait for her. `mix` runs in the sounddevice callback thread and `poll` in the main
loop; the clip and its play position are swapped together under a lock.
"""
import platform
import threading
import wave

import numpy as np

from openpilot.common.params import Params

KESTREL_GAIN = 1.0
DUCK_GAIN = 0.1        # clips are leveled up first, so under an alert she is as quiet as before
TARGET_RMS = 0.32      # -10 dBFS; her TTS arrives near -18, too quiet to hear on the road (2026-12-22)
MAX_BOOST = 4.0
PEAK_LIMIT = 0.97
MAX_SECONDS = 60.0     # never hold more than a minute of her voice in soundd


def load_wav_mono(path: str, out_rate: int, level: bool = False) -> np.ndarray | None:
  """Read a mono 16-bit WAV and resample it to out_rate. None on anything unexpected.

  level: make it loud too. Done before resampling, on a third of the samples; interpolating never adds a peak."""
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
  if level:
    data = level_voice(data, rate)
  if rate != out_rate and len(data):
    n = int(len(data) * out_rate / rate)
    data = np.interp(np.linspace(0, len(data) - 1, n), np.arange(len(data)), data).astype(np.float32)
  return data


def level_voice(x: np.ndarray, rate: int) -> np.ndarray:
  """Make her voice loud: boost toward TARGET_RMS, with a look-ahead limiter so peaks never clip."""
  if not len(x):
    return x
  loud = x[np.abs(x) > 0.01]
  if not len(loud):
    return x
  gain = float(np.clip(TARGET_RMS / np.sqrt(np.mean(loud ** 2)), 1.0, MAX_BOOST))
  block = max(1, rate // 200)   # 5 ms
  n = -(-len(x) // block)
  peaks = np.abs(np.pad(x, (0, n * block - len(x)))).reshape(n, block).max(1) * gain
  g = np.minimum(1.0, PEAK_LIMIT / np.maximum(peaks, 1e-6))
  # each block takes the lowest gain of its neighbours, so interpolating between centers never overshoots
  p = np.pad(g, 1, mode="edge")
  g = np.minimum(np.minimum(p[:-2], p[1:-1]), p[2:])
  centers = (np.arange(n) + 0.5) * block
  out = x * gain * np.interp(np.arange(len(x)), centers, g)
  return np.clip(out, -PEAK_LIMIT, PEAK_LIMIT).astype(np.float32)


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
      if req.get("stop"):
        with self.lock:
          self.audio, self.pos = None, 0
      else:
        threading.Thread(target=self._load, args=(self.last_id, str(req.get("path", ""))), daemon=True).start()
    except Exception:
      return

  def _load(self, rid, path: str) -> None:
    try:
      audio = load_wav_mono(path, self.out_rate, level=True)
    except Exception:
      return
    if audio is None:
      return
    with self.lock:
      if rid == self.last_id:   # not stopped or replaced meanwhile
        self.audio, self.pos = audio, 0

  def mix(self, frames: int, alert_active: bool) -> np.ndarray:
    """Audio callback only. Never raises: an error here would stop the stream the alarms use."""
    try:
      return self._mix(frames, alert_active)
    except Exception:
      self.audio = None
      return np.zeros(frames, dtype=np.float32)

  def _mix(self, frames: int, alert_active: bool) -> np.ndarray:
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

"""On-device "Hey Kestrel" with microWakeWord (the same model the house satellites use).

pymicro-wakeword and pymicro-features are vendored under third_party/kestrel_ww/<machine>, because
the comma's Python env is baked into AGNOS. Audio never leaves the car until the wake word fires.
"""
import os
import platform
import sys
from pathlib import Path

from openpilot.common.basedir import BASEDIR

MODELS_DIR = Path(__file__).parent / "models"
VENDOR_DIR = Path(BASEDIR) / "openpilot" / "third_party" / "kestrel_ww"


def _add_vendor_path() -> None:
  vend = VENDOR_DIR / platform.machine()
  if vend.is_dir() and str(vend) not in sys.path:
    sys.path.insert(0, str(vend))


class WakeWord:
  def __init__(self, model_json: str | None = None):
    _add_vendor_path()
    from pymicro_wakeword import MicroWakeWord, MicroWakeWordFeatures, Model
    self._features_cls = MicroWakeWordFeatures
    path = Path(model_json) if model_json else MODELS_DIR / "hey_kestrel.json"
    if path.exists():
      self.model = MicroWakeWord.from_config(path)
    else:
      # Fallback so the pipeline is testable before the Kestrel model is copied in.
      self.model = MicroWakeWord.from_builtin(Model.OKAY_NABU)
    self.name = self.model.wake_word
    self.features = MicroWakeWordFeatures()

  def process(self, pcm16: bytes) -> bool:
    hit = False
    for f in self.features.process_streaming(pcm16):
      if self.model.process_streaming(f):
        hit = True
    return hit

  def reset(self) -> None:
    self.model.reset()
    self.features = self._features_cls()


if __name__ == "__main__":
  # Offline check: python -m openpilot.sunnypilot.kestrel.wakeword some_16k_mono.wav [model.json]
  import wave
  w = WakeWord(sys.argv[2] if len(sys.argv) > 2 else None)
  with wave.open(sys.argv[1], "rb") as f:
    data = f.readframes(f.getnframes())
  step = 1600
  hits = [i / 32000 for i in range(0, len(data), step) if w.process(data[i:i + step])]
  print(os.path.basename(sys.argv[1]), w.name, "hits at", [round(h, 2) for h in hits])

"""Speaker Gate check on the comma side.

Speaker Gate is the Kestrel pipeline's STT (stt.speaker_gate on skynet). Its contract, read from live
pipeline runs on 2026-12-08:
  - Rich:      the plain transcript, untouched ("Are you online yet?")
  - anyone else: the words are WITHHELD and replaced by a marker only, e.g. "⟪speaker:unknown:0.44⟫"
So the gate has already failed closed before the text reaches the car: an unknown voice's words never
arrive. The car still refuses any marker whose speaker is not allowed, and refuses empty text.

The car splits a turn (STT here, then text to Kestrel) so it can catch speed commands; this check is
what keeps the second half from bypassing the gate.
"""
import re
from dataclasses import dataclass

DEFAULT_PATTERN = r"⟪\s*speaker\s*:\s*(?P<who>[^:⟫]+?)\s*(?::\s*-?[\d.]+)?\s*⟫"
DEFAULT_SPEAKERS = "rich"


@dataclass(frozen=True)
class GateResult:
  allowed: bool
  speaker: str | None
  text: str           # transcript with any marker removed


class SpeakerGate:
  def __init__(self, pattern: str | None = None, speakers: str | None = None, enabled: bool = True):
    self.enabled = enabled
    self.pattern = re.compile(pattern or DEFAULT_PATTERN, re.IGNORECASE)
    self.speakers = {s.strip().lower() for s in (speakers or DEFAULT_SPEAKERS).split(",") if s.strip()}

  def check(self, transcript: str) -> GateResult:
    transcript = (transcript or "").strip()
    m = self.pattern.search(transcript)
    if not m and self.enabled and ("⟪" in transcript or "⟫" in transcript):
      # A marker we can't read is still a marker: never Rich. (2026-12-22: a score of -0.01 didn't match
      # the pattern, so the marker itself was taken for his words.)
      return GateResult(False, "unknown", "")
    if not m:
      # Speaker Gate passes Rich's words through untagged; anything else never reaches here as words.
      return GateResult(bool(transcript), "rich" if self.enabled else None, transcript)
    who = m.group("who").strip().lower()
    text = (transcript[:m.start()] + transcript[m.end():]).strip()
    allowed = bool(text) and ((not self.enabled) or who in self.speakers)
    return GateResult(allowed, who, text)

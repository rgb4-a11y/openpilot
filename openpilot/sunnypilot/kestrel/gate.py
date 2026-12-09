"""Speaker Gate check on the comma side.

Speaker Gate (on the HA box) tags each transcript with who spoke. Kestrel's own integration drops
voice turns not tagged as Rich, but the car runs STT and the rest of the turn separately (so it can
catch speed commands first), and the second half goes in as text. So the comma must enforce the gate
itself. It fails CLOSED: no recognizable tag means nobody is talking to her.

The tag format is configurable (KestrelGatePattern) because it lives in Speaker Gate's code; the
pattern needs a named group "who". KestrelGateSpeakers is a comma list of allowed speakers.
"""
import re
from dataclasses import dataclass

DEFAULT_PATTERN = r"^\s*\[\[?\s*speaker\s*[:=]\s*(?P<who>[\w .-]+?)\s*\]?\]\s*"
DEFAULT_SPEAKERS = "rich"


@dataclass(frozen=True)
class GateResult:
  allowed: bool
  speaker: str | None
  text: str           # transcript with the tag removed


class SpeakerGate:
  def __init__(self, pattern: str | None = None, speakers: str | None = None, enabled: bool = True):
    self.enabled = enabled
    self.pattern = re.compile(pattern or DEFAULT_PATTERN, re.IGNORECASE)
    self.speakers = {s.strip().lower() for s in (speakers or DEFAULT_SPEAKERS).split(",") if s.strip()}

  def check(self, transcript: str) -> GateResult:
    transcript = transcript or ""
    m = self.pattern.search(transcript)
    if not m:
      # Disabled gate passes untagged speech; enabled gate refuses it.
      return GateResult(not self.enabled, None, transcript.strip())
    who = m.group("who").strip().lower()
    text = (transcript[:m.start()] + transcript[m.end():]).strip()
    allowed = (not self.enabled) or who in self.speakers
    return GateResult(allowed, who, text)

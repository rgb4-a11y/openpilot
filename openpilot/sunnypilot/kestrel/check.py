#!/usr/bin/env python3
"""Kestrel bench check: run over SSH on the comma, car off or on. Talks to HA, never to the car.

  python -m openpilot.sunnypilot.kestrel.check          # everything but sound
  python -m openpilot.sunnypilot.kestrel.check --say    # also plays her voice (soundd must be running:
                                                        # car on, or KestrelBench on)

Checks, in order: params, HA sign-in, the pinned Kestrel pipeline, that a pipeline run's stt-start names
stt.speaker_gate (the car refuses every turn otherwise; this was the open question from the review),
her TTS voice, and the on-device wake word. Prints PASS / FAIL / WARN per line; exits 1 on any FAIL.
The HA token is never printed.
"""
import argparse
import queue
import sys
import time

from openpilot.common.params import Params
from openpilot.sunnypilot.kestrel.ha_client import HAClient, HAError, SAMPLE_RATE
from openpilot.sunnypilot.kestrel.kestreld import SPEAKER_GATE_STT, Kestrel, wav_seconds

PINNED = "01m0bpdn1ydgwnejcyxywxqwmv"


class Report:
  def __init__(self):
    self.failed = False

  def line(self, status: str, what: str, detail: str = "") -> None:
    if status == "FAIL":
      self.failed = True
    print(f"{status:4}  {what}" + (f": {detail}" if detail else ""), flush=True)


def silence(seconds: float) -> "queue.Queue[bytes | None]":
  q: queue.Queue[bytes | None] = queue.Queue()
  chunk = bytes(2 * SAMPLE_RATE // 10)   # 100 ms of 16-bit silence
  for _ in range(int(seconds * 10)):
    q.put(chunk)
  q.put(None)
  return q


def main(argv=None) -> int:
  ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
  ap.add_argument("--say", action="store_true", help="play her voice through the comma speaker")
  args = ap.parse_args(argv)
  r = Report()
  p = Params()

  # 1. params
  r.line("PASS" if p.get_bool("KestrelEnabled") else "WARN", "KestrelEnabled",
         "on" if p.get_bool("KestrelEnabled") else "off: she won't run on the road until it's on")
  url = p.get("KestrelHAUrl", return_default=True) or ""
  token = p.get("KestrelHAToken") or ""
  r.line("PASS" if url else "FAIL", "KestrelHAUrl", url or "missing")
  r.line("PASS" if token else "FAIL", "KestrelHAToken", "set" if token else "missing")
  pid = p.get("KestrelPipelineId", return_default=True) or ""
  r.line("PASS" if pid == PINNED else "WARN", "KestrelPipelineId", pid or "not pinned: follows HA's preferred pipeline")
  gate_on = bool(p.get("KestrelGateEnabled", return_default=True))
  r.line("PASS" if gate_on else "WARN", "Speaker Gate check on the comma", "on" if gate_on else "OFF: speed and distance are off")
  if not url or not token:
    return 1

  ha = HAClient(url, token, pid or None)

  # 2 + 3. sign-in and pipeline
  try:
    t0 = time.monotonic()
    pipe = ha.pipeline()
    r.line("PASS", "HA sign-in", f"{(time.monotonic() - t0) * 1000:.0f} ms")
    r.line("PASS", "pipeline", f"{pipe.get('name')!r} stt={pipe.get('stt_engine')} tts={pipe.get('tts_engine')} " +
                               f"agent={pipe.get('conversation_engine')}")
  except Exception as e:
    r.line("FAIL", "HA sign-in / pipeline", str(e))
    return 1

  # 4. what stt-start names
  try:
    ha.transcribe(silence(1.5), max_seconds=4.0)
  except HAError as e:
    if ha.last_stt_engine is None:
      r.line("FAIL", "pipeline STT run", str(e))
  engine = ha.last_stt_engine
  if engine == SPEAKER_GATE_STT:
    r.line("PASS", "stt-start engine", f"{engine} (car turns will be accepted)")
  elif engine is None:
    r.line("FAIL", "stt-start engine", "HA sent no engine, so every car turn will play the offline tone")
  else:
    r.line("FAIL", "stt-start engine", f"{engine!r}, not {SPEAKER_GATE_STT!r}: every car turn will play the offline tone")

  # 5. her voice
  try:
    t0 = time.monotonic()
    wav = ha.speak_wav("Kestrel's ready in the car.")
    r.line("PASS", "TTS", f"{wav_seconds(wav):.1f} s of audio in {(time.monotonic() - t0) * 1000:.0f} ms")
    if args.say:
      k = Kestrel.__new__(Kestrel)   # no full init: only the shared-memory player is needed
      k.mem = Params("/dev/shm/params")
      k.play(wav)
      r.line("PASS", "played", "you should have heard her (needs soundd running)")
  except Exception as e:
    r.line("FAIL", "TTS", str(e))

  from openpilot.sunnypilot.kestrel import phrases
  r.line("PASS" if phrases.fetch_missing(ha) else "WARN", "offline lines", phrases.PHRASE_DIR)
  svc = p.get("KestrelPhoneService") or ""
  r.line("PASS" if svc else "WARN", "car audio by phone",
         f"phone set, {'on' if p.get_bool('KestrelPhoneAudio') else 'off'}" if svc else "KestrelPhoneService not set")

  # 6. wake word
  try:
    from openpilot.sunnypilot.kestrel.wakeword import WakeWord
    ww = WakeWord()
    r.line("PASS", "wake word", ww.name)
  except Exception as e:
    r.line("FAIL", "wake word", str(e))

  print("\nall good" if not r.failed else "\nsomething failed: see FAIL lines", flush=True)
  return 1 if r.failed else 0


if __name__ == "__main__":
  sys.exit(main())

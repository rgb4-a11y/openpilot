#!/usr/bin/env python3
"""kestreld: Kestrel in the car.

  mic (micd's rawAudioData) -> "Hey Kestrel" on device -> earcon
    -> Kestrel pipeline STT on Home Assistant (Speaker Gate withholds anyone but Rich)
    -> gate check here (fails closed: not Rich = silence)
    -> speed command?  yes: confirm by voice, then ASK card via KestrelSpeedRequest
    -> following distance?  yes: confirm by voice, then ASK selfdrived via KestrelPersonalityRequest
    -> anything else: Kestrel's conversation agent (lights, questions, anything)
    -> reply in her pipeline voice, mixed into soundd

kestreld never touches the car. The only paths to the car are a set-speed request that card's
voice_speed.evaluate accepts or refuses, and a following-distance request that selfdrived's
voice_personality.evaluate accepts or refuses. If HA is unreachable she plays an offline tone and stops.
"""
import glob
import io
import os
import platform
import queue
import threading
import time
import uuid
import wave

import numpy as np

from openpilot.cereal import messaging
from openpilot.common.constants import CV
from openpilot.common.params import Params
from openpilot.common.swaglog import cloudlog
from openpilot.sunnypilot.kestrel import speech
from openpilot.sunnypilot.kestrel.gate import SpeakerGate
from openpilot.sunnypilot.kestrel.ha_client import HAClient, HAError
from openpilot.sunnypilot.kestrel import voice_personality as vp
from openpilot.sunnypilot.kestrel.voice_speed import ACK_KEY, REQ_KEY, ABS_MAX_KPH, MAX_STEP_KPH

SAY_DIR = "/dev/shm" if platform.system() == "Linux" else "/tmp"
SAMPLE_RATE = 16000
MAX_FOLLOW_UPS = 2
CONFIRM_LISTEN_S = 5.0
COMMAND_LISTEN_S = 10.0
SPEAKER_GATE_STT = "stt.speaker_gate"   # the only STT whose untagged text means Rich


def tone(freqs: list[tuple[float, float]], gain: float = 0.35) -> bytes:
  """Kestrel's own earcons: short sine glides, (Hz, seconds) segments with soft edges."""
  parts = []
  for f, d in freqs:
    t = np.arange(int(SAMPLE_RATE * d)) / SAMPLE_RATE
    seg = np.sin(2 * np.pi * f * t) * gain
    fade = min(len(seg) // 4, 400)
    if fade:
      seg[:fade] *= np.linspace(0, 1, fade)
      seg[-fade:] *= np.linspace(1, 0, fade)
    parts.append(seg)
  pcm = (np.concatenate(parts) * 32767).astype(np.int16).tobytes()
  buf = io.BytesIO()
  with wave.open(buf, "wb") as w:
    w.setnchannels(1)
    w.setsampwidth(2)
    w.setframerate(SAMPLE_RATE)
    w.writeframes(pcm)
  return buf.getvalue()


EARCON_WAKE = tone([(660, 0.07), (880, 0.09)])
EARCON_OFFLINE = tone([(520, 0.12), (390, 0.18)])
EARCON_CANCEL = tone([(700, 0.06), (520, 0.08)])


def wav_seconds(wav: bytes) -> float:
  with wave.open(io.BytesIO(wav), "rb") as w:
    return w.getnframes() / float(w.getframerate())


class Kestrel:
  def __init__(self):
    self.params = Params()
    self.mem = Params("/dev/shm/params") if platform.system() != "Darwin" else self.params
    self.state = "idle"
    self.audio_q: queue.Queue[bytes | None] | None = None
    self.need_wake_reset = False
    self.lock = threading.Lock()
    self.conversation_id: str | None = None
    # latest car facts, updated by the main loop
    self.v_cruise_kph = 255.0
    self.engaged = False
    self.personality: int | None = None   # selfdriveState.personality, None until first seen
    self.is_metric = self.params.get_bool("IsMetric")
    self.reload()

  def reload(self) -> None:
    p = self.params
    self.ha = HAClient(p.get("KestrelHAUrl", return_default=True) or "", p.get("KestrelHAToken") or "",
                       p.get("KestrelPipelineId", return_default=True) or None)
    self.gate = SpeakerGate(p.get("KestrelGatePattern") or None, p.get("KestrelGateSpeakers", return_default=True),
                            enabled=bool(p.get("KestrelGateEnabled", return_default=True)))
    self.speed_enabled = bool(p.get("KestrelSpeedEnabled", return_default=True))
    self.personality_enabled = bool(p.get("KestrelPersonalityEnabled", return_default=True))

  # --- state + audio out ------------------------------------------------------
  def set_state(self, state: str) -> None:
    self.state = state
    try:
      self.mem.put("KestrelState", {"state": state, "t": time.monotonic()})
    except Exception:
      pass

  def play(self, wav: bytes) -> None:
    sid = uuid.uuid4().hex[:8]
    path = f"{SAY_DIR}/kestrel_say_{sid}.wav"
    with open(path, "wb") as f:
      f.write(wav)
    try:
      self.mem.put("KestrelSay", {"id": sid, "path": path})
      time.sleep(wav_seconds(wav) + 0.35)  # mic stays deaf to her own voice until she is done
    finally:
      # soundd reads the whole file within 50 ms of the request, so it is done with it by now
      try:
        os.remove(path)
      except OSError:
        pass

  @staticmethod
  def clean_say_files() -> None:
    for p in glob.glob(f"{SAY_DIR}/kestrel_say_*.wav"):
      try:
        os.remove(p)
      except OSError:
        pass

  def say(self, text: str) -> None:
    if not text:
      return
    try:
      wav = self.ha.speak_wav(text)  # still "thinking" on screen while her voice is fetched
      self.set_state("speaking")
      self.play(wav)
    except Exception as e:
      cloudlog.warning(f"kestrel tts failed: {e}")
      self.play(EARCON_OFFLINE)

  # --- listening ----------------------------------------------------------------
  def listen(self, seconds: float) -> str:
    """Open the mic for one utterance and return the raw (still tagged) transcript."""
    q: queue.Queue[bytes | None] = queue.Queue()
    with self.lock:
      self.audio_q = q
    self.set_state("listening")
    try:
      return self.ha.transcribe(q, max_seconds=seconds, require_stt=SPEAKER_GATE_STT if self.gate.enabled else None)
    finally:
      with self.lock:
        self.audio_q = None
      self.set_state("thinking")

  # --- a full turn ---------------------------------------------------------------
  def turn(self) -> None:
    try:
      self.play(EARCON_WAKE)
      follow_ups = 0
      while True:
        raw = self.listen(COMMAND_LISTEN_S)
        g = self.gate.check(raw)
        cloudlog.info(f"kestrel heard speaker={g.speaker} allowed={g.allowed} text={g.text!r}")
        if not g.allowed or not g.text:
          return  # not Rich, or nothing said: complete silence, per his rule

        # Car commands only from the first thing said after the wake word (so a follow-up like
        # "set it to 70" about the thermostat stays a house command), and never with Speaker Gate off.
        car_ok = self.gate.enabled and follow_ups == 0
        cmd = speech.parse_speed(g.text) if car_ok and self.speed_enabled else None
        if cmd is not None:
          self.speed_turn(cmd)
          return
        pcmd = speech.parse_personality(g.text) if car_ok and self.personality_enabled else None
        if pcmd is not None:
          self.personality_turn(pcmd)
          return

        reply = self.ha.converse(g.text, self.conversation_id)
        self.conversation_id = reply.conversation_id
        self.say(reply.speech)
        if not reply.continue_conversation or follow_ups >= MAX_FOLLOW_UPS:
          return
        follow_ups += 1
    except (HAError, OSError, Exception) as e:  # noqa: BLE001 - never let a turn kill the daemon
      cloudlog.warning(f"kestrel turn failed: {e}")
      try:
        self.play(EARCON_OFFLINE)
      except Exception:
        pass
    finally:
      self.set_state("idle")
      self.need_wake_reset = True

  def speed_turn(self, cmd: speech.SpeedCommand) -> None:
    self.is_metric = self.params.get_bool("IsMetric")  # can change between turns
    to_kph = 1.0 if self.is_metric else CV.MPH_TO_KPH
    if not self.engaged or self.v_cruise_kph >= 250:
      self.say("Cruise isn't engaged, so I can't set a speed.")
      return
    current = round(self.v_cruise_kph / to_kph)
    target = current + cmd.value if cmd.relative else cmd.value
    target_kph = target * to_kph
    if target_kph > ABS_MAX_KPH:
      self.say(f"That's above my limit of {speech.speakable_speed(round(ABS_MAX_KPH / to_kph), self.is_metric)}.")
      return
    if abs(target_kph - self.v_cruise_kph) > MAX_STEP_KPH + 0.05:
      self.say(f"That's too big a jump from {current}. Twenty at a time.")
      return
    if target == current:
      self.say(f"You're already set at {current}.")
      return

    self.say(f"Set {target}?")
    answer = self.gate.check(self.listen(CONFIRM_LISTEN_S))
    if not answer.allowed or speech.parse_confirm(answer.text) is not True:
      self.play(EARCON_CANCEL)
      return

    ack = self.ask_car(REQ_KEY, ACK_KEY, {"kph": target_kph})
    if ack and ack.get("ok"):
      self.say(f"{target}.")
    else:
      reason = (ack or {}).get("reason", "no_answer")
      cloudlog.warning(f"kestrel speed refused: {reason}")
      self.say({"not_engaged": "Cruise isn't engaged.", "driver_buttons": "You've got the buttons, I'll leave it.",
                "stale": "That took too long, so I left it."}.get(reason, "I couldn't change it."))

  def ask_car(self, req_key: str, ack_key: str, body: dict) -> dict | None:
    """Write a one-shot request for the car side to judge, and wait up to 1 s for its answer."""
    rid = uuid.uuid4().hex[:8]
    self.mem.put(req_key, {"id": rid, "t": time.monotonic(), **body})
    for _ in range(20):
      time.sleep(0.05)
      a = self.mem.get(ack_key)
      if a and a.get("id") == rid:
        return a
    return None

  def op_long(self) -> bool:
    try:
      from opendbc.car.structs import car
      cp = self.params.get("CarParams")
      return bool(cp) and messaging.log_from_bytes(cp, car.CarParams).openpilotLongitudinalControl
    except Exception:
      return False

  def personality_turn(self, cmd: speech.PersonalityCommand) -> None:
    if not self.op_long():
      self.say("Following distance only works when openpilot is driving the speed.")
      return
    current = self.personality
    if cmd.target is not None:
      target = cmd.target
    elif current is None:
      self.say("I can't see the following distance yet.")
      return
    else:
      target = current + cmd.step
      if target > vp.RELAXED:
        self.say("You're already at the longest following distance.")
        return
      if target < vp.AGGRESSIVE:
        self.say("You're already at the shortest following distance.")
        return
    name = vp.NAMES[target]
    if target == current:
      self.say(f"You're already on {name}.")
      return

    self.say(f"Following distance {name}?")
    answer = self.gate.check(self.listen(CONFIRM_LISTEN_S))
    if not answer.allowed or speech.parse_confirm(answer.text) is not True:
      self.play(EARCON_CANCEL)
      return

    ack = self.ask_car(vp.REQ_KEY, vp.ACK_KEY, {"personality": target})
    if ack and ack.get("ok"):
      self.say(f"{name.capitalize()}.")
    else:
      reason = (ack or {}).get("reason", "no_answer")
      cloudlog.warning(f"kestrel personality refused: {reason}")
      self.say({"not_openpilot_long": "Following distance only works when openpilot is driving the speed.",
                "driver_buttons": "You've got the distance button, I'll leave it.",
                "stale": "That took too long, so I left it."}.get(reason, "I couldn't change it."))

  # --- main loop -------------------------------------------------------------------
  def run(self) -> None:
    from openpilot.sunnypilot.kestrel.wakeword import WakeWord
    self.clean_say_files()
    wake = WakeWord()
    cloudlog.info(f"kestreld up, wake word '{wake.name}'")
    audio_sock = messaging.sub_sock("rawAudioData", conflate=False)
    sm = messaging.SubMaster(["carState", "selfdriveState"])
    self.set_state("idle")
    worker: threading.Thread | None = None

    while True:
      msgs = messaging.drain_sock(audio_sock, wait_for_one=True)
      sm.update(0)
      if sm.updated["carState"]:
        self.v_cruise_kph = sm["carState"].vCruise
      if sm.updated["selfdriveState"]:
        self.engaged = sm["selfdriveState"].enabled
        self.personality = sm["selfdriveState"].personality.raw

      if self.need_wake_reset:
        wake.reset()
        self.need_wake_reset = False

      for m in msgs:
        pcm = bytes(m.rawAudioData.data)
        with self.lock:
          q = self.audio_q
        if q is not None:
          q.put(pcm)
        elif self.state == "idle" and (worker is None or not worker.is_alive()):
          if wake.process(pcm):
            cloudlog.info("kestrel wake")
            self.set_state("listening")
            worker = threading.Thread(target=self.turn, daemon=True)
            worker.start()


def main():
  Kestrel().run()


if __name__ == "__main__":
  main()

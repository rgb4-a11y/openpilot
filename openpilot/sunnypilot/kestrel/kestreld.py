#!/usr/bin/env python3
"""kestreld: Kestrel in the car.

  mic (micd's rawAudioData) -> "Hey Kestrel" on device -> earcon
    -> Kestrel pipeline STT on Home Assistant (Speaker Gate withholds anyone but Rich)
    -> gate check here (fails closed: not Rich = silence)
    -> speed command?  yes: say it, ASK card via KestrelSpeedRequest, then listen for a no or a correction
    -> following distance?  yes: the same, ASKing selfdrived via KestrelPersonalityRequest
    -> "you drive"?  she sets the speed from the signs the car reads, each one said first and ASKed the same way (you_drive.py)
    -> "how fast am I going"?  answer from the car (read-only)
    -> "mark that"?  ASK the UI to press the bookmark (KestrelBookmarkRequest), note it in marks.jsonl
    -> "why did it let go" / "what was that"?  answer from her DriveLog of drops and alerts (read-only)
    -> "how's the drive going"?  miles, time and share steered from her Trip (read-only)
    -> anything else: Kestrel's conversation agent (lights, questions, anything)
    -> reply in her pipeline voice, mixed into soundd

On her own she only speaks up through Callouts (callouts.py): never over an alarm, and only while idle.

At Park, and on reaching home, she hands the house the trip (homecoming.py).
The car's position never leaves the comma.

kestreld never touches the car. The only paths to the car are a set-speed request that card's
voice_speed.evaluate accepts or refuses, and a following-distance request that selfdrived's
voice_personality.evaluate accepts or refuses. A bookmark only keeps a log segment. If HA is unreachable
she says so with a line kept on the comma (or an offline tone if she has none yet) and stops.

Bench mode (KestrelBench, set over SSH): with the car off, manager runs kestreld, micd and soundd parked so
the wake word, Speaker Gate and her voice can be tried in the garage. Car commands are refused while
parked. It turns itself off after BENCH_MAX_S, when the car starts, and on reboot. The scripted check
is `python -m openpilot.sunnypilot.kestrel.check`.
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
from openpilot.sunnypilot.kestrel import bookmark, callouts, explain, homecoming, phrases, speech, you_drive
from openpilot.sunnypilot.kestrel.gate import SpeakerGate
from openpilot.sunnypilot.kestrel.ha_client import HAClient, HAError
from openpilot.sunnypilot.kestrel import voice_personality as vp
from openpilot.sunnypilot.kestrel.voice_speed import ACK_KEY, REQ_KEY, ABS_MAX_KPH, REQUEST_MAX_AGE_S

SAY_DIR = "/dev/shm" if platform.system() == "Linux" else "/tmp"
SAMPLE_RATE = 16000
MAX_FOLLOW_UPS = 2
OBJECT_QUIET_S = 2.5                    # after a car command: this long to start saying no
OBJECT_MAX_S = 8.0                      # and this long to finish it
MAX_CORRECTIONS = 2
UNHEARD = "unheard"
IN_CAR = "[from the car] "              # tells her brain where he is; it strips this (titus function_app.CAR_TAG)
COMMAND_LISTEN_S = 10.0
SPEAKER_GATE_STT = "stt.speaker_gate"   # the only STT whose untagged text means Rich
BENCH_MAX_S = 30 * 60
ONROAD_CHECK_S = 1.0
ACK_WAIT_S = REQUEST_MAX_AGE_S + 0.5    # past this, the car side can only call a request stale
RESTART_MAX_S = 60.0
MIC_WAIT_MS = 200                       # audio comes every 50 ms; without a mic the rest of her keeps going
CALLOUT_FETCH_S = 6.0                   # her voice took longer than this: the moment has passed
# soundd repeats these until the alert clears
LOOPING_SOUNDS = {"promptRepeat", "promptDistracted", "warningSoft", "warningImmediateSystem", "warningImmediateUser"}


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


class HighPass:
  """Cut road and idle rumble below ~100 Hz out of her audio, before the gain.

  Over 80% of the energy in the first drive's clips was under 100 Hz (2026-12-22). It held MicGain down,
  and Speaker Gate's silence trim found no speech at all in it (score exactly 0.00). Fed every chunk, also
  while idle, so an utterance never starts on a filter transient. Adds 32 ms."""
  TAPS = 1023

  def __init__(self, cutoff_hz: float = 100.0):
    n = np.arange(self.TAPS) - (self.TAPS - 1) / 2
    h = -2 * cutoff_hz / SAMPLE_RATE * np.sinc(2 * cutoff_hz / SAMPLE_RATE * n) * np.hamming(self.TAPS)
    h[(self.TAPS - 1) // 2] += 1
    self.h = h.astype(np.float32)
    self.tail = np.zeros(self.TAPS - 1, dtype=np.float32)

  def apply(self, pcm: bytes) -> bytes:
    x = np.concatenate([self.tail, np.frombuffer(pcm, dtype=np.int16).astype(np.float32)])
    self.tail = x[-(self.TAPS - 1):]
    if len(x) < self.TAPS:
      return b""
    return np.clip(np.rint(np.convolve(x, self.h, "valid")), -32768, 32767).astype(np.int16).tobytes()


class MicGain:
  """Boost the comma mic before her audio goes to HA.

  The comma 4 mic arrives ~40x quieter than the house satellites (speech rms ~50-90 vs 2,000-3,700,
  measured 2026-12-21), and Speaker Gate scored Rich 0.10-0.13 on it. The same clips boosted to rms
  ~3,000 scored 0.53-0.57. Fixed gain with a limiter: a loud chunk drops the gain at once so nothing
  clips; it creeps back up afterwards. Reset per utterance. The wake word keeps the raw audio."""
  def __init__(self, gain: float = 40.0, ceiling: float = 24000.0, recover: float = 1.05):
    self.max_gain, self.ceiling, self.recover = gain, ceiling, recover
    self.gain = gain

  def reset(self) -> None:
    self.gain = self.max_gain

  def apply(self, pcm: bytes) -> bytes:
    x = np.frombuffer(pcm, dtype=np.int16).astype(np.float32)
    if not len(x):
      return pcm
    peak = float(np.abs(x).max())
    if peak * self.gain > self.ceiling:
      self.gain = max(1.0, self.ceiling / peak)
    else:
      self.gain = min(self.max_gain, self.gain * self.recover)
    return np.clip(x * self.gain, -32767, 32767).astype(np.int16).tobytes()


def wav_seconds(wav: bytes) -> float:
  with wave.open(io.BytesIO(wav), "rb") as w:
    return w.getnframes() / float(w.getframerate())


class Kestrel:
  def __init__(self):
    self.params = Params()
    self.mem = Params("/dev/shm/params") if platform.system() != "Darwin" else self.params
    self.state = "idle"
    self.audio_q: queue.Queue[bytes | None] | None = None
    self.high_pass = HighPass()
    self.mic_gain = MicGain()
    self.need_wake_reset = False
    self.lock = threading.Lock()
    self.conversation_id: str | None = None
    # latest car facts, updated by the main loop
    self.v_cruise_kph = 255.0
    self.engaged = False
    self.personality: int | None = None   # selfdriveState.personality, None until first seen
    self.v_ego = 0.0
    self.v_dash = 0.0   # what the dash shows, m/s
    self.lat_active = False
    self.onroad = False
    self.drive = explain.DriveLog()       # fed by the main loop, read by the turn thread under self.lock
    self.callouts = callouts.Callouts()   # both fed and read by the main loop, trip also by the turn thread
    self.trip = callouts.Trip()
    self.you_drive = you_drive.YouDrive()   # under self.lock
    self.sign_limit = 0.0                 # m/s, 0 unless read from a sign
    self.limit_source = "unknown"
    self.approach = homecoming.Approach(homecoming.load_home())
    self.gear: str | None = None
    self.stopped = threading.Event()      # set when run() ends, so a restart leaves no old threads behind
    self.house_q: queue.Queue[str] = queue.Queue()   # "report", worked off by house_loop
    self.wake_mono = 0.0
    self.wake_wall = 0.0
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
    self.mark_enabled = bool(p.get("KestrelMarkEnabled", return_default=True))
    self.explain_enabled = bool(p.get("KestrelExplainEnabled", return_default=True))
    self.callouts_enabled = bool(p.get("KestrelCallouts", return_default=True))
    self.homecoming_enabled = bool(p.get("KestrelHomecoming", return_default=True))
    self.phone_service = p.get("KestrelPhoneService") or ""
    self.phone_audio = bool(p.get("KestrelPhoneAudio", return_default=True)) and bool(self.phone_service)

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

  def say(self, text: str) -> bool:
    """Speak on the comma. True only if there was real audio to play, so a question that never came out
    is never followed by listening for its yes."""
    if not text:
      return False
    try:
      wav = self.ha.speak_wav(text)  # still "thinking" on screen while her voice is fetched
      if wav_seconds(wav) < 0.1:
        raise ValueError("her voice came back empty")
      self.set_state("speaking")
      self.play(wav)
      return True
    except Exception as e:
      cloudlog.warning(f"kestrel tts failed: {e}")
      self.play(EARCON_OFFLINE)
      return False

  def reply(self, text: str) -> None:
    """An answer that needs nothing back: from the car's speakers via his phone if that is on, else the
    comma. Confirm questions always use say(): the phone's delay would run into her listening for the yes."""
    if not text:
      return
    if self.phone_audio:
      try:
        self.ha.speak_on_phone(self.phone_service, text)
        self.set_state("speaking")
        time.sleep(min(3.0 + len(text.split()) / 2.5, 45.0))  # a guess: the phone never says when it is done
        return
      except Exception as e:
        cloudlog.warning(f"kestrel phone audio failed: {e}")
    self.say(text)

  def audio_turn(self, car: bool) -> None:
    if car and not self.phone_service:
      self.say("I don't know which phone to use yet.")
      return
    self.phone_audio = car
    self.params.put_bool("KestrelPhoneAudio", car)
    cloudlog.info(f"kestrel phone audio {'on' if car else 'off'}")
    if car:
      self.say("Trying the car speakers.")
      self.reply("This is Kestrel, through your phone. To switch me back, say, use your own speaker.")
    else:
      self.say("Back on my own speaker.")

  def play_problem(self, e: BaseException) -> None:
    kind = phrases.problem(e)
    wav = phrases.load(kind) if kind else None
    if wav:
      self.set_state("speaking")
    self.play(wav or EARCON_OFFLINE)

  def fetch_phrases(self) -> None:
    while not self.stopped.is_set() and not phrases.fetch_missing(self.ha):
      self.stopped.wait(30)

  # --- listening ----------------------------------------------------------------
  def listen(self, seconds: float, quiet_s: float | None = None) -> str:
    """Open the mic for one utterance and return the raw (still tagged) transcript. quiet_s: see transcribe."""
    q: queue.Queue[bytes | None] = queue.Queue()
    with self.lock:
      self.mic_gain.reset()
      self.audio_q = q
    self.set_state("listening")
    try:
      return self.ha.transcribe(q, max_seconds=seconds, require_stt=SPEAKER_GATE_STT if self.gate.enabled else None,
                                quiet_s=quiet_s)
    except HAError as e:
      if "stt-no-text-recognized" in str(e):
        if quiet_s is not None and self.ha.sent_bytes < SAMPLE_RATE:   # under half a second of mic
          raise HAError("no audio reached the speech engine") from e
        return ""   # he said nothing (usually no follow-up): stay quiet, no error tone
      raise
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

        if speech.parse_speed_question(g.text):   # read-only, so fine as a follow-up too
          self.speed_question_turn()
          return

        if self.onroad and speech.parse_trip(g.text):
          self.trip_turn()
          return

        # Whoever talks to the comma is in the car, so the car comes first in follow-ups too (Rich, 2026-12-27:
        # "if I'm talking there, I'm definitely in my car"). Before, those went to the house, which said it
        # couldn't set his speed.
        mcmd = speech.parse_mark(g.text) if self.mark_enabled else None
        if mcmd is not None:
          self.mark_turn(mcmd)
          return
        kind = speech.parse_explain(g.text) if self.explain_enabled else None
        if kind is not None and (follow_ups == 0 or kind != speech.EITHER):   # "what was that?" right after her answer is about it
          self.explain_turn(kind)
          return
        car_audio = speech.parse_audio(g.text)
        if car_audio is not None:
          self.audio_turn(car_audio)
          return

        car_ok = self.gate.enabled   # never with Speaker Gate off
        drive = speech.parse_drive(g.text) if car_ok and self.speed_enabled else None
        if drive is not None and (drive != speech.DRIVE_OFF or self.you_drive.on):   # "I've got it" means nothing when she hasn't
          self.drive_turn(drive)
          return
        cmd = speech.parse_speed(g.text) if car_ok and self.speed_enabled else None
        pcmd = speech.parse_personality(g.text) if car_ok and self.personality_enabled and cmd is None else None
        if (cmd is not None or pcmd is not None) and not self.onroad:
          self.say("The car's off, so I won't touch it. That would have worked on the road.")
          return
        if cmd is not None:
          self.speed_turn(cmd)
          return
        if pcmd is not None:
          self.personality_turn(pcmd)
          return

        reply = self.ha.converse(IN_CAR + g.text, self.conversation_id)
        self.conversation_id = reply.conversation_id
        self.reply(reply.speech)
        if not reply.continue_conversation or follow_ups >= MAX_FOLLOW_UPS:
          return
        follow_ups += 1
    except (HAError, OSError, Exception) as e:
      cloudlog.warning(f"kestrel turn failed: {e}")
      try:
        self.play_problem(e)
      except Exception:
        pass
    finally:
      self.set_state("idle")
      self.need_wake_reset = True

  def speed_question_turn(self) -> None:
    if not self.onroad:
      self.reply("The car's off.")
      return
    self.is_metric = self.params.get_bool("IsMetric")
    to_unit = CV.MS_TO_KPH if self.is_metric else CV.MS_TO_MPH
    v = round(self.v_dash * to_unit)
    text = "You're stopped." if v < 1 else f"You're doing {speech.speakable_speed(v, self.is_metric)}."
    if self.engaged and 0 < self.v_cruise_kph < 250:
      text += f" Cruise is set to {round(self.v_cruise_kph / (1.0 if self.is_metric else CV.MPH_TO_KPH))}."
    self.reply(text)

  def trip_turn(self) -> None:
    self.is_metric = self.params.get_bool("IsMetric")
    with self.lock:
      text = self.trip.summary(time.monotonic(), self.is_metric, self.callouts.alarms)
    self.reply(text)

  # --- coming home ------------------------------------------------------------------
  def fetch_home(self) -> None:
    """Home Assistant's home zone, kept on the comma so an approach works even if it can't be asked again."""
    while not self.stopped.is_set():
      try:
        home = self.ha.home_position()
        homecoming.save_home(home)
        with self.lock:
          self.approach.home = home
        return
      except Exception as e:
        cloudlog.info(f"kestrel home zone not read yet: {type(e).__name__}")   # never the reply: it holds the address
        self.stopped.wait(30)

  def house_loop(self) -> None:
    """Its own thread: the house is told even while she's talking, and a slow network never holds up the car."""
    wait = 5.0
    while not self.stopped.is_set():
      try:
        what = self.house_q.get(timeout=wait)
      except queue.Empty:
        self.send_report((0.0,))   # one the last power cut or a dead spot held back
        wait = 30.0
        continue
      try:
        self.report_drive()
      except Exception as e:
        cloudlog.warning(f"kestrel {what} failed: {type(e).__name__}")

  def report_drive(self) -> None:
    with self.lock:
      if self.trip.meters < homecoming.REPORT_MIN_M:
        return
      report = self.trip.report(time.monotonic(), self.is_metric, self.callouts.alarms)
    report["ended"] = int(time.time())  # noqa: TID251 - the house needs the wall clock
    homecoming.save_report(report)
    self.send_report((0.0, 1.0, 3.0))   # parked: the power can go within seconds, so the first try is at once

  def send_report(self, waits: tuple[float, ...]) -> None:
    for wait in waits:
      time.sleep(wait)
      report = homecoming.load_report()
      if report is None:
        return
      try:
        self.ha.run_script("kestrel_drive_report", report)
        homecoming.clear_report(report)
        cloudlog.info("kestrel handed over the drive")
        return
      except Exception as e:
        cloudlog.warning(f"kestrel drive report not sent: {type(e).__name__}")

  def call_out(self, c: callouts.Callout) -> None:
    """Something she says on her own: always from the comma, and silent if it can't be said."""
    try:
      asked = time.monotonic()
      wav = phrases.load(c.line) if c.line else self.ha.speak_wav(c.text)
      if time.monotonic() - asked > CALLOUT_FETCH_S or self.callouts.alarm_on:
        cloudlog.info("kestrel callout dropped: too late, or an alarm started")
        return
      if wav and wav_seconds(wav) >= 0.1:
        self.set_state("speaking")
        self.play(wav)
    except Exception as e:
      cloudlog.warning(f"kestrel callout failed: {e}")
    finally:
      self.set_state("idle")
      self.need_wake_reset = True

  def objection(self, judge):
    """Listen while it happens. FINE for silence, else what judge makes of his words. UNHEARD: there were
    words, but Speaker Gate didn't know the voice. It withholds them and misses some short ones of his, so
    that may have been his no. Raises when the mic or the network can't show that he was silent."""
    raw = self.listen(OBJECT_MAX_S, quiet_s=OBJECT_QUIET_S)
    if not raw.strip():
      cloudlog.info("kestrel no objection")
      return speech.FINE
    g = self.gate.check(raw)
    cloudlog.info(f"kestrel after-word speaker={g.speaker} allowed={g.allowed} text={g.text!r}")
    return judge(g.text) if g.allowed else UNHEARD

  def set_mph(self, kph: float) -> int:
    return round(kph / (1.0 if self.is_metric else CV.MPH_TO_KPH))

  def speed_refused(self, ack: dict | None) -> None:
    reason = (ack or {}).get("reason", "no_answer")
    cloudlog.warning(f"kestrel speed refused: {reason}")
    self.say({"not_engaged": "Cruise isn't engaged.", "driver_buttons": "You've got the buttons, I'll leave it.",
              "driver_changed": "You've set it yourself, so I'll leave it.",
              "stale": "That took too long, so I left it."}.get(reason, "I couldn't change it."))

  def speed_turn(self, cmd: speech.SpeedCommand) -> None:
    """Say it, start it, and listen for a no while the car steps there."""
    self.is_metric = self.params.get_bool("IsMetric")  # can change between turns
    to_kph = 1.0 if self.is_metric else CV.MPH_TO_KPH
    before = None   # his set speed from before any of this, for "no"
    for _ in range(MAX_CORRECTIONS + 1):
      if not self.engaged or self.v_cruise_kph >= 250:
        self.say("Cruise isn't engaged, so I can't set a speed.")
        return
      start = self.v_cruise_kph if before is None else before
      target = self.set_mph(start) + cmd.value if cmd.relative else cmd.value
      target_kph = target * to_kph
      if target_kph > ABS_MAX_KPH:
        self.hold_speed(before)
        self.say(f"That's above my limit of {speech.speakable_speed(round(ABS_MAX_KPH / to_kph), self.is_metric)}.")
        return
      if before is None and target == self.set_mph(start):
        self.say(f"You're already set at {target}.")
        return

      self.hold_speed(before)   # a correction: don't keep climbing to the wrong number while she talks
      now_kph = self.v_cruise_kph
      if not self.say(f"Okay, setting the speed to {target}."):
        return   # he got the error tone instead of the number, so she doesn't touch it
      if before is None and abs(self.v_cruise_kph - now_kph) > 0.05:
        self.speed_refused({"reason": "driver_changed"})
        return
      ack = self.ask_car(REQ_KEY, ACK_KEY, {"kph": target_kph})
      if not (ack and ack.get("ok")):
        self.speed_refused(ack)
        return
      before = start

      try:
        said = self.objection(lambda text, target=target, cmd=cmd: speech.parse_speed_objection(text, target, cmd))
      except Exception:
        self.hold_speed(before)   # she can't hear a no, so she doesn't go on
        raise
      if said == speech.FINE:
        return
      if said == speech.NO:
        ack = self.ask_car(REQ_KEY, ACK_KEY, {"kph": before, "undo": True})
        if ack and ack.get("ok"):
          self.say(f"Okay, back to {self.set_mph(before)}.")
        else:
          self.speed_refused(ack)
        return
      if not isinstance(said, speech.SpeedCommand):
        at = self.hold_speed(before)
        self.say("I heard something, so I stopped." if at is None else f"I heard something, so I stopped at {self.set_mph(at)}.")
        return
      cmd = said
    self.hold_speed(before)
    self.say("I keep getting that wrong, so I stopped.")

  # --- "you drive" ------------------------------------------------------------------
  def signed_limit(self) -> int:
    """The limit read from a sign, in the car's display unit, 0 for none."""
    return round(self.sign_limit * (CV.MS_TO_KPH if self.is_metric else CV.MS_TO_MPH))

  def drive_turn(self, what: str) -> None:
    self.is_metric = self.params.get_bool("IsMetric")
    if what == speech.DRIVE_ASK:
      self.say("Yes, I'm setting the speed from the signs." if self.you_drive.on else "No, the speed is yours.")
      return
    if what == speech.DRIVE_OFF:
      self.drive_off()
      self.say(f"Okay, it's yours. The speed stays at {self.set_mph(self.v_cruise_kph)}." if self.engaged else "Okay, it's yours.")
      return
    if not self.onroad:
      self.say("The car's off, so I won't touch it. That would have worked on the road.")
      return
    if self.you_drive.on:
      self.say("I already have the speed.")
      return
    if not self.engaged or self.v_cruise_kph >= 250:
      self.say("Cruise isn't engaged, so I can't take the speed.")
      return
    if not self.op_long():
      self.say("I can only do that when openpilot is driving the speed.")
      return
    if self.limit_source == "unknown":
      self.say("I can't see the speed limit signs right now.")
      return

    limit, before = self.signed_limit(), self.v_cruise_kph
    now = you_drive.YouDrive.usable(limit)
    if not self.say(f"Okay, I've got the speed. The sign says {limit}." if now else "Okay, I've got the speed. I'll change it at the next sign."):
      return
    if not self.engaged or abs(self.v_cruise_kph - before) > 0.05:
      self.speed_refused({"reason": "driver_changed" if self.engaged else "not_engaged"})
      return
    changed = False
    if now and limit != self.set_mph(before):
      ack = self.ask_car(REQ_KEY, ACK_KEY, {"kph": limit * self.to_kph()})
      if not (ack and ack.get("ok")):
        self.speed_refused(ack)
        return
      changed = True
    with self.lock:
      self.you_drive.start(limit if now else 0)
    cloudlog.info(f"kestrel you drive: on, sign {limit}")
    try:
      said = self.objection(speech.parse_drive_objection)
    except Exception:
      self.drive_off()   # she can't hear a no, so she doesn't go on
      raise
    if said == speech.FINE:
      return
    undone = False
    if changed:
      ack = self.ask_car(REQ_KEY, ACK_KEY, {"kph": before, "undo": True})
      undone = bool(ack and ack.get("ok"))
    self.drive_off()
    back = f" Back to {self.set_mph(before)}." if undone else ""
    self.say(("Okay, it's yours." if said == speech.NO else "I heard something, so it's yours.") + back)

  def drive_off(self) -> None:
    """She stops setting the speed, and a climb she is in the middle of stops where it is."""
    with self.lock:
      was = self.you_drive.on
      self.you_drive.stop()
    if was:
      cloudlog.info("kestrel you drive: off")
      self.ask_car(REQ_KEY, ACK_KEY, {"hold": True})

  def to_kph(self) -> float:
    return 1.0 if self.is_metric else CV.MPH_TO_KPH

  def drive_move(self, m: you_drive.Move) -> None:
    """One line of "you drive", and the speed that goes with it. Nothing is set that she couldn't say."""
    try:
      before = None
      if m.line != you_drive.YOURS:   # still climbing to the sign before? Not past this one
        ack = self.ask_car(REQ_KEY, ACK_KEY, {"hold": True})
        before = ack.get("kph") if ack and ack.get("ok") else None
        if before is None and m.limit is not None:
          self.speed_refused(ack)
          return
      asked = time.monotonic()
      wav = phrases.load(m.line) or self.ha.speak_wav(m.text)
      if self.callouts.alarm_on:
        cloudlog.info("kestrel you drive: an alarm started, so nothing said or set")
        self.drive_again(m)
        return
      if time.monotonic() - asked > CALLOUT_FETCH_S or wav_seconds(wav) < 0.1:
        raise ValueError("her voice didn't come in time")
      self.set_state("speaking")
      self.play(wav)
      if m.limit is None:
        return
      with self.lock:
        still = self.you_drive.on and self.engaged and self.signed_limit() == m.limit and not self.callouts.alarm_on
      if not still or abs(self.v_cruise_kph - before) > 0.05:   # the sign ran out, he took over, or he set his own while she spoke
        cloudlog.info(f"kestrel you drive: {m.limit} no longer wanted")
        return
      ack = self.ask_car(REQ_KEY, ACK_KEY, {"kph": m.limit * self.to_kph()})
      cloudlog.info(f"kestrel you drive: sign {m.limit}, set speed was {self.set_mph(before)}, answer {ack}")
      if not (ack and ack.get("ok")) and (ack or {}).get("reason") not in ("driver_buttons", "not_engaged"):
        self.speed_refused(ack)
    except Exception as e:
      cloudlog.warning(f"kestrel you drive failed: {e}")
      try:
        self.play(EARCON_OFFLINE)
      except Exception:
        pass
    finally:
      self.set_state("idle")
      self.need_wake_reset = True

  def drive_again(self, m: you_drive.Move) -> None:
    """An alarm came first: deal with this sign after it."""
    with self.lock:
      if m.limit is not None and self.you_drive.last == m.limit:
        self.you_drive.last = None

  def drive_step(self, now: float, free: bool) -> you_drive.Move | None:
    """Main loop: anything for "you drive" to do now?"""
    with self.lock:
      if not self.onroad:
        self.you_drive.stop()
        return None
      self.you_drive.update(now, self.engaged, self.limit_source)
      return self.you_drive.next(now, free, self.callouts.alarm_on, self.signed_limit(), self.set_mph(self.v_cruise_kph))

  def hold_speed(self, before: float | None) -> float | None:
    """Stop stepping where it is. Returns the set speed it stopped at. Nothing to stop before her first request."""
    if before is None:
      return None
    ack = self.ask_car(REQ_KEY, ACK_KEY, {"hold": True})
    return ack.get("kph") if ack and ack.get("ok") else None

  def mark_turn(self, cmd: speech.MarkCommand) -> None:
    with self.lock:
      alert = self.drive.last_alert(time.monotonic())
    mark = {
      "time": bookmark.est_now(self.wake_wall or time.time()),  # noqa: TID251 - a mark needs the wall clock
      "unix": round(self.wake_wall or time.time(), 2),  # noqa: TID251
      "segment": bookmark.current_segment(),
      "note": cmd.note,
      "mph": round(self.v_ego * CV.MS_TO_MPH, 1),
      "steering": self.lat_active,
      "engaged": self.engaged,
      "last_alert": None if alert is None else {"text": f"{alert.text1} {alert.text2}".strip(), "event": alert.name,
                                                "seconds_before": round(self.wake_mono - alert.t, 1)},
    }
    ack = self.ask_car(bookmark.REQ_KEY, bookmark.ACK_KEY, {})
    mark["bookmark"] = bool(ack and ack.get("ok"))
    saved = bookmark.save_mark(mark)
    cloudlog.event("kestrel_mark", **mark)
    if mark["bookmark"]:
      self.reply("Marked, with your note." if cmd.note and saved else "Marked.")
    elif saved:
      self.say("I noted it, but the bookmark didn't take.")
    else:
      self.say("I couldn't mark that.")

  def explain_turn(self, kind: str) -> None:
    with self.lock:
      answer = self.drive.explain(time.monotonic(), kind)
    self.reply(answer)

  def ask_car(self, req_key: str, ack_key: str, body: dict) -> dict | None:
    """Write a one-shot request for the car side to judge, and wait for its answer.

    The wait outlives the request: the car side refuses anything older than REQUEST_MAX_AGE_S, so once this
    gives up, the change can no longer happen after she has said it didn't."""
    rid = uuid.uuid4().hex[:8]
    self.mem.put(req_key, {"id": rid, "t": time.monotonic(), **body})
    deadline = time.monotonic() + ACK_WAIT_S
    while time.monotonic() < deadline:
      time.sleep(0.05)
      a = self.mem.get(ack_key)
      if a and a.get("id") == rid:
        return a
    try:
      self.mem.remove(req_key)
    except Exception:
      pass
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
    if target == current:
      self.say(f"You're already on {vp.NAMES[target]}.")
      return

    for _ in range(MAX_CORRECTIONS + 1):
      if not self.say(f"Okay, following distance {vp.NAMES[target]}."):
        return
      if not self.ask_personality(target):
        return
      said = self.objection(lambda text, target=target: speech.parse_personality_objection(text, target))
      if said == speech.FINE:
        return
      if isinstance(said, speech.PersonalityCommand):
        base = current if current is not None else target
        target = said.target if said.target is not None else min(max(base + said.step, vp.AGGRESSIVE), vp.RELAXED)
        continue
      break
    if current is None or self.personality not in (None, target):   # nothing to go back to, or he used the button
      self.say("I'll leave it there.")
    elif self.ask_personality(current):
      self.say(f"Okay, back to {vp.NAMES[current]}." if said == speech.NO else f"I heard something, so it's back on {vp.NAMES[current]}.")

  def ask_personality(self, target: int) -> bool:
    ack = self.ask_car(vp.REQ_KEY, vp.ACK_KEY, {"personality": target})
    if ack and ack.get("ok"):
      return True
    reason = (ack or {}).get("reason", "no_answer")
    cloudlog.warning(f"kestrel personality refused: {reason}")
    self.say({"not_openpilot_long": "Following distance only works when openpilot is driving the speed.",
              "driver_buttons": "You've got the distance button, I'll leave it.",
              "stale": "That took too long, so I left it."}.get(reason, "I couldn't change it."))
    return False

  # --- main loop -------------------------------------------------------------------
  def run(self) -> None:
    from openpilot.sunnypilot.kestrel.wakeword import WakeWord
    self.clean_say_files()
    wake = WakeWord()
    cloudlog.info(f"kestreld up, wake word '{wake.name}'")
    audio_sock = messaging.sub_sock("rawAudioData", conflate=False, timeout=MIC_WAIT_MS)
    sm = messaging.SubMaster(["carState", "selfdriveState", "carStateSP", "carControl", "gpsLocation", "gpsLocationExternal"])
    # every message, not just the latest: a disable reason or a green light can last a single frame
    event_socks = [messaging.sub_sock(s, conflate=False) for s in ("onroadEvents", "onroadEventsSP", "longitudinalPlanSP")]
    self.set_state("idle")
    threading.Thread(target=self.fetch_phrases, daemon=True).start()
    if self.homecoming_enabled:
      threading.Thread(target=self.fetch_home, daemon=True).start()
      threading.Thread(target=self.house_loop, daemon=True).start()
    worker: threading.Thread | None = None

    self.onroad = not self.params.get_bool("IsOffroad")
    bench_until = None
    if not self.onroad and self.params.get_bool("KestrelBench"):
      bench_until = time.monotonic() + BENCH_MAX_S
      cloudlog.info("kestreld bench mode")
      worker = threading.Thread(target=self.bench_hello, daemon=True)
      worker.start()
    next_onroad_check = 0.0

    while True:
      msgs = messaging.drain_sock(audio_sock, wait_for_one=True)
      sm.update(0)
      now = time.monotonic()
      self.feed(sm, event_socks, now)

      if now >= next_onroad_check:
        next_onroad_check = now + ONROAD_CHECK_S
        self.onroad = not self.params.get_bool("IsOffroad")
        if bench_until is not None and (self.onroad or now > bench_until):
          cloudlog.info("kestreld bench mode over")
          self.params.put_bool("KestrelBench", False)   # manager stops us (and micd, soundd) if parked
          bench_until = None

      if self.need_wake_reset:
        wake.reset()
        self.need_wake_reset = False

      if self.callouts_enabled and self.onroad:
        free = self.state == "idle" and (worker is None or not worker.is_alive())
        with self.lock:
          c = self.callouts.next(now, free)
        if c is not None:
          cloudlog.info(f"kestrel callout: {c.text}")
          self.state = "thinking"   # not listening for the wake word until she's done
          worker = threading.Thread(target=self.call_out, args=(c,), daemon=True)
          worker.start()

      move = self.drive_step(now, self.state == "idle" and (worker is None or not worker.is_alive()))
      if move is not None:
        cloudlog.info(f"kestrel you drive: {move.text}")
        self.state = "thinking"
        worker = threading.Thread(target=self.drive_move, args=(move,), daemon=True)
        worker.start()

      for m in msgs:
        pcm = bytes(m.rawAudioData.data)
        clean = self.high_pass.apply(pcm)   # the wake word keeps the raw audio it was tuned on
        with self.lock:
          q = self.audio_q
        if q is not None:
          q.put(self.mic_gain.apply(clean))
        elif self.state == "idle" and (worker is None or not worker.is_alive()):
          try:
            woke = wake.process(pcm)
          except Exception as e:   # one bad chunk must not take her down
            cloudlog.warning(f"kestrel wake word failed on a chunk: {e}")
            woke = False
            self.need_wake_reset = True
          if woke:
            cloudlog.info("kestrel wake")
            self.wake_mono, self.wake_wall = time.monotonic(), time.time()  # noqa: TID251 - wall clock for marks
            self.set_state("listening")
            worker = threading.Thread(target=self.turn, daemon=True)
            worker.start()

  def feed(self, sm, event_socks, now: float) -> None:
    """Latest car facts for her answers. Never raises: a bad message just isn't remembered."""
    try:
      with self.lock:
        if sm.updated["carState"]:
          cs = sm["carState"]
          self.v_cruise_kph = cs.vCruise
          self.v_ego = cs.vEgo
          self.v_dash = cs.vEgoCluster or cs.vEgo
          self.drive.driver(now, cs.steeringPressed, cs.brakePressed, cs.gasPressed)
          self.trip.update(now, self.v_dash, self.lat_active)
          gear = str(cs.gearShifter)
          if gear == "park" and self.gear not in (None, "park"):
            self.tell_house("report")
          self.gear = gear
        if sm.updated["carStateSP"]:
          self.sign_limit = sm["carStateSP"].signLimit
          self.limit_source = str(sm["carStateSP"].limitSource)
        if sm.updated["carControl"]:
          self.lat_active = sm["carControl"].latActive
          self.drive.car(now, lat_active=self.lat_active)
        if sm.updated["selfdriveState"]:
          ss = sm["selfdriveState"]
          self.engaged = ss.enabled
          self.personality = ss.personality.raw
          self.drive.car(now, enabled=ss.enabled)
          self.drive.alert(now, ss.alertText1, ss.alertText2, ss.alertType)
          self.callouts.alert(now, (ss.alertType or "").split("/")[0], str(ss.alertSound) in LOOPING_SOUNDS)
        for name in ("gpsLocationExternal", "gpsLocation"):
          if sm.updated[name] and sm[name].hasFix:
            gps = sm[name]
            if self.approach.update(now, (gps.latitude, gps.longitude), gps.horizontalAccuracy) is not None:
              self.tell_house("report")   # again at Park, if the power lasts
        for sock in event_socks:
          for m in messaging.drain_sock(sock):
            if m.which() == "longitudinalPlanSP":
              e2e = m.longitudinalPlanSP.e2eAlerts   # only ever set with GreenLightAlert / LeadDepartAlert on
              self.callouts.moment(now, "green_light", e2e.greenLightAlert)
              self.callouts.moment(now, "lead_moving", e2e.leadDepartAlert)
              continue
            evs = m.onroadEvents if m.which() == "onroadEvents" else m.onroadEventsSP.events
            self.drive.onroad_events(now, explain.from_capnp(evs))
    except Exception as e:
      cloudlog.warning(f"kestrel feed failed: {e}")

  def tell_house(self, what: str) -> None:
    if self.homecoming_enabled and self.onroad:
      self.house_q.put(what)

  def bench_hello(self) -> None:
    try:
      self.set_state("thinking")
      self.say("Bench mode. Say hey Kestrel.")
    finally:
      self.set_state("idle")
      self.need_wake_reset = True


def main():
  # Manager never restarts a process that exits, so she restarts herself. selfdrived also ignores kestreld
  # (ignored_processes), so even a hard crash here can't disengage openpilot or block engaging.
  backoff = 1.0
  while True:
    started = time.monotonic()
    k = None
    try:
      k = Kestrel()
      k.run()
    except Exception:
      cloudlog.exception("kestreld crashed, restarting")
    finally:
      if k is not None:
        k.stopped.set()
    if time.monotonic() - started > RESTART_MAX_S:
      backoff = 1.0
    time.sleep(backoff)
    backoff = min(backoff * 2, RESTART_MAX_S)


if __name__ == "__main__":
  main()

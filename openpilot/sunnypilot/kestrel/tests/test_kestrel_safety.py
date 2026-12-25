"""Branch review fixes, 2026-12-22: a crash can't disengage, no unheard questions, a strict yes, honest answers."""
import io
import threading
import time
import types
import wave
from pathlib import Path

import pytest

from openpilot.sunnypilot.kestrel.tests.test_kestrel_drive import make_kestrel  # also installs the stubs
from openpilot.common.constants import CV
from openpilot.sunnypilot.kestrel import bookmark, kestreld as kd, voice_personality as vp, voice_speed as vs
from openpilot.sunnypilot.kestrel.gate import SpeakerGate
from openpilot.sunnypilot.kestrel.speech import PersonalityCommand, SpeedCommand, parse_confirm, parse_speed

MPH = CV.MPH_TO_KPH


class Mem(dict):
  def put(self, k, v):
    self[k] = v

  def remove(self, k):
    self.pop(k, None)


def wav(seconds):
  buf = io.BytesIO()
  with wave.open(buf, "wb") as w:
    w.setnchannels(1)
    w.setsampwidth(2)
    w.setframerate(16000)
    w.writeframes(bytes(2 * int(16000 * seconds)))
  return buf.getvalue()


def make_driving(answers=("yes",), voice=None):
  """A Kestrel with the real say / confirm / turn code, at 55 mph set speed. voice() makes each TTS clip."""
  k, _ = make_kestrel([])
  for name in ("say", "play", "speed_turn", "personality_turn", "ask_car", "listen"):
    k.__dict__.pop(name)
  k.gate, k.mem = SpeakerGate(), Mem()
  k.params = types.SimpleNamespace(get_bool=lambda key: False)
  k.v_cruise_kph, k.engaged, k.personality = 55 * MPH, True, vp.STANDARD
  k.op_long = lambda: True
  k.spoken, k.tones, k.listened = [], [], []

  def speak_wav(text):
    clip = voice() if voice else wav(0.5)
    k.spoken.append(text)
    return clip
  k.ha = types.SimpleNamespace(speak_wav=speak_wav)
  k.play = lambda clip: k.tones.append(clip) if clip in (kd.EARCON_OFFLINE, kd.EARCON_CANCEL) else None
  answers = list(answers)

  def listen(seconds):
    k.listened.append(seconds)
    return answers.pop(0)
  k.listen = listen
  return k


def poller(cls, mem):
  v = cls.__new__(cls)
  v.mem, v.frame, v.last_id = mem, 0, None
  return v


def car_answers(k, delay):
  """card's real poller, first looking at the request `delay` seconds after it is written."""
  out, v = [], poller(vs.VoiceSpeed, k.mem)

  def loop():
    seen, end = None, time.monotonic() + 5
    while time.monotonic() < end:
      if seen is None and vs.REQ_KEY in k.mem:
        seen = time.monotonic()
      if seen is not None and time.monotonic() - seen >= delay:
        kph = v.update(55 * MPH, 20 * MPH, True, True, False)
        if kph is not None:
          out.append(round(kph / MPH))
        if vs.ACK_KEY in k.mem:
          return
      time.sleep(0.002)
  t = threading.Thread(target=loop, daemon=True)
  t.start()
  return out, t


# --- a question he never heard ---------------------------------------------------

def tts_down():
  raise OSError("tts down")


@pytest.mark.parametrize("voice", [tts_down, lambda: wav(0), lambda: b"not a wav"])
@pytest.mark.parametrize("ask", [
  lambda k: k.speed_turn(SpeedCommand(70, False)),
  lambda k: k.personality_turn(PersonalityCommand(target=vp.RELAXED)),
])
def test_unspoken_question_is_never_answered(voice, ask):
  k = make_driving(["yes"], voice)
  asked = []
  k.ask_car = lambda *a: asked.append(a)
  ask(k)
  assert k.listened == [] and asked == [] and k.tones == [kd.EARCON_OFFLINE]


def test_spoken_question_and_yes_still_works():
  k = make_driving(["Yes."])
  out, t = car_answers(k, 0)
  k.speed_turn(SpeedCommand(70, False))
  t.join()
  assert out == [70] and k.spoken == ["Set 70?", "70."] and k.tones == []


@pytest.mark.parametrize("answer", ["Turn right up here.", "Yes, 60.", "no", "", "⟪speaker:unknown:0.2⟫"])
def test_anything_but_a_clear_yes_cancels(answer):
  k = make_driving([answer])
  asked = []
  k.ask_car = lambda *a: asked.append(a)
  k.speed_turn(SpeedCommand(70, False))
  assert asked == [] and k.tones == [kd.EARCON_CANCEL]


# --- what counts as a yes -------------------------------------------------------------

@pytest.mark.parametrize("text", [
  "turn right up here", "right", "yeah I told her we would be there by six", "okay so anyway", "are you sure",
  "is that right", "sure is cold out", "make it 65", "set it", "please", "she said yes",
])
def test_talk_is_not_a_yes(text):
  assert parse_confirm(text, 70) is None


@pytest.mark.parametrize("text", [
  "Yes.", "yes please", "Yeah, go ahead.", "yep yep", "um, yes", "Sure, do it.", "Yes, Kestrel.", "yes, set it", "Okay, sounds good.",
  "Yes, 70.", "yes seventy", "yes, set it to 70 miles an hour",
])
def test_plain_yes(text):
  assert parse_confirm(text, 70) is True


def test_yes_to_another_number_is_not_a_yes():
  assert parse_confirm("yes, 60", 70) is None
  assert parse_confirm("yes, 70") is None      # following distance: no number was asked about
  assert parse_confirm("no, 70", 70) is False


# --- she never says no and then it happens -------------------------------------------------

def test_slow_answer_is_waited_for():
  k = make_driving(["yes"])
  out, t = car_answers(k, 1.4)
  k.speed_turn(SpeedCommand(70, False))
  t.join()
  assert out == [70] and k.spoken[-1] == "70."


def test_wait_outlives_every_request():
  assert kd.ACK_WAIT_S > max(vs.REQUEST_MAX_AGE_S, vp.REQUEST_MAX_AGE_S, bookmark.REQUEST_MAX_AGE_S)


def test_unanswered_request_is_withdrawn(monkeypatch):
  monkeypatch.setattr(kd, "ACK_WAIT_S", 0.1)
  k = make_driving(["yes"])
  k.speed_turn(SpeedCommand(70, False))
  assert vs.REQ_KEY not in k.mem and k.spoken[-1] == "I couldn't change it."


# --- a crash stays hers ---------------------------------------------------------------------

def test_selfdrived_ignores_kestreld():
  src = (Path(kd.__file__).parents[2] / "selfdrive/selfdrived/selfdrived.py").read_text(encoding="utf-8")
  line = next(ln for ln in src.splitlines() if "self.ignored_processes =" in ln)
  assert "'kestreld'" in line and "'mapd'" in line


def test_main_restarts_with_backoff(monkeypatch):
  runs, naps = [], []

  class Crashy:
    stopped = types.SimpleNamespace(set=lambda: None)

    def run(self):
      runs.append(1)
      if len(runs) == 9:
        raise KeyboardInterrupt   # what manager's SIGINT looks like: this one must get out
      raise RuntimeError("boom")
  monkeypatch.setattr(kd, "Kestrel", Crashy)
  monkeypatch.setattr(kd, "time", types.SimpleNamespace(monotonic=lambda: 0.0, sleep=naps.append))
  with pytest.raises(KeyboardInterrupt):
    kd.main()
  assert naps == [1, 2, 4, 8, 16, 32, 60, 60]


def test_bad_wake_chunk_does_not_stop_her(monkeypatch):
  from openpilot.sunnypilot.kestrel import wakeword
  seen, resets = [], []

  class Wake:
    name = "test"

    def process(self, pcm):
      seen.append(pcm)
      if len(seen) == 1:
        raise ValueError("bad chunk")
      return False

    def reset(self):
      resets.append(1)
  monkeypatch.setattr(wakeword, "WakeWord", Wake)
  chunk = types.SimpleNamespace(rawAudioData=types.SimpleNamespace(data=bytes(1600)))
  batches = [[chunk], [chunk]]

  def drain(sock, wait_for_one=False):
    if not batches:
      raise KeyboardInterrupt
    return batches.pop(0)
  monkeypatch.setattr(kd, "messaging", types.SimpleNamespace(
    drain_sock=drain, sub_sock=lambda *a, **kw: None, SubMaster=lambda s: types.SimpleNamespace(update=lambda t: None)))
  k = make_driving()
  k.state, k.audio_q, k.high_pass, k.mic_gain = "idle", None, kd.HighPass(), kd.MicGain()
  k.callouts_enabled = True
  k.feed = lambda *a: None
  k.fetch_phrases = lambda: None
  with pytest.raises(KeyboardInterrupt):
    k.run()
  assert len(seen) == 2 and resets == [1]


# --- "drop it 5" -------------------------------------------------------------------------------

@pytest.mark.parametrize("text,value", [
  ("drop it 5", -5), ("Drop 20.", -20), ("drop by 10", -10), ("drop it down 10", -10), ("drop it by five", -5),
  ("drop my speed by 5", -5), ("Kestrel, drop it 5 miles an hour", -5),
])
def test_drop(text, value):
  assert parse_speed(text) == SpeedCommand(value, relative=True)


@pytest.mark.parametrize("text", [
  "how do I drop 20 pounds", "drop 20 dollars in the jar", "drop a bookmark here", "drop the garage light to 5",
])
def test_not_a_drop(text):
  assert parse_speed(text) is None

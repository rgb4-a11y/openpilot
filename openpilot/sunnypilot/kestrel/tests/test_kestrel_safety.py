"""Branch review fixes, 2026-12-22: a crash can't disengage, no unheard questions, a strict yes, honest answers.
Since 2026-12-27 she says it and does it, and he can say no."""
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
from openpilot.sunnypilot.kestrel.speech import FINE, NO, UNCLEAR, PersonalityCommand, SpeedCommand, parse_confirm, \
  parse_personality, parse_personality_objection, parse_speed, parse_speed_objection
from openpilot.sunnypilot.kestrel.tests.test_kestrel import TestTranscribeSttCheck as SttCheck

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
  k.play = lambda clip: k.tones.append(clip) if clip == kd.EARCON_OFFLINE else None
  answers = list(answers)

  k.answers = answers

  def listen(seconds, quiet_s=None):
    k.listened.append(seconds)
    return answers.pop(0)
  k.listen = listen
  return k


class Car:
  """card's side: the real VoiceSpeed on its own thread, holding the set speed kestreld reads back."""
  def __init__(self, k, mph=55, delay=0.0):
    self.k, self.delay = k, delay
    self.v = vs.VoiceSpeed.__new__(vs.VoiceSpeed)
    self.v.mem, self.v.frame, self.v.last_id, self.v.target, self.v.left_at = k.mem, 0, None, None, None
    self.kph = round(mph * MPH, 1)
    self.buttons, self.enabled, self.steps, self.stop = False, True, [], False
    k.v_cruise_kph = self.kph
    self.t = threading.Thread(target=self.loop, daemon=True)
    self.t.start()

  def loop(self):
    seen = None
    while not self.stop:
      seen = (seen or time.monotonic()) if vs.REQ_KEY in self.k.mem else None
      if self.v.target is not None or (seen and time.monotonic() - seen >= self.delay):
        new = self.v.update(self.kph, 20 * MPH, self.enabled, True, self.buttons)
        if new is not None:
          self.kph = self.k.v_cruise_kph = new
          self.steps.append(round(new / MPH))
      time.sleep(0.001)

  def done(self, seconds=0.0):
    time.sleep(seconds)
    self.stop = True
    self.t.join()
    return self.steps


@pytest.fixture
def quick(monkeypatch):
  monkeypatch.setattr(vs, "RAMP_EVERY_S", 0.05)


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


# --- she does it unless he objects (2026-12-27) ------------------------------------------------

@pytest.mark.parametrize("answer", ["", "Yes.", "Thank you.", "Yes, 70.", "yes, set it at 70", "70"])
def test_goes_ahead_without_an_objection(quick, answer):
  k = make_driving([answer])
  car = Car(k, 35)
  k.speed_turn(SpeedCommand(70, False))
  assert car.done(0.6) == [40, 45, 50, 55, 60, 65, 70]
  assert k.spoken == ["Okay, setting the speed to 70."] and k.tones == []


def test_nothing_moves_before_she_has_said_the_number(quick):
  k = make_driving([""])
  car = Car(k, 35)
  heard, speak = [], k.ha.speak_wav

  def speak_wav(text):
    heard.append(list(car.steps))
    return speak(text)
  k.ha.speak_wav = speak_wav
  k.speed_turn(SpeedCommand(70, False))
  car.done()
  assert heard == [[]]


def slow_listen(k, car, seconds, answer):
  def listen(max_s, quiet_s=None):
    k.listened.append(max_s)
    time.sleep(seconds)
    if isinstance(answer, Exception):
      raise answer
    return answer
  k.listen = listen


def test_no_puts_it_back_at_once(quick):
  k = make_driving()
  car = Car(k, 35)
  slow_listen(k, car, 0.17, "No, no, no.")
  k.speed_turn(SpeedCommand(70, False))
  steps = car.done(0.3)
  assert len(steps) >= 3 and steps[-1] == 35 and steps[-2] > 40   # straight back, not step by step
  assert k.spoken[-1] == "Okay, back to 35."


def test_correction_goes_to_the_new_number(quick):
  k = make_driving(["No, I didn't say 50, I said 55.", ""])
  car = Car(k, 45)
  k.speed_turn(SpeedCommand(50, False))
  assert car.done(0.3)[-1] == 55
  assert k.spoken == ["Okay, setting the speed to 50.", "Okay, setting the speed to 55."]


def test_no_after_a_correction_goes_back_to_where_he_was(quick):
  k = make_driving(["no, 65", "no"])
  car = Car(k, 45)
  k.speed_turn(SpeedCommand(55, False))
  assert car.done(0.3)[-1] == 45 and k.spoken[-1] == "Okay, back to 45."


@pytest.mark.parametrize("answer", ["⟪speaker:unknown:0.20⟫", "Turn right up here."])
def test_words_she_cannot_place_stop_the_climb(quick, answer):
  """Speaker Gate withholds the words, so this may have been his no."""
  k = make_driving()
  car = Car(k, 35)
  slow_listen(k, car, 0.12, answer)
  k.speed_turn(SpeedCommand(70, False))
  steps = car.done(0.3)
  assert 35 < steps[-1] < 70 and k.spoken[-1] == f"I heard something, so I stopped at {steps[-1]}."


def test_deaf_stops_the_climb(quick):
  k = make_driving()
  car = Car(k, 35)
  slow_listen(k, car, 0.12, OSError("network gone"))
  with pytest.raises(OSError):
    k.speed_turn(SpeedCommand(70, False))
  assert 35 < car.done(0.3)[-1] < 70


@pytest.mark.parametrize("take_over", ["buttons", "enabled"])
def test_driver_ends_the_climb_and_no_does_not_undo_him(quick, take_over):
  k = make_driving()
  car = Car(k, 35)

  def listen(max_s, quiet_s=None):
    time.sleep(0.12)
    setattr(car, take_over, take_over == "buttons")
    time.sleep(0.05)
    k.at = car.kph
    if take_over == "buttons":     # his press moves it, then he lets go
      car.kph = k.v_cruise_kph = k.at = round(car.kph - 1.6, 1)
      car.buttons = False
    return "no"
  k.listen = listen
  k.speed_turn(SpeedCommand(70, False))
  car.done(0.2)
  assert car.kph == k.at and "back to" not in k.spoken[-1]


def test_his_own_change_while_she_speaks_wins(quick):
  k = make_driving([""])
  car = Car(k, 35)
  speak = k.ha.speak_wav

  def speak_wav(text):
    car.kph = k.v_cruise_kph = round(42 * MPH, 1)
    return speak(text)
  k.ha.speak_wav = speak_wav
  k.speed_turn(SpeedCommand(70, False))
  assert car.done(0.1) == [] and k.spoken[-1] == "You've set it yourself, so I'll leave it."


def test_corrections_run_out(quick):
  k = make_driving(["no, 60", "no, 65", "no, 40"])
  car = Car(k, 45)
  k.speed_turn(SpeedCommand(50, False))
  car.done()
  assert k.answers == [] and k.spoken[-1] == "I keep getting that wrong, so I stopped."


def test_above_the_limit_is_still_refused():
  k = make_driving()
  car = Car(k, 60)
  k.speed_turn(SpeedCommand(90, False))
  assert car.done() == [] and k.spoken == ["That's above my limit of 85 miles an hour."]


# --- the steps ----------------------------------------------------------------------------------

@pytest.mark.parametrize("now,target,want", [
  (35, 70, [40, 45, 50, 55, 60, 65, 70]), (33, 52, [35, 40, 45, 50, 52]), (70, 45, [65, 60, 55, 50, 45]),
  (52, 48, [50, 48]), (50, 51, [51]), (30, 50, [35, 40, 45, 50]),
])
def test_steps(now, target, want):
  v, out = round(now * MPH, 1), []
  while round(v / MPH) != target:
    v = vs.next_step(v, target * MPH, False)
    out.append(round(v / MPH))
  assert out == want


def test_thirty_to_fifty_from_the_cars_own_number():
  """Pressing + from 40 kph leaves "30" at 48.0 kph, which made 30 -> 50 more than 20 mph (2026-12-27)."""
  assert vs.next_step(48.0, 50 * MPH, False) == round(35 * MPH, 1)


def test_steps_are_a_second_apart():
  assert vs.RAMP_EVERY_S == 1.0


def test_interrupted_climb_is_dropped(monkeypatch):
  now = [100.0]
  monkeypatch.setattr(vs, "time", types.SimpleNamespace(monotonic=lambda: now[0]))
  v = vs.VoiceSpeed.__new__(vs.VoiceSpeed)
  v.mem, v.frame, v.last_id = Mem(), 0, None
  v.target, v.left_at, v.step_t = 70 * MPH, 40 * MPH, 100.0
  now[0] = 103.0   # card wasn't asked for 3 s: cruise was off in between
  assert v.update(40 * MPH, 20 * MPH, True, True, False) is None and v.target is None


# --- following distance --------------------------------------------------------------------------

def make_distance(answers):
  k = make_driving(answers)
  k.set_to = []

  def ask_car(req, ack, body):
    k.set_to.append(body["personality"])
    k.personality = body["personality"]
    return {"ok": True}
  k.ask_car = ask_car
  return k


@pytest.mark.parametrize("answer,want,last", [
  ("", [vp.RELAXED], "Okay, following distance relaxed."),
  ("yes", [vp.RELAXED], "Okay, following distance relaxed."),
  ("no", [vp.RELAXED, vp.STANDARD], "Okay, back to standard."),
  ("⟪speaker:unknown:0.20⟫", [vp.RELAXED, vp.STANDARD], "I heard something, so it's back on standard."),
])
def test_distance(answer, want, last):
  k = make_distance([answer])
  k.personality_turn(PersonalityCommand(step=1))
  assert k.set_to == want and k.spoken[-1] == last


def test_distance_correction():
  k = make_distance(["No, I said aggressive.", ""])
  k.personality_turn(PersonalityCommand(target=vp.RELAXED))
  assert k.set_to == [vp.RELAXED, vp.AGGRESSIVE]


@pytest.mark.parametrize("text,want", [
  ("no", NO), ("nope, not that", NO), ("no I said standard", PersonalityCommand(target=1)), ("not relaxed, standard", PersonalityCommand(target=1)),
  ("no, follow closer", PersonalityCommand(step=-1)), ("no don't follow closer", NO), ("thanks", FINE), ("how long until we get there", UNCLEAR),
])
def test_distance_objection(text, want):
  assert parse_personality_objection(text, vp.RELAXED) == want


@pytest.mark.parametrize("text,want", [
  ("Back off a little bit.", 1), ("back off a little", 1), ("back off a bit", 1), ("give me a little bit more room", 1),
])
def test_back_off_a_little_bit(text, want):
  assert parse_personality(text) == PersonalityCommand(step=want)


# --- what counts as an objection -------------------------------------------------------------------

@pytest.mark.parametrize("text,want", [
  ("No, I didn't say 50, I said 55.", 55), ("no, 55", 55), ("I said 55", 55), ("55", 55), ("No, fifty-five.", 55), ("55, not 50", 55),
  ("no no set it to 55", 55), ("no, set the speed to 55 miles an hour", 55), ("make it 55", 55), ("not 50, 55", 55), ("Kestrel, no, 55.", 55),
  ("No.", NO), ("no I didn't say 50", NO), ("wait", NO), ("stop", NO), ("never mind", NO), ("don't do that", NO), ("no, 45 or 55", NO),
  ("no, don't slow down 5", NO), ("that's wrong", NO),
  ("Yes.", FINE), ("okay", FINE), ("Cool, sounds good.", FINE), ("Yes, set it at 50.", FINE), ("I said 50", FINE), ("", FINE), ("perfect thank you", FINE),
  ("exit 42 is coming up", UNCLEAR), ("turn right up here", UNCLEAR), ("that one over there", UNCLEAR), ("we need to be there by six", UNCLEAR),
])
def test_speed_objection(text, want):
  got = parse_speed_objection(text, 50, SpeedCommand(50, False))
  assert got == (SpeedCommand(want, False) if isinstance(want, int) else want)


def test_relative_correction():
  up5 = SpeedCommand(5, True)
  assert parse_speed_objection("no, I said 10", 60, up5) == SpeedCommand(10, True)
  assert parse_speed_objection("no, I said 65", 60, up5) == SpeedCommand(65, False)
  assert parse_speed_objection("no, slow down by 5", 60, up5) == SpeedCommand(-5, True)
  assert parse_speed_objection("no", 60, up5) == NO


# --- silence has to be real silence ------------------------------------------------------------------

@pytest.mark.parametrize("sent,ok", [(0, False), (16000 * 2, True)])
def test_silence_needs_a_working_mic(sent, ok):
  k = make_driving()
  del k.listen
  k.mic_gain, k.audio_q = kd.MicGain(), None

  def transcribe(q, **kw):
    k.ha.sent_bytes = sent
    raise kd.HAError("stt-no-text-recognized: No text recognized")
  k.ha.transcribe = transcribe
  if ok:
    assert k.objection(lambda t: "judged") == FINE
  else:
    with pytest.raises(kd.HAError):
      k.objection(lambda t: "judged")


def transcribe_with(events, chunks, **kw):
  import queue
  q = queue.Queue()
  for _ in range(chunks):
    q.put(bytes(1600))
  c = SttCheck()._client(events)
  return c, lambda: c.transcribe(q, **kw)


def test_run_without_a_transcript_is_not_silence():
  start = [SttCheck.RUN_START, {"type": "run-end", "data": {}}]
  assert transcribe_with(start, 4, max_seconds=1)[1]() == ""
  with pytest.raises(kd.HAError):
    transcribe_with(start, 4, max_seconds=1, quiet_s=0.5)[1]()


@pytest.mark.parametrize("talking,least,most", [(False, 0.1, 0.5), (True, 0.7, 1.5)])
def test_mic_stays_open_only_while_he_talks(talking, least, most):
  import queue
  import websocket
  events = [SttCheck.RUN_START] + ([{"type": "stt-vad-start", "data": {}}] if talking else [])
  c = SttCheck()._client(events)
  ws, q, t0, closed = c._connect(), queue.Queue(), time.monotonic(), []

  def recv():
    if ws.msgs:
      return ws.msgs.pop(0)
    if closed:
      raise OSError("done")
    time.sleep(0.02)
    q.put(bytes(640))
    raise websocket.WebSocketTimeoutException()

  def send_binary(b):
    if len(b) == 1:
      closed.append(time.monotonic() - t0)
  ws.recv, ws.send_binary = recv, send_binary
  c._connect = lambda: ws
  with pytest.raises(OSError):
    c.transcribe(q, max_seconds=0.8, quiet_s=0.2)
  assert least < closed[0] < most


# --- what counts as a yes -------------------------------------------------------------

@pytest.mark.parametrize("text", [
  "turn right up here", "right", "yeah I told her we would be there by six", "okay so anyway", "are you sure",
  "is that right", "sure is cold out", "make it 65", "set it", "please", "she said yes",
])
def test_talk_is_not_a_yes(text):
  assert parse_confirm(text, 70) is None


@pytest.mark.parametrize("text", [
  "Yes.", "yes please", "Yeah, go ahead.", "yep yep", "um, yes", "Sure, do it.", "Yes, Kestrel.", "yes, set it", "Okay, sounds good.",
  "Yes, 70.", "yes seventy", "Yes, set it at 70.", "yes, set it to 70 miles an hour",
])
def test_plain_yes(text):
  assert parse_confirm(text, 70) is True


def test_yes_to_another_number_is_not_a_yes():
  assert parse_confirm("yes, 60", 70) is None
  assert parse_confirm("yes, 70") is None      # following distance: no number was asked about
  assert parse_confirm("no, 70", 70) is False


# --- she never says no and then it happens -------------------------------------------------

def test_slow_answer_is_waited_for(quick):
  k = make_driving([""])
  car = Car(k, 65, delay=1.4)
  k.speed_turn(SpeedCommand(70, False))
  assert car.done() == [70] and k.spoken == ["Okay, setting the speed to 70."]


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

import sys
import types

import pytest

# voice_speed imports Params at module level; the pure function under test does not use it.
if "openpilot.common.params" not in sys.modules:
  try:
    import openpilot.common.params  # noqa: F401
  except Exception:
    stub = types.ModuleType("openpilot.common.params")
    stub.Params = object
    sys.modules["openpilot.common.params"] = stub

from openpilot.common.constants import CV
from openpilot.sunnypilot.kestrel.gate import SpeakerGate
from openpilot.sunnypilot.kestrel.speech import SpeedCommand, parse_confirm, parse_speed, words_to_int
from openpilot.sunnypilot.kestrel.voice_speed import ABS_MAX_KPH, evaluate


@pytest.mark.parametrize("text,expected", [
  ("Set speed to 55", SpeedCommand(55, False)),
  ("set the cruise to fifty five", SpeedCommand(55, False)),
  ("Kestrel, set cruise control to 60 miles an hour.", SpeedCommand(60, False)),
  ("hey kestrel set speed to seventy", SpeedCommand(70, False)),
  ("speed 65", SpeedCommand(65, False)),
  ("go 55", SpeedCommand(55, False)),
  ("cruise at sixty-two", SpeedCommand(62, False)),
  ("can you set the speed to 45 please", SpeedCommand(45, False)),
  ("speed up by five", SpeedCommand(5, True)),
  ("slow down 10", SpeedCommand(-10, True)),
  ("increase speed by 3 mph", SpeedCommand(3, True)),
  ("lower the set speed by two", SpeedCommand(-2, True)),
  ("drop it 20", SpeedCommand(-20, True)),
  ("drop 20", SpeedCommand(-20, True)),
  ("drop by 10", SpeedCommand(-10, True)),
  ("drop it down 10", SpeedCommand(-10, True)),
  ("drop it by five", SpeedCommand(-5, True)),
])
def test_parse_speed(text, expected):
  assert parse_speed(text) == expected


@pytest.mark.parametrize("text", [
  "turn on the office lights",
  "what's the speed limit here",
  "how fast am I going",
  "play some music",
  "set a timer for 5 minutes",
  "turn the speed of the fan to 3",
  "",
])
def test_not_speed(text):
  assert parse_speed(text) is None


def test_words_to_int():
  assert words_to_int("fifty five") == 55
  assert words_to_int("one hundred") == 100
  assert words_to_int("seventy") == 70
  assert words_to_int("banana") is None


@pytest.mark.parametrize("text,expected", [
  ("yes", True), ("Yeah.", True), ("go ahead", True), ("yep do it", True),
  ("no", False), ("cancel", False), ("no wait yes", False), ("never mind", False),
  ("what", None), ("", None), ("the light is green", None),
])
def test_parse_confirm(text, expected):
  assert parse_confirm(text) is expected


class TestGate:
  # Shapes copied from real Kestrel pipeline runs on skynet (2026-12-08)
  def test_rich_plain_passes(self):
    r = SpeakerGate().check("Are you online yet?")
    assert r.allowed and r.text == "Are you online yet?"

  def test_unknown_marker_refused(self):
    r = SpeakerGate().check("⟪speaker:unknown:0.44⟫")
    assert not r.allowed and r.speaker == "unknown" and r.text == ""

  def test_unknown_marker_with_words_still_refused(self):
    assert not SpeakerGate().check("⟪speaker:unknown:0.9⟫ set speed to 85").allowed

  def test_allowed_marker_stripped(self):
    r = SpeakerGate().check("⟪speaker:rich:0.91⟫ lights on")
    assert r.allowed and r.text == "lights on"

  def test_empty_refused(self):
    assert not SpeakerGate().check("   ").allowed

  def test_unreadable_marker_refused(self):
    # if Speaker Gate ever changes its tag format, a stranger's words must not pass as Rich's
    for t in ("[speaker:unknown] set speed to 85", "<guest> lights on", "speaker=unknown set speed to 85",
              "⟪who:unknown⟫ set speed to 85", "{unknown} open the garage"):
      assert not SpeakerGate().check(t).allowed, t

  def test_gate_off_passes_plain_text(self):
    assert SpeakerGate(enabled=False).check("[note] lights on").allowed

  def test_custom_pattern(self):
    g = SpeakerGate(pattern=r"\s*<(?P<who>\w+)>\s*$")
    assert g.check("lights on <rich>").text == "lights on"
    assert not g.check("lights on <guest>").allowed


MPH = CV.MPH_TO_KPH
BASE = {"enabled": True, "own_set_speed": True, "v_cruise_kph": 55 * MPH, "v_cruise_min": 20 * MPH, "buttons_active": False}


def req(kph, t=100.0):
  return {"id": "x", "kph": kph, "t": t}


class TestFence:
  def test_ok(self):
    kph, why = evaluate(req(60 * MPH), 100.5, **BASE)
    assert why == "ok" and kph == round(60 * MPH, 1)

  def test_stale(self):
    assert evaluate(req(60 * MPH), 104.0, **BASE) == (None, "stale")

  def test_not_engaged(self):
    assert evaluate(req(60 * MPH), 100.1, **{**BASE, "enabled": False})[1] == "not_engaged"

  def test_stock_cruise_refused(self):
    assert evaluate(req(60 * MPH), 100.1, **{**BASE, "own_set_speed": False})[1] == "not_openpilot_long"

  def test_buttons_win(self):
    assert evaluate(req(60 * MPH), 100.1, **{**BASE, "buttons_active": True})[1] == "driver_buttons"

  def test_step_limit(self):
    assert evaluate(req(75 * MPH), 100.1, **BASE)[0] is not None          # exactly +20 allowed
    assert evaluate(req(76 * MPH), 100.1, **BASE)[1] == "step_too_big"

  def test_abs_max(self):
    assert evaluate(req(ABS_MAX_KPH + 1), 100.1, **{**BASE, "v_cruise_kph": ABS_MAX_KPH})[1] == "out_of_range"

  def test_below_min(self):
    assert evaluate(req(5), 100.1, **BASE)[1] == "out_of_range"

  def test_garbage(self):
    assert evaluate({"id": "x"}, 100.1, **BASE)[1] == "bad_request"


# --- review fixes, 2026-12-09 ---------------------------------------------------

@pytest.mark.parametrize("text", [
  "Don't do it.", "Don\u2019t do it", "do not do it", "not yet", "no, don't", "hold on", "nah",
])
def test_confirm_negations_are_no(text):
  assert parse_confirm(text) is False


@pytest.mark.parametrize("text", ["That's right.", "Yes, do it", "OK."])
def test_confirm_apostrophe_yes(text):
  assert parse_confirm(text) is True


@pytest.mark.parametrize("text", [
  "set the bedroom fan speed to 3",
  "fan speed 3",
  "turn the bedroom fan speed to 2",
  "the thermostat set to 70",
])
def test_house_speed_phrases_not_car(text):
  assert parse_speed(text) is None


@pytest.mark.parametrize("text,expected", [
  ("set speed 62", SpeedCommand(62, False)),
  ("Kestrel, set it to 70", SpeedCommand(70, False)),
  ("can you set it to 70", SpeedCommand(70, False)),
])
def test_anchored_speed_still_parses(text, expected):
  assert parse_speed(text) == expected


class TestVoiceChannel:
  def _wav(self, tmp_path, rate, n):
    import wave
    import numpy as np
    p = tmp_path / "v.wav"
    with wave.open(str(p), "wb") as w:
      w.setnchannels(1)
      w.setsampwidth(2)
      w.setframerate(rate)
      w.writeframes((np.ones(n) * 16384).astype(np.int16).tobytes())
    return str(p)

  def test_resampled_to_stream_rate(self, tmp_path):
    from openpilot.sunnypilot.kestrel.voice_channel import load_wav_mono
    a = load_wav_mono(self._wav(tmp_path, 16000, 16000), 48000)
    assert len(a) == 48000   # one second stays one second at soundd's 48 kHz

  def test_mix_and_duck(self, tmp_path):
    from openpilot.sunnypilot.kestrel import voice_channel as vc
    ch = vc.VoiceChannel.__new__(vc.VoiceChannel)
    import threading
    ch.lock, ch.pos, ch.last_id, ch.out_rate = threading.Lock(), 0, None, 48000
    ch.audio = vc.load_wav_mono(self._wav(tmp_path, 48000, 100), 48000)
    out = ch.mix(60, alert_active=False, volume=0.5)
    assert abs(out[0] - 0.5 * vc.KESTREL_GAIN * 0.5) < 1e-3   # follows soundd's alert volume
    out = ch.mix(60, alert_active=False, volume=1.0)
    assert abs(out[0] - 0.5 * vc.KESTREL_GAIN) < 1e-3 and out[40] == 0 and not ch.active

  def test_alert_cuts_her_off(self, tmp_path):
    from openpilot.sunnypilot.kestrel import voice_channel as vc
    import threading
    ch = vc.VoiceChannel.__new__(vc.VoiceChannel)
    ch.lock, ch.pos, ch.last_id, ch.out_rate = threading.Lock(), 0, None, 48000
    ch.audio = vc.load_wav_mono(self._wav(tmp_path, 48000, 1000), 48000)
    assert not ch.mix(60, alert_active=True, volume=1.0).any()
    assert not ch.active                                          # dropped, not paused
    assert not ch.mix(60, alert_active=False, volume=1.0).any()   # nothing resumes after the alert

  def test_never_louder_than_an_alert(self, tmp_path):
    from openpilot.sunnypilot.kestrel import voice_channel as vc
    import threading
    ch = vc.VoiceChannel.__new__(vc.VoiceChannel)
    ch.lock, ch.pos, ch.last_id, ch.out_rate = threading.Lock(), 0, None, 48000
    clip = vc.load_wav_mono(self._wav(tmp_path, 48000, 100), 48000)   # samples at 0.5
    for vol in (0.067, 0.2, 1.0, 3.0):
      ch.audio, ch.pos = clip, 0
      # an alert sample of the same level would play at 0.5 * min(vol, 1)
      assert ch.mix(10, alert_active=False, volume=vol)[0] < 0.5 * min(vol, 1.0)

  def test_long_off_rate_clip_refused_in_soundd(self, tmp_path):
    from openpilot.sunnypilot.kestrel import voice_channel as vc
    assert vc.load_wav_mono(self._wav(tmp_path, 16000, 16000 * 10), 48000) is None   # 10 s at 16 kHz: kestreld's job
    assert len(vc.load_wav_mono(self._wav(tmp_path, 48000, 48000 * 10), 48000)) == 48000 * 10

  def test_kestreld_resamples(self, tmp_path):
    import io
    import wave
    from openpilot.sunnypilot.kestrel import voice_channel as vc
    src = open(self._wav(tmp_path, 22050, 22050), "rb").read()
    out = vc.wav_to_rate(src, 48000)
    with wave.open(io.BytesIO(out), "rb") as w:
      assert w.getframerate() == 48000 and abs(w.getnframes() - 48000) <= 1
    same = vc.wav_to_rate(out, 48000)
    assert same is out

  def test_poll_never_raises(self):
    from openpilot.sunnypilot.kestrel import voice_channel as vc
    import threading

    class Mem:
      def __init__(self, v): self.v = v
      def get(self, k): return self.v
    for bad in ["junk", ["x"], {"id": 1, "path": "/nope.wav"}, {"id": 2, "path": None}]:
      ch = vc.VoiceChannel.__new__(vc.VoiceChannel)
      ch.lock, ch.pos, ch.last_id, ch.out_rate, ch.audio = threading.Lock(), 0, None, 48000, None
      ch.mem = Mem(bad)
      ch.poll()
      assert ch.audio is None


class TestVoiceSpeedUpdate:
  class Mem:
    def __init__(self, v):
      self.v, self.acks = v, []
    def get(self, k):
      if isinstance(self.v, Exception):
        raise self.v
      return self.v
    def put(self, k, v): self.acks.append(v)
    def remove(self, k): self.v = None

  def _vs(self, val):
    from openpilot.sunnypilot.kestrel.voice_speed import VoiceSpeed, POLL_EVERY
    vs = VoiceSpeed.__new__(VoiceSpeed)
    vs.mem, vs.frame, vs.last_id = self.Mem(val), POLL_EVERY - 1, None
    return vs

  @pytest.mark.parametrize("val", ["{not json", ["a"], 5, RuntimeError("io"), {"id": "x", "kph": "fast", "t": 0}])
  def test_garbage_never_raises(self, val):
    assert self._vs(val).update(55 * MPH, 20 * MPH, True, True, False) is None

  def test_ok_once(self):
    import time
    vs = self._vs({"id": "a", "kph": 60 * MPH, "t": time.monotonic()})
    assert vs.update(55 * MPH, 20 * MPH, True, True, False) == round(60 * MPH, 1)
    assert vs.mem.acks[-1]["ok"] and vs.mem.v is None


class FakeWS:
  """Plays back HA websocket messages for HAClient.transcribe."""
  def __init__(self, events):
    import json
    self.msgs = [json.dumps({"id": 1, "type": "event", "event": e}) for e in events]
    self.sent = []
  def settimeout(self, t): pass
  def recv(self):
    import websocket
    if not self.msgs:
      raise websocket.WebSocketTimeoutException()
    return self.msgs.pop(0)
  def send(self, s): self.sent.append(s)
  def send_binary(self, b): self.sent.append(b)
  def close(self): pass


class TestTranscribeSttCheck:
  def _client(self, events):
    pytest.importorskip("websocket")
    from openpilot.sunnypilot.kestrel.ha_client import HAClient
    c = HAClient("https://ha.invalid", "t", "pid")
    c._pipeline = {"id": "pid"}
    c._connect = lambda: FakeWS(events)
    return c

  RUN_START = {"type": "run-start", "data": {"runner_data": {"stt_binary_handler_id": 1}}}
  STT_END = {"type": "stt-end", "data": {"stt_output": {"text": "set speed to 62"}}}

  def _run(self, events, require):
    import queue
    q = queue.Queue()
    q.put(b"\x00\x00" * 160)
    q.put(None)
    return self._client(events).transcribe(q, max_seconds=1, require_stt=require)

  def test_speaker_gate_passes(self):
    ev = [self.RUN_START, {"type": "stt-start", "data": {"engine": "stt.speaker_gate"}}, self.STT_END]
    assert self._run(ev, "stt.speaker_gate") == "set speed to 62"

  def test_other_stt_refused(self):
    from openpilot.sunnypilot.kestrel.ha_client import HAError
    ev = [self.RUN_START, {"type": "stt-start", "data": {"engine": "stt.faster_whisper_2"}}, self.STT_END]
    with pytest.raises(HAError):
      self._run(ev, "stt.speaker_gate")

  def test_missing_stt_start_refused(self):
    from openpilot.sunnypilot.kestrel.ha_client import HAError
    with pytest.raises(HAError):
      self._run([self.RUN_START, self.STT_END], "stt.speaker_gate")

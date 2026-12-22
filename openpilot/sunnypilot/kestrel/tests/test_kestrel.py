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

  def test_custom_pattern(self):
    g = SpeakerGate(pattern=r"\s*<(?P<who>\w+)>\s*$")
    assert g.check("lights on <rich>").text == "lights on"
    assert not g.check("lights on <guest>").allowed


MPH = CV.MPH_TO_KPH
BASE = dict(enabled=True, own_set_speed=True, v_cruise_kph=55 * MPH, v_cruise_min=20 * MPH, buttons_active=False)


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
    out = ch.mix(60, alert_active=True)
    assert abs(out[0] - 0.5 * vc.DUCK_GAIN) < 1e-3
    out = ch.mix(60, alert_active=False)
    assert abs(out[0] - 0.5 * vc.KESTREL_GAIN) < 1e-3 and out[40] == 0 and not ch.active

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


# --- following distance (driving personality) ---------------------------------------------------
from openpilot.sunnypilot.kestrel.speech import PersonalityCommand, parse_personality  # noqa: E402
from openpilot.sunnypilot.kestrel import voice_personality as vp  # noqa: E402

REL, STD, AGG = PersonalityCommand(target=2), PersonalityCommand(target=1), PersonalityCommand(target=0)
MORE, LESS = PersonalityCommand(step=1), PersonalityCommand(step=-1)


@pytest.mark.parametrize("text,expected", [
  ("Set following distance to relaxed", REL),
  ("kestrel, set the following distance to far.", REL),
  ("change the gap to normal", STD),
  ("following distance standard", STD),
  ("follow distance aggressive", AGG),
  ("personality relaxed", REL),
  ("switch to aggressive mode", AGG),
  ("relaxed following distance", REL),
  ("close gap", AGG),
  ("more following distance", MORE),
  ("increase the following distance", MORE),
  ("give me more room", MORE),
  ("back off a bit", MORE),
  ("follow further back", MORE),
  ("less following distance", LESS),
  ("follow closer please", LESS),
  ("close the gap", LESS),
  ("tighten up the gap", LESS),
])
def test_parse_personality(text, expected):
  assert parse_personality(text) == expected


@pytest.mark.parametrize("text", [
  "turn on the office lights",
  "how far is the next gas station",
  "is there more room in the garage",
  "set the thermostat to normal",
  "play something relaxing",
  "set speed to 55",
  "back off the volume",
  "what's the distance to home",
  "",
])
def test_not_personality(text):
  assert parse_personality(text) is None


def test_speed_wins_over_personality():
  # kestreld checks speed first; make sure speed phrases are not distance phrases either way
  assert parse_personality("speed up by five") is None
  assert parse_speed("set following distance to relaxed") is None


class TestPersonalityFence:
  def _req(self, p=2, age=0.0):
    return {"id": "a", "personality": p, "t": 100.0 - age}

  def test_ok(self):
    assert vp.evaluate(self._req(), 100.0, True, False) == (2, "ok")

  def test_ok_disengaged_is_fine(self):
    assert vp.evaluate(self._req(0), 100.0, True, False) == (0, "ok")

  def test_stale(self):
    assert vp.evaluate(self._req(age=vp.REQUEST_MAX_AGE_S + 0.1), 100.0, True, False) == (None, "stale")

  def test_future(self):
    assert vp.evaluate(self._req(age=-2.0), 100.0, True, False) == (None, "stale")

  def test_stock_long_refused(self):
    assert vp.evaluate(self._req(), 100.0, False, False) == (None, "not_openpilot_long")

  def test_button_wins(self):
    assert vp.evaluate(self._req(), 100.0, True, True) == (None, "driver_buttons")

  @pytest.mark.parametrize("p", [3, -1, "relaxed", 1.5, True, None])
  def test_bad_value(self, p):
    assert vp.evaluate(self._req(p), 100.0, True, False) == (None, "bad_request")

  def test_garbage(self):
    assert vp.evaluate({}, 100.0, True, False) == (None, "bad_request")
    assert vp.evaluate({"personality": 1, "t": "x"}, 100.0, True, False) == (None, "bad_request")


class TestVoicePersonalityUpdate:
  Mem = TestVoiceSpeedUpdate.Mem

  def _vp(self, val):
    o = vp.VoicePersonality.__new__(vp.VoicePersonality)
    o.mem, o.frame, o.last_id = self.Mem(val), vp.POLL_EVERY - 1, None
    return o

  @pytest.mark.parametrize("val", ["{not json", ["a"], 5, RuntimeError("io"), {"id": "x", "personality": "far", "t": 0}])
  def test_garbage_never_raises(self, val):
    assert self._vp(val).update(True, False) is None

  def test_ok_once(self):
    import time
    o = self._vp({"id": "a", "personality": 0, "t": time.monotonic()})
    assert o.update(True, False) == 0
    assert o.mem.acks[-1] == {"id": "a", "ok": True, "reason": "ok", "personality": 0} and o.mem.v is None

  def test_same_id_used_once(self):
    import time
    req = {"id": "a", "personality": 2, "t": time.monotonic()}
    o = self._vp(req)
    assert o.update(True, False) == 2
    o.mem.v = dict(req)
    for _ in range(vp.POLL_EVERY):
      assert o.update(True, False) is None

  def test_refusal_acked(self):
    import time
    o = self._vp({"id": "b", "personality": 2, "t": time.monotonic()})
    assert o.update(False, False) is None
    assert o.mem.acks[-1]["reason"] == "not_openpilot_long" and not o.mem.acks[-1]["ok"]


class TestFixWav:
  """HA's Kokoro streams its WAV with placeholder sizes (0xFFFFFFFF); seen on the comma 2026-12-21."""

  @staticmethod
  def streamed(pcm: bytes, rate=16000) -> bytes:
    fmt = (1).to_bytes(2, "little") + (1).to_bytes(2, "little") + rate.to_bytes(4, "little") + \
          (rate * 2).to_bytes(4, "little") + (2).to_bytes(2, "little") + (16).to_bytes(2, "little")
    return b"RIFF" + b"\xff\xff\xff\xff" + b"WAVE" + b"fmt " + (16).to_bytes(4, "little") + fmt + \
           b"data" + b"\xff\xff\xff\xff" + pcm

  def test_streamed_header_gets_real_length(self):
    import io
    import wave
    from openpilot.sunnypilot.kestrel.ha_client import fix_wav
    pcm = b"\x01\x00" * 24000 + b"\x07"  # 1.5 s plus a stray half sample
    raw = self.streamed(pcm)
    with wave.open(io.BytesIO(raw)) as w:
      assert w.getnframes() > 10 ** 9  # the bug: 37 hours
    with wave.open(io.BytesIO(fix_wav(raw))) as w:
      assert (w.getnchannels(), w.getsampwidth(), w.getframerate(), w.getnframes()) == (1, 2, 16000, 24000)
      assert w.readframes(24000) == pcm[:-1]

  def test_good_wav_unchanged_in_content(self):
    import io
    import wave
    from openpilot.sunnypilot.kestrel.ha_client import fix_wav
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
      w.setnchannels(1); w.setsampwidth(2); w.setframerate(22050); w.writeframes(b"\x02\x00" * 100)
    with wave.open(io.BytesIO(fix_wav(buf.getvalue()))) as w:
      assert (w.getframerate(), w.getnframes()) == (22050, 100)

  def test_not_wav_passthrough(self):
    from openpilot.sunnypilot.kestrel.ha_client import fix_wav
    assert fix_wav(b"ID3 mp3 data") == b"ID3 mp3 data"


class TestMicGain:
  """The comma 4 mic is ~40x quieter than the house mics (2026-12-21); Speaker Gate needs it boosted."""

  @staticmethod
  def pcm(amplitude: float, n: int = 1600) -> bytes:
    import numpy as np
    t = np.arange(n) / 16000
    return (np.sin(2 * np.pi * 220 * t) * amplitude).astype(np.int16).tobytes()

  @staticmethod
  def level(pcm: bytes) -> tuple[float, float]:
    import numpy as np
    x = np.frombuffer(pcm, dtype=np.int16).astype(np.float32)
    return float(np.sqrt((x ** 2).mean())), float(np.abs(x).max())

  def get(self):
    from openpilot.sunnypilot.kestrel.kestreld import MicGain
    return MicGain()

  def test_quiet_speech_boosted_to_house_level(self):
    rms, _ = self.level(self.get().apply(self.pcm(100)))  # comma speech: rms ~70
    assert 2000 < rms < 4000

  def test_loud_chunk_never_clips_and_gain_recovers(self):
    g = self.get()
    _, peak = self.level(g.apply(self.pcm(20000)))
    assert peak <= 24001
    assert g.gain < 2
    for _ in range(200):
      g.apply(self.pcm(100))
    assert g.gain == 40.0

  def test_reset_and_empty(self):
    g = self.get()
    g.apply(self.pcm(20000))
    g.reset()
    assert g.gain == 40.0
    assert g.apply(b"") == b""

"""Fixes after the first K drives (2026-12-22): rumble filter, gate marker, offline lines, loudness, car audio."""
import socket
import ssl
import types

import numpy as np
import pytest
import requests

from openpilot.sunnypilot.kestrel.tests.test_kestrel_drive import make_kestrel  # also installs the stubs
from openpilot.sunnypilot.kestrel import phrases
from openpilot.sunnypilot.kestrel import voice_channel as vc
from openpilot.sunnypilot.kestrel.gate import SpeakerGate
from openpilot.sunnypilot.kestrel.speech import parse_audio, parse_explain, parse_mark, parse_personality, parse_speed, parse_speed_question


@pytest.mark.parametrize("raw", [
  "⟪speaker:unknown:-0.01⟫", "⟪speaker:unknown:-0.01⟫ set speed to 80", "⟪speaker:unknown:nan⟫ hi",
  "⟪speaker:unknown", "hello ⟫", "⟪speaker:rich:1e-3⟫ hi",
])
def test_any_marker_is_refused(raw):
  r = SpeakerGate().check(raw)
  assert not r.allowed


def test_plain_words_still_pass():
  assert SpeakerGate().check("Set the cruise control to 50 miles an hour.").allowed


def _tone(hz, amp, n=16000):
  return (np.sin(2 * np.pi * hz * np.arange(n) / 16000) * amp).astype(np.int16)


def _rms(b):
  return float(np.sqrt((np.frombuffer(b, np.int16).astype(float)[2000:] ** 2).mean()))


def test_high_pass_cuts_rumble_keeps_voice():
  from openpilot.sunnypilot.kestrel.kestreld import HighPass
  assert _rms(HighPass().apply(_tone(40, 5000).tobytes())) < 50
  assert _rms(HighPass().apply(_tone(200, 5000).tobytes())) == pytest.approx(5000 / 2 ** .5, rel=0.03)


def test_high_pass_chunks_match_whole():
  from openpilot.sunnypilot.kestrel.kestreld import HighPass
  x = (_tone(30, 3000) + _tone(300, 500)).astype(np.int16)
  whole, f = HighPass().apply(x.tobytes()), HighPass()
  parts = b"".join(f.apply(x[i:i + 1600].tobytes()) for i in range(0, len(x), 1600))
  assert parts == whole and len(whole) == 2 * len(x) and f.apply(b"") == b""


def test_level_voice_louder_never_clips():
  t = np.arange(48000) / 48000
  x = (np.sin(2 * np.pi * 200 * t) * 0.6 * np.exp(-((t * 5 % 1) * 5))).astype(np.float32)
  y = vc.level_voice(x, 48000)
  rms = lambda a: np.sqrt((a ** 2).mean())  # noqa: E731
  assert np.abs(y).max() <= vc.PEAK_LIMIT + 1e-6 and rms(y) > 1.5 * rms(x) and len(y) == len(x)
  assert vc.level_voice(np.zeros(100, np.float32), 48000).max() == 0
  assert len(vc.level_voice(np.zeros(0, np.float32), 48000)) == 0


@pytest.mark.parametrize("e,kind", [
  (ssl.SSLCertVerificationError(1, "certificate verify failed: certificate is not yet valid"), "clock"),
  (ssl.SSLCertVerificationError(1, "certificate has expired"), "offline"),
  (socket.gaierror(-3, "Temporary failure in name resolution"), "offline"),
  (requests.exceptions.ConnectionError("x"), "offline"), (TimeoutError(), "offline"),
  (ValueError("bug"), None),
])
def test_problem_kind(e, kind):
  assert phrases.problem(e) == kind


def test_phrases_saved_once(tmp_path, monkeypatch):
  monkeypatch.setattr(phrases, "PHRASE_DIR", str(tmp_path / "p"))
  asked = []
  ha = types.SimpleNamespace(speak_wav=lambda t: asked.append(t) or b"wav")
  assert phrases.load("offline") is None
  assert phrases.fetch_missing(ha) and phrases.fetch_missing(ha) and len(asked) == len(phrases.LINES)
  assert phrases.load("offline") == b"wav"

  def down(t):
    raise OSError
  monkeypatch.setattr(phrases, "PHRASE_DIR", str(tmp_path / "q"))
  assert not phrases.fetch_missing(types.SimpleNamespace(speak_wav=down))


def test_offline_turn_says_so(monkeypatch):
  k, kd = make_kestrel([])

  def down(_):
    raise socket.gaierror(-3, "Temporary failure in name resolution")
  k.listen = down
  monkeypatch.setattr(phrases, "load", lambda n: b"line " + n.encode())
  k.turn()
  assert k.played == [kd.EARCON_WAKE, b"line offline"]
  k.played.clear()
  monkeypatch.setattr(phrases, "load", lambda n: None)
  k.turn()
  assert k.played == [kd.EARCON_WAKE, kd.EARCON_OFFLINE]


@pytest.mark.parametrize("text,want", [
  ("Use the car speakers.", True), ("Hey Kestrel, test the car audio", True), ("switch to car audio", True),
  ("Talk to me through the car's speakers", True), ("use my phone audio", True),
  ("Use your own speaker.", False), ("use the comma speaker", False), ("turn off the car audio", False),
  ("turn up the car audio", None), ("use the office speakers", None), ("play music on the kitchen speaker", None),
  ("start the car", None), ("set speed to 50", None),
])
def test_parse_audio(text, want):
  assert parse_audio(text) is want
  if want is not None:
    assert not (parse_speed(text) or parse_personality(text) or parse_mark(text) or parse_explain(text))


def _phone(k, kd, monkeypatch, fail=False):
  sent, params = [], {}

  def speak(svc, text):
    if fail:
      raise OSError("no")
    sent.append((svc, text))
  k.ha.speak_on_phone = speak
  k.params = types.SimpleNamespace(put_bool=params.__setitem__)
  k.phone_service = "phone"
  monkeypatch.setattr(kd.time, "sleep", lambda s: None)
  return sent, params


def test_car_audio_on_then_replies_go_to_phone(monkeypatch):
  k, kd = make_kestrel(["use the car speakers", "turn on the office lights", "use your own speaker", "hello"])
  sent, params = _phone(k, kd, monkeypatch)
  k.turn()
  assert params == {"KestrelPhoneAudio": True} and k.said == ["Trying the car speakers."] and len(sent) == 1
  k.turn()
  assert sent[-1] == ("phone", "ok") and len(k.said) == 1
  k.turn()
  assert params == {"KestrelPhoneAudio": False}
  k.turn()
  assert k.said[-1] == "ok" and len(sent) == 2


def test_phone_failure_falls_back_to_comma(monkeypatch):
  k, kd = make_kestrel(["hello"])
  _phone(k, kd, monkeypatch, fail=True)
  k.phone_audio = True
  k.turn()
  assert k.said == ["ok"]


def test_car_audio_without_a_phone():
  k, _ = make_kestrel(["use the car speakers"])
  k.turn()
  assert k.said == ["I don't know which phone to use yet."] and not k.phone_audio


# Second drive, 2026-12-22 afternoon: "set my speed" went to the house, and she didn't know his speed.
@pytest.mark.parametrize("text,value,relative", [
  ("Set my speed to 55.", 55, False), ("Set my speed to 55 miles an hour.", 55, False),
  ("set my cruise control to 60", 60, False), ("Can you please set my speed at fifty five?", 55, False),
  ("set speed 45", 45, False), ("bump my speed up to 65", 65, False), ("lower my cruise to 40", 40, False),
  ("slow down to 45", 45, False), ("speed up to 60 miles an hour", 60, False),
  ("increase my speed by 5", 5, True), ("slow down by 5", -5, True),
])
def test_set_my_speed(text, value, relative):
  c = parse_speed(text)
  assert (c.value, c.relative) == (value, relative)
  assert not parse_speed_question(text)


@pytest.mark.parametrize("text", [
  "Excellent. So are you able to set my speed and whatnot now?", "You're supposed to have the ability to set my speed on my cruise control.",
  "set my fan speed to 3", "set the bedroom fan speed to 3", "turn the lights down to 40", "set my alarm to 7", "set my speed to the speed limit",
])
def test_still_not_speed(text):
  assert parse_speed(text) is None and not parse_speed_question(text)


@pytest.mark.parametrize("text", [
  "What speed am I going?", "Can you tell me what speed I'm doing right now?", "Can you tell my current speed?",
  "How fast am I going?", "what's my speed", "Hey Kestrel, how fast are we going right now", "tell me my speed", "what's my set speed",
])
def test_speed_question(text):
  assert parse_speed_question(text) and parse_speed(text) is None


@pytest.mark.parametrize("text", ["what's the speed limit here", "what's my internet speed", "how fast is the vacuum going",
                                  "what's the wind speed", "what is my speed limit"])
def test_not_speed_question(text):
  assert not parse_speed_question(text)


@pytest.mark.parametrize("v,engaged,cruise,onroad,want", [
  (20.93, True, 80.5, True, "You're doing 47 miles an hour. Cruise is set to 50."),
  (20.93, False, 80.5, True, "You're doing 47 miles an hour."), (0.0, True, 255.0, True, "You're stopped."),
  (0.0, False, 255.0, False, "The car's off."),
])
def test_speed_answer(v, engaged, cruise, onroad, want):
  k, _ = make_kestrel(["how fast am I going"], onroad=onroad)
  k.v_dash, k.engaged, k.v_cruise_kph = v, engaged, cruise
  k.params = types.SimpleNamespace(get_bool=lambda key: False)
  k.turn()
  assert k.said == [want] and k.ha.conversed == [] and k.asked == []


def test_silence_is_quiet_but_real_errors_are_not():
  k, kd = make_kestrel([])
  del k.listen   # the real one
  k.mic_gain, k.audio_q = kd.MicGain(), None

  def fail(msg):
    def f(*a, **kw):
      raise kd.HAError(msg)
    return f
  k.ha.transcribe = fail("stt-no-text-recognized: No text recognized")
  k.gate = SpeakerGate()
  k.turn()
  assert k.played == [kd.EARCON_WAKE] and k.said == []
  k.ha.transcribe = fail("stt-stream-failed: x")
  k.turn()
  assert k.played[-1] == kd.EARCON_OFFLINE

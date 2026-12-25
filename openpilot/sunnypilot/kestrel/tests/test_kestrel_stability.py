"""Found in the 2026-12-25 look-over: she must never hold up an alarm, hang without a mic, or speak too late."""
import threading
import time
import types
import wave

import numpy as np
import pytest

from openpilot.sunnypilot.kestrel import callouts, explain, phrases
from openpilot.sunnypilot.kestrel.tests.test_kestrel_drive import make_kestrel


def wav_file(path, seconds, rate=16000, loud=3000):
  with wave.open(str(path), "wb") as w:
    w.setnchannels(1)
    w.setsampwidth(2)
    w.setframerate(rate)
    t = np.arange(int(rate * seconds)) / rate
    w.writeframes((np.sin(2 * np.pi * 220 * t) * loud).astype(np.int16).tobytes())
  return str(path)


def channel(req):
  from openpilot.sunnypilot.kestrel import voice_channel as vc
  ch = vc.VoiceChannel.__new__(vc.VoiceChannel)
  ch.lock, ch.pos, ch.last_id, ch.out_rate, ch.audio = threading.Lock(), 0, None, 48000, None
  ch.mem = types.SimpleNamespace(get=lambda k: req)
  return vc, ch


def wait_for(cond, seconds=5.0):
  end = time.monotonic() + seconds
  while not cond() and time.monotonic() < end:
    time.sleep(0.005)
  return cond()


def test_loading_a_clip_never_blocks_the_alarm_loop(monkeypatch, tmp_path):
  req = {"id": "a", "path": wav_file(tmp_path / "v.wav", 1)}
  vc, ch = channel(req)
  go, real = threading.Event(), vc.load_wav_mono
  monkeypatch.setattr(vc, "load_wav_mono", lambda *a, **k: go.wait(5) and real(*a, **k))
  ch.poll()                       # returns while the clip is still loading
  assert not ch.active
  go.set()
  assert wait_for(lambda: ch.active) and len(ch.audio) == 48000
  assert 0.3 < np.abs(ch.audio).max() <= vc.PEAK_LIMIT


def test_a_clip_stopped_or_replaced_while_loading_never_plays(monkeypatch, tmp_path):
  req = {"id": "a", "path": wav_file(tmp_path / "v.wav", 1)}
  vc, ch = channel(req)
  ch.last_id = "b"
  ch._load("a", req["path"])
  assert not ch.active
  ch._load("b", req["path"])
  assert ch.active
  ch.mem = types.SimpleNamespace(get=lambda k: {"id": "c", "stop": True})
  ch.poll()
  assert not ch.active


def test_her_voice_failing_never_stops_the_audio_stream():
  _, ch = channel(None)
  ch.audio = "not audio"
  assert ch.mix(64, False).tolist() == [0.0] * 64 and not ch.active
  assert ch.mix(64, False).tolist() == [0.0] * 64


def test_holding_the_wheel_keeps_older_causes():
  d = explain.DriveLog()
  d.car(0.0, lat_active=True)
  d.driver(9.8, False, True, False)
  d.car(10.0, lat_active=False)
  for i in range(20 * 120):       # then two minutes of gas and hands on the wheel at 20 Hz
    d.driver(12.0 + i / 20, True, False, True)
  assert d.explain(130.0, "drop") == "Steering let go about 2 minutes ago because you pressed the brake."


def test_input_is_noted_the_moment_it_starts():
  d = explain.DriveLog()
  d.car(0.0, lat_active=True)
  d.driver(5.0, True, False, False)
  d.car(5.05, lat_active=False)
  assert "you turned the wheel" in d.explain(20.0, "drop")


@pytest.mark.parametrize("took,alarm,said", [(1.0, False, 1), (9.0, False, 0), (1.0, True, 0)])
def test_fetched_callout_is_dropped_when_late_or_an_alarm_started(monkeypatch, took, alarm, said):
  k, kd = make_kestrel([])
  clock = [100.0]
  monkeypatch.setattr(kd.time, "monotonic", lambda: clock[0])
  monkeypatch.setattr(kd, "wav_seconds", lambda w: 1.0)

  def speak(text):
    clock[0] += took
    if alarm:
      k.callouts.alert(clock[0], "steerSaturated", True)
    return b"wav"
  k.ha.speak_wav = speak
  k.call_out(callouts.Callout("Why it went off."))
  assert len(k.played) == said and k.need_wake_reset


def test_almost_home_alone_uses_the_kept_line():
  k, _ = make_kestrel([])
  k.ha.run_script = lambda name, data=None: {"say": "Almost home."}
  k.almost_home()
  assert k.callouts._news[0].line == "almost_home"


def test_dropped_connection_is_offline():
  import websocket
  for e in (websocket.WebSocketTimeoutException("x"), websocket.WebSocketConnectionClosedException("x")):
    assert phrases.problem(e) == "offline"


def test_a_crash_leaves_no_threads_behind(monkeypatch):
  from openpilot.sunnypilot.kestrel import kestreld as kd
  made = []

  class K:
    def __init__(self):
      self.stopped = threading.Event()
      made.append(self)
    def run(self):
      raise RuntimeError("boom")

  def sleep(s):
    if len(made) == 2:
      raise KeyboardInterrupt
  monkeypatch.setattr(kd, "Kestrel", K)
  monkeypatch.setattr(kd.time, "sleep", sleep)
  with pytest.raises(KeyboardInterrupt):
    kd.main()
  assert len(made) == 2 and all(k.stopped.is_set() for k in made)


def test_background_threads_end_when_stopped(monkeypatch):
  k, kd = make_kestrel([])
  k.stopped = threading.Event()
  monkeypatch.setattr(kd.phrases, "fetch_missing", lambda ha: False)
  k.ha.home_position = lambda: 1 / 0
  threads = [threading.Thread(target=f, daemon=True) for f in (k.fetch_phrases, k.fetch_home)]
  for t in threads:
    t.start()
  k.stopped.set()
  for t in threads:
    t.join(2)
    assert not t.is_alive()


def test_the_rest_of_her_runs_without_a_mic(monkeypatch):
  """The real wait has a timeout, and an empty one still reaches the callouts."""
  k, kd = make_kestrel([])
  opts, loops, fed = {}, [0], []
  monkeypatch.setattr(kd.Kestrel, "clean_say_files", staticmethod(lambda: None))
  from openpilot.sunnypilot.kestrel import wakeword
  monkeypatch.setattr(wakeword, "WakeWord", lambda: types.SimpleNamespace(name="x", reset=lambda: None, process=lambda p: False))

  def drain(sock, wait_for_one=False):
    loops[0] += 1
    if loops[0] > 3:
      raise KeyboardInterrupt
    return []
  monkeypatch.setattr(kd, "messaging", types.SimpleNamespace(
    drain_sock=drain, sub_sock=lambda name, **kw: opts.setdefault(name, kw),
    SubMaster=lambda s: types.SimpleNamespace(update=lambda t: None)))
  k.stopped, k.homecoming_enabled, k.callouts_enabled, k.state, k.audio_q = threading.Event(), False, True, "idle", None
  k.fetch_phrases = lambda: None
  k.feed = lambda *a: fed.append(1)
  with pytest.raises(KeyboardInterrupt):
    k.run()
  assert 0 < opts["rawAudioData"]["timeout"] <= 1000 and len(fed) == 3
